"""Derivatives market inputs: option contracts and quote snapshots, interest-rate curves."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Annotated, Any

import requests
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.analysis.findings import plain
from app.api.marketdata import AdapterFor
from app.config import get_settings
from app.db import SessionDep
from app.derivatives import (
    black76,
    bsm,
    history,
    montecarlo,
    perpetuals,
    trees,
    tse_options,
    valuation,
    volatility,
)
from app.derivatives import rates as rt
from app.derivatives.iv import implied_vol, implied_vol_lattice
from app.derivatives.quotes import mid
from app.derivatives.results import Input, Result
from app.marketdata import registry
from app.marketdata.types import AdapterError
from app.models import Instrument, InstrumentType, QuoteSnapshot

router = APIRouter(tags=["derivatives"])


def tsetmc_get() -> Callable[[str], object]:
    if not get_settings().iran_markets:
        raise HTTPException(409, "Iranian markets are disabled (FORSYN_IRAN_MARKETS=false)")
    return registry.tsetmc_client().get


def kucoin_fetch() -> Callable[[str], object]:
    proxy = get_settings().marketdata_proxy
    return perpetuals.kucoin_get(proxy.get_secret_value() if proxy else None)


KucoinGet = Annotated[Callable[[str], object], Depends(kucoin_fetch)]


def _perp(session, instrument_id: int) -> Instrument:
    inst = session.get(Instrument, instrument_id, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise HTTPException(404, "Instrument not found")
    try:
        perpetuals.check(inst)
    except perpetuals.PerpError as exc:
        raise HTTPException(422, str(exc)) from exc
    return inst


@router.post("/instruments/{instrument_id}/perpetual/sync", response_model=dict[str, Any])
def sync_perpetual(instrument_id: int, session: SessionDep, get: KucoinGet, days: int = 365):
    """Funding history (to `days` back), a contract snapshot, and daily bars of the perpetual
    and its spot pair from KuCoin. Steps fail independently and say why."""
    if not 1 <= days <= 1500:
        raise HTTPException(422, "days must be in [1, 1500]")
    return perpetuals.refresh(session, _perp(session, instrument_id), get, days=days)


@router.get("/instruments/{instrument_id}/perpetual", response_model=dict[str, Any])
def perpetual_report(instrument_id: int, session: SessionDep, as_of: datetime | None = None):
    """Stored funding statistics, latest mark/index/open interest, and basis vs spot."""
    return plain(perpetuals.report(session, _perp(session, instrument_id), as_of))


def fred_fetch() -> Callable[[str], str]:
    proxy = get_settings().marketdata_proxy
    p = proxy.get_secret_value() if proxy else None

    def fetch(url: str) -> str:
        r = requests.get(
            url,
            timeout=30,
            proxies={"http": p, "https": p} if p else None,
            headers={"User-Agent": "Mozilla/5.0 (Forsyn research app)"},
        )
        r.raise_for_status()
        return r.text

    return fetch


TsetmcGet = Annotated[Callable[[str], object], Depends(tsetmc_get)]
FredFetch = Annotated[Callable[[str], str], Depends(fred_fetch)]


@router.post("/derivatives/tse/sync", response_model=dict[str, Any])
def sync_tse_options(session: SessionDep, get: TsetmcGet) -> dict:
    """Option contracts (for underlyings already synced) and one quote snapshot per contract."""
    try:
        return tse_options.sync(session, get)
    except AdapterError as exc:
        session.rollback()
        raise HTTPException(502, f"TSETMC option feed failed: {exc}") from exc


def _snapshot(s: QuoteSnapshot | None, now: datetime) -> dict | None:
    if s is None:
        return None
    ts = s.ts if s.ts.tzinfo else s.ts.replace(tzinfo=UTC)
    return {
        "ts": ts.isoformat(),
        "ts_basis": s.ts_basis,
        "source": s.source,
        "age_minutes": round((now - ts).total_seconds() / 60, 1),
        "bid": s.bid,
        "bid_size": s.bid_size,
        "ask": s.ask,
        "ask_size": s.ask_size,
        "mid": mid(s.bid, s.ask),
        "last": s.last,
        "close": s.close,
        "volume": s.volume,
        "trades": s.trades,
        "open_interest": s.open_interest,
        "underlying_price": s.underlying_price,
        "flags": s.flags,
    }


def _terms(i: Instrument) -> dict:
    return {
        "id": i.id,
        "symbol": i.symbol,
        "name": i.name,
        "right": i.option_right,
        "strike": i.strike,
        "expiry": i.expiry_date.isoformat() if i.expiry_date else None,
        "multiplier": i.contract_multiplier,
        "exercise_style": i.exercise_style,
        "settlement": i.settlement,
        "terms_source": i.terms_source,
        "active": i.is_active,
    }


@router.get("/instruments/{instrument_id}/options", response_model=dict[str, Any])
def option_chain(
    instrument_id: int,
    session: SessionDep,
    as_of: datetime | None = None,
    include_expired: bool = False,
) -> dict:
    """The option chain of an underlying (or one option's terms), with the latest quote snapshot
    taken at or before `as_of` (point-in-time; default now)."""
    inst = session.get(Instrument, instrument_id, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise HTTPException(404, "Instrument not found")
    now = as_of or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    if inst.instrument_type == InstrumentType.OPTION:
        opts = [inst]
    else:
        q = select(Instrument).where(
            Instrument.underlying_id == inst.id, Instrument.instrument_type == InstrumentType.OPTION
        )
        if not include_expired:
            q = q.where(Instrument.expiry_date >= now.date())
        opts = list(session.scalars(q.order_by(Instrument.expiry_date, Instrument.strike)))
    latest = (
        select(QuoteSnapshot.instrument_id, func.max(QuoteSnapshot.ts).label("ts"))
        .where(QuoteSnapshot.instrument_id.in_([o.id for o in opts]), QuoteSnapshot.ts <= now)
        .group_by(QuoteSnapshot.instrument_id)
        .subquery()
    )
    snaps = {
        s.instrument_id: s
        for s in session.scalars(
            select(QuoteSnapshot).join(
                latest,
                (QuoteSnapshot.instrument_id == latest.c.instrument_id)
                & (QuoteSnapshot.ts == latest.c.ts),
            )
        )
    }
    expiries: dict[str, list] = {}
    for o in opts:
        key = o.expiry_date.isoformat() if o.expiry_date else "unknown"
        expiries.setdefault(key, []).append(_terms(o) | {"quote": _snapshot(snaps.get(o.id), now)})
    return {
        "instrument_id": inst.id,
        "symbol": inst.symbol,
        "as_of": now.isoformat(),
        "expiries": [
            {
                "expiry": k,
                "days": (date.fromisoformat(k) - now.date()).days if k != "unknown" else None,
                "contracts": v,
            }
            for k, v in expiries.items()
        ],
        "notes": [
            "Quotes are snapshots from the source; the midpoint is not an executable price.",
            "TSETMC rows carry no quote timestamp: ts is the retrieval time (ts_basis).",
            "Exercise style is from a secondary source and unverified; settlement is unknown.",
        ]
        if opts
        else ["No option contracts stored for this instrument."],
    }


@router.post("/rates/sync", response_model=dict[str, Any])
def sync_rates(session: SessionDep, get: TsetmcGet, fetch: FredFetch, currency: str = "all"):
    """Rebuild today's IRR treasury-bill curve and/or the USD constant-maturity proxy curve."""
    now, out = datetime.now(UTC), {}
    jobs = {"IRR": lambda: rt.bill_points(get, now), "USD": lambda: rt.fred_points(fetch, now)}
    for ccy, job in jobs.items():
        if currency.upper() not in ("ALL", ccy):
            continue
        try:
            pts, skipped = job()
            out[ccy] = {"stored": rt.store(session, pts), "skipped": skipped}
        except (AdapterError, requests.RequestException) as exc:
            session.rollback()
            out[ccy] = {"stored": 0, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    return out


@router.get("/rates/{currency}", response_model=dict[str, Any])
def get_rates(currency: str, session: SessionDep, on: date | None = None, user: bool = False):
    curve, why = rt.load_curve(session, currency, on, user)
    if curve is None:
        return {"currency": currency.upper(), "available": False, "reason": why}
    samples = []
    for days in (30, 91, 182, 365):
        r, flags = curve.zero(days / 365)
        samples.append({"days": days, "rate_cc": r, "flags": flags})
    age = ((on or datetime.now(UTC).date()) - curve.as_of).days
    return {
        "currency": curve.currency,
        "available": True,
        **curve.to_dict(),
        "age_days": age,
        "samples": samples,
    }


class UserRateIn(BaseModel):
    rate_annual: float = Field(description="annual effective, decimal (0.3 = 30%)")
    note: str = Field(min_length=3, max_length=300, description="why this assumption")


@router.put("/rates/{currency}/user", response_model=dict[str, Any])
def put_user_rate(currency: str, body: UserRateIn, session: SessionDep) -> dict:
    try:
        p = rt.set_user_rate(session, currency, body.rate_annual, body.note)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {k: (v.isoformat() if isinstance(v, date | datetime) else v) for k, v in p.items()}


@router.delete("/rates/{currency}/user", response_model=dict[str, Any])
def delete_user_rate(currency: str, session: SessionDep) -> dict:
    return {"deleted": rt.clear_user_rate(session, currency)}


@router.get("/instruments/{instrument_id}/options/valuation", response_model=dict[str, Any])
def option_valuation(
    instrument_id: int,
    session: SessionDep,
    as_of: datetime | None = None,
    user_rate: bool = False,
    sigma: float | None = None,
) -> dict:
    """Underlying: the chain with IVs, Greeks and parity checks. Option: one full valuation
    (`sigma` overrides the midpoint IV). Point-in-time on `as_of`."""
    inst = session.get(Instrument, instrument_id, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise HTTPException(404, "Instrument not found")
    if sigma is not None and not 0 < sigma <= bsm.LIMITS["sigma"]:
        raise HTTPException(422, f"sigma must be in (0, {bsm.LIMITS['sigma']}]")
    if inst.instrument_type == InstrumentType.OPTION:
        return valuation.value(session, inst, as_of, sigma=sigma, user_rate=user_rate).to_dict()
    return valuation.chain(session, inst, as_of, user_rate)


class BsmIn(BaseModel):
    spot: float = Field(gt=0)
    strike: float = Field(gt=0)
    years: float = Field(ge=0, le=100, description="time to expiry, ACT/365F")
    rate: float = Field(ge=-5, le=5, description="continuously compounded")
    dividend_yield: float = Field(0.0, ge=-5, le=5, description="continuously compounded")
    sigma: float | None = Field(None, ge=0, le=10)
    right: str = Field(pattern="^(call|put)$")
    market_price: float | None = Field(None, gt=0, description="to solve the implied volatility")


@router.post("/derivatives/bsm", response_model=dict[str, Any])
def bsm_calculator(body: BsmIn) -> dict:
    """Black-Scholes-Merton on caller-supplied inputs (European exercise assumed)."""
    if body.sigma is None and body.market_price is None:
        raise HTTPException(422, "give sigma (to price) and/or market_price (to solve IV)")
    a = (body.spot, body.strike, body.years, body.rate, body.dividend_yield)
    res = Result(
        "valid",
        "bsm_calculator",
        bsm.MODEL,
        bsm.VERSION,
        inputs=[Input(k, v, "caller", None, "user") for k, v in body.model_dump().items()],
        assumptions=[
            "European exercise",
            "constant rate, dividend yield and volatility",
            "inputs supplied by the caller, not validated against a market",
        ],
    )
    lo, hi = bsm.bounds(*a, body.right)
    res.value |= {
        "lower_bound": lo,
        "upper_bound": hi,
        "intrinsic": bsm.intrinsic(body.spot, body.strike, body.right),
    }
    if body.sigma is not None:
        p = bsm.price(*a, body.sigma, body.right)
        res.value |= {
            "price": p.price,
            "time_value": p.time_value,
            "regime": p.regime,
            "greeks": bsm.greeks(*a, body.sigma, body.right),
        }
    if body.market_price is not None:
        res.value["implied_vol"] = implied_vol(body.market_price, *a, body.right)
        if res.value["implied_vol"]["status"] != "converged":
            res.degrade("analysis_incomplete", res.value["implied_vol"]["reason"])
    return res.to_dict()


class Black76In(BaseModel):
    futures_price: float = Field(gt=0)
    strike: float = Field(gt=0)
    years: float = Field(ge=0, le=100, description="time to expiry, ACT/365F")
    rate: float = Field(ge=-5, le=5, description="continuously compounded")
    sigma: float | None = Field(None, ge=0, le=10)
    right: str = Field(pattern="^(call|put)$")
    market_price: float | None = Field(None, gt=0, description="to solve the implied volatility")


@router.post("/derivatives/black76", response_model=dict[str, Any])
def black76_calculator(body: Black76In) -> dict:
    """Black-76 on caller-supplied inputs (European option on a futures or forward price)."""
    if body.sigma is None and body.market_price is None:
        raise HTTPException(422, "give sigma (to price) and/or market_price (to solve IV)")
    F, K, T, r = body.futures_price, body.strike, body.years, body.rate
    res = Result(
        "valid",
        "black76_calculator",
        black76.MODEL,
        black76.VERSION,
        inputs=[Input(k, v, "caller", None, "user") for k, v in body.model_dump().items()],
        assumptions=["European exercise", "constant rate and volatility", "caller inputs"],
    )
    lo, hi = black76.bounds(F, K, T, r, body.right)
    res.value |= {"lower_bound": lo, "upper_bound": hi}
    if body.sigma is not None:
        p = black76.price(F, K, T, r, body.sigma, body.right)
        res.value |= {
            "price": p.price,
            "regime": p.regime,
            "greeks": black76.greeks(F, K, T, r, body.sigma, body.right),
        }
    if body.market_price is not None:
        res.value["implied_vol"] = implied_vol(body.market_price, F, K, T, r, r, body.right)
        if res.value["implied_vol"]["status"] != "converged":
            res.degrade("analysis_incomplete", res.value["implied_vol"]["reason"])
    return res.to_dict()


class DividendIn(BaseModel):
    years: float = Field(gt=0, description="ex-dividend time from now, ACT/365F")
    amount: float = Field(ge=0)


class LatticeIn(BaseModel):
    spot: float = Field(gt=0)
    strike: float = Field(gt=0)
    years: float = Field(ge=0, le=100)
    rate: float = Field(ge=-5, le=5)
    dividend_yield: float = Field(0.0, ge=-5, le=5)
    sigma: float | None = Field(None, gt=0, le=10)
    right: str = Field(pattern="^(call|put)$")
    style: str = Field("american", pattern="^(american|european)$")
    method: str = Field("crr", pattern="^(crr|trinomial)$")
    steps: int = Field(500, ge=trees.MIN_STEPS, le=trees.MAX_STEPS)
    dividends: list[DividendIn] = Field(default_factory=list, max_length=50)
    market_price: float | None = Field(None, gt=0, description="American IV (CRR lattice)")


@router.post("/derivatives/lattice", response_model=dict[str, Any])
def lattice_calculator(body: LatticeIn) -> dict:
    """CRR or trinomial lattice with early exercise and known cash dividends (escrowed)."""
    if body.sigma is None and body.market_price is None:
        raise HTTPException(422, "give sigma (to price) and/or market_price (to solve IV)")
    a = (body.spot, body.strike, body.years, body.rate, body.dividend_yield)
    divs = [(d.years, d.amount) for d in body.dividends]
    res = Result(
        "valid",
        "lattice_calculator",
        f"{body.method}-tree",
        trees.VERSION,
        inputs=[Input(k, str(v), "caller", None, "user") for k, v in body.model_dump().items()],
        assumptions=[
            f"{body.style} exercise",
            "constant rate, dividend yield and volatility",
            "cash dividends: escrowed model (volatility applies to the spot net of their PV)",
        ],
    )
    try:
        if body.sigma is not None:
            res.value |= trees.price(
                *a, body.sigma, body.right, style=body.style, steps=body.steps,
                method=body.method, dividends=divs,
            )  # fmt: skip
        if body.market_price is not None:
            if divs or body.style != "american" or body.method != "crr":
                raise bsm.InvalidInput("market_price inversion: American CRR, no cash dividends")
            res.value["implied_vol"] = implied_vol_lattice(body.market_price, *a, body.right)
            if res.value["implied_vol"]["status"] != "converged":
                res.degrade("analysis_incomplete", res.value["implied_vol"]["reason"])
    except bsm.InvalidInput as exc:
        raise HTTPException(422, str(exc)) from exc
    if res.value.get("error_estimate", 0) > 1e-3 * body.spot:
        res.degrade("indicative", "lattice error estimate above 0.1% of spot: use more steps")
    return res.to_dict()


class MonteCarloIn(BaseModel):
    spot: float = Field(gt=0)
    strike: float = Field(gt=0)
    years: float = Field(gt=0, le=100)
    rate: float = Field(ge=-5, le=5)
    dividend_yield: float = Field(0.0, ge=-5, le=5)
    sigma: float = Field(gt=0, le=10)
    right: str = Field(pattern="^(call|put)$")
    payoff: str = Field("european", pattern="^(european|asian|barrier)$")
    paths: int = Field(100_000, ge=1_000, le=montecarlo.LIMITS["paths"])
    steps: int = Field(1, ge=1, le=montecarlo.LIMITS["steps"])
    seed: int
    reduction: str = "antithetic+control"
    barrier: float | None = Field(None, gt=0)
    barrier_type: str | None = None
    continuous: bool = False


MC_OPTIONS = ("payoff", "paths", "steps", "seed", "reduction", "barrier", "barrier_type",
              "continuous")  # fmt: skip


@router.post("/derivatives/montecarlo", response_model=dict[str, Any])
def montecarlo_calculator(body: MonteCarloIn) -> dict:
    """Seeded GBM Monte Carlo (research payoffs: European, Asian, barrier)."""
    b = body.model_dump()
    a = (body.spot, body.strike, body.years, body.rate, body.dividend_yield, body.sigma)
    try:
        out = montecarlo.simulate(*a, body.right, **{k: b[k] for k in MC_OPTIONS})
    except bsm.InvalidInput as exc:
        raise HTTPException(422, str(exc)) from exc
    res = Result(
        "valid" if body.payoff == "european" else "indicative",
        "montecarlo_calculator",
        out.pop("model"),
        out.pop("version"),
        value=out,
        inputs=[Input(k, str(v), "caller", None, "user") for k, v in b.items()],
        assumptions=["geometric Brownian motion", "constant rate, dividend yield, volatility"],
    )
    if body.payoff != "european":
        res.warnings.append("research payoff: no listed contract has it")
    return res.to_dict()


def _underlying(session, instrument_id: int) -> Instrument:
    inst = session.get(Instrument, instrument_id, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise HTTPException(404, "Instrument not found")
    if inst.instrument_type == InstrumentType.OPTION:
        raise HTTPException(422, "give the underlying instrument, not an option contract")
    return inst


@router.post("/instruments/{instrument_id}/options/history", response_model=dict[str, Any])
def refresh_option_history(
    instrument_id: int, session: SessionDep, get: TsetmcGet, adapter_for: AdapterFor
) -> dict:
    """Daily bars of the underlying and its live contracts, and past IRR-TBILL curves. Slow:
    about one second per contract."""
    inst = _underlying(session, instrument_id)
    try:
        return history.refresh(session, inst, adapter_for, get)
    except AdapterError as exc:
        session.rollback()
        raise HTTPException(502, f"TSETMC history failed: {exc}") from exc


@router.get("/instruments/{instrument_id}/options/volatility", response_model=dict[str, Any])
def option_volatility(
    instrument_id: int, session: SessionDep, as_of: datetime | None = None, user_rate: bool = False
) -> dict:
    """Smiles (with SVI fits), term structure, realized vs implied and IV history."""
    inst = _underlying(session, instrument_id)
    if as_of is not None and as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=UTC)
    return plain(volatility.report(session, inst, as_of, user_rate))
