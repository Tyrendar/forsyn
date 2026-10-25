"""Confluence: agreement counted by indicator family, then by group of related families.

Members of one family measure nearly the same thing, and trend-following families overlap
heavily with each other, so the headline count is by GROUP (one vote each, the majority of its
families' non-neutral votes). Volatility is non-directional and left out; divergence and Elliott
are re-readings of the oscillator and swing families and are not counted again. The count is
agreement, not a probability, and it is not validated.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig

GROUPS = {
    "trend": ("moving_average", "trend_strength", "trailing_stop", "channel"),
    "momentum": ("bounded_oscillator", "momentum"),
    "participation": ("volume_flow",),
    "structure": ("structure", "chart_patterns"),
    "relative": ("relative_strength",),
}


def _vote(family: str, x: float | None, rule: str) -> dict:
    v = None if x is None or not np.isfinite(x) else "bullish" if x > 0 else "bearish" if x < 0 \
        else "neutral"  # fmt: skip
    return {"family": family, "vote": v or "unavailable", "rule": rule}


def family_votes(df: pd.DataFrame, cfg: TechnicalConfig, structure_bias: str | None,
                 rel: dict, patterns: list[dict]) -> list[dict]:  # fmt: skip
    h, lo, c, v = df["high"], df["low"], df["close"], df["volume"]

    def last(s: pd.Series) -> float:
        return float(s.iloc[-1]) if len(s) and pd.notna(s.iloc[-1]) else np.nan

    def agree(*xs: float) -> float:
        s = [np.sign(x) for x in xs]
        return np.nan if any(np.isnan(s)) else (s[0] if len(set(s)) == 1 else 0.0)

    cl = last(c)
    s50, s200 = last(ind.sma(c, 50)), last(ind.sma(c, 200))
    a = ind.adx(h, lo, c, 14).iloc[-1]
    di = np.sign(a["plus_di"] - a["minus_di"]) if a["adx"] >= cfg.adx_weak else 0.0
    ich = ind.ichimoku(h, lo).iloc[-1]
    top, bot = max(ich["span_a"], ich["span_b"]), min(ich["span_a"], ich["span_b"])
    cloud = np.nan if np.isnan(top) else 1.0 if cl > top else -1.0 if cl < bot else 0.0
    rsi = last(ind.rsi(c, 14))
    osc = np.nan if np.isnan(rsi) else 1.0 if rsi >= 55 else -1.0 if rsi <= 45 else 0.0
    cmf = last(ind.cmf(h, lo, c, v, 20)) if v.iloc[-21:].notna().all() else np.nan
    flow = np.nan if np.isnan(cmf) else 1.0 if cmf >= 0.05 else -1.0 if cmf <= -0.05 else 0.0
    sb = {"bullish": 1.0, "bearish": -1.0}.get(structure_bias or "", np.nan)
    recent = df.index[-cfg.recent_bars_patterns].isoformat() if len(df) >= \
        cfg.recent_bars_patterns else df.index[0].isoformat()  # fmt: skip
    pat = [
        p for p in patterns if p["status"] == "confirmed" and (p["confirmed_at"] or "") >= recent
    ]
    pv = sum({"bullish": 1, "bearish": -1}.get(p["direction"], 0) for p in pat)
    lead = {"leader": 1.0, "laggard": -1.0, "mixed": 0.0}.get(rel.get("leadership", ""), np.nan)
    return [
        _vote("moving_average", agree(cl - s50, s50 - s200), "close vs SMA50 and SMA50 vs SMA200 "
              "agree"),
        _vote("trend_strength", di if np.isfinite(a["adx"]) else np.nan,
              f"+DI vs -DI when ADX >= {cfg.adx_weak:g}, else neutral"),
        _vote("trailing_stop", last(ind.supertrend(h, lo, c)["direction"]),
              "Supertrend(10,3) direction"),
        _vote("channel", cloud, "close above / below / inside the Ichimoku cloud"),
        _vote("bounded_oscillator", osc, "RSI14 >= 55 / <= 45, else neutral"),
        _vote("momentum", agree(last(ind.macd(c)["hist"]), last(ind.roc(c, 10))),
              "MACD histogram and ROC10 agree in sign"),
        _vote("volume_flow", flow, "CMF20 >= 0.05 / <= -0.05, else neutral"),
        _vote("structure", sb, "direction of the last BOS/CHOCH"),
        _vote("chart_patterns", float(np.sign(pv)) if pat else 0.0,
              f"confirmed chart patterns in the last {cfg.recent_bars_patterns} bars"),
        _vote("relative_strength", lead, "leader / laggard / mixed vs the benchmark"),
    ]  # fmt: skip


def confluence(votes: list[dict]) -> dict:
    by = {v["family"]: v["vote"] for v in votes}
    groups = []
    for g, fams in GROUPS.items():
        vs = [by[f] for f in fams if by.get(f) not in (None, "unavailable")]
        if not vs:
            groups.append({"group": g, "vote": "unavailable", "families": list(fams)})
            continue
        net = vs.count("bullish") - vs.count("bearish")
        groups.append(
            {
                "group": g,
                "families": list(fams),
                "vote": "bullish" if net > 0 else "bearish" if net < 0 else "neutral",
            }
        )
    count = {k: sum(x["vote"] == k for x in groups)
             for k in ("bullish", "bearish", "neutral", "unavailable")}  # fmt: skip
    return {
        "families": votes,
        "groups": groups,
        **count,
        "net": count["bullish"] - count["bearish"],
        "note": "agreement counted once per group of related families; not a probability and "
        "not validated",
    }


def for_direction(conf: dict, direction: str, exclude: tuple[str, ...]) -> tuple[list, list]:
    """Supporting and contradicting families for a setup, without its own ingredients."""
    want = "bullish" if direction == "long" else "bearish"
    against = "bearish" if direction == "long" else "bullish"
    fams = [v for v in conf["families"] if v["family"] not in exclude]
    return ([v["family"] for v in fams if v["vote"] == want],
            [v["family"] for v in fams if v["vote"] == against])  # fmt: skip
