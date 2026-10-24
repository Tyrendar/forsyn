"""Weekly and monthly bars built from stored daily bars, without look-ahead.

- Input must be daily bars keyed by trading date at 00:00 UTC (the storage convention), so
  intraday sessions are never mixed into a period.
- Only COMPLETED periods are emitted: a period counts as complete once its last calendar day
  has closed (the daily-bar rule `is_closed`), so the still-forming week or month never appears.
- Weeks follow the market's week (`MarketRules.week_anchor`): Mon-Sun by default, Sat-Fri for
  Tehran markets.
- Volume and turnover are sums only when every daily value is known (NaN otherwise); missing
  trading days are not filled, and `bars` records how many daily bars each period contains.
"""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

PERIODS = {"1w": None, "1mo": "M"}  # "1w" uses the market's weekly anchor


def _strict_sum(g, col: str) -> pd.Series:
    """Sum per period, NaN unless every daily value in the period is known."""
    return g[col].sum(min_count=1).where(g[col].count() == g[col].size())


def resample(df: pd.DataFrame, period: str, now: datetime, week_anchor: str = "W-SUN"):
    """OHLCV per completed period, indexed by the period's first calendar day (00:00 UTC)."""
    if period not in PERIODS:
        raise ValueError(f"unsupported period {period!r}; use one of {sorted(PERIODS)}")
    if len(df) and not (df.index == df.index.normalize()).all():
        raise ValueError("resample() needs daily bars keyed at 00:00 UTC")
    cols = ["open", "high", "low", "close", "volume", "turnover", "bars", "first_ts", "last_ts"]
    if df.empty:
        return pd.DataFrame(columns=cols, index=pd.DatetimeIndex([], tz="UTC", name="ts"))
    freq = PERIODS[period] or week_anchor
    per = df.index.tz_convert(None).to_period(freq)
    g = df.assign(_ts=df.index).groupby(per)
    out = pd.DataFrame(
        {
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "volume": _strict_sum(g, "volume"),
            "turnover": _strict_sum(g, "turnover") if "turnover" in df else np.nan,
            "bars": g["close"].size(),
            "first_ts": g["_ts"].first(),
            "last_ts": g["_ts"].last(),
        }
    )
    end = out.index.end_time.normalize() + timedelta(days=1)  # close of the last calendar day
    complete = end.tz_localize("UTC") <= pd.Timestamp(now)
    out = out[np.asarray(complete)]
    out.index = pd.DatetimeIndex(out.index.start_time.tz_localize("UTC"), name="ts")
    return out[cols]
