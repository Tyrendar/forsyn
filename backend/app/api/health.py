import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Response
from sqlalchemy import text

from app import __version__
from app.db import SessionDep
from app.schemas import ComponentHealth, HealthOut

router = APIRouter(tags=["health"])
log = logging.getLogger(__name__)


@router.get("/health", response_model=HealthOut)
def health(response: Response, session: SessionDep) -> HealthOut:
    try:
        session.execute(text("SELECT 1"))
        db = ComponentHealth(ok=True)
    except Exception as exc:  # report, never crash the health check
        log.warning("database health check failed: %s", exc)
        db = ComponentHealth(ok=False, detail=type(exc).__name__)
    ok = db.ok
    if not ok:
        response.status_code = 503
    return HealthOut(
        status="ok" if ok else "degraded",
        version=__version__,
        time=datetime.now(UTC),
        components={"database": db},
    )
