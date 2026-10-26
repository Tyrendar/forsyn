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
    false,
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
    OPTION = "option"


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
    # Units as delivered by the source, e.g. "IRR per share", "USDT per BTC"; None = unknown.
    price_unit: Mapped[str | None] = mapped_column(String(48))
    volume_unit: Mapped[str | None] = mapped_column(String(48))
    tick_size: Mapped[float | None] = mapped_column(Double)  # minimum price increment
    lot_size: Mapped[float | None] = mapped_column(Double)  # minimum quantity increment
    # Derivative contract terms. None = not provided by an authoritative source (never guessed
    # from the ticker); `terms_source` says where the stored terms came from.
    underlying_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="SET NULL"), index=True
    )
    contract_multiplier: Mapped[float | None] = mapped_column(Double)  # underlying units
    strike: Mapped[float | None] = mapped_column(Double)  # in the quote currency
    expiry_date: Mapped[date | None] = mapped_column(Date)  # exchange-local last trading day
    option_right: Mapped[str | None] = mapped_column(String(4))  # call | put
    exercise_style: Mapped[str | None] = mapped_column(String(16))  # european | american
    settlement: Mapped[str | None] = mapped_column(String(16))  # physical | cash
    terms_source: Mapped[str | None] = mapped_column(String(200))
    # Normalized symbol + names (Persian letters unified, ZWNJ removed) for search.
    search_text: Mapped[str] = mapped_column(String(600), default="", server_default="")

    venue: Mapped[Venue] = relationship(back_populates="instruments")
    underlying: Mapped["Instrument | None"] = relationship(remote_side=[id])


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


