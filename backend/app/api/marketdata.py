import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.db import SessionDep
from app.marketdata import quality, registry, service
from app.marketdata.types import AdapterError, MarketDataAdapter, Timeframe, utc
from app.models import Bar, DataFetch, Instrument, Venue
from app.schemas import (
    BarOut,
    BarSeriesOut,
    FetchReportOut,
    GapOut,
    LastFetchOut,
    MarketVenueOut,
    SyncOut,
    VenueCheckOut,
)

router = APIRouter(tags=["market data"])


def adapter_provider() -> Callable[[str], MarketDataAdapter]:
    return registry.get_adapter


AdapterFor = Annotated[Callable[[str], MarketDataAdapter], Depends(adapter_provider)]


def _adapter(adapter_for: AdapterFor, code: str) -> MarketDataAdapter:
    try:
        return adapter_for(code)
    except KeyError:
        raise HTTPException(404, f"Venue '{code}' is unknown or not enabled") from None


def _instrument(session, instrument_id: int) -> Instrument:
    inst = session.get(Instrument, instrument_id, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise HTTPException(404, "Instrument not found")
    return inst


@router.get("/marketdata/venues", response_model=list[MarketVenueOut])
def list_market_venues(session: SessionDep) -> list[MarketVenueOut]:
    counts = dict(
        session.execute(
            select(Venue.code, func.count(Instrument.id))
            .join(Instrument, isouter=True)
            .group_by(Venue.code)
        ).all()
    )
    enabled = registry.enabled_venues()
    return [
        MarketVenueOut(
            code=c, name=d.name, note=d.note, enabled=c in enabled, instruments=counts.get(c, 0)
        )
        for c, d in registry.VENUES.items()
    ]


@router.post("/marketdata/venues/{code}/check", response_model=VenueCheckOut)
def check_venue(code: str, adapter_for: AdapterFor) -> VenueCheckOut:
    """Make one real request to verify the venue is reachable from this machine right now."""
    adapter = _adapter(adapter_for, code)
    t0 = time.perf_counter()
    try:
        adapter.ping()
        err = None
    except AdapterError as exc:
        err = exc
    ms = int((time.perf_counter() - t0) * 1000)
    return VenueCheckOut(
        code=code, ok=err is None, latency_ms=ms,
        error_kind=err.kind if err else None, error=str(err) if err else None,
    )  # fmt: skip


@router.post("/marketdata/venues/{code}/sync", response_model=SyncOut)
def sync_venue(code: str, session: SessionDep, adapter_for: AdapterFor) -> SyncOut:
    adapter = _adapter(adapter_for, code)
    venue = registry.ensure_venue(session, code)
    try:
        result = service.sync_instruments(session, venue, adapter)
    except AdapterError as exc:
        session.rollback()
        raise HTTPException(502, f"{code}: {exc.kind}: {exc}") from exc
    return SyncOut(**vars(result))


@router.post("/instruments/{instrument_id}/bars/refresh", response_model=FetchReportOut)
def refresh_bars(
    instrument_id: int,
    timeframe: Timeframe,
    session: SessionDep,
    adapter_for: AdapterFor,
    response: Response,
) -> FetchReportOut:
    inst = _instrument(session, instrument_id)
    report = service.refresh_bars(session, inst, timeframe, _adapter(adapter_for, inst.venue.code))
    if report.status == "error":
        response.status_code = 502
    return FetchReportOut(**vars(report))


@router.get("/instruments/{instrument_id}/bars", response_model=BarSeriesOut)
def get_bars(
    instrument_id: int,
    timeframe: Timeframe,
    session: SessionDep,
    limit: int = Query(1000, ge=1, le=5000),
) -> BarSeriesOut:
    inst = _instrument(session, instrument_id)
    rows = list(
        session.scalars(
            select(Bar)
            .where(Bar.instrument_id == inst.id, Bar.timeframe == timeframe)
            .order_by(Bar.ts.desc())
            .limit(limit)
        )
    )[::-1]
    now = datetime.now(UTC)
    ts = [utc(b.ts) for b in rows]
    status, behind = quality.freshness(ts[-1] if ts else None, timeframe, now)
    last_fetch = session.scalar(
        select(DataFetch)
        .where(DataFetch.instrument_id == inst.id, DataFetch.timeframe == timeframe)
        .order_by(DataFetch.id.desc())
        .limit(1)
    )
    return BarSeriesOut(
        instrument_id=inst.id,
        timeframe=timeframe.value,
        sources=sorted({b.source for b in rows}),
        bars=[
            BarOut(t=int(t.timestamp()), o=b.open, h=b.high, l=b.low, c=b.close, v=b.volume)
            for t, b in zip(ts, rows, strict=True)
        ],
        last_bar_open=ts[-1] if ts else None,
        last_retrieved_at=max((utc(b.retrieved_at) for b in rows), default=None),
        freshness=status,
        bars_behind=behind,
        gaps=[GapOut(after=a, missing=n) for a, n in quality.find_gaps(ts, timeframe)],
        last_fetch=LastFetchOut(
            status=last_fetch.status,
            finished_at=utc(last_fetch.finished_at) if last_fetch.finished_at else None,
            error=last_fetch.error,
        )
        if last_fetch
        else None,
        note="Closed bars only; the still-forming candle is not stored. Times are UTC bar opens.",
    )
