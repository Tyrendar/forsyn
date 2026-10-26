import math
import subprocess
from dataclasses import asdict
from functools import lru_cache
from typing import Any, Literal

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.analysis.technical import annualization, benchmark_frame
from app.api.marketdata import _instrument
from app.config import REPO_ROOT
from app.db import SessionDep
from app.derivatives import perpetuals
from app.marketdata import registry
from app.marketdata.series import adjustment_mode, load_series
from app.marketdata.types import Timeframe
from app.models import BacktestRun, Instrument, InstrumentType
from app.quant import backtest as bt
from app.quant import stats as qs
from app.quant.presets import constraints_for, cost_preset

router = APIRouter(tags=["quant"])
MAX_BARS = 20_000


def jsonable(x: Any) -> Any:
    """Strict JSON: NaN/inf -> None, numpy scalars -> Python, timestamps -> ISO strings."""
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [jsonable(v) for v in x]
    if isinstance(x, np.generic):
        x = x.item()
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, pd.Timestamp):
        return x.isoformat()
    return x


def _adjust(inst, tf: Timeframe, wanted: bool) -> bool:
    """Adjusted only when requested AND the instrument actually supports adjustment."""
    vdef = registry.VENUES.get(inst.venue.code)
    return wanted and tf == Timeframe.D1 and adjustment_mode(inst, vdef) is not None


@lru_cache
def code_version() -> str | None:
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        return (sha + ("+dirty" if dirty else "")) or None
    except (OSError, subprocess.SubprocessError):
        return None


@router.get("/backtest/strategies", response_model=list[dict[str, Any]])
def strategies() -> list[dict]:
    docs = {
        "buy_and_hold": "Always long (benchmark).",
        "sma_cross": "Long while SMA(fast) > SMA(slow); flat otherwise (long_short: short).",
        "donchian": "Long on a close above the prior N-bar high; exit below the prior M-bar low.",
        "rsi_reversion": "Long when RSI < lower; exit when RSI > upper.",
    }
    return [
        {"name": k, "description": docs[k], "defaults": d, "grid": g}
        for k, (_, d, g) in bt.STRATEGIES.items()
    ]


@router.get("/instruments/{instrument_id}/backtest/defaults", response_model=dict[str, Any])
def defaults(instrument_id: int, session: SessionDep) -> dict:
    inst = _instrument(session, instrument_id)
    costs, cost_note = cost_preset(inst)
    cons, notes = constraints_for(inst)
    return {
        "costs": asdict(costs),
        "constraints": asdict(cons),
        "notes": [cost_note, *notes, "All costs are editable assumptions."],
    }


class CostsIn(BaseModel):
    fee_bps: float = Field(ge=0, le=500)
    spread_bps: float = Field(ge=0, le=1000)
    slippage_bps: float = Field(ge=0, le=1000)
    funding_bps_per_day: float = Field(0, ge=-100, le=100)
    sell_extra_bps: float = Field(0, ge=0, le=500)


class BacktestIn(BaseModel):
    instrument_id: int
    timeframe: Timeframe = Timeframe.D1
    strategy: str
    params: dict[str, Any] = {}
    costs: CostsIn | None = None  # None: venue preset
    allow_short: bool = False  # honoured only where the instrument permits shorting
    adjusted: bool = True
    walk_forward: bool = True
    funding_source: Literal["auto", "constant"] = "auto"  # auto: stored history where it exists


