"""Load a stored bar series with its quality context and (optional) corporate-action adjustment.

Shared by the bars API and the analysis engine so both see exactly the same data.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.marketdata import quality, registry, service
from app.marketdata.types import Timeframe, utc
from app.models import AssetClass, Bar, CorporateAction, DataFetch, Instrument


def adjustment_mode(inst: Instrument, d: registry.VenueDef | None) -> str | None:
    """How this instrument's prices can be adjusted, if at all. Dividend adjustment applies only
    to dividend-paying kinds (equities, ETFs), never to FX, futures or indices."""
    if d is None or not d.adjustable:
        return None
    if d.adjustment == "dividends" and inst.asset_class not in (AssetClass.EQUITY, AssetClass.ETF):
        return None
    return d.adjustment


def _explain(adj: quality.Adjustment, actions: list[CorporateAction]) -> list[str]:
    lo, hi = adj.prev_ts.date(), adj.ts.date()
    return [
        f"{a.kind} {a.ex_date.isoformat()}" + (f" ({a.amount:g})" if a.amount else "")
        for a in actions
        if lo < a.ex_date <= hi and a.kind != "split"  # splits are already in the prices
    ]


def _status(explained: list[str], adj: quality.Adjustment) -> str:
    """explained: matches a source record. unexplained: consecutive sessions re-based without a
    record (applied, flagged). data_gap: bars are missing in between, so the move may be
    ordinary price change on those sessions: not applied."""
    if explained:
        return "explained"
    return "data_gap" if adj.missing_sessions else "unexplained"


@dataclass
class LoadedSeries:
    instrument: Instrument
    venue: registry.VenueDef | None
    timeframe: Timeframe
    adjusted: bool
    rows: list[Bar]
    ts: list[datetime]
    factors: list[float]
    freshness: str
    bars_behind: int
    gaps: list[tuple[datetime, int]]
    gap_basis: str
    calendar_days: list[date]
    classified: list[tuple[quality.Adjustment, list[str], str]] = field(default_factory=list)
    last_fetch: DataFetch | None = None

    @property
    def applied(self) -> list[quality.Adjustment]:
        return [a for a, _, st in self.classified if st != "data_gap"]

    @property
    def notes(self) -> list[str]:
        return list(self.venue.notes) if self.venue else []

    @property
    def note(self) -> str:
        note = "Closed bars only; the still-forming candle is not stored."
        if self.adjusted and self.applied:
            note += " Prices back-adjusted for corporate actions; volume and turnover unadjusted."
        if self.freshness == "unknown":
            note += " Freshness unknown: no trading calendar for this market."
        return note

    def frame(self) -> pd.DataFrame:
        """OHLCV (adjusted when requested) indexed by UTC bar open. Missing volume stays NaN."""
        f = self.factors
        df = pd.DataFrame(
            {
                "open": [b.open * x for b, x in zip(self.rows, f, strict=True)],
                "high": [b.high * x for b, x in zip(self.rows, f, strict=True)],
                "low": [b.low * x for b, x in zip(self.rows, f, strict=True)],
                "close": [b.close * x for b, x in zip(self.rows, f, strict=True)],
                "volume": [b.volume for b in self.rows],
                "turnover": [b.turnover for b in self.rows],
            },
            index=pd.DatetimeIndex(self.ts, name="ts"),
            dtype="float64",
        )
        return df


def load_series(
    session: Session,
    inst: Instrument,
    timeframe: Timeframe,
    adjusted: bool = False,
    limit: int | None = None,
    now: datetime | None = None,
) -> LoadedSeries:
    vdef = registry.VENUES.get(inst.venue.code)
    calendar = inst.calendar or (vdef.calendar if vdef else None)
    where = (Bar.instrument_id == inst.id, Bar.timeframe == timeframe)
    stmt = select(Bar).where(*where).order_by(Bar.ts.desc())
    rows = list(session.scalars(stmt.limit(limit) if limit else stmt))
    rows.reverse()
    now = now or datetime.now(UTC)
    ts = [utc(b.ts) for b in rows]

    days = service.trading_days(session, calendar) if calendar else []
    last = ts[-1] if ts else None
    gap_basis, gaps = "none", []
    if vdef and vdef.continuous:
        status, behind = quality.freshness(last, timeframe, now)
        gaps, gap_basis = quality.find_gaps(ts, timeframe), "continuous"
    elif days and timeframe == Timeframe.D1:
        status, behind = quality.calendar_freshness(last, days, now)
        gaps, gap_basis = quality.calendar_gaps(ts, days), "calendar"
    elif days:  # intraday bars of a session market: day-level freshness, no intraday gaps
        status, behind = quality.session_intraday_freshness(last, days, now)
    else:  # no calendar for this market: do not guess
        status, behind = ("missing", 0) if last is None else ("unknown", 0)

    # Adjustments are inferred over the full stored history (events after the window count).
    adjustments: list[quality.Adjustment] = []
    actions = list(
        session.scalars(select(CorporateAction).where(CorporateAction.instrument_id == inst.id))
    )
    mode = adjustment_mode(inst, vdef) if timeframe == Timeframe.D1 else None
    if mode == "dividends":
        history = session.execute(select(Bar.ts, Bar.close).where(*where).order_by(Bar.ts)).all()
        divs = [(a.ex_date, a.amount) for a in actions if a.kind == "dividend" and a.amount]
        adjustments = quality.dividend_adjustments([(utc(t), c) for t, c in history], divs)
    elif mode == "inferred":
        history = session.execute(
            select(Bar.ts, Bar.close, Bar.official_close, Bar.ref_price)
            .where(*where)
            .order_by(Bar.ts)
        ).all()
        # The reference price is based on the previous *official* close.
        adjustments = quality.infer_adjustments(
            [(utc(t), oc if oc is not None else c, r) for t, c, oc, r in history], days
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
    return LoadedSeries(
        instrument=inst, venue=vdef, timeframe=timeframe, adjusted=adjusted, rows=rows, ts=ts,
        factors=factors, freshness=status, bars_behind=behind, gaps=gaps, gap_basis=gap_basis,
        calendar_days=days, classified=classified, last_fetch=last_fetch,
    )  # fmt: skip
