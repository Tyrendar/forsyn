"""Deterministic data-quality checks. Problems are reported, never repaired by invention."""

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from app.marketdata.types import RawBar, Timeframe

Freshness = Literal["fresh", "stale", "missing"]


@dataclass
class BarCheck:
    valid: list[RawBar] = field(default_factory=list)
    incomplete: int = 0  # still-forming candles, dropped
    invalid: list[str] = field(default_factory=list)  # reasons, one per rejected bar
    duplicates: int = 0


def is_closed(ts: datetime, tf: Timeframe, now: datetime) -> bool:
    return ts + timedelta(seconds=tf.seconds) <= now


def invalid_reason(b: RawBar, tf: Timeframe) -> str | None:
    prices = (b.open, b.high, b.low, b.close)
    if any(not math.isfinite(p) or p <= 0 for p in prices):
        return "non-positive or non-finite price"
    if b.high < max(b.open, b.close, b.low) or b.low > min(b.open, b.close):
        return "high/low inconsistent with open/close"
    if b.volume is not None and (not math.isfinite(b.volume) or b.volume < 0):
        return "negative or non-finite volume"
    if int(b.ts.timestamp()) % tf.seconds:
        return "timestamp not aligned to timeframe"
    return None


def check_bars(bars: list[RawBar], tf: Timeframe, now: datetime) -> BarCheck:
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
        elif reason := invalid_reason(b, tf):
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
