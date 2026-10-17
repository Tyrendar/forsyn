"""Core domain models: venues and instruments."""

from enum import StrEnum

from sqlalchemy import Boolean, Enum, ForeignKey, String, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, TimestampMixin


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

    venue: Mapped[Venue] = relationship(back_populates="instruments")
