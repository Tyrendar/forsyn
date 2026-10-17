import time
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.db import SessionDep
from app.marketdata import registry, service
from app.marketdata.series import adjustment_mode, load_series
from app.marketdata.types import AdapterError, MarketDataAdapter, Timeframe, utc
from app.models import Instrument, Venue
from app.schemas import (
    AdjustmentOut,
    BarOut,
    BarSeriesOut,
    CapabilitiesOut,
    FetchReportOut,
    GapOut,
    InstrumentOut,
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
        result = service.sync_instruments(
            session, venue, adapter, deactivate_missing=registry.VENUES[code].full_universe
        )
        calendars = adapter.reference_calendars()
        days = sum(
            service.sync_calendar(session, cal, d, adapter.source) for cal, d in calendars.items()
        )
    except AdapterError as exc:
        session.rollback()
        raise HTTPException(502, f"{code}: {exc.kind}: {exc}") from exc
    return SyncOut(**vars(result), calendar_days=days if calendars else None)


@router.get("/instruments/{instrument_id}/capabilities", response_model=CapabilitiesOut)
def capabilities(instrument_id: int, session: SessionDep, adapter_for: AdapterFor):
    inst = _instrument(session, instrument_id)
    d = registry.VENUES.get(inst.venue.code)
    if d is None:
        raise HTTPException(404, f"No market-data venue '{inst.venue.code}'")
    adapter = _adapter(adapter_for, inst.venue.code)
    return CapabilitiesOut(
        timeframes=[t.value for t in adapter.timeframes],
        calendar=inst.calendar or d.calendar,
        adjustable=adjustment_mode(inst, d) is not None,
        adjustment=adjustment_mode(inst, d),
        disclosures=d.disclosures,
        price_unit=inst.quote_currency,
        exchange=inst.exchange,
        notes=list(d.notes),
    )


@router.post("/marketdata/venues/{code}/instruments", response_model=InstrumentOut)
def add_instrument(
    code: str,
    session: SessionDep,
    adapter_for: AdapterFor,
    symbol: str = Query(..., min_length=1, max_length=32, pattern=r"^[A-Za-z0-9.^=\-]+$"),
) -> Instrument:
    """Add one instrument by the source's symbol (for vendors without a full universe)."""
    adapter = _adapter(adapter_for, code)
    try:
        spec = adapter.lookup(symbol)
    except AdapterError as exc:
        status = 400 if exc.kind == "bad_request" else 502
        raise HTTPException(status, f"{code}: {exc}") from exc
    return service.add_instrument(session, registry.ensure_venue(session, code), spec)


@router.post("/instruments/{instrument_id}/bars/refresh", response_model=FetchReportOut)
def refresh_bars(
    instrument_id: int,
    timeframe: Timeframe,
    session: SessionDep,
    adapter_for: AdapterFor,
    response: Response,
    full: bool = Query(False, description="Re-fetch everything (fills holes; never deletes)"),
) -> FetchReportOut:
    inst = _instrument(session, instrument_id)
    adapter = _adapter(adapter_for, inst.venue.code)
    report = service.refresh_bars(session, inst, timeframe, adapter, full=full)
    if report.status == "error":
        response.status_code = 502
    return FetchReportOut(**vars(report))


@router.get("/instruments/{instrument_id}/bars", response_model=BarSeriesOut)
def get_bars(
    instrument_id: int,
    timeframe: Timeframe,
    session: SessionDep,
    limit: int = Query(1000, ge=1, le=5000),
    adjusted: bool = Query(False, description="Back-adjust prices for corporate actions"),
) -> BarSeriesOut:
    inst = _instrument(session, instrument_id)
    ls = load_series(session, inst, timeframe, adjusted, limit)
    rows, ts, factors, last_fetch = ls.rows, ls.ts, ls.factors, ls.last_fetch
    return BarSeriesOut(
        instrument_id=inst.id,
        timeframe=timeframe.value,
        sources=sorted({b.source for b in rows}),
        bars=[
            BarOut(
                t=int(t.timestamp()),
                o=b.open * f,
                h=b.high * f,
                l=b.low * f,
                c=b.close * f,
                v=b.volume,
                oc=b.official_close * f if b.official_close is not None else None,
                turnover=b.turnover,
                trades=b.trades,
            )
            for t, b, f in zip(ts, rows, factors, strict=True)
        ],
        last_bar_open=ts[-1] if ts else None,
        last_retrieved_at=max((utc(b.retrieved_at) for b in rows), default=None),
        freshness=ls.freshness,
        bars_behind=ls.bars_behind,
        gaps=[GapOut(after=a, missing=n) for a, n in ls.gaps],
        gap_basis=ls.gap_basis,
        adjusted=adjusted,
        adjustments=[
            AdjustmentOut(
                date=a.ts,
                factor=a.factor,
                prev_close=a.prev_close,
                ref_price=a.ref_price,
                explained_by=ex,
                missing_sessions=a.missing_sessions,
                applied=st != "data_gap",
                status=st,
            )
            for a, ex, st in ls.classified
        ],
        last_fetch=LastFetchOut(
            status=last_fetch.status,
            finished_at=utc(last_fetch.finished_at) if last_fetch.finished_at else None,
            error=last_fetch.error,
            received=last_fetch.received,
            invalid_rejected=last_fetch.invalid_rejected,
        )
        if last_fetch
        else None,
        note=ls.note,
        notes=ls.notes,
    )
