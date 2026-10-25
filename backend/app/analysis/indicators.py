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
    seeded = v[start:].copy()
    seeded[0] = v[valid[0] : start + 1].mean()
    # Same recursion, vectorized: adjust=False with ignore_na=True holds y over missing values.
    y = pd.Series(seeded).ewm(alpha=alpha, adjust=False, ignore_na=True).mean().to_numpy()
    out[start:] = y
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


# ---------- trend (TA-2) ----------


def _weighted(x: pd.Series, w: np.ndarray) -> pd.Series:
    """Weighted window average (weights oldest -> newest); NaN when any value is missing."""
    v = x.to_numpy(dtype="float64")
    out = np.full(len(v), np.nan)
    n = len(w)
    if len(v) >= n:
        out[n - 1 :] = np.lib.stride_tricks.sliding_window_view(v, n) @ (w / w.sum())
    return pd.Series(out, index=x.index)


def wma(x: pd.Series, n: int) -> pd.Series:
    """Linearly weighted moving average (weights 1..n, newest heaviest)."""
    return _weighted(x, np.arange(1, n + 1, dtype="float64"))


def hma(x: pd.Series, n: int) -> pd.Series:
    """Hull MA: WMA(2*WMA(n/2) - WMA(n), round(sqrt(n)))."""
    return wma(2 * wma(x, max(1, n // 2)) - wma(x, n), max(1, round(np.sqrt(n))))


def dema(x: pd.Series, n: int) -> pd.Series:
    e = ema(x, n)
    return 2 * e - ema(e, n)


def tema(x: pd.Series, n: int) -> pd.Series:
    e1 = ema(x, n)
    e2 = ema(e1, n)
    return 3 * e1 - 3 * e2 + ema(e2, n)


def vwma(close: pd.Series, volume: pd.Series, n: int = 20) -> pd.Series:
    """Volume-weighted MA; NaN when any volume in the window is missing or all are zero."""
    num = (close * volume).rolling(n, min_periods=n).sum()
    den = volume.rolling(n, min_periods=n).sum()
    return (num / den.where(den > 0)).where(volume.rolling(n, min_periods=n).count() == n)


def efficiency_ratio(close: pd.Series, n: int = 10) -> pd.Series:
    """Kaufman efficiency: |net change over n| / sum of |bar changes| (0 noise, 1 straight)."""
    path = close.diff().abs().rolling(n, min_periods=n).sum()
    return ((close - close.shift(n)).abs() / path.where(path > 0)).where(path.notna())


def kama(close: pd.Series, n: int = 10, fast: int = 2, slow: int = 30) -> pd.Series:
    """Kaufman adaptive MA, seeded with the close at the first bar with an efficiency ratio
    (a flat window counts as efficiency 0, i.e. the slowest smoothing)."""
    er = efficiency_ratio(close, n).fillna(0).where(close.shift(n).notna())
    sc = ((er * (2 / (fast + 1) - 2 / (slow + 1)) + 2 / (slow + 1)) ** 2).to_numpy()
    c = close.to_numpy(dtype="float64")
    out = np.full(len(c), np.nan)
    for i in range(len(c)):
        if np.isnan(sc[i]):
            continue
        prev = out[i - 1] if i else np.nan
        out[i] = c[i] if np.isnan(prev) else prev + sc[i] * (c[i] - prev)
    return pd.Series(out, index=close.index)


def alma(x: pd.Series, n: int = 9, offset: float = 0.85, sigma: float = 6.0) -> pd.Series:
    """Arnaud Legoux MA: Gaussian weights centred at offset*(n-1), width n/sigma."""
    i = np.arange(n, dtype="float64")
    return _weighted(x, np.exp(-((i - offset * (n - 1)) ** 2) / (2 * (n / sigma) ** 2)))


def slope_pct(x: pd.Series, k: int = 10) -> pd.Series:
    """Percent change of a series over k bars (e.g. a moving-average slope)."""
    return 100 * (x / x.shift(k) - 1)


def _bars_since_extreme(x: pd.Series, n: int, fn) -> pd.Series:
    # Window of n+1 bars; reversed so ties resolve to the most recent bar.
    return x.rolling(n + 1, min_periods=n + 1).apply(lambda a: float(fn(a[::-1])), raw=True)


def aroon(high: pd.Series, low: pd.Series, n: int = 25) -> pd.DataFrame:
    """Aroon over n+1 bars: 100*(n - bars since the extreme)/n; ties use the most recent bar."""
    up = 100 * (n - _bars_since_extreme(high, n, np.argmax)) / n
    down = 100 * (n - _bars_since_extreme(low, n, np.argmin)) / n
    return pd.DataFrame({"up": up, "down": down, "osc": up - down})


def supertrend(
    high: pd.Series, low: pd.Series, close: pd.Series, n: int = 10, mult: float = 3.0
) -> pd.DataFrame:
    """Supertrend on Wilder ATR(n): final bands ratchet only in the trend's favour; the line is
    the lower band in an uptrend (direction +1) and the upper band in a downtrend (-1)."""
    a = atr(high, low, close, n).to_numpy()
    mid = ((high + low) / 2).to_numpy()
    c = close.to_numpy(dtype="float64")
    m = len(c)
    up, dn, line, d = (np.full(m, np.nan) for _ in range(4))
    for i in range(m):
        if np.isnan(a[i]):
            continue
        bu, bd = mid[i] + mult * a[i], mid[i] - mult * a[i]
        if i == 0 or np.isnan(up[i - 1]):
            up[i], dn[i], d[i] = bu, bd, 1.0 if c[i] >= mid[i] else -1.0
        else:
            up[i] = bu if bu < up[i - 1] or c[i - 1] > up[i - 1] else up[i - 1]
            dn[i] = bd if bd > dn[i - 1] or c[i - 1] < dn[i - 1] else dn[i - 1]
            if d[i - 1] < 0:
                d[i] = 1.0 if c[i] > up[i - 1] else -1.0
            else:
                d[i] = -1.0 if c[i] < dn[i - 1] else 1.0
        line[i] = dn[i] if d[i] > 0 else up[i]
    return pd.DataFrame({"line": line, "direction": d, "upper": up, "lower": dn}, index=close.index)


def psar(high: pd.Series, low: pd.Series, step: float = 0.02, max_step: float = 0.2) -> pd.Series:
    """Wilder's Parabolic SAR, starting long at bar 0 (NaN there). The SAR never moves inside
    the prior two bars' range; on a reversal it resets to the extreme point."""
    h, lo = high.to_numpy(dtype="float64"), low.to_numpy(dtype="float64")
    out = np.full(len(h), np.nan)
    if len(h) < 2:
        return pd.Series(out, index=high.index)
    long, af, ep, sar = True, step, h[0], lo[0]
    for i in range(1, len(h)):
        sar = sar + af * (ep - sar)
        j = max(i - 2, 0)
        if long:
            sar = min(sar, lo[i - 1], lo[j])
            if lo[i] < sar:
                long, sar, ep, af = False, ep, lo[i], step
            elif h[i] > ep:
                ep, af = h[i], min(af + step, max_step)
        else:
            sar = max(sar, h[i - 1], h[j])
            if h[i] > sar:
                long, sar, ep, af = True, ep, h[i], step
            elif lo[i] < ep:
                ep, af = lo[i], min(af + step, max_step)
        out[i] = sar
    return pd.Series(out, index=high.index)


def _mid_range(high: pd.Series, low: pd.Series, n: int) -> pd.Series:
    return (high.rolling(n, min_periods=n).max() + low.rolling(n, min_periods=n).min()) / 2


def ichimoku(
    high: pd.Series, low: pd.Series, conv: int = 9, base: int = 26, span: int = 52
) -> pd.DataFrame:
    """Tenkan/Kijun and the cloud that applies TO each bar: spans computed `base` bars earlier
    (no future data). The lagging span is omitted: plotted back, it uses future closes."""
    tenkan, kijun = _mid_range(high, low, conv), _mid_range(high, low, base)
    return pd.DataFrame(
        {
            "tenkan": tenkan,
            "kijun": kijun,
            "span_a": ((tenkan + kijun) / 2).shift(base),
            "span_b": _mid_range(high, low, span).shift(base),
        }
    )


def donchian(high: pd.Series, low: pd.Series, n: int = 20) -> pd.DataFrame:
    """Highest high / lowest low of the last n bars including the current one."""
    upper, lower = high.rolling(n, min_periods=n).max(), low.rolling(n, min_periods=n).min()
    mid = (upper + lower) / 2
    return pd.DataFrame(
        {"upper": upper, "lower": lower, "mid": mid, "width": (upper - lower) / mid}
    )


def linreg(x: pd.Series, n: int = 50, k: float = 2.0) -> pd.DataFrame:
    """Rolling least-squares line over the last n bars: slope per bar (and in % of the fitted
    end value), fitted end value, R^2 and a +-k residual-sd channel."""
    v = x.to_numpy(dtype="float64")
    out = {key: np.full(len(v), np.nan) for key in ("slope", "value", "r2", "sd")}
    if len(v) >= n:
        win = np.lib.stride_tricks.sliding_window_view(v, n)
        tc = np.arange(n, dtype="float64") - (n - 1) / 2
        yc = win - win.mean(axis=1, keepdims=True)
        slope = (yc @ tc) / (tc @ tc)
        resid = yc - slope[:, None] * tc
        ss_res, ss_tot = (resid**2).sum(axis=1), (yc**2).sum(axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            r2 = np.where(ss_tot > 0, 1 - ss_res / ss_tot, np.nan)
        fitted = {"slope": slope, "value": win.mean(axis=1) + slope * tc[-1], "r2": r2,
                  "sd": np.sqrt(ss_res / max(n - 2, 1))}  # fmt: skip
        for key, arr in fitted.items():
            out[key][n - 1 :] = arr
    df = pd.DataFrame(out, index=x.index)
    df["slope_pct"] = 100 * df["slope"] / df["value"]
    df["upper"], df["lower"] = df["value"] + k * df["sd"], df["value"] - k * df["sd"]
    return df


# ---------- momentum (TA-2) ----------


def stochastic(
    high: pd.Series, low: pd.Series, close: pd.Series, k: int = 14, d: int = 3, smooth: int = 1
) -> pd.DataFrame:
    """%K = 100*(close - lowest low)/(highest high - lowest low) over k bars (smoothed over
    `smooth` bars), %D = SMA(%K, d). Undefined (NaN) when the range is zero."""
    hh, ll = high.rolling(k, min_periods=k).max(), low.rolling(k, min_periods=k).min()
    raw = 100 * (close - ll) / (hh - ll).where(hh > ll)
    pk = sma(raw, smooth) if smooth > 1 else raw
    return pd.DataFrame({"k": pk, "d": sma(pk, d)})


def stoch_rsi(close: pd.Series, n: int = 14, k: int = 3, d: int = 3) -> pd.DataFrame:
    """Stochastic of RSI(n) over n bars, 0-100; %K = SMA(raw, k), %D = SMA(%K, d)."""
    r = rsi(close, n)
    lo, hi = r.rolling(n, min_periods=n).min(), r.rolling(n, min_periods=n).max()
    raw = 100 * (r - lo) / (hi - lo).where(hi > lo)
    kk = sma(raw, k)
    return pd.DataFrame({"raw": raw, "k": kk, "d": sma(kk, d)})


def cci(
    high: pd.Series, low: pd.Series, close: pd.Series, n: int = 20, c: float = 0.015
) -> pd.Series:
    """Lambert's CCI: (typical price - SMA)/(c * mean absolute deviation)."""
    tp = (high + low + close) / 3
    v = tp.to_numpy(dtype="float64")
    mad = pd.Series(np.nan, index=tp.index)
    if len(v) >= n:
        win = np.lib.stride_tricks.sliding_window_view(v, n)
        mad.iloc[n - 1 :] = np.abs(win - win.mean(axis=1, keepdims=True)).mean(axis=1)
    return (tp - sma(tp, n)) / (c * mad.where(mad > 0))


def williams_r(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    hh, ll = high.rolling(n, min_periods=n).max(), low.rolling(n, min_periods=n).min()
    return -100 * (hh - close) / (hh - ll).where(hh > ll)


def ultimate(
    high: pd.Series, low: pd.Series, close: pd.Series, short: int = 7, mid: int = 14,
    long: int = 28,
) -> pd.Series:  # fmt: skip
    """Williams' ultimate oscillator: weighted 4:2:1 buying pressure / true range averages."""
    pc = close.shift(1)
    lo = pd.concat([low, pc], axis=1).min(axis=1)
    hi = pd.concat([high, pc], axis=1).max(axis=1)
    bp, tr = (close - lo).where(pc.notna()), (hi - lo).where(pc.notna())

    def avg(n: int) -> pd.Series:
        return bp.rolling(n, min_periods=n).sum() / tr.rolling(n, min_periods=n).sum()

    return 100 * (4 * avg(short) + 2 * avg(mid) + avg(long)) / 7


def tsi(close: pd.Series, long: int = 25, short: int = 13) -> pd.Series:
    """True strength index: double-smoothed momentum over double-smoothed |momentum|."""
    d = close.diff()
    num, den = ema(ema(d, long), short), ema(ema(d.abs(), long), short)
    return 100 * num / den.where(den > 0)


def trix(close: pd.Series, n: int = 15) -> pd.Series:
    """Percent rate of change of a triple EMA."""
    e = ema(ema(ema(close, n), n), n)
    return 100 * (e / e.shift(1) - 1)


def dpo(close: pd.Series, n: int = 20) -> pd.Series:
    """Detrended price oscillator without look-ahead: close n/2+1 bars ago minus SMA(n) now."""
    return close.shift(n // 2 + 1) - sma(close, n)


def fisher(high: pd.Series, low: pd.Series, n: int = 9) -> pd.DataFrame:
    """Ehlers' Fisher transform of the median price's position in its n-bar range."""
    med_s = (high + low) / 2
    med = med_s.to_numpy(dtype="float64")
    hh = med_s.rolling(n, min_periods=n).max().to_numpy()
    ll = med_s.rolling(n, min_periods=n).min().to_numpy()
    f = np.full(len(med), np.nan)
    pv = pf = 0.0
    for i in range(len(med)):
        if np.isnan(hh[i]):
            continue
        rng = hh[i] - ll[i]
        x = 0.67 * pv + (0.66 * ((med[i] - ll[i]) / rng - 0.5) if rng > 0 else 0.0)
        x = min(max(x, -0.999), 0.999)
        pf = 0.5 * np.log((1 + x) / (1 - x)) + 0.5 * pf
        pv, f[i] = x, pf
    out = pd.DataFrame({"fisher": f}, index=high.index)
    out["signal"] = out["fisher"].shift(1)
    return out


def _sym4(s: pd.Series) -> pd.Series:
    return (s + 2 * s.shift(1) + 2 * s.shift(2) + s.shift(3)) / 6


def rvi(
    open_: pd.Series, high: pd.Series, low: pd.Series, close: pd.Series, n: int = 10
) -> pd.DataFrame:
    """Relative vigor index: SMA of 1-2-2-1 weighted (close - open) over SMA of weighted
    (high - low); signal = 1-2-2-1 weighted RVI."""
    num, den = sma(_sym4(close - open_), n), sma(_sym4(high - low), n)
    r = num / den.where(den > 0)
    return pd.DataFrame({"rvi": r, "signal": _sym4(r)})


def awesome(high: pd.Series, low: pd.Series, fast: int = 5, slow: int = 34) -> pd.Series:
    med = (high + low) / 2
    return sma(med, fast) - sma(med, slow)


def ppo(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    slow_e = ema(close, slow)
    line = 100 * (ema(close, fast) - slow_e) / slow_e
    sig = ema(line, signal)
    return pd.DataFrame({"ppo": line, "signal": sig, "hist": line - sig})


# ---------- volatility (TA-2): per-bar values; annualize with sqrt(periods per year) ----------


def parkinson(high: pd.Series, low: pd.Series, n: int = 20) -> pd.Series:
    hl = np.log(high / low)
    return np.sqrt((hl**2).rolling(n, min_periods=n).mean() / (4 * np.log(2)))


def garman_klass(open_, high, low, close, n: int = 20) -> pd.Series:
    v = 0.5 * np.log(high / low) ** 2 - (2 * np.log(2) - 1) * np.log(close / open_) ** 2
    return np.sqrt(v.rolling(n, min_periods=n).mean().clip(lower=0))


def _rs_terms(open_, high, low, close) -> pd.Series:
    hc, ho = np.log(high / close), np.log(high / open_)
    lc, lo = np.log(low / close), np.log(low / open_)
    return hc * ho + lc * lo


def rogers_satchell(open_, high, low, close, n: int = 20) -> pd.Series:
    rs = _rs_terms(open_, high, low, close)
    return np.sqrt(rs.rolling(n, min_periods=n).mean().clip(lower=0))


def yang_zhang(open_, high, low, close, n: int = 20) -> pd.Series:
    """Yang-Zhang (2000): overnight variance + k * open-to-close variance + (1-k) * RS mean."""
    on = np.log(open_ / close.shift(1))
    oc = np.log(close / open_)
    rs = _rs_terms(open_, high, low, close).rolling(n, min_periods=n).mean()
    k = 0.34 / (1.34 + (n + 1) / (n - 1))
    var_on = on.rolling(n, min_periods=n).var(ddof=1)
    var_oc = oc.rolling(n, min_periods=n).var(ddof=1)
    return np.sqrt((var_on + k * var_oc + (1 - k) * rs).clip(lower=0))


def keltner(
    high: pd.Series, low: pd.Series, close: pd.Series, n: int = 20, mult: float = 2.0,
    atr_n: int = 10,
) -> pd.DataFrame:  # fmt: skip
    """EMA(n) of close +- mult * Wilder ATR(atr_n)."""
    mid = ema(close, n)
    a = atr(high, low, close, atr_n)
    return pd.DataFrame({"mid": mid, "upper": mid + mult * a, "lower": mid - mult * a})


def percentile_rank(x: pd.Series, n: int = 250) -> pd.Series:
    """Share (0-100) of the previous n values at or below the current one (trailing only)."""
    v = x.to_numpy(dtype="float64")
    out = np.full(len(v), np.nan)
    if len(v) > n:
        win = np.lib.stride_tricks.sliding_window_view(v[:-1], n)  # win[j] = v[j : j + n]
        cur = v[n:]
        ok = ~np.isnan(cur) & ~np.isnan(win).any(axis=1)
        out[n:] = np.where(ok, 100 * (win <= cur[:, None]).mean(axis=1), np.nan)
    return pd.Series(out, index=x.index)


def downside_vol(close: pd.Series, n: int = 20) -> pd.Series:
    """Semi-deviation of log returns below zero (root mean square of negative returns)."""
    r = np.log(close / close.shift(1))
    return np.sqrt((r.clip(upper=0) ** 2).rolling(n, min_periods=n).mean())


def gap_vol(open_: pd.Series, close: pd.Series, n: int = 20) -> pd.Series:
    """Standard deviation of opening gaps, log(open / previous close)."""
    return np.log(open_ / close.shift(1)).rolling(n, min_periods=n).std(ddof=1)


def jumps(close: pd.Series, n: int = 50, k: float = 4.0) -> pd.Series:
    """True where |log return| exceeds k * a jump-robust per-bar sigma from the previous n bars
    (bipower variation, Barndorff-Nielsen & Shephard). A heuristic flag, not a formal test."""
    r = np.log(close / close.shift(1)).abs()
    bv = (np.pi / 2) * (r * r.shift(1)).shift(1).rolling(n, min_periods=n).mean()
    return (r > k * np.sqrt(bv)) & (bv > 0)


def autocorr(x: pd.Series, n: int = 100, lag: int = 1) -> pd.Series:
    """Rolling lag-`lag` autocorrelation over the last n values."""
    return x.rolling(n, min_periods=n).corr(x.shift(lag))


# ---------- volume flow (TA-3); volume is never treated as 0 when missing ----------


def _cumulative(x: pd.Series, volume: pd.Series) -> pd.Series:
    """Cumulative sum that becomes NaN from the first missing volume onward."""
    out = x.fillna(0).cumsum()
    if volume.isna().any():
        out.iloc[int(volume.isna().to_numpy().argmax()) :] = np.nan
    return out


def clv(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """Close location value in [-1, 1]; 0 for a bar without range."""
    rng = high - low
    return (((close - low) - (high - close)) / rng.where(rng > 0)).fillna(0.0)


def ad_line(high, low, close, volume) -> pd.Series:
    """Accumulation/distribution line: cumulative CLV x volume."""
    return _cumulative(clv(high, low, close) * volume, volume)


def cmf(high, low, close, volume, n: int = 20) -> pd.Series:
    """Chaikin money flow: sum(CLV x volume) / sum(volume) over n bars."""
    mfv = (clv(high, low, close) * volume).rolling(n, min_periods=n).sum()
    v = volume.rolling(n, min_periods=n).sum()
    return mfv / v.where(v > 0)


def chaikin_osc(high, low, close, volume, fast: int = 3, slow: int = 10) -> pd.Series:
    a = ad_line(high, low, close, volume)
    return ema(a, fast) - ema(a, slow)


def mfi(high, low, close, volume, n: int = 14) -> pd.Series:
    """Money flow index: RSI-like ratio of positive to negative raw money flow (typical price x
    volume, signed by the typical-price change; unchanged bars count as neither)."""
    tp = (high + low + close) / 3
    raw = tp * volume
    d = tp.diff()
    pos = raw.where(d > 0, 0.0).where(volume.notna()).rolling(n, min_periods=n).sum()
    neg = raw.where(d < 0, 0.0).where(volume.notna()).rolling(n, min_periods=n).sum()
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100 - 100 / (1 + pos / neg)
    out = out.where(neg != 0, 100.0).where(~((pos == 0) & (neg == 0)), 50.0)
    return out.where(pos.notna() & neg.notna())


def force_index(close: pd.Series, volume: pd.Series, n: int = 13) -> pd.Series:
    return ema(close.diff() * volume, n)


def ease_of_movement(high, low, volume, n: int = 14, scale: float = 1e8) -> pd.Series:
    """Arms' ease of movement, SMA(n) of midpoint move x range / volume (x scale)."""
    mid_move = (high.diff() + low.diff()) / 2
    emv = mid_move * (high - low) / volume.where(volume > 0) * scale
    return sma(emv, n)


def vpt(close: pd.Series, volume: pd.Series) -> pd.Series:
    """Volume price trend: cumulative volume x percent change."""
    return _cumulative(close.pct_change() * volume, volume)


def volume_index(close: pd.Series, volume: pd.Series, negative: bool) -> pd.Series:
    """NVI (negative=True) / PVI: start at 1000, move with price only on bars where volume fell
    (NVI) or rose (PVI) versus the previous bar."""
    pc = close.pct_change().to_numpy()
    v = volume.to_numpy(dtype="float64")
    out = np.full(len(v), np.nan)
    if len(v) == 0 or np.isnan(v[0]):
        return pd.Series(out, index=close.index)
    moved = (v[1:] < v[:-1]) if negative else (v[1:] > v[:-1])
    out[0] = 1000.0
    out[1:] = 1000.0 * np.cumprod(np.where(moved, 1 + pc[1:], 1.0))
    gone = np.flatnonzero(np.isnan(v))
    if len(gone):
        out[gone[0] :] = np.nan  # unknown from the first missing volume on
    return pd.Series(out, index=close.index)


def volume_osc(volume: pd.Series, fast: int = 5, slow: int = 10) -> pd.Series:
    """Percent difference between fast and slow EMAs of volume."""
    s = ema(volume, slow)
    return 100 * (ema(volume, fast) - s) / s.where(s > 0)


def up_volume_share(close: pd.Series, volume: pd.Series, n: int = 20) -> pd.Series:
    """Share of volume on up-close bars among up- and down-close bars over n bars (0.5 = even);
    a price-volume confirmation measure."""
    d = close.diff()
    up = volume.where(d > 0, 0.0).where(volume.notna()).rolling(n, min_periods=n).sum()
    dn = volume.where(d < 0, 0.0).where(volume.notna()).rolling(n, min_periods=n).sum()
    tot = up + dn
    return up / tot.where(tot > 0)
