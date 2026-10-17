"""Deterministic data-quality checks. Problems are reported, never repaired by invention."""

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from app.marketdata.types import RawBar, Timeframe

Freshness = Literal["fresh", "stale", "missing", "unknown"]


@dataclass
class BarCheck:
    valid: list[RawBar] = field(default_factory=list)
    incomplete: int = 0  # still-forming candles, dropped
    invalid: list[str] = field(default_factory=list)  # reasons, one per rejected bar
    duplicates: int = 0
    no_trade: int = 0  # sessions without trades (suspensions); not stored as bars


def is_closed(ts: datetime, tf: Timeframe, now: datetime) -> bool:
    return ts + timedelta(seconds=tf.seconds) <= now


def invalid_reason(b: RawBar, tf: Timeframe, aligned: bool = True) -> str | None:
    prices = (b.open, b.high, b.low, b.close)
    if any(not math.isfinite(p) or p <= 0 for p in prices):
        return "non-positive or non-finite price"
    if b.high < max(b.open, b.close, b.low) or b.low > min(b.open, b.close):
        return "high/low inconsistent with open/close"
    if b.volume is not None and (not math.isfinite(b.volume) or b.volume < 0):
        return "negative or non-finite volume"
    # Session markets: intraday bars follow the session grid (e.g. :30), but daily bars are
    # always keyed by trading date at 00:00 UTC.
    step = tf.seconds if aligned or tf == Timeframe.D1 else 60
    if int(b.ts.timestamp()) % step:
        return "timestamp not aligned to timeframe"
    return None


def check_bars(bars: list[RawBar], tf: Timeframe, now: datetime, aligned: bool = True) -> BarCheck:
    """Split a provider batch into storable closed bars and reported problems."""
    out = BarCheck()
    seen: set[datetime] = set()
    for b in sorted(bars, key=lambda x: x.ts):
        if b.ts in seen:
            out.duplicates += 1
            continue
        seen.add(b.ts)
        if not is_closed(b.ts, tf, now):
            out.incomplete += 1
        elif b.trades == 0:
            # The source carries prices over on days without trades; storing them as a bar
            # would invent an observation.
            out.no_trade += 1
        elif reason := invalid_reason(b, tf, aligned):
            out.invalid.append(f"{b.ts.isoformat()}: {reason}")
        else:
            out.valid.append(b)
    return out


def find_gaps(ts: list[datetime], tf: Timeframe) -> list[tuple[datetime, int]]:
    """Gaps in a sorted series of a continuously trading (24/7) market.

    Returns (timestamp after which bars are missing, number of missing bars).
    Session-based markets need a trading calendar instead (added with their adapters).
    """
    step = timedelta(seconds=tf.seconds)
    return [(a, int((b - a) / step) - 1) for a, b in zip(ts, ts[1:], strict=False) if b - a > step]


def last_closed_open(tf: Timeframe, now: datetime) -> datetime:
    """Open time of the most recent bar that has fully closed at `now` (24/7 markets)."""
    epoch = int(now.timestamp())
    current_open = epoch - epoch % tf.seconds
    return datetime.fromtimestamp(current_open - tf.seconds, now.tzinfo)


