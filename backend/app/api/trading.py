from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.api.marketdata import _instrument
from app.db import SessionDep
from app.models import BoardReview, Instrument, TradePlan
from app.paper import service as paper
from app.trading import risk, settings
from app.trading.planner import build_plan
from app.trading.settings import RiskSettings

router = APIRouter(tags=["trading"])


@router.get("/risk/settings", response_model=dict[str, Any])
def get_settings(session: SessionDep) -> dict:
    s = settings.load(session)
    return {"settings": s.model_dump(), "required": list(settings.REQUIRED)}


@router.put("/risk/settings", response_model=dict[str, Any])
def put_settings(body: RiskSettings, session: SessionDep) -> dict:
    return {
        "settings": settings.save(session, body).model_dump(),
        "required": list(settings.REQUIRED),
    }


def _out(p: TradePlan) -> dict:
    return {
        "id": p.id,
        "instrument_id": p.instrument_id,
        "board_review_id": p.board_review_id,
        "status": p.status,
        "direction": p.direction,
        "approved": p.approved,
        "plan": p.plan,
        "risk": p.risk,
        "settings": p.settings,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


@router.post("/instruments/{instrument_id}/trade-plan", response_model=dict[str, Any])
def create_plan(instrument_id: int, session: SessionDep) -> dict:
    """Build a deterministic plan from the latest board decision and run the risk gate.
    No LLM is involved; nothing is executed (paper trading comes in M11)."""
    inst = _instrument(session, instrument_id)
    inst = session.get(Instrument, inst.id, options=[joinedload(Instrument.venue)])
    review = session.scalar(
        select(BoardReview)
        .where(BoardReview.instrument_id == inst.id)
        .order_by(BoardReview.id.desc())
        .limit(1)
    )
    s = settings.load(session)
    plan = build_plan(session, inst, review, s)
    verdict = risk.evaluate(
        session, inst, plan, s, open_exposure=paper.exposure(session, inst.quote_currency)
    )
    row = TradePlan(
        instrument_id=inst.id,
        board_review_id=review.id if review else None,
        status=plan["status"],
        direction=plan.get("direction"),
        approved=verdict["approved"],
        plan=plan,
        risk=verdict,
        settings=s.model_dump(),
    )
    session.add(row)
    session.commit()
    return _out(row)


@router.get("/instruments/{instrument_id}/trade-plans", response_model=list[dict[str, Any]])
def list_plans(
    instrument_id: int, session: SessionDep, limit: int = Query(10, ge=1, le=50)
) -> list[dict]:
    inst = _instrument(session, instrument_id)
    rows = session.scalars(
        select(TradePlan)
        .where(TradePlan.instrument_id == inst.id)
        .order_by(TradePlan.id.desc())
        .limit(limit)
    )
    return [_out(r) for r in rows]
