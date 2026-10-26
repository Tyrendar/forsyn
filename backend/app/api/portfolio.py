"""Portfolio construction (research weights) and holdings risk (quantities, options included)."""

from typing import Any, Literal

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


@router.post("/portfolio/construct", response_model=dict[str, Any])
def construct(body: ConstructIn, session: SessionDep) -> dict:
    """Weights by each method on the full sample, and their out-of-sample comparison with
    rebalancing costs, VaR/ES (with backtests) and stress windows. Stored as an experiment."""
    from app import experiments as X
    from app.api.quant import code_version

    bad = [m for m in body.methods if m not in C.METHODS]
    if bad or not body.methods:
        raise HTTPException(422, f"methods must be among {C.METHODS}")
    _instruments(session, body.instrument_ids)  # 404 for unknown ids
    try:
        exp = X.run(session, "portfolio", body.model_dump(), code_version())
    except X.ExperimentError as exc:
        raise HTTPException(422, str(exc)) from exc
    return exp.result | {"experiment_id": exp.id}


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