def freshness(last_ts: datetime | None, tf: Timeframe, now: datetime) -> tuple[Freshness, int]:
    """('fresh'|'stale'|'missing', bars behind the latest closed bar)."""
    if last_ts is None:
        return "missing", 0
    behind = max(0, int((last_closed_open(tf, now) - last_ts).total_seconds()) // tf.seconds)
    return ("fresh" if behind == 0 else "stale"), behind


# ---------- session markets (trading calendar) ----------


def day_ts(d: date) -> datetime:
    """Daily bars of session markets are keyed by local trading date at 00:00 UTC."""
    return datetime.combine(d, time(), UTC)


def calendar_freshness(
    last_ts: datetime | None, days: list[date], now: datetime
) -> tuple[Freshness, int]:
    """Like `freshness`, but counts only real trading days (sorted `days`) as expected bars."""
    if last_ts is None:
        return "missing", 0
    closed = [d for d in days if is_closed(day_ts(d), Timeframe.D1, now)]
    behind = len(closed) - bisect_right(closed, last_ts.date())
    return ("fresh" if behind == 0 else "stale"), behind


def calendar_gaps(ts: list[datetime], days: list[date]) -> list[tuple[datetime, int]]:
    """Trading days with no bar between the first and last bar (suspensions or no trades),
    as (timestamp after which days are missing, number of missing trading days)."""
    if len(ts) < 2 or not days:
        return []
    have = {t.date() for t in ts}
    lo, hi = bisect_left(days, ts[0].date()), bisect_right(days, ts[-1].date())
    gaps: list[tuple[datetime, int]] = []
    prev, missing = ts[0], 0
    for d in days[lo:hi]:
        if d in have:
            if missing:
                gaps.append((prev, missing))
                missing = 0
            prev = day_ts(d)
        else:
            missing += 1
    return gaps


# ---------- corporate-action adjustment ----------


@dataclass(frozen=True)
class Adjustment:
    prev_ts: datetime  # last session on the old basis
    ts: datetime  # first session priced on the new basis; earlier bars get `factor`
    factor: float  # reference price / previous close (< 1 for dividends, capital increases)
    prev_close: float
    ref_price: float
    missing_sessions: int = 0  # market trading days between the two bars without a bar


def infer_adjustments(
    bars: list[tuple[datetime, float, float | None]],
    days: list[date] | None = None,
    rel_tol: float = 0.0005,
    abs_tol: float = 1.0,
) -> list[Adjustment]:
    """Adjustments from (ts, close, ref_price) rows sorted by ts.

    The exchange's reference price for a session equals the previous close unless a corporate
    action re-based it; the ratio is the adjustment factor (TSETMC methodology). With a
    calendar, each event records how many trading days between the two bars have no bar:
    the official close may have moved on those days, so such events need corroboration.
    """
    out = []
    for (prev_ts, prev_close, _), (ts, _, ref) in zip(bars, bars[1:], strict=False):
        if ref is None or prev_close <= 0 or ref <= 0:
            continue
        if abs(ref - prev_close) > max(abs_tol, rel_tol * prev_close):
            missing = 0
            if days:
                missing = bisect_left(days, ts.date()) - bisect_right(days, prev_ts.date())
            out.append(Adjustment(prev_ts, ts, ref / prev_close, prev_close, ref, missing))
    return out


def cumulative_factors(ts: list[datetime], adjustments: list[Adjustment]) -> list[float]:
    """Multiplier per bar: product of factors of all adjustments after that bar."""
    events = sorted(adjustments, key=lambda a: a.ts)
    out, f, j = [1.0] * len(ts), 1.0, len(events) - 1
    for i in range(len(ts) - 1, -1, -1):
        while j >= 0 and events[j].ts > ts[i]:
            f *= events[j].factor
            j -= 1
        out[i] = f
    return out


def session_intraday_freshness(
    last_ts: datetime | None, days: list[date], now: datetime
) -> tuple[Freshness, int]:
    """Day-level freshness for intraday bars of session markets: fresh when the last bar falls
    on or after the latest trading day before today (UTC)."""
    if last_ts is None:
        return "missing", 0
    past = [d for d in days if d < now.date()]
    behind = len(past) - bisect_right(past, last_ts.date())
    return ("fresh" if behind == 0 else "stale"), behind


def dividend_adjustments(
    bars: list[tuple[datetime, float]], dividends: list[tuple[date, float]]
) -> list[Adjustment]:
    """Back-adjustment for cash dividends (CRSP/Yahoo method): at the ex-date, earlier prices
    are multiplied by 1 - dividend / previous close. `bars` are (ts, close) sorted by ts."""
    out = []
    ts = [t for t, _ in bars]
    for ex, amount in sorted(dividends):
        i = bisect_left(ts, day_ts(ex))  # first bar on/after the ex-date
        if i == 0 or i == len(ts) or amount <= 0:
            continue
        prev_ts, prev_close = bars[i - 1]
        if prev_close <= amount:
            continue  # implausible: the factor would be <= 0
        f = 1 - amount / prev_close
        out.append(Adjustment(prev_ts, ts[i], f, prev_close, prev_close - amount))
    return out
