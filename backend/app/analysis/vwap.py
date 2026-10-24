"""VWAP: session, period-to-date and anchored, with volume-weighted bands.

Price per bar (stated in every result):
- "traded value / volume": the exchange-reported average traded price of the bar (TSETMC daily
  traded value). On adjusted series it is rescaled by the bar's adjustment factor. Used when it
  lies within the bar's range (+-1%);
- otherwise the typical price (high + low + close) / 3, an approximation.
No source here provides trade-level data, so even "session VWAP" on hourly bars is built from bar
prices and volumes, not individual trades.

Bands: +-1 and +-2 volume-weighted standard deviations of the bar price around the VWAP.
Anchors: the latest confirmed swing high and swing low (the line is drawn from the swing bar but
only became known at its confirmation bar, which is reported), the latest structure break, and
the start of the current week and month (daily charts) or session (intraday).
Events over the last `reclaim_bars` bars use closes only: reclaim (close crosses above), loss
(crosses below), rejection (the bar trades through the VWAP but closes back on its prior side).
"""

import numpy as np
import pandas as pd

from app.analysis.config import TechnicalConfig
from app.analysis.findings import Finding, Point, iso
from app.analysis.markets import MarketRules


def bar_price(df: pd.DataFrame, raw_close: pd.Series) -> tuple[pd.Series, pd.Series]:
    """(price per bar, True where it is the exchange-reported traded value / volume)."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    factor = df["close"] / raw_close  # 1 on unadjusted series
    avg = df["turnover"] / df["volume"].where(df["volume"] > 0) * factor
    ok = avg.notna() & (avg >= df["low"] * 0.99) & (avg <= df["high"] * 1.01)
    return avg.where(ok, tp), ok


def anchored(price: pd.Series, volume: pd.Series, start: int) -> pd.DataFrame:
    """VWAP and volume-weighted sd from bar `start` onward (NaN before it, and from the first
    missing volume after it)."""
    p, v = price.iloc[start:], volume.iloc[start:]
    pv, pv2, cv = (p * v).cumsum(), (p * p * v).cumsum(), v.cumsum()
    vw = pv / cv.where(cv > 0)
    sd = np.sqrt((pv2 / cv.where(cv > 0) - vw**2).clip(lower=0))
    out = pd.DataFrame({"vwap": vw, "sd": sd}).reindex(price.index)
    if v.isna().any():
        out.loc[v.index[int(v.isna().to_numpy().argmax())] :] = np.nan
    return out


def _events(close: pd.Series, high: pd.Series, low: pd.Series, line: pd.Series, n: int) -> list:
    out = []
    for i in range(max(1, len(close) - n), len(close)):
        prev, c, lv = close.iloc[i - 1], close.iloc[i], line.iloc[i]
        pl = line.iloc[i - 1]
        if not (np.isfinite(lv) and np.isfinite(pl)):
            continue
        if prev <= pl and c > lv:
            out.append((close.index[i], "reclaim", "bullish"))
        elif prev >= pl and c < lv:
            out.append((close.index[i], "loss", "bearish"))
        elif prev < pl and high.iloc[i] >= lv and c < lv:
            out.append((close.index[i], "rejection from below", "bearish"))
        elif prev > pl and low.iloc[i] <= lv and c > lv:
            out.append((close.index[i], "rejection from above", "bullish"))
    return out


def vwap_report(df: pd.DataFrame, raw_close: pd.Series, timeframe: str, rules: MarketRules,
                cfg: TechnicalConfig, struct_raw: list, brks: list, atr_v: float,
                quality: str) -> dict:  # fmt: skip
    """VWAP lines for the defined anchors, with position, slope, bands and recent events."""
    if not rules.volume_expected or df["volume"].iloc[-cfg.level_lookback :].isna().all():
        return {"availability": "unavailable", "reason": "no volume from this source"}
    price, exact = bar_price(df, raw_close)
    pos = {t: i for i, t in enumerate(df.index)}
    anchors: list[tuple[str, int, str | None]] = []  # (label, start bar, known from)
    highs = [w for w in struct_raw if w.kind == "high"]
    lows = [w for w in struct_raw if w.kind == "low"]
    if highs:
        anchors.append(("last swing high", pos[highs[-1].ts], iso(highs[-1].confirmed_at)))
    if lows:
        anchors.append(("last swing low", pos[lows[-1].ts], iso(lows[-1].confirmed_at)))
    if brks:
        b = brks[-1]
        anchors.append((f"last {b.event} {b.direction}", pos[b.ts], iso(b.ts)))
    idx = df.index
    if timeframe == "1d":
        loc = idx.tz_convert(None)
        week = loc.to_period(rules.week_anchor)
        month = loc.to_period("M")
        anchors.append(("week to date", int(np.flatnonzero(week == week[-1])[0]), None))
        anchors.append(("month to date", int(np.flatnonzero(month == month[-1])[0]), None))
    elif timeframe in ("1h", "4h"):
        day = idx.tz_convert(rules.timezone).date
        anchors.append(("session", int(np.flatnonzero(day == day[-1])[0]), None))
    merged: dict[int, tuple[str, str | None]] = {}  # anchors on the same bar are one line
    for label, start, known in anchors:
        if start in merged:
            merged[start] = (f"{merged[start][0]} / {label}", merged[start][1] or known)
        else:
            merged[start] = (label, known)
    c, h, lo = df["close"], df["high"], df["low"]
    lines, findings = [], []
    for start, (label, known) in merged.items():
        a = anchored(price, df["volume"], start)
        vw, sd = a["vwap"].iloc[-1], a["sd"].iloc[-1]
        if not np.isfinite(vw):
            lines.append({"anchor": label, "available": False,
                          "reason": "volume missing inside the anchored window"})  # fmt: skip
            continue
        k = cfg.vwap_slope_bars
        prev = a["vwap"].iloc[-1 - k] if len(a) > k else np.nan
        ev = _events(c, h, lo, a["vwap"], cfg.reclaim_bars)
        lines.append({
            "anchor": label, "available": True, "anchor_ts": iso(idx[start]),
            "known_from": known, "bars": len(df) - start, "vwap": float(vw), "sd": float(sd),
            "bands": {f"{m:+d}sd": float(vw + m * sd) for m in (-2, -1, 1, 2)},
            "slope_pct": float(100 * (vw / prev - 1)) if np.isfinite(prev) else None,
            "close_vs_vwap_atr": float((c.iloc[-1] - vw) / atr_v) if atr_v > 0 else None,
            "position": "above" if c.iloc[-1] > vw else "below" if c.iloc[-1] < vw else "at",
            "events": [{"ts": iso(t), "event": e} for t, e, _ in ev],
        })  # fmt: skip
        for t, e, d in ev:
            findings.append(Finding(
                module="vwap", name=f"{e} of the {label} VWAP", kind="rule", timeframe=timeframe,
                status="confirmed", method="close crosses (reclaim/loss) or the bar trades "
                "through and closes back (rejection); closes only",
                detected_at=iso(t), confirmed_at=iso(t), direction=d,
                points=[Point(iso(t), float(a["vwap"].loc[t]), f"{label} VWAP")],
                invalidation="a close back on the other side of the VWAP",
                invalidation_price=float(a["vwap"].loc[t]), data_quality=quality,
            ))  # fmt: skip
    share = float(exact.iloc[-cfg.level_lookback :].mean())
    return {
        "availability": "available",
        "price_basis": (
            "exchange-reported traded value / volume"
            if share > 0.95
            else "typical price (approximation)"
            if share < 0.05
            else f"traded value / volume on {share:.0%} of bars, typical price otherwise"
        ),  # fmt: skip
        "lines": lines,
        "findings": findings,
        "note": "Built from bars, not trades: an approximation of exchange VWAP intraday.",
    }


def anchor_levels(vw: dict) -> list[tuple[float, str, str]]:
    """Current anchored-VWAP values as zone candidates (family: volume-based)."""
    if vw.get("availability") != "available":
        return []
    return [(ln["vwap"], "volume", f"{ln['anchor']} VWAP") for ln in vw["lines"] if ln["available"]]