class Experiment(Base):
    """One stored analysis run (see app.experiments): inputs, data range, code version, results."""

    __tablename__ = "experiments"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    params: Mapped[dict] = mapped_column(JSON)
    data_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    n_obs: Mapped[int] = mapped_column(Integer)
    code_version: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)
    rerun_of: Mapped[int | None] = mapped_column(ForeignKey("experiments.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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


class LlmCall(Base):
    """One request to an LLM provider (successful or not): observability and quota accounting."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    provider: Mapped[str] = mapped_column(String(32), index=True)
    model: Mapped[str] = mapped_column(String(128))
    task: Mapped[str] = mapped_column(String(64))
    workflow_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_tasks.id", ondelete="SET NULL"), index=True
    )
    status: Mapped[str] = mapped_column(String(16))  # ok | error
    error_kind: Mapped[str | None] = mapped_column(String(32))
    http_status: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)


class LlmProviderState(Base):
    """Last reachability probe and the model IDs the provider confirmed for our key."""

    __tablename__ = "llm_provider_state"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(24))  # ok|auth|forbidden|unreachable|not_configured
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    verified_models: Mapped[list] = mapped_column(JSON, default=list)
    detail: Mapped[str | None] = mapped_column(Text)


class WorkflowRun(Base):
    """A durable multi-step job. The idempotency key prevents duplicate runs of the same work."""

    __tablename__ = "workflow_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str | None] = mapped_column(String(128))
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    status: Mapped[str] = mapped_column(
        String(16), index=True
    )  # pending|running|completed|incomplete
    input: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    tasks: Mapped[list["WorkflowTask"]] = relationship(
        back_populates="run", order_by="WorkflowTask.id", cascade="all, delete-orphan"
    )


class WorkflowTask(Base):
    __tablename__ = "workflow_tasks"
    __table_args__ = (UniqueConstraint("run_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(64))
    depends_on: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16))  # pending|running|completed|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    output: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    run: Mapped[WorkflowRun] = relationship(back_populates="tasks")


class AnalystReport(Base):
    """One specialist agent's report, with the exact evidence it saw (reproducibility)."""

    __tablename__ = "analyst_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL"), index=True
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    agent: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))  # ok | failed
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    prompt_version: Mapped[str] = mapped_column(String(32))
    evidence: Mapped[dict] = mapped_column(JSON)
    report: Mapped[dict | None] = mapped_column(JSON)
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(128))
    cached_from: Mapped[int | None] = mapped_column(Integer)  # reused report id, if cached
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BoardReview(Base):
    """Final investment-board synthesis for one set of analyst reports."""

    __tablename__ = "board_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL"), index=True
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    analysis_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL")
    )
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    prompt_version: Mapped[str] = mapped_column(String(32))
    decision: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Double)
    synthesis: Mapped[dict] = mapped_column(JSON)
    facts: Mapped[dict] = mapped_column(JSON)  # deterministic checks the board had to address
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RiskSettingsRow(Base):
    """The single user's risk settings (validated by app.trading.settings.RiskSettings)."""

    __tablename__ = "risk_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    values: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TradePlan(Base):
    """A deterministic conditional plan plus the independent risk gate's verdict."""

    __tablename__ = "trade_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    board_review_id: Mapped[int | None] = mapped_column(
        ForeignKey("board_reviews.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16))  # plan | no_trade
    direction: Mapped[str | None] = mapped_column(String(8))
    approved: Mapped[bool] = mapped_column(Boolean)
    plan: Mapped[dict] = mapped_column(JSON)
    risk: Mapped[dict] = mapped_column(JSON)
    settings: Mapped[dict] = mapped_column(JSON)  # snapshot used for sizing and the gate
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaperPosition(Base):
    """A simulated position opened from an approved trade plan. Never sent to any broker."""

    __tablename__ = "paper_positions"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("trade_plans.id", ondelete="CASCADE"), unique=True
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    direction: Mapped[str] = mapped_column(String(8))
    currency: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)  # pending/open/closed/cancelled
    quantity: Mapped[float] = mapped_column(Double)
    entry_low: Mapped[float] = mapped_column(Double)
    entry_high: Mapped[float] = mapped_column(Double)
    stop: Mapped[float] = mapped_column(Double)
    target: Mapped[float] = mapped_column(Double)
    risk_amount: Mapped[float] = mapped_column(Double)  # planned loss at stop incl. costs
    entry_valid_bars: Mapped[int | None] = mapped_column(Integer)
    max_holding_bars: Mapped[int | None] = mapped_column(Integer)
    fill_price: Mapped[float | None] = mapped_column(Double)
    fill_ts: Mapped[str | None] = mapped_column(String(40))
    exit_price: Mapped[float | None] = mapped_column(Double)
    exit_ts: Mapped[str | None] = mapped_column(String(40))
    exit_reason: Mapped[str | None] = mapped_column(String(16))
    bars_waiting: Mapped[int] = mapped_column(Integer, default=0)
    bars_held: Mapped[int] = mapped_column(Integer, default=0)
    net_pnl: Mapped[float | None] = mapped_column(Double)
    costs: Mapped[float | None] = mapped_column(Double)
    last_bar_ts: Mapped[str] = mapped_column(String(40))  # later bars are not yet simulated
    events: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Alert(Base):
    """Monitoring alert. `key` de-duplicates a repeated condition (one alert per condition)."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(200), unique=True)
    level: Mapped[str] = mapped_column(String(8))  # info | warn | error
    kind: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text)
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE")
    )
    position_id: Mapped[int | None] = mapped_column(
        ForeignKey("paper_positions.id", ondelete="CASCADE")
    )
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class ModelPreferencesRow(Base):
    """The user's default model per role (validated by app.llm.preferences.ModelPreferences)."""

    __tablename__ = "model_preferences"

    id: Mapped[int] = mapped_column(primary_key=True)
    values: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QuoteSnapshot(Base):
    """A best bid/ask snapshot of one instrument as published by its source.

    `ts` is when the quote was valid: the source's own timestamp when it provides one, else the
    retrieval time (`ts_basis` says which). Point-in-time use: only snapshots with ts <= the
    decision time may be used. `flags` are the quote checks computed at ingestion."""

    __tablename__ = "quote_snapshots"
    __table_args__ = (UniqueConstraint("instrument_id", "ts", "source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ts_basis: Mapped[str] = mapped_column(String(16))  # source | retrieval
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bid: Mapped[float | None] = mapped_column(Double)
    bid_size: Mapped[float | None] = mapped_column(Double)
    ask: Mapped[float | None] = mapped_column(Double)
    ask_size: Mapped[float | None] = mapped_column(Double)
    last: Mapped[float | None] = mapped_column(Double)
    close: Mapped[float | None] = mapped_column(Double)  # source's reference/closing price
    volume: Mapped[float | None] = mapped_column(Double)
    trades: Mapped[int | None] = mapped_column(Integer)
    open_interest: Mapped[float | None] = mapped_column(Double)
    underlying_price: Mapped[float | None] = mapped_column(Double)  # perpetuals: index price
    mark_price: Mapped[float | None] = mapped_column(Double)  # perpetuals: exchange mark price
    flags: Mapped[list] = mapped_column(JSON, default=list)


class FundingRate(Base):
    """One settled funding payment of a perpetual contract, as published by the exchange.

    `rate` is per funding interval, as a fraction of notional: positive = longs pay shorts.
    `ts` is the settlement time."""

    __tablename__ = "funding_rates"
    __table_args__ = (UniqueConstraint("instrument_id", "ts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rate: Mapped[float] = mapped_column(Double)
    interval_hours: Mapped[float | None] = mapped_column(Double)
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RatePoint(Base):
    """One point of an interest-rate curve on one day.

    `kind`: market (derived from traded prices), proxy (a published rate used as an
    approximation, e.g. constant-maturity yields as zero rates) or user (an entered assumption).
    Rates are stored continuously compounded (ACT/365F) and as annual effective."""

    __tablename__ = "rate_points"
    __table_args__ = (UniqueConstraint("curve", "as_of", "maturity"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    curve: Mapped[str] = mapped_column(String(48), index=True)  # e.g. IRR-TBILL, USD-CMT
    currency: Mapped[str] = mapped_column(String(8), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # market | proxy | user
    as_of: Mapped[date] = mapped_column(Date)
    maturity: Mapped[date] = mapped_column(Date)
    tenor_days: Mapped[int] = mapped_column(Integer)
    rate_cc: Mapped[float] = mapped_column(Double)
    rate_annual: Mapped[float] = mapped_column(Double)
    source: Mapped[str] = mapped_column(String(64))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)  # inputs, quote basis, flags


class ForecastCache(Base):
    """A computed Kronos forecast + track record for one instrument at one latest bar."""

    __tablename__ = "forecast_cache"
    __table_args__ = (UniqueConstraint("instrument_id", "last_ts", "config_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    last_ts: Mapped[str] = mapped_column(String(40))
    config_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)
    seconds: Mapped[float] = mapped_column(Double)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
