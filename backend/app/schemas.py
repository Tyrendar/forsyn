"""API response schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.models import AssetClass, InstrumentType


class VenueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    country: str | None
    timezone: str


class InstrumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    venue: VenueOut
    external_id: str
    symbol: str
    name: str
    name_fa: str | None
    asset_class: AssetClass
    instrument_type: InstrumentType
    base_currency: str | None
    quote_currency: str
    isin: str | None
    exchange: str | None = None
    is_active: bool
    updated_at: datetime


class InstrumentPage(BaseModel):
    items: list[InstrumentOut]
    total: int
    limit: int
    offset: int


class ComponentHealth(BaseModel):
    ok: bool
    detail: str | None = None


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    time: datetime
    components: dict[str, ComponentHealth]


class MarketVenueOut(BaseModel):
    code: str
    name: str
    note: str
    enabled: bool
    instruments: int


class VenueCheckOut(BaseModel):
    code: str
    ok: bool
    latency_ms: int
    error_kind: str | None = None
    error: str | None = None


class SyncOut(BaseModel):
    venue: str
    total: int
    created: int
    updated: int
    deactivated: int
    calendar_days: int | None = None  # trading days loaded (session markets)


class CapabilitiesOut(BaseModel):
    timeframes: list[str]
    calendar: str | None  # None = trades 24/7
    adjustable: bool
    adjustment: str | None  # inferred | dividends
    disclosures: bool
    price_unit: str  # currency prices are quoted in
    exchange: str | None
    notes: list[str]  # data caveats for this source/instrument


class FetchReportOut(BaseModel):
    status: Literal["ok", "partial", "error"]
    source: str
    received: int
    stored: int
    incomplete_dropped: int
    invalid: list[str]
    duplicates: int
    no_trade: int
    corporate_actions: int
    error_kind: str | None
    error: str | None


class BarOut(BaseModel):
    t: int  # UTC open time, epoch seconds
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: float | None  # null = volume not provided by the source
    oc: float | None = None  # exchange official close where it differs from `c` (last trade)
    turnover: float | None = None  # traded value in the quote currency
    trades: int | None = None


class AdjustmentOut(BaseModel):
    date: datetime  # first session on the new price basis
    factor: float
    prev_close: float
    ref_price: float
    explained_by: list[str]  # matching source records, e.g. "price_adjustment 2026-08-03"
    missing_sessions: int  # trading days between the two bars without a bar
    applied: bool  # used for adjusted prices
    status: Literal["explained", "unexplained", "data_gap"]


class GapOut(BaseModel):
    after: datetime
    missing: int


class LastFetchOut(BaseModel):
    status: str
    finished_at: datetime | None
    error: str | None
    received: int = 0
    invalid_rejected: int = 0  # source rows rejected by validation


class BarSeriesOut(BaseModel):
    instrument_id: int
    timeframe: str
    sources: list[str]
    bars: list[BarOut]
    last_bar_open: datetime | None
    last_retrieved_at: datetime | None
    freshness: Literal["fresh", "stale", "missing", "unknown"]
    bars_behind: int
    gaps: list[GapOut]
    gap_basis: Literal["continuous", "calendar", "none"]
    adjusted: bool
    adjustments: list[AdjustmentOut]
    last_fetch: LastFetchOut | None
    note: str
    notes: list[str]


class DisclosureOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tracing_no: int
    symbol: str
    company_name: str
    title: str
    letter_code: str | None
    published_at: datetime
    published_at_jalali: str  # as published by Codal (Tehran time, Solar Hijri)
    url: str | None
    excel_url: str | None
    retrieved_at: datetime


class DisclosureListOut(BaseModel):
    items: list[DisclosureOut]
    source: str
    note: str


class DisclosureRefreshOut(BaseModel):
    stored: int
    total_at_source: int
