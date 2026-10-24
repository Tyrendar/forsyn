"""Divergence between price and indicators on explicit pairs of confirmed swing pivots.

Pairs: two consecutive confirmed swing lows (or highs) between `divergence_min_bars` and
`divergence_max_bars` bars apart. Price must differ by more than `equal_tol_atr` x ATR to count
as higher or lower. Indicator values are read AT the pivot bars (they use data up to that bar).
- regular bullish: price lower low, indicator higher low;  hidden bullish: price higher low,
  indicator lower low;
- regular bearish: price higher high, indicator lower high; hidden bearish: price lower high,
  indicator higher high.
The divergence is known only when the second pivot is CONFIRMED (`confirmed_at`), which is its
detection time. One finding per pivot pair and type lists every agreeing indicator and the
number of independent families (RSI and Stochastic are one family), so similar oscillators do not
become separate alerts. Benchmark-relative divergence compares price with the instrument/benchmark
ratio. Breadth divergence is unavailable (no breadth data).
A divergence is an observation about momentum, not a reversal signal by itself.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.findings import Finding, Point, iso

FAMILY = {"RSI": "range oscillator", "Stochastic %K": "range oscillator",
          "MACD histogram": "momentum", "OBV": "volume", "MFI": "volume",
          "relative strength": "benchmark-relative"}  # fmt: skip


def indicator_set(df: pd.DataFrame, bench_close: pd.Series | None) -> dict[str, pd.Series]:
    h, lo, c, v = df["high"], df["low"], df["close"], df["volume"]
    out = {"RSI": ind.rsi(c, 14), "Stochastic %K": ind.stochastic(h, lo, c)["k"],
           "MACD histogram": ind.macd(c)["hist"]}  # fmt: skip
    if v.iloc[-250:].notna().all():
        out["OBV"] = ind.obv(c, v)
        out["MFI"] = ind.mfi(h, lo, c, v)
    if bench_close is not None:
        b = bench_close.reindex(df.index).ffill()
        if b.notna().sum() > 50:
            out["relative strength"] = c / b
    return out


def divergences(df: pd.DataFrame, raw: list, cfg: TechnicalConfig, atr_v: float,
                bench_close: pd.Series | None = None) -> list[dict]:  # fmt: skip
    pos = {t: i for i, t in enumerate(df.index)}
    series = indicator_set(df, bench_close)
    tol = cfg.equal_tol_atr * atr_v
    out = []
    for kind in ("low", "high"):
        pts = [w for w in raw if w.kind == kind]
        for p1, p2 in zip(pts, pts[1:], strict=False):
            gap = pos[p2.ts] - pos[p1.ts]
            if not cfg.divergence_min_bars <= gap <= cfg.divergence_max_bars:
                continue
            dp = p2.price - p1.price
            if abs(dp) <= tol:
                continue
            for name, s in series.items():
                a, b = s.loc[p1.ts], s.loc[p2.ts]
                if not (np.isfinite(a) and np.isfinite(b)) or a == b:
                    continue
                price_up, ind_up = dp > 0, b > a
                if price_up == ind_up:
                    continue
                if kind == "low":
                    typ = "regular bullish" if not price_up else "hidden bullish"
                else:
                    typ = "regular bearish" if price_up else "hidden bearish"
                out.append({"type": typ, "indicator": name, "p1": p1, "p2": p2,
                            "values": (float(a), float(b))})  # fmt: skip
    return out


def divergence_findings(df: pd.DataFrame, raw: list, cfg: TechnicalConfig, atr_v: float,
                        timeframe: str, quality: str,
                        bench_close: pd.Series | None = None) -> list[Finding]:  # fmt: skip
    """Grouped findings whose second pivot lies within the last `pattern_lookback` bars."""
    start = df.index[max(0, len(df) - cfg.pattern_lookback)]
    pos = {t: i for i, t in enumerate(df.index)}
    groups: dict[tuple, list[dict]] = {}
    for d in divergences(df, raw, cfg, atr_v, bench_close):
        if d["p2"].ts >= start:
            groups.setdefault((d["type"], d["p1"].ts, d["p2"].ts), []).append(d)
    keep: dict[str, tuple] = {}  # nearby pairs: keep only the latest pair per type
    for key in sorted(groups, key=lambda k: k[2]):
        keep[key[0]] = key
    out = []
    for key in keep.values():
        ds = groups[key]
        p1, p2 = ds[0]["p1"], ds[0]["p2"]
        bull = "bullish" in key[0]
        fams = sorted({FAMILY[d["indicator"]] for d in ds})
        out.append(Finding(
            module="divergence", name=f"{key[0]} divergence", kind="rule", timeframe=timeframe,
            status="confirmed",
            method=f"consecutive confirmed swing {p1.kind}s {cfg.divergence_min_bars}-"
            f"{cfg.divergence_max_bars} bars apart; price vs indicator values at the pivots",
            detected_at=iso(p2.confirmed_at), confirmed_at=iso(p2.confirmed_at),
            direction="bullish" if bull else "bearish",
            points=[Point(iso(p1.ts), p1.price, f"pivot {p1.kind} 1"),
                    Point(iso(p2.ts), p2.price, f"pivot {p2.kind} 2")],
            invalidation=f"a close {'below' if bull else 'above'} {p2.price:.6g}",
            invalidation_price=p2.price, data_quality=quality,
            details={"indicators": {d["indicator"]: d["values"] for d in ds},
                     "families": fams, "independent_families": len(fams),
                     "breadth": "unavailable (no market breadth data)",
                     "bars_ago": len(df) - 1 - pos[p2.confirmed_at]},
        ))  # fmt: skip
    return out