def _validate_params(strategy: str, params: dict) -> dict:
    if strategy not in bt.STRATEGIES:
        raise HTTPException(422, f"unknown strategy {strategy!r}")
    defaults = bt.STRATEGIES[strategy][1]
    unknown = set(params) - set(defaults)
    if unknown:
        raise HTTPException(422, f"unknown parameter(s) for {strategy}: {sorted(unknown)}")
    for k, v in params.items():
        d = defaults[k]
        if isinstance(d, int | float) and not isinstance(d, bool):
            # Window lengths must be whole numbers; bool is an int subclass in Python.
            kind = int if isinstance(d, int) else (int, float)
            if isinstance(v, bool) or not isinstance(v, kind) or not 0 < v <= 1000:
                what = "an integer" if isinstance(d, int) else "a number"
                raise HTTPException(422, f"{k} must be {what} in (0, 1000]")
        if k == "mode" and v not in ("long_only", "long_short"):
            raise HTTPException(422, "mode must be long_only or long_short")
    p = {**defaults, **params}
    if strategy == "sma_cross" and p["fast"] >= p["slow"]:
        raise HTTPException(422, "fast must be smaller than slow")
    if strategy == "rsi_reversion" and not p["lower"] < p["upper"] <= 100:
        raise HTTPException(422, "need lower < upper <= 100")
    return p


@router.post("/backtests", response_model=dict[str, Any])
def create_backtest(body: BacktestIn, session: SessionDep) -> dict:
    inst = _instrument(session, body.instrument_id)
    params = _validate_params(body.strategy, body.params)
    preset, cost_note = cost_preset(inst)
    costs = bt.Costs(**body.costs.model_dump()) if body.costs else preset
    cons, cons_notes = constraints_for(inst)
    cons = bt.Constraints(
        allow_short=cons.allow_short and body.allow_short, skip_locked=cons.skip_locked
    )
    ls = load_series(
        session, inst, body.timeframe, adjusted=_adjust(inst, body.timeframe, body.adjusted)
    )
    df = ls.frame().iloc[-MAX_BARS:]
    if len(df) < 100:
        raise HTTPException(
            422, f"need at least 100 stored {body.timeframe.value} bars, have {len(df)}"
        )
    ppy = annualization(ls, df)
    fund_note = None
    if body.funding_source == "auto" and inst.instrument_type == InstrumentType.PERPETUAL:
        f = perpetuals.funding_frame(session, inst)
        if not f.empty:
            df = df.assign(funding=perpetuals.per_bar_funding(f, df.index))
            covered = float(df["funding"].notna().mean())
            fund_note = (
                f"Funding: settled history ({len(f)} payments, {f.index[0]:%Y-%m-%d} to "
                f"{f.index[-1]:%Y-%m-%d}) on {covered:.0%} of bars; the constant assumption "
                f"({costs.funding_bps_per_day:g} bps/day) elsewhere."
            )
    res = bt.run_backtest(df, body.strategy, params, costs, cons, ppy, body.walk_forward)
    notes = [cost_note, *([fund_note] if fund_note else []), *cons_notes, *ls.notes]
    if ls.freshness in ("stale", "unknown"):
        notes.append(f"Data freshness: {ls.freshness}.")
    if inst.quote_currency == "IRR":
        res.warnings.insert(
            2,
            "Returns are nominal in rials: Iranian inflation and currency depreciation inflate "
            "them; compare against inflation or USD/IRR before judging.",
        )
    result = jsonable(
        {**asdict(res), "notes": notes, "periods_per_year": ppy, "freshness": ls.freshness}
    )
    row = BacktestRun(
        instrument_id=inst.id,
        timeframe=body.timeframe.value,
        strategy=body.strategy,
        params=jsonable(params),
        costs=asdict(costs),
        constraints=asdict(cons),
        adjusted=ls.adjusted,
        data_start=df.index[0].to_pydatetime(),
        data_end=df.index[-1].to_pydatetime(),
        bars=len(df),
        code_version=code_version(),
        result=result,
    )
    session.add(row)
    session.commit()
    return _out(row)


