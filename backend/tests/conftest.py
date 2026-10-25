"""Test fixtures.

Tests run against a throwaway SQLite database built with the real Alembic migrations.
Set TEST_DATABASE_URL to an empty PostgreSQL database to run them against Postgres instead
(all tables in it are dropped afterwards).
"""

import os
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_session
from app.main import app
from app.models import AssetClass, Instrument, InstrumentType, Venue

BACKEND_DIR = Path(__file__).resolve().parents[1]


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


@pytest.fixture(autouse=True)
def fresh_report_cache():
    """Each test starts with an empty technical-report cache (databases differ per test)."""
    from app.analysis.technical import clear_cache

    clear_cache()


@pytest.fixture(autouse=True)
def no_real_forecast_model(monkeypatch):
    """Tests never load the real Kronos model (it may or may not be installed): the forecast
    analyst is 'unavailable' unless a test installs a fake sampler (see test_forecast.py)."""
    monkeypatch.setattr(
        "app.forecast.evidence.unavailable_reason", lambda: "Forecast model disabled in tests."
    )


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture
def engine(db_url: str) -> Iterator[Engine]:
    cfg = alembic_config(db_url)
    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    yield eng
    eng.dispose()
    command.downgrade(cfg, "base")


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        yield s


@asynccontextmanager
async def _no_lifespan(_app):
    yield


@pytest.fixture
def client(engine: Engine) -> Iterator[TestClient]:
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def _session() -> Iterator[Session]:
        with factory() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.router.lifespan_context = _no_lifespan  # never touch the real database from tests
    with TestClient(app, base_url="http://localhost") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def seeded(session: Session) -> dict[str, Instrument]:
    """Small, clearly synthetic test fixture; not real market metadata."""
    tse = Venue(code="TSE", name="Tehran Stock Exchange", country="IR", timezone="Asia/Tehran")
    kraken = Venue(code="kraken", name="Kraken", country=None, timezone="UTC")
    okx = Venue(code="okx", name="OKX", country=None, timezone="UTC")
    items = {
        "foolad": Instrument(
            venue=tse, external_id="TEST-0001", symbol="FOOLAD", name="Test Steel Co",
            name_fa="فولاد آزمایشی", asset_class=AssetClass.EQUITY,
            instrument_type=InstrumentType.STOCK, quote_currency="IRR",
        ),
        "btc_kraken": Instrument(
            venue=kraken, external_id="XBTUSDT", symbol="BTC/USDT", name="Bitcoin / Tether",
            asset_class=AssetClass.CRYPTO, instrument_type=InstrumentType.SPOT,
            base_currency="BTC", quote_currency="USDT",
        ),
        "btc_okx": Instrument(
            venue=okx, external_id="BTC-USDT", symbol="BTC/USDT", name="Bitcoin / Tether",
            asset_class=AssetClass.CRYPTO, instrument_type=InstrumentType.SPOT,
            base_currency="BTC", quote_currency="USDT",
        ),
        "delisted": Instrument(
            venue=okx, external_id="OLD-USDT", symbol="OLD/USDT", name="Delisted Token",
            asset_class=AssetClass.CRYPTO, instrument_type=InstrumentType.SPOT,
            base_currency="OLD", quote_currency="USDT", is_active=False,
        ),
    }  # fmt: skip
    session.add_all(items.values())
    session.commit()
    return items
