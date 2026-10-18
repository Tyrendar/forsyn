from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select, update

from app.api.marketdata import AdapterFor
from app.db import SessionDep
from app.models import Alert, PaperPosition
from app.paper import service

router = APIRouter(tags=["paper"])


@router.post("/trade-plans/{plan_id}/paper", response_model=dict[str, Any])
def open_position(plan_id: int, session: SessionDep) -> dict:
    """Open a SIMULATED position from an approved plan (re-checked by the risk gate)."""
    try:
        pos = service.open_from_plan(session, plan_id)
    except service.PaperError as exc:
        raise HTTPException(409, str(exc)) from None
    service.simulate(session, pos)
    session.commit()
    return service.mark(session, pos)


@router.get("/paper/positions", response_model=list[dict[str, Any]])
def positions(
    session: SessionDep,
    status: str | None = Query(None, pattern="^(pending|open|closed|cancelled|active)$"),
    instrument_id: int | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[dict]:
    q = select(PaperPosition).order_by(PaperPosition.id.desc()).limit(limit)
    if status == "active":
        q = q.where(PaperPosition.status.in_(service.ACTIVE))
    elif status:
        q = q.where(PaperPosition.status == status)
    if instrument_id is not None:
        q = q.where(PaperPosition.instrument_id == instrument_id)
    return [service.mark(session, p) for p in session.scalars(q)]


@router.post("/paper/positions/{position_id}/close", response_model=dict[str, Any])
def close(position_id: int, session: SessionDep) -> dict:
    """Cancel a pending order or close an open position at the last stored close."""
    pos = session.get(PaperPosition, position_id)
    if pos is None:
        raise HTTPException(404, "Paper position not found")
    try:
        service.close_manually(session, pos)
    except service.PaperError as exc:
        raise HTTPException(409, str(exc)) from None
    return service.mark(session, pos)


@router.get("/paper/performance", response_model=list[dict[str, Any]])
def performance(session: SessionDep) -> list[dict]:
    return service.performance(session)


@router.post("/monitor/run", response_model=dict[str, Any])
def run_monitor(
    session: SessionDep,
    adapter_for: AdapterFor,
    refresh: bool = Query(True, description="Fetch new daily bars for active positions first"),
) -> dict:
    return service.monitor(session, adapter_for if refresh else None)


@router.get("/monitor/status", response_model=dict[str, Any])
def monitor_status(session: SessionDep) -> dict:
    return service.status(session)


@router.get("/alerts", response_model=list[dict[str, Any]])
def alerts(
    session: SessionDep, unacknowledged: bool = False, limit: int = Query(50, ge=1, le=500)
) -> list[dict]:
    q = select(Alert).order_by(Alert.id.desc()).limit(limit)
    if unacknowledged:
        q = q.where(Alert.acknowledged.is_(False))
    return [
        {
            "id": a.id,
            "level": a.level,
            "kind": a.kind,
            "message": a.message,
            "instrument_id": a.instrument_id,
            "position_id": a.position_id,
            "acknowledged": a.acknowledged,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in session.scalars(q)
    ]


@router.post("/alerts/acknowledge", response_model=dict[str, int])
def acknowledge(session: SessionDep, alert_id: int | None = None) -> dict:
    """Acknowledge one alert, or all of them when no id is given."""
    q = update(Alert).where(Alert.acknowledged.is_(False))
    if alert_id is not None:
        q = q.where(Alert.id == alert_id)
    n = session.execute(q.values(acknowledged=True)).rowcount
    session.commit()
    return {"acknowledged": n}
