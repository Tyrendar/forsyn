"""Experiment tracking: every analysis run is stored with its inputs, the data range it used, the
code version and its results, and can be re-run on the same data range.

Kinds: `timeseries` (stationarity, breaks, ARIMA vs random walk), `volforecast` (volatility
model comparison), `portfolio` (construction report), `cointegration`. Backtests keep their own
table (`backtests`, since M6) and are listed alongside.

Reproduction: a re-run uses the stored parameters with `end` = the stored last data date, then
compares the summary numbers. Differences are reported, not hidden: stored bars can change
(re-fetches, new price adjustments) and so can the code.
"""

import math
from collections.abc import Callable
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session, joinedload

from app.analysis.findings import plain
from app.analysis.markets import rules_for
from app.analysis.technical import annualization
from app.marketdata import registry
from app.marketdata.series import adjustment_mode, load_series
from app.marketdata.types import Timeframe
from app.models import Experiment, Instrument
from app.portfolio import data as D
from app.portfolio.report import construct_report
from app.quant import cointegration, timeseries, volforecast

KINDS = ("timeseries", "volforecast", "portfolio", "cointegration")


class ExperimentError(ValueError):
    pass


def _inst(session: Session, iid: int) -> Instrument:
    inst = session.get(Instrument, iid, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise ExperimentError(f"instrument {iid} not found")
    return inst


def _frame(session: Session, inst: Instrument, end) -> tuple[pd.DataFrame, float | None]:
    vdef = registry.VENUES.get(inst.venue.code)
    ls = load_series(session, inst, Timeframe.D1, adjusted=adjustment_mode(inst, vdef) is not None)
    df = ls.frame()
    if end is not None:
        df = df[df.index <= D._ts(end)]
    if df.empty:
        raise ExperimentError(f"{inst.symbol}: no daily bars up to {end or 'now'}")
    return df, annualization(ls, df)


def _limits(inst: Instrument) -> bool:
    return rules_for(inst).price_limits.startswith("daily price limits")


def _timeseries(session: Session, p: dict) -> tuple[dict, dict, tuple]:
    inst = _inst(session, p["instrument_id"])
    df, _ = _frame(session, inst, p.get("end"))
    close, quality = timeseries.clean_close(df, _limits(inst))  # data breaks dropped (TSE/IFB)
    rep = timeseries.report(close) | {"symbol": inst.symbol, "data_quality": quality}
    s = {}
    if rep["available"]:
        st, a = rep["stationarity"], rep["arima"]
        s = {"price": st["log_price"]["verdict"], "returns": st["log_returns"]["verdict"],
             "adf_p_price": st["log_price"]["adf"]["p"],
             "variance_breaks": rep["breaks"]["variance_breaks"],
             "cusum_p": rep["breaks"]["cusum_mean"]["p"],
             "arima_r2_oos": a.get("r2_oos"),
             "arima_dm_p": (a.get("dm_vs_random_walk") or {}).get("p")}  # fmt: skip
    return rep, s, (df.index[0], df.index[-1], len(df))


def _option_horizons(session: Session, inst: Instrument, ppy: float | None, end) -> list[dict]:
    """Expiries of this underlying's live options with their ATM IV (quality-filtered smile)."""
    from sqlalchemy import select

    from app.derivatives import volatility as dv
    from app.models import InstrumentType

    has = session.scalar(select(Instrument.id).where(
        Instrument.underlying_id == inst.id, Instrument.instrument_type == InstrumentType.OPTION
    ).limit(1))  # fmt: skip
    if not has or not ppy:
        return []
    rep = dv.report(session, inst, D._ts(end).to_pydatetime() if end else None)
    return [{"expiry": e["expiry"], "days": max(1, round(e["T_years"] * ppy)),
             "atm_iv": e["smile"].get("atm_iv")} for e in rep["expiries"]]  # fmt: skip


def _volforecast(session: Session, p: dict) -> tuple[dict, dict, tuple]:
    inst = _inst(session, p["instrument_id"])
    df, ppy = _frame(session, inst, p.get("end"))
    limits = _limits(inst)
    ev = volforecast.evaluate(df, price_limits=limits)
    opts = _option_horizons(session, inst, ppy, p.get("end"))
    horizons = sorted({1, 5, 21, 63, *(o["days"] for o in opts)})
    ts = volforecast.term_structure(df, horizons, ppy, price_limits=limits)
    pref = ev.get("preferred", "ewma")
    compare = []
    if ts.get("available"):
        by_days = {h["days"]: h for h in ts["horizons"]}
        for o in opts:
            fa = (by_days[o["days"]].get(pref) or by_days[o["days"]]["ewma"])["sigma_annual"]
            gap = o["atm_iv"] - fa if o["atm_iv"] is not None and fa else None
            compare.append(o | {"forecast_annual": fa, "iv_minus_forecast": gap})
    rep = {
        "symbol": inst.symbol, "periods_per_year": ppy, "price_limits": limits,
        "evaluation": ev, "term_structure": ts, "options": compare,
        "notes": [
            "Forecasts are statistical estimates of variance, not trade signals.",
            "A model replaces EWMA only when it is significantly better out of sample "
            "(Diebold-Mariano on QLIKE, p < 0.05).",
            "ATM IV minus forecast is descriptive: IV also prices risk premia and events.",
        ],
    }  # fmt: skip
    s = {}
    if ev["available"]:
        s = {"preferred": ev["preferred"],
             **{f"qlike_{k}": m.get("qlike") for k, m in ev["models"].items()}}  # fmt: skip
    return rep, s, (df.index[0], df.index[-1], len(df))


def _instruments(session: Session, p: dict) -> list[Instrument]:
    ids = p.get("instrument_ids") or []
    return [_inst(session, i) for i in ids]


def _portfolio(session: Session, p: dict) -> tuple[dict, dict, tuple]:
    rep = construct_report(session, _instruments(session, p), p)
    oos = rep["out_of_sample"].get("methods", {})
    s = {f"sharpe_{m}": v.get("sharpe") for m, v in oos.items() if v.get("available")}
    s |= {f"vol_{m}": v.get("volatility") for m, v in oos.items() if v.get("available")}
    return rep, s, (pd.Timestamp(rep["first"]), pd.Timestamp(rep["last"]), rep["periods"])


def _cointegration(session: Session, p: dict) -> tuple[dict, dict, tuple]:
    insts = _instruments(session, p)
    a = D.aligned(session, insts, p.get("base_currency", "USD"), p.get("frequency", "auto"),
                  end=p.get("end"))  # fmt: skip
    rep = cointegration.analyze(np.log1p(a.returns), [x["label"] for x in a.assets], a.ppy)
    rep |= {"frequency": a.frequency, "base_currency": a.base, "notes": a.notes}
    s = {}
    if rep["available"]:
        s = {f"p_{r['y']}~{r['x']}": r["p"] for r in rep["pairs"]}
        s["credible_pairs"] = sum(r["credible"] for r in rep["pairs"])
        if "johansen" in rep:
            s["johansen_rank_trace"] = rep["johansen"]["rank_trace"]
    r = a.returns
    return rep, s, (r.index[0], r.index[-1], len(r))


RUNNERS: dict[str, Callable] = {
    "timeseries": _timeseries,
    "volforecast": _volforecast,
    "portfolio": _portfolio,
    "cointegration": _cointegration,
}


def run(session: Session, kind: str, params: dict, code_version: str | None,
        rerun_of: int | None = None) -> Experiment:  # fmt: skip
    if kind not in RUNNERS:
        raise ExperimentError(f"kind must be one of {KINDS}")
    try:
        result, summary, (start, end, n) = RUNNERS[kind](session, params)
    except (D.PortfolioError, ValueError, KeyError) as exc:
        raise ExperimentError(str(exc)) from exc
    exp = Experiment(kind=kind, params=plain(params), data_start=start.to_pydatetime(),
                     data_end=end.to_pydatetime(), n_obs=int(n), code_version=code_version,
                     summary=plain(summary), result=plain(result), rerun_of=rerun_of,
                     created_at=datetime.now(UTC))  # fmt: skip
    session.add(exp)
    session.commit()
    return exp


def compare(a: dict, b: dict, rel: float = 1e-9) -> dict:
    """Summary differences between an original run (a) and its re-run (b)."""
    diffs = {}
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k), b.get(k)
        same = x == y or (isinstance(x, int | float) and isinstance(y, int | float)
                          and math.isclose(x, y, rel_tol=rel, abs_tol=1e-12))  # fmt: skip
        if not same:
            diffs[k] = {"original": x, "rerun": y}
    return {"reproduced": not diffs, "differences": diffs}


def rerun(session: Session, exp: Experiment, code_version: str | None) -> tuple[Experiment, dict]:
    params = dict(exp.params) | {"end": exp.data_end.isoformat()}
    new = run(session, exp.kind, params, code_version, rerun_of=exp.id)
    cmp = compare(exp.summary, new.summary)
    cmp["code_changed"] = exp.code_version != code_version
    cmp["data_range_same"] = (new.data_start, new.data_end, new.n_obs) == (
        exp.data_start, exp.data_end, exp.n_obs)  # fmt: skip
    return new, cmp


def row(exp: Experiment, full: bool = False) -> dict:
    out = {"id": exp.id, "kind": exp.kind, "params": exp.params, "summary": exp.summary,
           "data_start": exp.data_start.isoformat(), "data_end": exp.data_end.isoformat(),
           "n_obs": exp.n_obs, "code_version": exp.code_version, "rerun_of": exp.rerun_of,
           "created_at": exp.created_at.isoformat() if exp.created_at else None}  # fmt: skip
    if full:
        out["result"] = exp.result
    return out
