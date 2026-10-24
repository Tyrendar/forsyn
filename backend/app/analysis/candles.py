"""Candlestick patterns as explicit, backtestable rules (no predictive value is implied).

Geometry per bar (range R = high - low; bars with R = 0, e.g. limit-locked sessions, never form
a pattern): body B = |close - open|, upper shadow U, lower shadow L. Thresholds are fractions of
R from `TechnicalConfig` (doji, small, long body; shadow multiple of the body).

Context: the prior trend is the close change over `candle_trend_bars` bars BEFORE the pattern's
first candle: up/down when it exceeds 0.5 ATR, else flat. Reversal patterns need the opposite
trend (a hammer needs a prior decline; the same shape after a rise is a hanging man).

Confirmation of directional patterns, within `breakout_confirm` bars after the last candle:
- confirmed: a close beyond the pattern's extreme in its direction (bullish: above its high);
- failed: a close beyond the opposite extreme first, or no confirmation in time (expired);
- provisional: not yet decided. Neutral shapes (doji, spinning top, inside/outside bar) carry
  no direction and are informational.
Invalidation: a close beyond the pattern's opposite extreme.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.findings import Finding, Point, iso

# name: (candles, direction or None)
PATTERNS = {
    "doji": (1, None), "spinning top": (1, None), "bullish marubozu": (1, "bullish"),
    "bearish marubozu": (1, "bearish"), "hammer": (1, "bullish"), "hanging man": (1, "bearish"),
    "inverted hammer": (1, "bullish"), "shooting star": (1, "bearish"),
    "bullish engulfing": (2, "bullish"), "bearish engulfing": (2, "bearish"),
    "piercing line": (2, "bullish"), "dark cloud cover": (2, "bearish"),
    "bullish harami": (2, "bullish"), "bearish harami": (2, "bearish"),
    "tweezer bottom": (2, "bullish"), "tweezer top": (2, "bearish"),
    "bullish kicker": (2, "bullish"), "bearish kicker": (2, "bearish"),
    "inside bar": (2, None), "outside bar": (2, None),
    "morning star": (3, "bullish"), "evening star": (3, "bearish"),
    "bullish abandoned baby": (3, "bullish"), "bearish abandoned baby": (3, "bearish"),
    "three white soldiers": (3, "bullish"), "three black crows": (3, "bearish"),
    "three inside up": (3, "bullish"), "three inside down": (3, "bearish"),
    "three outside up": (3, "bullish"), "three outside down": (3, "bearish"),
    "rising three methods": (5, "bullish"), "falling three methods": (5, "bearish"),
}  # fmt: skip


def detect(df: pd.DataFrame, cfg: TechnicalConfig) -> pd.DataFrame:
    """Boolean frame: True at the LAST candle of each pattern occurrence (uses bars up to it)."""
    o, h, lo, c = (df[k] for k in ("open", "high", "low", "close"))
    r = h - lo
    ok = r > 0
    b = (c - o).abs()
    top, bot = np.maximum(o, c), np.minimum(o, c)
    up_sh, lo_sh = h - top, bot - lo
    bull, bear = c > o, c < o
    small, long_ = b <= cfg.candle_small * r, b >= cfg.candle_long * r
    at = ind.atr(h, lo, c, 14)
    n = cfg.candle_trend_bars

    def trend(lag: int) -> tuple[pd.Series, pd.Series]:
        """Prior trend before a pattern whose first candle is `lag` bars before the last."""
        ch = c.shift(lag + 1) - c.shift(lag + 1 + n)
        thr = 0.5 * at.shift(lag + 1)
        return ch > thr, ch < -thr

    p = lambda s, k=1: s.shift(k, fill_value=False) if s.dtype == bool else s.shift(k)  # noqa: E731
    out = {}
    up1, dn1 = trend(0)
    up2, dn2 = trend(1)
    up3, dn3 = trend(2)
    up5, _ = trend(4)
    _, dn5 = trend(4)
    out["doji"] = ok & (b <= cfg.candle_doji * r)
    out["spinning top"] = ok & ~out["doji"] & small & (up_sh >= b) & (lo_sh >= b)
    maru = ok & long_ & (up_sh <= 0.05 * r) & (lo_sh <= 0.05 * r)
    out["bullish marubozu"], out["bearish marubozu"] = maru & bull, maru & bear
    hammer = ok & small & (b > 0) & (lo_sh >= cfg.candle_shadow * b) & (up_sh <= 0.1 * r)
    inverted = ok & small & (b > 0) & (up_sh >= cfg.candle_shadow * b) & (lo_sh <= 0.1 * r)
    out["hammer"], out["hanging man"] = hammer & dn1, hammer & up1
    out["inverted hammer"], out["shooting star"] = inverted & dn1, inverted & up1
    ok2 = ok & p(ok)
    eng_bull = ok2 & p(bear) & bull & (o <= p(c)) & (c >= p(o)) & (b > p(b))
    eng_bear = ok2 & p(bull) & bear & (o >= p(c)) & (c <= p(o)) & (b > p(b))
    out["bullish engulfing"], out["bearish engulfing"] = eng_bull & dn2, eng_bear & up2
    mid_p = (p(o) + p(c)) / 2
    out["piercing line"] = (ok2 & dn2 & p(bear) & p(long_) & bull & (o < p(c)) & (c > mid_p)
                            & (c < p(o)))  # fmt: skip
    out["dark cloud cover"] = (ok2 & up2 & p(bull) & p(long_) & bear & (o > p(c)) & (c < mid_p)
                               & (c > p(o)))  # fmt: skip
    inside_body = (top <= np.maximum(p(o), p(c))) & (bot >= np.minimum(p(o), p(c)))
    har_bull = ok2 & p(bear) & p(long_) & inside_body & (b < 0.5 * p(b))
    har_bear = ok2 & p(bull) & p(long_) & inside_body & (b < 0.5 * p(b))
    out["bullish harami"], out["bearish harami"] = har_bull & dn2, har_bear & up2
    tol = 0.1 * at
    out["tweezer bottom"] = ok2 & dn2 & p(bear) & bull & ((lo - p(lo)).abs() <= tol)
    out["tweezer top"] = ok2 & up2 & p(bull) & bear & ((h - p(h)).abs() <= tol)
    out["bullish kicker"] = ok2 & p(bear) & p(long_) & bull & long_ & (o >= p(o))
    out["bearish kicker"] = ok2 & p(bull) & p(long_) & bear & long_ & (o <= p(o))
    out["inside bar"] = ok2 & (h < p(h)) & (lo > p(lo))
    out["outside bar"] = ok2 & (h > p(h)) & (lo < p(lo))
    ok3 = ok2 & p(ok, 2)
    mid_a = (p(o, 2) + p(c, 2)) / 2
    star_b = p(small) & p(ok)
    out["morning star"] = (ok3 & dn3 & p(bear, 2) & p(long_, 2) & star_b
                           & (np.maximum(p(o), p(c)) <= p(c, 2)) & bull & (c > mid_a))  # fmt: skip
    out["evening star"] = (ok3 & up3 & p(bull, 2) & p(long_, 2) & star_b
                           & (np.minimum(p(o), p(c)) >= p(c, 2)) & bear & (c < mid_a))  # fmt: skip
    doji_b = p(out["doji"])
    out["bullish abandoned baby"] = (ok3 & dn3 & p(bear, 2) & doji_b & (p(h) < p(lo, 2))
                                     & (p(h) < lo) & bull)  # fmt: skip
    out["bearish abandoned baby"] = (ok3 & up3 & p(bull, 2) & doji_b & (p(lo) > p(h, 2))
                                     & (p(lo) > h) & bear)  # fmt: skip
    body_half = b >= 0.5 * r
    sold = bull & body_half & (up_sh <= 0.3 * r)
    crow = bear & body_half & (lo_sh <= 0.3 * r)
    out["three white soldiers"] = (ok3 & sold & p(sold) & p(sold, 2) & (c > p(c)) & (p(c) > p(c, 2))
                                   & (o >= p(o)) & (o <= p(c)) & (p(o) >= p(o, 2))
                                   & (p(o) <= p(c, 2)))  # fmt: skip
    out["three black crows"] = (ok3 & crow & p(crow) & p(crow, 2) & (c < p(c)) & (p(c) < p(c, 2))
                                & (o <= p(o)) & (o >= p(c)) & (p(o) <= p(o, 2))
                                & (p(o) >= p(c, 2)))  # fmt: skip
    out["three inside up"] = ok3 & p(out["bullish harami"]) & bull & (c > p(o, 2))
    out["three inside down"] = ok3 & p(out["bearish harami"]) & bear & (c < p(o, 2))
    out["three outside up"] = ok3 & p(out["bullish engulfing"]) & bull & (c > p(c))
    out["three outside down"] = ok3 & p(out["bearish engulfing"]) & bear & (c < p(c))
    first_h, first_l = p(h, 4), p(lo, 4)
    inside3 = pd.concat([(p(h, k) <= first_h) & (p(lo, k) >= first_l) & p(small, k)
                         for k in (1, 2, 3)], axis=1).all(axis=1)  # fmt: skip
    ok5 = ok3 & p(ok, 3) & p(ok, 4)
    out["rising three methods"] = (ok5 & up5 & p(bull, 4) & p(long_, 4) & inside3 & bull & long_
                                   & (c > p(c, 4)))  # fmt: skip
    out["falling three methods"] = (ok5 & dn5 & p(bear, 4) & p(long_, 4) & inside3 & bear & long_
                                    & (c < p(c, 4)))  # fmt: skip
    return pd.DataFrame({k: out[k].fillna(False).astype(bool) for k in PATTERNS}, index=df.index)


def _status(df: pd.DataFrame, i: int, k: int, direction: str, confirm: int):
    """(status, confirmed_at index or None, reason) using bars after the pattern only."""
    hi = df["high"].iloc[i - k + 1 : i + 1].max()
    lo = df["low"].iloc[i - k + 1 : i + 1].min()
    after = df["close"].iloc[i + 1 : i + 1 + confirm]
    for j, cl in enumerate(after):
        win = cl > hi if direction == "bullish" else cl < lo
        lose = cl < lo if direction == "bullish" else cl > hi
        if win:
            return "confirmed", i + 1 + j, None, hi, lo
        if lose:
            return "failed", None, "closed beyond the opposite extreme", hi, lo
    if len(after) < confirm:
        return "provisional", None, None, hi, lo
    return "failed", None, f"expired: no confirming close within {confirm} bars", hi, lo


def candle_findings(df: pd.DataFrame, cfg: TechnicalConfig, timeframe: str,
                    quality: str) -> tuple[list[Finding], dict]:  # fmt: skip
    """Findings for patterns ending in the last `recent_bars_patterns` bars, plus how often each
    pattern occurred in the whole series (for later evaluation)."""
    hits = detect(df, cfg)
    counts = {k: int(v) for k, v in hits.sum().items() if v}
    start = max(0, len(df) - cfg.recent_bars_patterns)
    out = []
    for name, (k, direction) in PATTERNS.items():
        for i in np.flatnonzero(hits[name].to_numpy()):
            if i < start:
                continue
            first = df.index[i - k + 1]
            pts = [Point(iso(first), float(df["open"].iloc[i - k + 1]), "first open"),
                   Point(iso(df.index[i]), float(df["close"].iloc[i]), "last close")]  # fmt: skip
            if direction is None:
                out.append(Finding(
                    module="candles", name=name, kind="rule", timeframe=timeframe, status="n/a",
                    method="candle geometry only (no direction)", detected_at=iso(df.index[i]),
                    direction="neutral", points=pts, data_quality=quality,
                    details={"candles": k},
                ))  # fmt: skip
                continue
            status, ci, why, hi, lo = _status(df, i, k, direction, cfg.breakout_confirm)
            inv = lo if direction == "bullish" else hi
            out.append(Finding(
                module="candles", name=name, kind="rule", timeframe=timeframe, status=status,
                method=f"{k}-candle geometry with prior-trend context; confirmed by a close beyond "
                f"the pattern {'high' if direction == 'bullish' else 'low'} within "
                f"{cfg.breakout_confirm} bars",
                detected_at=iso(df.index[i]),
                confirmed_at=iso(df.index[ci]) if ci is not None else None,
                direction=direction, points=pts,
                invalidation=f"a close {'below' if direction == 'bullish' else 'above'} {inv:.6g}",
                invalidation_price=float(inv), data_quality=quality,
                details={"candles": k, "pattern_high": float(hi), "pattern_low": float(lo),
                         **({"reason": why} if why else {})},
            ))  # fmt: skip
    out.sort(key=lambda f: f.detected_at or "")
    return out, counts
