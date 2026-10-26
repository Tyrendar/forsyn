"""Instrument sync, bar ingestion and freshness reporting."""

import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.marketdata import quality
from app.marketdata.types import (
    AdapterError,
    CorporateActionSpec,
    InstrumentSpec,
    MarketDataAdapter,
    RawBar,
    Timeframe,
    utc,
)
from app.models import Bar, CorporateAction, DataFetch, Instrument, TradingDay, Venue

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


def sync_instruments(
    session: Session, venue: Venue, adapter: MarketDataAdapter, deactivate_missing: bool = True
) -> SyncResult:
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
            symbol=s.symbol, name=s.name, name_fa=s.name_fa, asset_class=s.asset_class,
            instrument_type=s.instrument_type, base_currency=s.base_currency,
            quote_currency=s.quote_currency, is_active=s.active, isin=s.isin,
            exchange=s.exchange, calendar=s.calendar, price_unit=s.price_unit,
            volume_unit=s.volume_unit, tick_size=s.tick_size, lot_size=s.lot_size,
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
        if deactivate_missing and ext_id not in seen and inst.is_active:
            inst.is_active = False  # delisted at the provider; keep history
            deactivated += 1
    session.commit()
    return SyncResult(venue.code, len(specs), created, updated, deactivated)


def upsert(session: Session, model, rows: list[dict], keys: list[str]) -> None:
    """Insert or update rows on conflict of `keys` (PostgreSQL and SQLite)."""
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    for i in range(0, len(rows), 500):  # stay below driver bind-parameter limits
        stmt = insert(model).values(rows[i : i + 500])
        update = {c: stmt.excluded[c] for c in rows[0] if c not in keys}
        session.execute(stmt.on_conflict_do_update(index_elements=keys, set_=update))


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
    no_trade: int = 0
    corporate_actions: int = 0
    error_kind: str | None = None
    error: str | None = None


def refresh_bars(
    session: Session,
    instrument: Instrument,
    tf: Timeframe,
    adapter: MarketDataAdapter,
    now: datetime | None = None,
    full: bool = False,
) -> FetchReport:
    """Fetch closed bars after the last stored one and store them.

    `full` re-fetches from the start (full-history sources) or the backfill window (paged
    sources) and upserts: it fills holes left by an earlier degraded response, and never
    deletes stored bars.

    Paged sources start with a bounded backfill; full-history sources return everything in one
    request. Corporate actions are refreshed alongside daily bars when the source has them.
    """
    now = now or datetime.now(UTC)
    step = timedelta(seconds=tf.seconds)
    last = None if full else last_bar_ts(session, instrument.id, tf)
    report = FetchReport(status="ok", source=adapter.source)
    started = datetime.now(UTC)

    def store(batch: list[RawBar]) -> None:
        report.received += len(batch)
        checked = quality.check_bars(batch, tf, now, adapter.aligned)
        report.incomplete_dropped += checked.incomplete
        report.invalid += checked.invalid
        report.duplicates += checked.duplicates
        report.no_trade += checked.no_trade
        retrieved = datetime.now(UTC)
        rows = [
            dict(
                instrument_id=instrument.id, timeframe=tf.value, ts=b.ts, open=b.open,
                high=b.high, low=b.low, close=b.close, volume=b.volume,
                official_close=b.official_close, turnover=b.turnover, trades=b.trades,
                ref_price=b.ref_price,
                source=adapter.source, retrieved_at=retrieved,
            )
            for b in checked.valid
        ]  # fmt: skip
        if rows:
            upsert(session, Bar, rows, ["instrument_id", "timeframe", "ts"])
        session.commit()
        report.stored += len(rows)

    try:
        if adapter.full_history:
            since = last + step if last else None
            store(adapter.fetch_bars(instrument.external_id, instrument.symbol, tf, since, 0))
        else:
            target = quality.last_closed_open(tf, now)
            since = last + step if last else target - step * (BACKFILL - 1)
            while since <= target and report.received < MAX_BARS:
                batch = adapter.fetch_bars(
                    instrument.external_id, instrument.symbol, tf, since, PAGE
                )
                batch = [b for b in batch if b.ts >= since]  # ignore anything before the cursor
                if not batch:
                    break
                store(batch)
                since = max(b.ts for b in batch) + step
        if tf == Timeframe.D1:
            report.corporate_actions = sync_corporate_actions(session, instrument, adapter)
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


def _chain(pairs: list[tuple[float | None, float | None]]) -> tuple[float | None, float | None]:
    """Compose same-day before -> after steps: start where no other step ends, then apply
    every step's ratio."""
    if any(b is None or a is None or b == 0 for b, a in pairs):
        return pairs[0]
    afters = {a for _, a in pairs}
    start = next((b for b, _ in pairs if b not in afters), pairs[0][0])
    return start, start * math.prod(a / b for b, a in pairs)


def merge_same_day(actions: list[CorporateActionSpec]) -> list[CorporateActionSpec]:
    """One record per (kind, ex_date). TSETMC can list two adjustments on one day (وبملت
    2010-07-25: 1663 -> 1422 -> 1345); upserting both in one statement fails on PostgreSQL."""
    groups: dict[tuple, list[CorporateActionSpec]] = {}
    for a in actions:
        groups.setdefault((a.kind, a.ex_date), []).append(a)
    out = []
    for (kind, ex), g in groups.items():
        if len(g) == 1:
            out.append(g[0])
            continue
        pb, pa = _chain([(a.price_before, a.price_after) for a in g])
        sb, sa = _chain([(a.shares_before, a.shares_after) for a in g])
        amounts = [a.amount for a in g if a.amount is not None]
        ratios = [a.ratio for a in g if a.ratio is not None]
        out.append(CorporateActionSpec(
            kind, ex, pb, pa, sb, sa, sum(amounts) if amounts else None,
            math.prod(ratios) if ratios else None,
        ))  # fmt: skip
    return out


def sync_corporate_actions(
    session: Session, instrument: Instrument, adapter: MarketDataAdapter
) -> int:
    actions = merge_same_day(adapter.fetch_corporate_actions(instrument.external_id))
    if actions:
        now = datetime.now(UTC)
        rows = [
            dict(instrument_id=instrument.id, source=adapter.source, retrieved_at=now, **asdict(a))
            for a in actions
        ]
        upsert(session, CorporateAction, rows, ["instrument_id", "kind", "ex_date"])
        session.commit()
    return len(actions)


def sync_calendar(session: Session, calendar: str, days: list, source: str) -> int:
    rows = [dict(calendar=calendar, day=d, source=source) for d in days]
    if rows:
        upsert(session, TradingDay, rows, ["calendar", "day"])
        session.commit()
    return len(rows)


def trading_days(session: Session, calendar: str) -> list:
    return list(
        session.scalars(
            select(TradingDay.day).where(TradingDay.calendar == calendar).order_by(TradingDay.day)
        )
    )


def add_instrument(session: Session, venue: Venue, spec: InstrumentSpec) -> Instrument:
    """Create or update one instrument resolved by symbol lookup."""
    inst = session.scalar(
        select(Instrument).where(
            Instrument.venue_id == venue.id, Instrument.external_id == spec.external_id
        )
    )
    fields = {k: v for k, v in asdict(spec).items() if k not in ("external_id", "active")}
    if inst is None:
        inst = Instrument(venue=venue, external_id=spec.external_id, is_active=True, **fields)
        session.add(inst)
    else:
        for k, v in fields.items():
            setattr(inst, k, v)
        inst.is_active = True
    session.commit()
    return inst