def _out(row: BacktestRun, full: bool = True) -> dict:
    base = {
        "id": row.id,
        "instrument_id": row.instrument_id,
        "timeframe": row.timeframe,
        "strategy": row.strategy,
        "params": row.params,
        "costs": row.costs,
        "constraints": row.constraints,
        "adjusted": row.adjusted,
        "data_start": row.data_start.isoformat(),
        "data_end": row.data_end.isoformat(),
        "bars": row.bars,
        "code_version": row.code_version,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if full:
        return {**base, **row.result}
    m = row.result["metrics"]
    return {
        **base,
        "total_return": m["total_return"],
        "sharpe": m["sharpe"]["value"],
        "max_drawdown": m["max_drawdown"],
        "trades_closed": m["trades_closed"],
    }


@router.get("/backtests", response_model=list[dict[str, Any]])
def list_backtests(
    session: SessionDep, instrument_id: int | None = None, limit: int = Query(50, ge=1, le=200)
) -> list[dict]:
    stmt = select(BacktestRun).order_by(BacktestRun.id.desc()).limit(limit)
    if instrument_id is not None:
        stmt = stmt.where(BacktestRun.instrument_id == instrument_id)
    return [_out(r, full=False) for r in session.scalars(stmt)]


@router.get("/backtests/{backtest_id}", response_model=dict[str, Any])
def get_backtest(backtest_id: int, session: SessionDep) -> dict:
    row = session.get(BacktestRun, backtest_id)
    if row is None:
        raise HTTPException(404, "Backtest not found")
    return _out(row)


@router.get("/instruments/{instrument_id}/analysis/quant", response_model=dict[str, Any])
def quant_stats(instrument_id: int, timeframe: Timeframe, session: SessionDep) -> dict:
    """Return/risk statistics of the instrument itself (buy and hold), with sample sizes."""
    inst = _instrument(session, instrument_id)
    ls = load_series(session, inst, timeframe, adjusted=_adjust(inst, timeframe, True))
    df = ls.frame()
    if len(df) < 30:
        return {
            "instrument_id": inst.id,
            "timeframe": timeframe.value,
            "bars": len(df),
            "warnings": [f"Only {len(df)} bars; need at least 30."],
        }
    ppy = annualization(ls, df)
    r = qs.simple_returns(df["close"])
    equity = df["close"] / df["close"].iloc[0]
    bench_df, bench_info = benchmark_frame(session, inst, timeframe)
    beta = None
    if bench_df is not None:
        b, rho, n = qs.beta(r, qs.simple_returns(bench_df["close"]))
        beta = {"benchmark": bench_info, "beta": b, "correlation": rho, "n": n}
    warnings = []
    if not ppy:
        warnings.append("No annualization basis (no calendar or < 1 year): per-bar figures only.")
    if len(r) < 250:
        warnings.append(f"Small sample ({len(r)} returns): estimates are uncertain.")
    dd = qs.drawdown(equity)
    return jsonable(
        {
            "instrument_id": inst.id,
            "timeframe": timeframe.value,
            "bars": len(df),
            "adjusted": ls.adjusted,
            "periods_per_year": ppy,
            "distribution": asdict(qs.distribution(r)),
            "annualized_return": qs.annualized_return(equity),
            "volatility": float(r.std(ddof=1) * np.sqrt(ppy)) if ppy else None,
            "sharpe": asdict(qs.sharpe(r, ppy)),
            "mean_return_annualized_ci95": qs.bootstrap_ci(r, lambda x: x.mean() * ppy, 500)
            if ppy
            else None,
            "drawdown": asdict(dd),
            "tail_risk": [asdict(qs.tail_risk(r, lv)) for lv in (0.95, 0.99)],
            "beta": beta if beta else {"benchmark": None, "reason": bench_info},
            "warnings": warnings,
        }
    )


FORECAST_TTL_S = 600
_forecast_cache: dict[tuple, tuple[float, dict]] = {}


def _option_horizons(session, inst, ppy: float | None) -> list[dict]:
    """Expiries of this underlying's live options with their ATM IV (quality-filtered smile)."""
    from app.derivatives import volatility as dv

    has = session.scalar(
        select(Instrument.id)
        .where(
            Instrument.underlying_id == inst.id, Instrument.instrument_type == InstrumentType.OPTION
        )
        .limit(1)
    )
    if not has or not ppy:
        return []
    rep = dv.report(session, inst)
    return [
        {"expiry": e["expiry"], "days": max(1, round(e["T_years"] * ppy)),  # sessions to expiry
         "atm_iv": e["smile"].get("atm_iv")}
        for e in rep["expiries"]
    ]  # fmt: skip


@router.get(
    "/instruments/{instrument_id}/analysis/volatility-forecast", response_model=dict[str, Any]
)
def volatility_forecast(instrument_id: int, session: SessionDep) -> dict:
    """Out-of-sample comparison of EWMA, GARCH, GJR, EGARCH and HAR on daily returns, and a
    forecast term structure (matched to option expiries when the instrument has options)."""
    import time

    from app.analysis.markets import rules_for
    from app.quant import volforecast as vf

    inst = _instrument(session, instrument_id)
    ls = load_series(session, inst, Timeframe.D1, adjusted=_adjust(inst, Timeframe.D1, True))
    df = ls.frame()
    key = (inst.id, str(df.index[-1]) if len(df) else None, len(df))
    hit = _forecast_cache.get(key)
    if hit and time.monotonic() - hit[0] < FORECAST_TTL_S:
        return hit[1]
    ppy = annualization(ls, df)
    limits = rules_for(inst).price_limits.startswith("daily price limits")
    ev = vf.evaluate(df, price_limits=limits)
    opts = _option_horizons(session, inst, ppy)
    horizons = sorted({1, 5, 21, 63, *(o["days"] for o in opts)})
    ts = vf.term_structure(df, horizons, ppy, price_limits=limits)
    pref = ev.get("preferred", "ewma")
    compare = []
    if ts.get("available"):
        by_days = {h["days"]: h for h in ts["horizons"]}
        for o in opts:
            f = by_days[o["days"]].get(pref) or by_days[o["days"]]["ewma"]
            fa = f["sigma_annual"]
            gap = o["atm_iv"] - fa if o["atm_iv"] is not None and fa else None
            compare.append(o | {"forecast_annual": fa, "iv_minus_forecast": gap})
    out = jsonable({
        "instrument_id": inst.id, "symbol": inst.symbol, "bars": len(df), "adjusted": ls.adjusted,
        "periods_per_year": ppy, "price_limits": limits, "evaluation": ev, "term_structure": ts,
        "options": compare,
        "notes": [
            "Forecasts are statistical estimates of variance, not trade signals.",
            "A model replaces EWMA only when it is significantly better out of sample "
            "(Diebold-Mariano on QLIKE, p < 0.05).",
            "ATM IV minus forecast is descriptive: IV also prices risk premia and events.",
        ],
    })  # fmt: skip
    _forecast_cache[key] = (time.monotonic(), out)
    return out


class CorrelationIn(BaseModel):
    instrument_ids: list[int] = Field(min_length=2, max_length=20)
    timeframe: Timeframe = Timeframe.D1


@router.post("/analysis/correlation", response_model=dict[str, Any])
def correlation(body: CorrelationIn, session: SessionDep) -> dict:
    returns, labels = {}, {}
    for iid in body.instrument_ids:
        inst = _instrument(session, iid)
        df = load_series(
            session, inst, body.timeframe, adjusted=_adjust(inst, body.timeframe, True)
        ).frame()
        returns[str(iid)] = qs.simple_returns(df["close"])
        labels[str(iid)] = f"{inst.symbol} ({inst.venue.code})"
    return jsonable(
        {
            "labels": labels,
            "matrix": qs.correlation_matrix(returns),
            "note": "Pearson correlation of simple returns on common timestamps; "
            "pairs with < 30 overlaps are not reported.",
        }
    )
