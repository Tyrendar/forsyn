"""Provider-neutral market-data types shared by all adapters."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum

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
    isin: str | None = None
    name_fa: str | None = None  # Persian name (Iranian venues)
    exchange: str | None = None  # listing exchange when the venue is a data vendor
    calendar: str | None = None  # trading calendar code, when known
    price_unit: str | None = None  # e.g. "IRR per share"; None = unknown
    volume_unit: str | None = None  # e.g. "shares", "BTC", "contracts"
    tick_size: float | None = None
    lot_size: float | None = None


@dataclass(frozen=True, slots=True)
class RawBar:
    """One OHLCV bar as delivered by a provider; `ts` is the UTC open time."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None  # None = provider gave no volume (never substitute 0)
    official_close: float | None = None  # regulated close where it differs from last trade
    turnover: float | None = None  # traded value in the quote currency
    trades: int | None = None  # number of trades; 0 = session without trades
    ref_price: float | None = None  # exchange reference (adjusted previous official close)


@dataclass(frozen=True, slots=True)
class CorporateActionSpec:
    kind: str  # price_adjustment | share_change
    ex_date: date
    price_before: float | None = None
    price_after: float | None = None
    shares_before: float | None = None
    shares_after: float | None = None
    amount: float | None = None
    ratio: float | None = None


class AdapterError(Exception):
    """Provider failure, classified so callers can react (and report) precisely."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind  # unreachable | rate_limited | bad_request | provider_error


class MarketDataAdapter:
    """Base for venue adapters. Subclasses implement list_instruments, fetch_bars and ping."""

    source: str  # provider/venue code recorded on every stored bar
    timeframes: tuple[Timeframe, ...] = (Timeframe.H1, Timeframe.H4, Timeframe.D1)
    full_history: bool = False  # one request returns the whole history (no paging)
    aligned: bool = True  # bar opens lie on the UTC grid of the timeframe (24/7 markets)

    def list_instruments(self) -> list[InstrumentSpec]:
        raise NotImplementedError

    def fetch_bars(
        self, external_id: str, symbol: str, timeframe: Timeframe, since: datetime | None,
        limit: int,
    ) -> list[RawBar]:  # fmt: skip
        raise NotImplementedError

    def fetch_corporate_actions(self, external_id: str) -> list[CorporateActionSpec]:
        return []

    def reference_calendars(self) -> dict[str, list[date]]:
        """Trading calendars derived from reference series, keyed by calendar code."""
        return {}

    def lookup(self, symbol: str) -> InstrumentSpec:
        """Resolve one symbol (for vendors without a full instrument list)."""
        raise AdapterError("bad_request", "this source does not support symbol lookup")

    def ping(self) -> None:
        raise NotImplementedError


def utc(dt: datetime) -> datetime:
    """Treat naive datetimes (e.g. read back from SQLite) as UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
