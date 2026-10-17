"""Instrument sync, bar ingestion and freshness reporting."""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.marketdata import quality
from app.marketdata.types import AdapterError, MarketDataAdapter, RawBar, Timeframe, utc
from app.models import Bar, DataFetch, Instrument, Venue

log = logging.getLogger(__name__)

PAGE = 1000  # bars per provider request
BACKFILL = 1000  # bars fetched when nothing is stored yet
MAX_BARS = 5000  # upper bound per refresh call (bounds time and provider load)


@dataclass
class SyncResult:
    venue: str
    total: int
    created: int
    updated: int
    deactivated: int


def sync_instruments(session: Session, venue: Venue, adapter: MarketDataAdapter) -> SyncResult:
    specs = adapter.list_instruments()
    existing = {
        i.external_id: i
        for i in session.scalars(select(Instrument).where(Instrument.venue_id == venue.id))
    }
    created = updated = 0
    seen: set[str] = set()
    for s in specs:
        seen.add(s.external_id)
        fields = dict(
            symbol=s.symbol, name=s.name, asset_class=s.asset_class,
            instrument_type=s.instrument_type, base_currency=s.base_currency,
            quote_currency=s.quote_currency, is_active=s.active,
        )  # fmt: skip
        inst = existing.get(s.external_id)
        if inst is None:
            session.add(Instrument(venue=venue, external_id=s.external_id, **fields))
            created += 1
        elif any(getattr(inst, k) != v for k, v in fields.items()):
            for k, v in fields.items():
                setattr(inst, k, v)
            updated += 1
    deactivated = 0
    for ext_id, inst in existing.items():
        if ext_id not in seen and inst.is_active:
            inst.is_active = False  # delisted at the provider; keep history
            deactivated += 1
    session.commit()
    return SyncResult(venue.code, len(specs), created, updated, deactivated)


def _upsert_bars(session: Session, rows: list[dict]) -> None:
    if not rows:
        return
    dialect = session.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = insert(Bar).values(rows)
    cols = ("open", "high", "low", "close", "volume", "source", "retrieved_at")
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["instrument_id", "timeframe", "ts"],
            set_={c: stmt.excluded[c] for c in cols},
        )
    )


def last_bar_ts(session: Session, instrument_id: int, tf: Timeframe) -> datetime | None:
    ts = session.scalar(
        select(func.max(Bar.ts)).where(Bar.instrument_id == instrument_id, Bar.timeframe == tf)
    )
    return utc(ts) if ts else None


@dataclass
class FetchReport:
    status: str  # ok | partial | error
    source: str
    received: int = 0
    stored: int = 0
    incomplete_dropped: int = 0
    invalid: list[str] = field(default_factory=list)
    duplicates: int = 0
    error_kind: str | None = None
    error: str | None = None


def refresh_bars(
    session: Session,
    instrument: Instrument,
    tf: Timeframe,
    adapter: MarketDataAdapter,
    now: datetime | None = None,
) -> FetchReport:
    """Fetch new closed bars after the last stored one (or a bounded backfill) and store them."""
    now = now or datetime.now(UTC)
    step = timedelta(seconds=tf.seconds)
    target = quality.last_closed_open(tf, now)
    last = last_bar_ts(session, instrument.id, tf)
    since = last + step if last else target - step * (BACKFILL - 1)
    report = FetchReport(status="ok", source=adapter.source)
    started = datetime.now(UTC)

    try:
        while since <= target and report.received < MAX_BARS:
            batch: list[RawBar] = adapter.fetch_bars(instrument.symbol, tf, since, PAGE)
            batch = [b for b in batch if b.ts >= since]  # ignore anything before the cursor
            if not batch:
                break
            report.received += len(batch)
            checked = quality.check_bars(batch, tf, now)
            report.incomplete_dropped += checked.incomplete
            report.invalid += checked.invalid
            report.duplicates += checked.duplicates
            retrieved = datetime.now(UTC)
            _upsert_bars(
                session,
                [
                    dict(
                        instrument_id=instrument.id, timeframe=tf.value, ts=b.ts, open=b.open,
                        high=b.high, low=b.low, close=b.close, volume=b.volume,
                        source=adapter.source, retrieved_at=retrieved,
                    )
                    for b in checked.valid
                ],
            )  # fmt: skip
            session.commit()
            report.stored += len(checked.valid)
            since = max(b.ts for b in batch) + step
    except AdapterError as exc:
        session.rollback()
        report.status = "partial" if report.stored else "error"
        report.error_kind, report.error = exc.kind, str(exc)
        log.warning("bar fetch %s %s %s failed: %s", adapter.source, instrument.symbol, tf, exc)

    session.add(
        DataFetch(
            instrument_id=instrument.id, timeframe=tf.value, source=adapter.source,
            started_at=started, finished_at=datetime.now(UTC), status=report.status,
            received=report.received, stored=report.stored,
            incomplete_dropped=report.incomplete_dropped, invalid_rejected=len(report.invalid),
            error=report.error,
        )
    )  # fmt: skip
    session.commit()
    return report
