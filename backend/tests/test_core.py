import io
import json
import logging

import pytest
from sqlalchemy import Engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.logging_setup import JsonFormatter, RedactingFilter, redact
from app.models import AssetClass, Instrument, InstrumentType


def test_migration_creates_expected_schema(engine: Engine) -> None:
    insp = inspect(engine)
    assert {"venues", "instruments", "alembic_version"} <= set(insp.get_table_names())
    uniques = {tuple(u["column_names"]) for u in insp.get_unique_constraints("instruments")}
    assert ("venue_id", "external_id") in uniques


def test_instrument_identity_is_venue_plus_external_id(session: Session, seeded) -> None:
    dup = Instrument(
        venue=seeded["btc_okx"].venue, external_id="BTC-USDT", symbol="BTC/USDT",
        name="dup", asset_class=AssetClass.CRYPTO, instrument_type=InstrumentType.SPOT,
        quote_currency="USDT",
    )  # fmt: skip
    session.add(dup)
    with pytest.raises(IntegrityError):
        session.commit()


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("postgresql+psycopg://forsyn:s3cr3t@localhost/db", "s3cr3t"),
        ("calling api_key=abc123XYZ now", "abc123XYZ"),
        ('{"token": "tok_999"}', "tok_999"),
        ("Authorization: Bearer-xyz", "Bearer-xyz"),
    ],
)
def test_redact(raw: str, secret: str) -> None:
    assert secret not in redact(raw)


def test_log_records_are_redacted_json() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("test.redact")
    logger.addHandler(handler)
    try:
        logger.warning("connecting to %s", "postgresql://u:pw123@h/db")
    finally:
        logger.removeHandler(handler)
    line = json.loads(stream.getvalue())
    assert "pw123" not in line["msg"] and line["level"] == "WARNING"


def test_settings_hide_database_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:topsecret@h/db")
    s = Settings()
    assert "topsecret" not in repr(s)
    assert s.database_url.get_secret_value().endswith("@h/db")
    assert s.api_host == "127.0.0.1"
