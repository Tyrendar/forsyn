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


class FetchReportOut(BaseModel):
    status: Literal["ok", "partial", "error"]
    source: str
    received: int
    stored: int
    incomplete_dropped: int
    invalid: list[str]
    duplicates: int
    error_kind: str | None
    error: str | None


class BarOut(BaseModel):
    t: int  # UTC open time, epoch seconds
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: float | None  # null = volume not provided by the source


class GapOut(BaseModel):
    after: datetime
    missing: int


class LastFetchOut(BaseModel):
    status: str
    finished_at: datetime | None
    error: str | None


class BarSeriesOut(BaseModel):
    instrument_id: int
    timeframe: str
    sources: list[str]
    bars: list[BarOut]
    last_bar_open: datetime | None
    last_retrieved_at: datetime | None
    freshness: Literal["fresh", "stale", "missing"]
    bars_behind: int
    gaps: list[GapOut]
    last_fetch: LastFetchOut | None
    note: str
