"""Signal families for setups: one boolean event series per family and direction.

Every series is computed from bars up to each bar's CLOSE (rolling windows end at the bar, prior
ranges are shifted by one bar), so an event at bar t is something a trader could have seen at
t's close. Parameters come from TechnicalConfig and were fixed before any evaluation; they are
never fitted to the data being evaluated.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.regime import trend_labels

# family -> (rule in words, indicator families it is built from). The second element keeps a
# setup from counting its own ingredients as independent confirmation.
SIGNALS = {
    "breakout": ("first close beyond the prior {breakout_n}-bar high (low)", ("channel",)),
    "retest": (
        "after a breakout of the last {retest_bars} bars, the first bar that comes back within "
        "{retest_tol_atr} ATR of the broken level and closes beyond it (no close back inside "
        "before)",
        ("channel",),
    ),
    "mean_reversion": (
        "first close outside the 20,2 Bollinger band with RSI14 beyond {rsi_oversold}/"
        "{rsi_overbought} (long below the lower band, short above the upper)",
        ("bounded_oscillator", "volatility"),
    ),
    "trend_pullback": (
        "trend label up (down) and the bar reaches EMA20 while closing on the trend side of it",
        ("moving_average", "trend_strength"),
    ),
    "new_extreme": (
        "close above (below) every close of the prior {new_extreme_bars} bars",
        ("channel",),
    ),  # fmt: skip
    "rs_leadership": (
        "ratio to the benchmark above (below) every value of the prior {rs_bars} common bars "
        "while the close is above (below) SMA50",
        ("relative_strength",),
    ),
    "level_reclaim": (
        "first close back above (below) a prior 20-bar low (high) that was closed beyond within "
        "the last {reclaim_window} bars (a failed breakdown / breakout)",
        ("structure",),
    ),
    "volatility_expansion": (
        "Bollinger bandwidth percentile <= {compress_pct} within the 5 prior bars, then a true "
        "range >= {expansion_tr_atr} x the prior ATR closing in the upper (lower) third",
        ("volatility",),
    ),
}


def rule_text(family: str, cfg: TechnicalConfig) -> str:
    return SIGNALS[family][0].format(**cfg.model_dump())


def _first(x: pd.Series) -> pd.Series:
    """True only on the first bar of each run of True."""
    return x & ~x.shift(1, fill_value=False)


def _retests(c, lo, hi_, lvl, up: np.ndarray, atr, bars: int, tol: float, sign: int) -> np.ndarray:
    """Retest after each breakout: price returns near the level and closes beyond it."""
    out = np.zeros(len(c), dtype=bool)
    for j in np.flatnonzero(up):
        L = lvl[j]
        for t in range(j + 1, min(len(c), j + 1 + bars)):
            if sign * (c[t] - L) <= 0:
                break  # closed back inside: the breakout failed, no retest
            near = lo[t] <= L + tol * atr[t] if sign > 0 else hi_[t] >= L - tol * atr[t]
            if near:
                out[t] = True
                break
    return out


def _reclaims(c, lvl, broke: np.ndarray, window: int, sign: int) -> np.ndarray:
    """First close back beyond a level within `window` bars after closing through it."""
    out = np.zeros(len(c), dtype=bool)
    for j in np.flatnonzero(broke):
        L = lvl[j]
        for t in range(j + 1, min(len(c), j + 1 + window)):
            if sign * (c[t] - L) > 0:
                out[t] = True
                break
    return out


def signal_frame(df: pd.DataFrame, cfg: TechnicalConfig,
                 bench_close: pd.Series | None = None) -> pd.DataFrame:  # fmt: skip
    """Columns '<family>:long' / '<family>:short' (bool). rs_leadership columns are absent
    without a benchmark."""
    h, lo, c = df["high"], df["low"], df["close"]
    a = ind.atr(h, lo, c, 14)
    an, cn, hn, ln = (x.to_numpy(dtype="float64") for x in (a, c, h, lo))
    out: dict[str, pd.Series] = {}

    n = cfg.breakout_n
    hi_n = h.shift(1).rolling(n, min_periods=n).max()
    lo_n = lo.shift(1).rolling(n, min_periods=n).min()
    up, dn = _first(c > hi_n), _first(c < lo_n)
    out["breakout:long"], out["breakout:short"] = up, dn

    for key, brk, lvl, sign in (("long", up, hi_n, 1), ("short", dn, lo_n, -1)):
        r = _retests(cn, ln, hn, lvl.to_numpy(), brk.to_numpy(), an, cfg.retest_bars,
                     cfg.retest_tol_atr, sign)  # fmt: skip
        out[f"retest:{key}"] = pd.Series(r, index=df.index)

    bb, rsi = ind.bollinger(c, 20, 2), ind.rsi(c, 14)
    out["mean_reversion:long"] = _first((c < bb["lower"]) & (rsi < cfg.rsi_oversold))
    out["mean_reversion:short"] = _first((c > bb["upper"]) & (rsi > cfg.rsi_overbought))

    lab = trend_labels(df, cfg).fillna("")
    e20 = ind.ema(c, 20)
    out["trend_pullback:long"] = lab.str.endswith(" up") & (lo <= e20) & (c > e20)
    out["trend_pullback:short"] = lab.str.endswith(" down") & (h >= e20) & (c < e20)

    m = cfg.new_extreme_bars
    out["new_extreme:long"] = c > c.shift(1).rolling(m, min_periods=m).max()
    out["new_extreme:short"] = c < c.shift(1).rolling(m, min_periods=m).min()

    if bench_close is not None:
        b = bench_close.reindex(df.index)  # common bars only, no forward-filling
        ratio = (c / b).dropna()
        k = cfg.rs_bars
        top = ratio > ratio.shift(1).rolling(k, min_periods=k).max()
        bottom = ratio < ratio.shift(1).rolling(k, min_periods=k).min()
        s50 = ind.sma(c, 50)
        out["rs_leadership:long"] = top.reindex(df.index, fill_value=False) & (c > s50)
        out["rs_leadership:short"] = bottom.reindex(df.index, fill_value=False) & (c < s50)

    lo20 = lo.shift(1).rolling(20, min_periods=20).min()
    hi20 = h.shift(1).rolling(20, min_periods=20).max()
    w = cfg.reclaim_window
    out["level_reclaim:long"] = pd.Series(
        _reclaims(cn, lo20.to_numpy(), (c < lo20).to_numpy(), w, 1), index=df.index
    )
    out["level_reclaim:short"] = pd.Series(
        _reclaims(cn, hi20.to_numpy(), (c > hi20).to_numpy(), w, -1), index=df.index)  # fmt: skip

    pct = ind.percentile_rank(bb["bandwidth"], cfg.pct_window)
    squeeze = (pct <= cfg.compress_pct).astype(float).shift(1).rolling(5, min_periods=1).max() > 0
    big = ind.true_range(h, lo, c) >= cfg.expansion_tr_atr * a.shift(1)
    rng = (h - lo).where(h > lo)
    pos = (c - lo) / rng
    out["volatility_expansion:long"] = squeeze & big & (pos >= 2 / 3)
    out["volatility_expansion:short"] = squeeze & big & (pos <= 1 / 3)

    known = a.notna()  # every family needs ATR for its levels
    return pd.DataFrame({k: (v.fillna(False).astype(bool) & known) for k, v in out.items()})
