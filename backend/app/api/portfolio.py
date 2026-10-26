"""Portfolio construction (research weights) and holdings risk (quantities, options included)."""

from typing import Any, Literal

import numpy as np
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.analysis.findings import plain
from app.db import SessionDep
from app.models import Instrument, PaperPosition
from app.portfolio import construct as C
from app.portfolio import data as D
from app.portfolio import holdings as H
from app.portfolio import risk as K
from app.quant.presets import cost_preset

router = APIRouter(tags=["portfolio"])
DEFAULTS = {"daily": (252, 21), "weekly": (104, 4)}  # estimation window, rebalance (periods)


class ConstructIn(BaseModel):
    instrument_ids: list[int] = Field(min_length=2, max_length=30)
    base_currency: str = Field("USD", min_length=3, max_length=8)
    frequency: Literal["auto", "daily", "weekly"] = "auto"
    methods: list[str] = Field(default_factory=lambda: [m for m in C.METHODS
                                                        if m != "mean_variance"])  # fmt: skip
    window: int | None = Field(None, ge=20, le=2000)
    rebalance: int | None = Field(None, ge=1, le=260)
    max_weight: float | None = Field(None, gt=0, le=1)
    risk_aversion: float | None = Field(None, gt=0, le=1000)
    level: float = Field(0.99, ge=0.9, le=0.999)


def _instruments(session, ids: list[int]) -> list[Instrument]:
    out = []
    for i in ids:
        inst = session.get(Instrument, i, options=[joinedload(Instrument.venue)])
        if inst is None:
            raise HTTPException(404, f"instrument {i} not found")
        out.append(inst)
    return out


def _var_es(x, level: float, method: str) -> dict:
    try:
        v, e = K.var_es(x, level, method)
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}
    return {"available": True, "var": v, "es": e}


def _risk(r, ppy: float, level: float, window: int) -> dict:
    x = r.to_numpy()
    return {
        "var_es": {m: _var_es(x, level, m) for m in K.VAR_METHODS},
        "backtests": {
            m: K.backtest(r, level, m, window) for m in ("historical", "filtered_historical")
        },  # fmt: skip
        "worst": K.worst_windows(r),
    }


@router.post("/portfolio/construct", response_model=dict[str, Any])
def construct(body: ConstructIn, session: SessionDep) -> dict:
    """Weights by each method on the full sample, and their out-of-sample comparison with
    rebalancing costs, VaR/ES (with backtests) and stress windows."""
    bad = [m for m in body.methods if m not in C.METHODS]
    if bad or not body.methods:
        raise HTTPException(422, f"methods must be among {C.METHODS}")
    insts = _instruments(session, body.instrument_ids)
    try:
        a = D.aligned(session, insts, body.base_currency, body.frequency)
    except D.PortfolioError as exc:
        raise HTTPException(422, str(exc)) from exc
    R, labels = a.returns, [x["symbol"] for x in a.assets]
    window, rebalance = DEFAULTS[a.frequency]
    window = body.window or min(window, len(R) // 2)  # leave at least half for testing
    rebalance = body.rebalance or rebalance
    presets = [cost_preset(i)[0] for i in insts]
    costs = np.array([c.per_side for c in presets])
    sell = np.array([c.sell_extra_bps / 1e4 for c in presets])
    full = {}
    for m in body.methods:
        try:
            w, diag = C.weights(m, R.to_numpy(), body.max_weight, body.risk_aversion)
        except C.ConstructionError as exc:
            full[m] = {"available": False, "reason": str(exc)}
            continue
        port = R @ w
        full[m] = {"available": True, "weights": dict(zip(labels, w.tolist(), strict=True)),
                   "risk_contributions": dict(zip(labels, C.risk_contributions(
                       w, diag["cov"]).tolist(), strict=True)),
                   "shrinkage": diag["shrinkage"], "volatility": float(port.std() * np.sqrt(a.ppy)),
                   "episodes": K.episodes(R, w, labels)}  # fmt: skip
    try:
        oos = C.backtest(R, a.ppy, body.methods, window, rebalance, costs, sell, body.max_weight,
                         body.risk_aversion)  # fmt: skip
    except C.ConstructionError as exc:
        oos = {"available": False, "reason": str(exc)}
    else:
        for m in oos["methods"].values():
            if m.get("available"):
                r = m.pop("returns")
                m["risk"] = _risk(r, a.ppy, body.level, min(250 if a.frequency == "daily" else 104,
                                                            len(r) // 2))  # fmt: skip
    return plain({
        "base_currency": a.base, "frequency": a.frequency, "periods_per_year": a.ppy,
        "periods": len(R), "first": R.index[0].isoformat(), "last": R.index[-1].isoformat(),
        "assets": a.assets, "costs_per_side": dict(zip(labels, costs.tolist(), strict=True)),
        "full_sample": full, "out_of_sample": oos, "level": body.level,
        "notes": [*a.notes,
                  "Full-sample weights use all data (in-sample); compare methods out of sample.",
                  "Past returns, volatilities and correlations are estimates, not forecasts."],
    })  # fmt: skip


class Position(BaseModel):
    instrument_id: int
    qty: float


class HoldingsIn(BaseModel):
    positions: list[Position] = Field(default_factory=list, max_length=50)
    include_paper: bool = True
    base_currency: str = Field("USD", min_length=3, max_length=8)
    frequency: Literal["auto", "daily", "weekly"] = "auto"
    level: float = Field(0.99, ge=0.9, le=0.999)
    shocks: dict[int, float] = Field(default_factory=dict, description="instrument id -> move")
    vol_shift: float = Field(0.0, ge=-1, le=2, description="additive, options only")
    fx_shocks: dict[str, float] = Field(default_factory=dict)


@router.post("/portfolio/holdings", response_model=dict[str, Any])
def holdings_risk(body: HoldingsIn, session: SessionDep) -> dict:
    """Value, delta exposure, concentration, historical full-repricing VaR/ES, episodes and user
    shocks of the given positions plus (optionally) open and pending paper positions."""
    pos = [p.model_dump() for p in body.positions]
    paper = []
    if body.include_paper:
        rows = session.scalars(select(PaperPosition).where(
            PaperPosition.status.in_(("pending", "open"))))  # fmt: skip
        sign = {"long": 1, "short": -1}
        paper = [{"instrument_id": p.instrument_id, "qty": sign[p.direction] * p.quantity}
                 for p in rows]  # fmt: skip
    if not pos + paper:
        raise HTTPException(422, "no positions (add some, or open paper positions)")
    if any(not -0.99 < v < 10 for v in [*body.shocks.values(), *body.fx_shocks.values()]):
        raise HTTPException(422, "shocks must be in (-99%, +1000%)")
    try:
        out = H.analyze(session, pos + paper, body.base_currency, body.level, body.frequency,
                        body.shocks, body.vol_shift, body.fx_shocks)  # fmt: skip
    except D.PortfolioError as exc:
        raise HTTPException(422, str(exc)) from exc
    out["paper_positions"] = len(paper)
    return plain(out)
