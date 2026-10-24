"""Fibonacci retracements, extensions and projections from confirmed swings.

Anchor selection (explicit; several interpretations are kept):
- last leg: the last two swings of the alternating confirmed-swing sequence;
- previous leg: the two swings before the last one, projected from the last swing (ABC);
- major leg: from the lowest low to the highest high (in time order) among confirmed swings of
  the last `pattern_lookback` bars.
Levels for a leg A -> B: retracements B - r (B - A) for r in 23.6%..78.6%; extensions
A + r (B - A) for r in 127.2%..261.8%. Projections for an A -> B -> C swing: C + r (B - A) for
r in 61.8%, 100% (the measured move) and 161.8%.
A Fibonacci level is NOT significant by itself; each level lists the S/R zone sources it falls
in (within `fib_confluence_atr` x ATR of a zone), so only confluence is highlighted.
"""

import pandas as pd

from app.analysis.config import TechnicalConfig
from app.analysis.findings import iso

RETRACE = (0.236, 0.382, 0.5, 0.618, 0.786)
EXTEND = (1.272, 1.618, 2.0, 2.618)
PROJECT = (0.618, 1.0, 1.618)


def _confluence(price: float, zones: list[dict], tol: float) -> list[str]:
    hits = [s for z in zones if z["low"] - tol <= price <= z["high"] + tol for s in z["sources"]]
    return hits[:4]


def leg_levels(a, b, zones: list[dict], tol: float, close: float) -> dict:
    span = b.price - a.price
    lv = [{"kind": "retracement", "ratio": r, "price": b.price - r * span} for r in RETRACE]
    lv += [{"kind": "extension", "ratio": r, "price": a.price + r * span} for r in EXTEND]
    for x in lv:
        x["confluence"] = _confluence(x["price"], zones, tol)
    return {
        "from": {"ts": iso(a.ts), "price": a.price, "kind": a.kind},
        "to": {"ts": iso(b.ts), "price": b.price, "kind": b.kind},
        "direction": "up" if span > 0 else "down",
        "known_from": iso(b.confirmed_at),
        "current_retracement": (b.price - close) / span if span else None,
        "levels": lv,
    }


def fib_report(seq: list, raw: list, df: pd.DataFrame, zones: list[dict], atr_v: float,
               cfg: TechnicalConfig) -> dict:  # fmt: skip
    """`seq`: alternating confirmed swings; `raw`: all confirmed swings."""
    close = float(df["close"].iloc[-1])
    tol = cfg.fib_confluence_atr * atr_v
    legs = []
    if len(seq) >= 2:
        legs.append(("last leg", leg_levels(seq[-2], seq[-1], zones, tol, close)))
    if len(seq) >= 3:
        a, b, c = seq[-3], seq[-2], seq[-1]
        prev = leg_levels(a, b, zones, tol, close)
        span = b.price - a.price
        prev["projections"] = [
            {"ratio": r, "price": c.price + r * span,
             "confluence": _confluence(c.price + r * span, zones, tol),
             "measured_move": r == 1.0}
            for r in PROJECT
        ]  # fmt: skip
        prev["projected_from"] = {"ts": iso(c.ts), "price": c.price}
        legs.append(("previous leg", prev))
    start = df.index[max(0, len(df) - cfg.pattern_lookback)]
    recent = [w for w in raw if w.ts >= start]
    highs = [w for w in recent if w.kind == "high"]
    lows = [w for w in recent if w.kind == "low"]
    if highs and lows:
        hi, lo = max(highs, key=lambda w: w.price), min(lows, key=lambda w: w.price)
        a, b = (lo, hi) if lo.ts < hi.ts else (hi, lo)
        legs.append(("major leg", leg_levels(a, b, zones, tol, close)))
    return {
        "anchors": "confirmed swings only: last leg, previous leg (with ABC projections), major "
        "leg (extremes of the lookback)",
        "legs": [{"leg": name, **body} for name, body in legs],
        "note": "Levels without confluence are reference prices, not support or resistance.",
    }
