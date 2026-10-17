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
from app.models import Bar, CorporateAction, DataFetch, Instrument, Venue
from app.schemas import (
    AdjustmentOut,
    BarOut,
    BarSeriesOut,
    CapabilitiesOut,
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
    calendar = registry.VENUES[code].calendar
    try:
        result = service.sync_instruments(session, venue, adapter)
        days = (
            service.sync_calendar(session, calendar, adapter.trading_days(), adapter.source)
            if calendar
            else None
        )
    except AdapterError as exc:
        session.rollback()
        raise HTTPException(502, f"{code}: {exc.kind}: {exc}") from exc
    return SyncOut(**vars(result), calendar_days=days)


@router.get("/instruments/{instrument_id}/capabilities", response_model=CapabilitiesOut)
def capabilities(instrument_id: int, session: SessionDep, adapter_for: AdapterFor):
    inst = _instrument(session, instrument_id)
    d = registry.VENUES.get(inst.venue.code)
    if d is None:
        raise HTTPException(404, f"No market-data venue '{inst.venue.code}'")
    adapter = _adapter(adapter_for, inst.venue.code)
    return CapabilitiesOut(
        timeframes=[t.value for t in adapter.timeframes],
        calendar=d.calendar,
        adjustable=d.adjustable,
        disclosures=d.disclosures,
        price_unit=inst.quote_currency,
    )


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


def _explain(adj: quality.Adjustment, actions: list[CorporateAction]) -> list[str]:
    lo, hi = adj.prev_ts.date(), adj.ts.date()
    return [f"{a.kind} {a.ex_date.isoformat()}" for a in actions if lo < a.ex_date <= hi]


def _status(explained: list[str], adj: quality.Adjustment) -> str:
    """explained: matches a source record. unexplained: consecutive sessions re-based without a
    record (applied, flagged). data_gap: bars are missing in between, so the move may be
    ordinary price change on those sessions: not applied."""
    if explained:
        return "explained"
    return "data_gap" if adj.missing_sessions else "unexplained"


@router.get("/instruments/{instrument_id}/bars", response_model=BarSeriesOut)
def get_bars(
    instrument_id: int,
    timeframe: Timeframe,
    session: SessionDep,
    limit: int = Query(1000, ge=1, le=5000),
    adjusted: bool = Query(False, description="Back-adjust prices for corporate actions"),
) -> BarSeriesOut:
    inst = _instrument(session, instrument_id)
    vdef = registry.VENUES.get(inst.venue.code)
    calendar = vdef.calendar if vdef else None
    where = (Bar.instrument_id == inst.id, Bar.timeframe == timeframe)
    rows = list(session.scalars(select(Bar).where(*where).order_by(Bar.ts.desc()).limit(limit)))
    rows.reverse()
    now = datetime.now(UTC)
    ts = [utc(b.ts) for b in rows]

    days = service.trading_days(session, calendar) if calendar else []
    if calendar:
        status, behind = quality.calendar_freshness(ts[-1] if ts else None, days, now)
        gaps = quality.calendar_gaps(ts, days)
    else:
        status, behind = quality.freshness(ts[-1] if ts else None, timeframe, now)
        gaps = quality.find_gaps(ts, timeframe)

    # Adjustments are inferred over the full stored history (events after the window count).
    adjustments: list[quality.Adjustment] = []
    if vdef and vdef.adjustable and timeframe == Timeframe.D1:
        history = session.execute(
            select(Bar.ts, Bar.close, Bar.official_close, Bar.ref_price)
            .where(*where)
            .order_by(Bar.ts)
        ).all()
        # The reference price is based on the previous *official* close.
        adjustments = quality.infer_adjustments(
            [(utc(t), oc if oc is not None else c, r) for t, c, oc, r in history], days
        )
    actions = list(
        session.scalars(select(CorporateAction).where(CorporateAction.instrument_id == inst.id))
    )
    classified = [(a, ex, _status(ex, a)) for a in adjustments for ex in [_explain(a, actions)]]
    applied = [a for a, _, st in classified if st != "data_gap"]
    factors = quality.cumulative_factors(ts, applied) if adjusted else [1.0] * len(ts)

    last_fetch = session.scalar(
        select(DataFetch)
        .where(DataFetch.instrument_id == inst.id, DataFetch.timeframe == timeframe)
        .order_by(DataFetch.id.desc())
        .limit(1)
    )
    note = "Closed bars only; the still-forming candle is not stored. Times are UTC bar opens."
    if calendar:
        note = (
            "Daily bars keyed by Tehran trading date. Close is the last trade price; the "
            "exchange's official closing price is kept separately. Days without trades are not "
            "stored; gaps are trading days without trades."
        )
    if adjusted:
        note += " Prices back-adjusted for corporate actions; volume and turnover unadjusted."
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
        freshness=status,
        bars_behind=behind,
        gaps=[GapOut(after=a, missing=n) for a, n in gaps],
        gap_basis="calendar" if calendar else "continuous",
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
            for a, ex, st in classified
        ],
        last_fetch=LastFetchOut(
            status=last_fetch.status,
            finished_at=utc(last_fetch.finished_at) if last_fetch.finished_at else None,
            error=last_fetch.error,
        )
        if last_fetch
        else None,
        note=note,
    )
