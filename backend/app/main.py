import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app import __version__
from app.api import (
    agents,
    analysis,
    derivatives,
    disclosures,
    experiments,
    health,
    instruments,
    llm,
    marketdata,
    paper,
    portfolio,
    quant,
    strategies,
    trading,
)
from app.config import get_settings
from app.logging_setup import configure_logging
from app.security import LocalOnlyMiddleware

log = logging.getLogger(__name__)


async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    log.warning("database unavailable on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse({"detail": "Database unavailable"}, status_code=503)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Workflows interrupted by a crash/restart become resumable (never silently lost).
    try:
        from app.llm.runtime import get_engine_runtime

        n = get_engine_runtime().recover()
        if n:
            log.warning("%d interrupted workflow run(s) marked resumable", n)
    except Exception as exc:  # e.g. database down: the API must still start
        log.warning("workflow recovery skipped: %s", exc)
    task = None
    minutes = get_settings().paper_monitor_minutes
    if minutes > 0:
        task = asyncio.create_task(_monitor_loop(minutes))
    yield
    if task:
        task.cancel()


def _monitor_once() -> None:
    from app.llm.runtime import session_factory
    from app.marketdata import registry
    from app.paper import service as paper_service

    with session_factory()() as db:
        paper_service.monitor(db, registry.get_adapter)


async def _monitor_loop(minutes: int) -> None:
    """Periodic paper-trading monitor (refresh bars, simulate, alert). Failures are logged and
    retried on the next tick; they never stop the API."""
    await asyncio.sleep(30)
    while True:
        try:
            await asyncio.to_thread(_monitor_once)
        except Exception as exc:
            log.warning("paper monitor pass failed: %s", exc)
        await asyncio.sleep(minutes * 60)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = FastAPI(title="Forsyn API", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
    )
    app.add_exception_handler(OperationalError, database_unavailable)
    app.add_middleware(LocalOnlyMiddleware, allowed_hosts=settings.allowed_hosts)
    app.include_router(health.router, prefix="/api")
    app.include_router(instruments.router, prefix="/api")
    app.include_router(marketdata.router, prefix="/api")
    app.include_router(disclosures.router, prefix="/api")
    app.include_router(analysis.router, prefix="/api")
    app.include_router(quant.router, prefix="/api")
    app.include_router(derivatives.router, prefix="/api")
    app.include_router(strategies.router, prefix="/api")
    app.include_router(llm.router, prefix="/api")
    app.include_router(agents.router, prefix="/api")
    app.include_router(trading.router, prefix="/api")
    app.include_router(paper.router, prefix="/api")
    app.include_router(portfolio.router, prefix="/api")
    app.include_router(experiments.router, prefix="/api")
    log.info("Forsyn API %s started (env=%s)", __version__, settings.env)
    return app


app = create_app()
