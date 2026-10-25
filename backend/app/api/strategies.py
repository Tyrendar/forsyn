"""Option strategies: templates, a calculator on caller inputs, and stored-chain analysis."""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import joinedload

from app.config import get_settings
from app.db import SessionDep
from app.derivatives import bsm
from app.derivatives import strategies as E
from app.derivatives import strategy_market as M
from app.derivatives.results import Input, Result
from app.marketdata import registry
from app.models import Instrument, InstrumentType

router = APIRouter(tags=["strategies"])


def tsetmc_get_or_none() -> Callable[[str], object] | None:
    """The TSETMC getter for price-band checks, or None when Iranian markets are disabled."""
    return registry.tsetmc_client().get if get_settings().iran_markets else None


@router.get("/strategies/templates", response_model=dict[str, Any])
def templates() -> dict:
    return {
        name: {
            "strikes": t["strikes"],
            "expiries": t.get("expiries", 1),
            "legs": [
                {"kind": k, "right": r, "strike_index": s, "expiry_index": e, "ratio": q}
                for k, r, s, e, q in t["legs"]
            ],
        }
        for name, t in E.TEMPLATES.items()
    }


class CalcLeg(BaseModel):
    kind: str = Field(pattern="^(option|underlying|cash)$")
    qty: float
    entry: float = Field(ge=0, description="per-unit price paid or received; cash: the amount")
    right: str | None = Field(None, pattern="^(call|put)$")
    strike: float | None = Field(None, gt=0)
    years: float | None = Field(None, gt=0, le=100)
    multiplier: float = Field(1.0, gt=0)
    sigma: float | None = Field(None, gt=0, le=10)
    model: str = Field(E.BSM, pattern="^(black-scholes-merton|black-76|crr-tree)$")
    fee: float = Field(0.0, ge=0)


class CalcIn(BaseModel):
    spot: float = Field(gt=0)
    rate: float = Field(ge=-5, le=5)
    dividend_yield: float = Field(0.0, ge=-5, le=5)
    legs: list[CalcLeg] = Field(min_length=1, max_length=E.MAX_LEGS)


@router.post("/strategies/analyze", response_model=dict[str, Any])
def analyze_calculator(body: CalcIn) -> dict:
    """Payoff, Greeks and scenarios of a strategy on caller-supplied prices and volatilities."""
    q = body.dividend_yield
    legs = [
        E.Leg(
            x.kind,
            x.qty,
            x.entry,
            x.right,
            x.strike,
            x.years,
            x.multiplier,
            x.sigma,
            body.rate,
            body.rate if x.model == E.B76 else q,
            x.model,
            x.fee,
            f"leg {i + 1}",
        )  # fmt: skip
        for i, x in enumerate(body.legs)
    ]
    try:
        out = E.analyze(legs, body.spot)
    except (E.InvalidStrategy, bsm.InvalidInput) as exc:
        raise HTTPException(422, str(exc)) from exc
    res = Result("valid", "strategy_calculator", "multi-leg", "strategy-1.0",
                 inputs=[Input("spot", body.spot, "caller", None, "user"),
                         Input("rate", body.rate, "caller", None, "user")],
                 assumptions=["prices, volatilities and fees supplied by the caller",
                              "exit, exercise and settlement costs not included"])  # fmt: skip
    res.warnings += out.pop("warnings")
    res.value = out
    return res.to_dict()


class StoredLeg(BaseModel):
    instrument_id: int
    kind: str = Field("option", pattern="^(option|underlying)$")
    qty: float


class StrategyIn(BaseModel):
    template: str | None = None
    strikes: list[float] = Field(default_factory=list, max_length=4)
    expiries: list[date] = Field(default_factory=list, max_length=2)
    qty: float = Field(1, gt=0)
    direction: str = Field("long", pattern="^(long|short)$")
    legs: list[StoredLeg] | None = Field(None, max_length=E.MAX_LEGS)
    basis: str = Field("executable", pattern="^(executable|mid)$")
    option_fee_bps: float | None = Field(None, ge=0, le=500)
    check_limits: bool = True
    as_of: datetime | None = None


@router.post("/instruments/{instrument_id}/strategies", response_model=dict[str, Any])
def analyze_stored(
    instrument_id: int,
    body: StrategyIn,
    session: SessionDep,
    get: Annotated[Callable[[str], object] | None, Depends(tsetmc_get_or_none)],
) -> dict:
    """A template or explicit legs on the listed options of this underlying."""
    u = session.get(Instrument, instrument_id, options=[joinedload(Instrument.venue)])
    if u is None:
        raise HTTPException(404, "Instrument not found")
    if u.instrument_type == InstrumentType.OPTION:
        raise HTTPException(422, "give the underlying, not an option contract")
    if (body.template is None) == (body.legs is None):
        raise HTTPException(422, "give either a template (with strikes/expiries) or legs")
    try:
        legs = (
            [x.model_dump() for x in body.legs]
            if body.legs is not None
            else M.build(
                session, u, body.template, body.strikes, body.expiries, body.qty, body.direction
            )  # fmt: skip
        )
        out = M.analyze(session, u, legs, body.as_of, body.basis, body.option_fee_bps,
                        get if body.check_limits else None)  # fmt: skip
    except (E.InvalidStrategy, bsm.InvalidInput) as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.template:
        out["value"]["template"] = {"name": body.template, "direction": body.direction,
                                    "strikes": body.strikes, "qty": body.qty,
                                    "expiries": [d.isoformat() for d in body.expiries]}  # fmt: skip
    return out
