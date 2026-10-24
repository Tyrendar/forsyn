"""Market structure from price data: pivots, support/resistance, breakouts, trend, momentum.

Look-ahead rules: a pivot at bar i needs `k` later bars to be confirmed, so the last k bars
never contain pivots; a breakout at bar t compares with the range of bars strictly before t.
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig

_DEFAULT = TechnicalConfig()


def pivots(high: pd.Series, low: pd.Series, k: int = 5) -> tuple[pd.Series, pd.Series]:
    """Confirmed swing highs/lows: the extreme of a centered 2k+1 window (ties -> first)."""
    win = 2 * k + 1
    hmax = high.rolling(win, center=True, min_periods=win).max()
    lmin = low.rolling(win, center=True, min_periods=win).min()
    ph = high.where(high == hmax)
    pl = low.where(low == lmin)
    # Drop repeats of an equal extreme inside one window (keep the first occurrence).
    ph = ph.where(ph.notna() & ph.shift(1).rolling(k, min_periods=1).max().ne(ph))
    pl = pl.where(pl.notna() & pl.shift(1).rolling(k, min_periods=1).min().ne(pl))
    return ph.dropna(), pl.dropna()


@dataclass
class Level:
    price: float
    kind: str  # support | resistance
    touches: int
    first_touch: pd.Timestamp
    last_touch: pd.Timestamp
    distance_pct: float  # (level / last close - 1) * 100


def support_resistance(
    df: pd.DataFrame, atr_last: float, k: int = 5, lookback: int = 250, tol_atr: float = 0.5,
    max_levels: int = 6,
) -> list[Level]:  # fmt: skip
    """Cluster confirmed pivot prices within `tol_atr` x ATR; nearest levels first."""
    recent = df.iloc[-lookback:]
    if len(recent) < 2 * k + 1 or not np.isfinite(atr_last) or atr_last <= 0:
        return []
    ph, pl = pivots(recent["high"], recent["low"], k)
    points = sorted([(p, t) for t, p in ph.items()] + [(p, t) for t, p in pl.items()])
    clusters: list[list[tuple[float, pd.Timestamp]]] = []
    for p, t in points:
        if clusters and p - clusters[-1][0][0] <= tol_atr * atr_last:
            clusters[-1].append((p, t))
        else:
            clusters.append([(p, t)])
    last = float(df["close"].iloc[-1])
    levels = []
    for c in clusters:
        price = float(np.mean([p for p, _ in c]))
        times = [t for _, t in c]
        levels.append(
            Level(price, "resistance" if price > last else "support", len(c), min(times),
                  max(times), (price / last - 1) * 100)
        )  # fmt: skip
    levels.sort(key=lambda lv: abs(lv.distance_pct))
    return levels[:max_levels]


@dataclass
class Breakout:
    ts: pd.Timestamp
    direction: str  # up | down
    level: float  # prior n-bar high (up) or low (down)
    status: str  # confirmed | failed | pending (fewer than `confirm` bars since)
    bars_since: int


def breakouts(df: pd.DataFrame, n: int = 20, confirm: int = 3, last: int = 5) -> list[Breakout]:
    """Closes beyond the prior n-bar range. Failed: closes back inside within `confirm` bars."""
    h, lo, c = df["high"], df["low"], df["close"]
    prior_hi = h.shift(1).rolling(n, min_periods=n).max()
    prior_lo = lo.shift(1).rolling(n, min_periods=n).min()
    up = (c > prior_hi) & ~(c.shift(1) > prior_hi.shift(1))
    down = (c < prior_lo) & ~(c.shift(1) < prior_lo.shift(1))
    events = []
    pos = {t: i for i, t in enumerate(df.index)}
    for direction, mask, lvl in (("up", up, prior_hi), ("down", down, prior_lo)):
        for t in df.index[mask.fillna(False).to_numpy()]:
            i, level = pos[t], float(lvl.loc[t])
            after = c.iloc[i + 1 : i + 1 + confirm]
            back_inside = (after < level).any() if direction == "up" else (after > level).any()
            status = (
                "failed" if back_inside else ("confirmed" if len(after) == confirm else "pending")
            )
            events.append(Breakout(t, direction, level, status, len(df) - 1 - i))
    events.sort(key=lambda e: e.ts)
    return events[-last:]


@dataclass
class State:
    label: str
    strength: str | None = None
    evidence: list[str] = field(default_factory=list)


def trend_state(df: pd.DataFrame, cfg: TechnicalConfig = _DEFAULT) -> State:
    c = df["close"]
    if len(c) < cfg.trend_min_bars:
        return State("insufficient data", None,
                     [f"only {len(c)} bars; need at least {cfg.trend_min_bars}"])  # fmt: skip
    s50, s200 = ind.sma(c, 50), ind.sma(c, 200)
    a = ind.adx(df["high"], df["low"], c)
    last, m50 = float(c.iloc[-1]), float(s50.iloc[-1])
    slope = float(s50.iloc[-1] / s50.iloc[-11] - 1) * 100 if len(c) >= 61 else float("nan")
    adx_v, pdi, mdi = (float(a[k].iloc[-1]) for k in ("adx", "plus_di", "minus_di"))
    ev = [f"close {last:.6g} is {'above' if last > m50 else 'below'} SMA50 {m50:.6g}",
          f"SMA50 10-bar slope {slope:+.2f}%",
          f"ADX {adx_v:.1f}, +DI {pdi:.1f} / -DI {mdi:.1f}"]  # fmt: skip
    score = (last > m50) + (slope > 0) + (pdi > mdi) - (last < m50) - (slope < 0) - (pdi < mdi)
    if np.isfinite(s200.iloc[-1]):
        m200 = float(s200.iloc[-1])
        ev.append(f"SMA50 {m50:.6g} is {'above' if m50 > m200 else 'below'} SMA200 {m200:.6g}")
        score += 1 if m50 > m200 else -1
    else:
        ev.append("SMA200 unavailable (fewer than 200 bars)")
    strength = "weak" if adx_v < cfg.adx_weak else (
        "developing" if adx_v < cfg.adx_strong else "strong")  # fmt: skip
    if adx_v < cfg.adx_weak or abs(score) <= 1:
        label = "range / no clear trend"
    else:
        label = "uptrend" if score > 0 else "downtrend"
    return State(label, strength, ev)


def momentum_state(df: pd.DataFrame, cfg: TechnicalConfig = _DEFAULT) -> State:
    c = df["close"]
    r, m, rc = ind.rsi(c), ind.macd(c), ind.roc(c, 10)
    if not np.isfinite(r.iloc[-1]) or not np.isfinite(m["hist"].iloc[-1]):
        return State("insufficient data", None, ["need at least ~35 bars for RSI/MACD"])
    rv, hist = float(r.iloc[-1]), m["hist"]
    cross = hist.ne(0) & (np.sign(hist) != np.sign(hist.shift(1)))
    since = len(hist) - 1 - int(np.flatnonzero(cross.to_numpy())[-1]) if cross.any() else None
    ev = [f"RSI(14) {rv:.1f}",
          f"MACD histogram {float(hist.iloc[-1]):+.4g}"
          + (f" (sign changed {since} bar(s) ago)" if since is not None else ""),
          f"ROC(10) {float(rc.iloc[-1]):+.2f}%"]  # fmt: skip
    zone = (
        "overbought" if rv >= cfg.rsi_overbought else "oversold" if rv <= cfg.rsi_oversold
        else None
    )  # fmt: skip
    direction = "positive" if hist.iloc[-1] > 0 and rc.iloc[-1] > 0 else (
        "negative" if hist.iloc[-1] < 0 and rc.iloc[-1] < 0 else "mixed")  # fmt: skip
    return State(f"{direction}" + (f", {zone}" if zone else ""), None, ev)


def relative_strength(
    df: pd.DataFrame, bench: pd.DataFrame, windows: tuple[int, ...] = (20, 60, 120)
) -> dict[str, float | None]:
    """Instrument return minus benchmark return (percentage points) over common bars."""
    j = pd.concat([df["close"], bench["close"]], axis=1, join="inner", keys=["a", "b"]).dropna()
    out: dict[str, float | None] = {}
    for w in windows:
        if len(j) > w:
            ra = j["a"].iloc[-1] / j["a"].iloc[-1 - w] - 1
            rb = j["b"].iloc[-1] / j["b"].iloc[-1 - w] - 1
            out[f"{w}"] = float((ra - rb) * 100)
        else:
            out[f"{w}"] = None
    return out
