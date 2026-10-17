"""Provider-neutral market-data types shared by all adapters."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from app.models import AssetClass, InstrumentType


class Timeframe(StrEnum):
    """Bar intervals used for swing-horizon analysis."""

    H1 = "1h"
    H4 = "4h"
    D1 = "1d"

    @property
    def seconds(self) -> int:
        return {"1h": 3600, "4h": 14400, "1d": 86400}[self.value]


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    external_id: str  # provider's stable market id, e.g. "BTC-USDT"
    symbol: str  # unified symbol used for requests, e.g. "BTC/USDT" or "BTC/USDT:USDT"
    name: str
    asset_class: AssetClass
    instrument_type: InstrumentType
    base_currency: str | None
    quote_currency: str
    active: bool


@dataclass(frozen=True, slots=True)
class RawBar:
    """One OHLCV bar as delivered by a provider; `ts` is the UTC open time."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None  # None = provider gave no volume (never substitute 0)


class AdapterError(Exception):
    """Provider failure, classified so callers can react (and report) precisely."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind  # unreachable | rate_limited | bad_request | provider_error


class MarketDataAdapter(Protocol):
    source: str  # provider/venue code recorded on every stored bar

    def list_instruments(self) -> list[InstrumentSpec]: ...

    def fetch_bars(
        self, symbol: str, timeframe: Timeframe, since: datetime | None, limit: int
    ) -> list[RawBar]: ...

    def ping(self) -> None: ...


def utc(dt: datetime) -> datetime:
    """Treat naive datetimes (e.g. read back from SQLite) as UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
