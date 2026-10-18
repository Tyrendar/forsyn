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
    disclosures,
    health,
    instruments,
    llm,
    marketdata,
    quant,
    trading,
)
from app.config import get_settings
from app.logging_setup import configure_logging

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
    yield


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
    app.include_router(health.router, prefix="/api")
    app.include_router(instruments.router, prefix="/api")
    app.include_router(marketdata.router, prefix="/api")
    app.include_router(disclosures.router, prefix="/api")
    app.include_router(analysis.router, prefix="/api")
    app.include_router(quant.router, prefix="/api")
    app.include_router(llm.router, prefix="/api")
    app.include_router(agents.router, prefix="/api")
    app.include_router(trading.router, prefix="/api")
    log.info("Forsyn API %s started (env=%s)", __version__, settings.env)
    return app


app = create_app()
