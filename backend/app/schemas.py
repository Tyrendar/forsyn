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
