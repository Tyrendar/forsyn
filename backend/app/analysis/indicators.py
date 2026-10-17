"""Deterministic technical indicators (pure functions on pandas Series).

Conventions (stated, because libraries differ):
- EMA: alpha = 2/(n+1), seeded with the SMA of the first n values (TA-Lib/StockCharts style).
- Wilder smoothing (RSI, ATR, ADX): alpha = 1/n, seeded with the SMA of the first n values.
- Bollinger: population standard deviation (ddof=0), as defined by Bollinger.
- Values are NaN until enough history exists; nothing is extrapolated or back-filled.
- Indicators run over the sequence of stored bars; calendar gaps are not interpolated.
"""

import numpy as np
import pandas as pd


def _seeded_recursive(x: pd.Series, n: int, alpha: float) -> pd.Series:
    """y[t] = y[t-1] + alpha * (x[t] - y[t-1]), seeded with mean(x[first n valid values])."""
    v = x.to_numpy(dtype="float64")
    out = np.full(len(v), np.nan)
    valid = np.flatnonzero(~np.isnan(v))
    if len(valid) < n:
        return pd.Series(out, index=x.index)
    start = valid[n - 1]
    if np.isnan(v[valid[0] : start + 1]).any():  # require n consecutive values for the seed
        return pd.Series(out, index=x.index)
    y = v[valid[0] : start + 1].mean()
    out[start] = y
    for i in range(start + 1, len(v)):
        if not np.isnan(v[i]):
            y += alpha * (v[i] - y)
        out[i] = y
    return pd.Series(out, index=x.index)


def sma(x: pd.Series, n: int) -> pd.Series:
    return x.rolling(n, min_periods=n).mean()


def ema(x: pd.Series, n: int) -> pd.Series:
    return _seeded_recursive(x, n, 2.0 / (n + 1))


def wilder(x: pd.Series, n: int) -> pd.Series:
    return _seeded_recursive(x, n, 1.0 / n)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    gain = wilder(d.clip(lower=0), n)
    loss = wilder((-d).clip(lower=0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = 100 - 100 / (1 + gain / loss)
    r = r.where(loss != 0, 100.0)  # only gains: 100
    return r.where(~((gain == 0) & (loss == 0)), 50.0).where(gain.notna())  # flat: 50


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    tr.iloc[0] = high.iloc[0] - low.iloc[0] if len(tr) else np.nan
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    # The first TR has no previous close; Wilder starts from the second bar.
    return wilder(true_range(high, low, close).iloc[1:], n).reindex(close.index)


def adx(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.DataFrame:
    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = true_range(high, low, close)
    # Wilder's smoothed sums are proportional to RMAs; ratios are identical, so use RMAs.
    s_tr = wilder(tr.iloc[1:], n)
    s_p, s_m = wilder(plus_dm.iloc[1:], n), wilder(minus_dm.iloc[1:], n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi, mdi = 100 * s_p / s_tr, 100 * s_m / s_tr
        dx = 100 * (pdi - mdi).abs() / (pdi + mdi)
    dx = dx.where((pdi + mdi) != 0, 0.0).where(pdi.notna())
    out = pd.DataFrame({"adx": wilder(dx, n), "plus_di": pdi, "minus_di": mdi})
    return out.reindex(close.index)


def roc(close: pd.Series, n: int = 10) -> pd.Series:
    return 100 * (close / close.shift(n) - 1)


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    width = upper - lower
    with np.errstate(divide="ignore", invalid="ignore"):
        pct_b = (close - lower) / width
    return pd.DataFrame(
        {"mid": mid, "upper": upper, "lower": lower, "pct_b": pct_b.where(width != 0),
         "bandwidth": width / mid}
    )  # fmt: skip


def realized_vol(close: pd.Series, n: int = 20, periods_per_year: float | None = None) -> pd.Series:
    """Rolling std of log returns (ddof=1); annualized when periods_per_year is given."""
    r = np.log(close / close.shift(1))
    vol = r.rolling(n, min_periods=n).std(ddof=1)
    return vol * np.sqrt(periods_per_year) if periods_per_year else vol


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """On-balance volume; NaN from the first missing volume onward (never treats NaN as 0)."""
    direction = np.sign(close.diff()).fillna(0)
    out = (direction * volume).cumsum()
    first_missing = volume.isna().to_numpy().argmax() if volume.isna().any() else None
    if first_missing is not None:
        out.iloc[first_missing:] = np.nan
    return out


def relative_volume(volume: pd.Series, n: int = 20) -> pd.Series:
    """Volume / average of the previous n bars (excludes the current bar)."""
    return volume / volume.shift(1).rolling(n, min_periods=n).mean()
