"""Process-wide gateway and workflow engine (single-user, single-process deployment)."""

from functools import lru_cache

from sqlalchemy.orm import sessionmaker

from app.agents import board, runner  # noqa: F401  (register the analysis and board workflows)
from app.config import get_settings
from app.db import get_engine
from app.llm.gateway import Gateway
from app.workflow import selftest  # noqa: F401  (registers workflow kinds)
from app.workflow.engine import Engine


@lru_cache
def session_factory() -> sessionmaker:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@lru_cache
def get_gateway() -> Gateway:
    return Gateway(get_settings(), session_factory())


@lru_cache
def get_engine_runtime() -> Engine:
    return Engine(session_factory(), get_gateway())
