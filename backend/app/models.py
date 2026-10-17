"""Domain models: venues, instruments, bars, corporate actions, calendars and disclosures."""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Double,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, TimestampMixin
from app.persian import search_text


class AssetClass(StrEnum):
    EQUITY = "equity"
    ETF = "etf"
    METAL = "metal"
    FOREX = "forex"
    CRYPTO = "crypto"
    INDEX = "index"


class InstrumentType(StrEnum):
    STOCK = "stock"
    FUND = "fund"
    RIGHTS = "rights"
    SPOT = "spot"
    PERPETUAL = "perpetual"
    FUTURE = "future"
    CFD = "cfd"
    INDEX = "index"


def _enum(cls: type[StrEnum]) -> Enum:
    # Stored as VARCHAR + CHECK so new members need only a small migration.
    return Enum(cls, native_enum=False, length=20, values_callable=lambda e: [m.value for m in e])


class Venue(TimestampMixin, Base):
    """An exchange, broker or data venue where prices originate (e.g. TSE, IFB, kraken)."""

    __tablename__ = "venues"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    country: Mapped[str | None] = mapped_column(String(2))  # ISO 3166-1 alpha-2
    timezone: Mapped[str] = mapped_column(String(64))  # IANA, e.g. Asia/Tehran

    instruments: Mapped[list["Instrument"]] = relationship(back_populates="venue")


class Instrument(TimestampMixin, Base):
    """A tradable or reference instrument at one venue.

    Identity is (venue, external_id): the provider's stable identifier (e.g. a TSETMC
    instrument code or an exchange market id), never the ticker alone.
    """

    __tablename__ = "instruments"
    __table_args__ = (UniqueConstraint("venue_id", "external_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id", ondelete="RESTRICT"), index=True)
    external_id: Mapped[str] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(256))
    name_fa: Mapped[str | None] = mapped_column(String(256))
    asset_class: Mapped[AssetClass] = mapped_column(_enum(AssetClass), index=True)
    instrument_type: Mapped[InstrumentType] = mapped_column(_enum(InstrumentType))
    base_currency: Mapped[str | None] = mapped_column(String(16))
    quote_currency: Mapped[str] = mapped_column(String(16))  # currency prices are quoted in
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    isin: Mapped[str | None] = mapped_column(String(16))
    exchange: Mapped[str | None] = mapped_column(String(64))  # listing exchange, if not the venue
    # Trading calendar for session markets; overrides the venue's (e.g. per Yahoo exchange).
    calendar: Mapped[str | None] = mapped_column(String(16))
    # Normalized symbol + names (Persian letters unified, ZWNJ removed) for search.
    search_text: Mapped[str] = mapped_column(String(600), default="", server_default="")

    venue: Mapped[Venue] = relationship(back_populates="instruments")


@event.listens_for(Instrument, "before_insert")
@event.listens_for(Instrument, "before_update")
def _set_search_text(_mapper, _conn, inst: Instrument) -> None:
    inst.search_text = search_text(inst.symbol, inst.name, inst.name_fa, inst.isin)


class Bar(Base):
    """A closed OHLCV bar. Still-forming candles are never stored.

    `ts` is the UTC open time. `volume` is NULL when the source provides none.
    """

    __tablename__ = "bars"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[float] = mapped_column(Double)
    high: Mapped[float] = mapped_column(Double)
    low: Mapped[float] = mapped_column(Double)
    close: Mapped[float] = mapped_column(Double)
    volume: Mapped[float | None] = mapped_column(Double)
    # Optional extras where the source provides them (e.g. TSETMC). `official_close` is the
    # exchange's regulated closing price (TSETMC pClosing); under the base-volume rule it can
    # lie outside high/low, so the candle `close` is the last trade price instead.
    official_close: Mapped[float | None] = mapped_column(Double)
    turnover: Mapped[float | None] = mapped_column(Double)
    trades: Mapped[int | None] = mapped_column(Integer)
    # Exchange reference price for the session (TSETMC "priceYesterday"): previous official close,
    # adjusted for corporate actions. Used to infer adjustment factors.
    ref_price: Mapped[float | None] = mapped_column(Double)
    source: Mapped[str] = mapped_column(String(32))  # venue/provider code that served it
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DataFetch(Base):
    """One attempt to fetch bars from a provider, kept for auditing and freshness reporting."""

    __tablename__ = "data_fetches"

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    timeframe: Mapped[str] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))  # ok | partial | error
    received: Mapped[int] = mapped_column(Integer, default=0)
    stored: Mapped[int] = mapped_column(Integer, default=0)
    incomplete_dropped: Mapped[int] = mapped_column(Integer, default=0)
    invalid_rejected: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class CorporateAction(Base):
    """Price adjustment events (dividends, capital increases) and share-count changes.

    For `price_adjustment`, `price_before` is the unadjusted previous close and `price_after`
    the adjusted one; bars dated before `ex_date` are multiplied by price_after/price_before.
    """

    __tablename__ = "corporate_actions"
    __table_args__ = (UniqueConstraint("instrument_id", "kind", "ex_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(24))  # price_adjustment | share_change
    ex_date: Mapped[date] = mapped_column(Date)
    price_before: Mapped[float | None] = mapped_column(Double)
    price_after: Mapped[float | None] = mapped_column(Double)
    shares_before: Mapped[float | None] = mapped_column(Double)
    shares_after: Mapped[float | None] = mapped_column(Double)
    amount: Mapped[float | None] = mapped_column(Double)  # dividend per share (quote ccy)
    ratio: Mapped[float | None] = mapped_column(Double)  # split: new shares per old share
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TradingDay(Base):
    """Days a market actually traded, derived from a reference series (e.g. TEDPIX)."""

    __tablename__ = "trading_days"

    calendar: Mapped[str] = mapped_column(String(16), primary_key=True)  # e.g. XTEH
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    source: Mapped[str] = mapped_column(String(64))


class Disclosure(Base):
    """An official company disclosure (Codal letter)."""

    __tablename__ = "disclosures"
    __table_args__ = (UniqueConstraint("source", "tracing_no"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="SET NULL"), index=True
    )
    source: Mapped[str] = mapped_column(String(16))  # codal
    tracing_no: Mapped[int] = mapped_column(Integer)
    symbol: Mapped[str] = mapped_column(String(64), index=True)
    company_name: Mapped[str] = mapped_column(String(256))
    title: Mapped[str] = mapped_column(Text)
    letter_code: Mapped[str | None] = mapped_column(String(32))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    published_at_jalali: Mapped[str] = mapped_column(String(32))  # as published (Tehran time)
    url: Mapped[str | None] = mapped_column(String(512))
    excel_url: Mapped[str | None] = mapped_column(String(512))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BacktestRun(Base):
    """A stored backtest with every input needed to reproduce it."""

    __tablename__ = "backtests"

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    timeframe: Mapped[str] = mapped_column(String(8))
    strategy: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict] = mapped_column(JSON)
    costs: Mapped[dict] = mapped_column(JSON)
    constraints: Mapped[dict] = mapped_column(JSON)
    adjusted: Mapped[bool] = mapped_column(Boolean)
    data_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bars: Mapped[int] = mapped_column(Integer)
    code_version: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)  # metrics, benchmark, regimes, walk-forward, ...
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
