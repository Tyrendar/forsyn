"""Opening gaps: detection, size, fill/hold, calendar context and HYPOTHESIS labels.

A gap is an open at least `gap_atr` x ATR (of the previous bar) away from the previous close;
"full" when the bar's range does not overlap the previous bar's range ("window"), else
"partial". Context (from the data, not inferred): weekend/holiday (calendar days between the
bars with no missing trading session), reopening after N missing sessions (suspension), or
overnight (intraday bars on a new local date).
Fill: the gap is filled when price trades back to the previous close; partially filled when it
enters the gap only; held when not filled within `gap_hold_bars` bars (it may fill later).

Type labels are HYPOTHESES from price alone (intent cannot be inferred), never facts:
- breakaway candidate: opens beyond the prior 20-bar range;
- continuation candidate: in the direction of a prior 20-bar move larger than 2 ATR;
- exhaustion candidate: after a move stretched over 3 ATR from SMA20; a fill within
  `gap_hold_bars` makes it "exhaustion (retrospective, after the fill)";
- common: none of the above.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.findings import Finding, Point, iso


def gap_events(df: pd.DataFrame, cfg: TechnicalConfig, missing: dict, tz: str,
               intraday: bool) -> list[dict]:  # fmt: skip
    """Every gap in the series with its fill history (bars up to the end of the data)."""
    o, h, lo, c = (df[k].to_numpy(dtype="float64") for k in ("open", "high", "low", "close"))
    at = ind.atr(df["high"], df["low"], df["close"], 14).to_numpy()
    s20 = ind.sma(df["close"], 20).to_numpy()
    hi20 = df["high"].rolling(20).max().shift(1).to_numpy()
    lo20 = df["low"].rolling(20).min().shift(1).to_numpy()
    idx = df.index
    local = idx.tz_convert(tz)
    out = []
    for t in range(1, len(c)):
        a = at[t - 1]
        if not np.isfinite(a) or a <= 0:
            continue
        g = o[t] - c[t - 1]
        if abs(g) < cfg.gap_atr * a:
            continue
        up = g > 0
        full = lo[t] > h[t - 1] if up else h[t] < lo[t - 1]
        n_missing = missing.get(idx[t - 1], 0)
        if n_missing:
            context = f"reopening after {n_missing} missing session(s)"
        elif intraday:
            context = "overnight" if local[t].date() != local[t - 1].date() else "intrasession"
        else:
            days = (local[t].date() - local[t - 1].date()).days
            context = "weekend/holiday" if days > 1 else "next session"
        fill = (lo[t:] <= c[t - 1]) if up else (h[t:] >= c[t - 1])
        into = (lo[t:] < o[t]) if up else (h[t:] > o[t])
        hit = np.flatnonzero(fill)
        filled_at = t + int(hit[0]) if len(hit) else None
        partial = bool(into[: hit[0] if len(hit) else len(into)].any())
        sign = 1 if up else -1
        prior = c[t - 1] - c[t - 21] if t >= 21 else np.nan
        if np.isfinite(hi20[t]) and (o[t] > hi20[t] if up else o[t] < lo20[t]):
            label = "breakaway candidate"
        elif np.isfinite(prior) and sign * prior > 2 * a:
            label = "continuation candidate"
        else:
            label = "common"
        stretched = np.isfinite(s20[t - 1]) and sign * (c[t - 1] - s20[t - 1]) > 3 * a
        if stretched and label != "breakaway candidate":
            label = "exhaustion candidate"
        quick = filled_at is not None and filled_at - t < cfg.gap_hold_bars
        if label == "exhaustion candidate" and quick:
            label = "exhaustion (retrospective, after the fill)"
        bars_after = len(c) - 1 - t
        state = (
            "filled" if filled_at is not None
            else "held" if bars_after >= cfg.gap_hold_bars
            else "open (too recent to judge)"
        )  # fmt: skip
        out.append({
            "ts": iso(idx[t]), "direction": "up" if up else "down",
            "kind": "full" if full else "partial", "size_atr": abs(g) / a,
            "size_pct": 100 * g / c[t - 1], "prev_close": float(c[t - 1]), "open": float(o[t]),
            "context": context, "state": state,
            "filled_at": iso(idx[filled_at]) if filled_at is not None else None,
            "bars_to_fill": (filled_at - t) if filled_at is not None else None,
            "partially_filled": partial and filled_at is None, "hypothesis": label,
            "failed_quickly": quick,
        })  # fmt: skip
    return out


def gap_report(df: pd.DataFrame, cfg: TechnicalConfig, missing: dict, tz: str,
               intraday: bool, timeframe: str, quality: str) -> dict:  # fmt: skip
    ev = gap_events(df, cfg, missing, tz, intraday)
    start = df.index[max(0, len(df) - 250)].isoformat()
    recent = [e for e in ev if e["ts"] >= start]
    judged = [e for e in recent if e["state"] != "open (too recent to judge)"]
    big = [e for e in recent if e["size_atr"] >= 1.0]
    summary = {
        "gaps_last_250": len(recent),
        "filled_within_hold_share": (sum(e["failed_quickly"] for e in judged) / len(judged))
        if judged else None,
        "stop_gap_exposure": len(big) / min(len(df), 250),
        "stop_note": "share of bars opening >= 1 ATR from the previous close: a stop near the "
        "previous close could fill at the open, well beyond its level",
    }  # fmt: skip
    findings = []
    for e in ev[-6:]:
        bull = e["direction"] == "up"
        findings.append(Finding(
            module="gaps", name=f"{e['kind']} gap {e['direction']} ({e['hypothesis']})",
            kind="interpretation" if e["hypothesis"] != "common" else "observation",
            timeframe=timeframe, status="n/a",
            method=f"open >= {cfg.gap_atr} ATR from the previous close; type is a price-only "
            "hypothesis",
            detected_at=e["ts"], direction="bullish" if bull else "bearish",
            points=[Point(e["ts"], e["prev_close"], "previous close"),
                    Point(e["ts"], e["open"], "open")],
            invalidation=f"a fill back to {e['prev_close']:.6g}",
            invalidation_price=e["prev_close"], data_quality=quality, details=e,
        ))  # fmt: skip
    return {"summary": summary, "recent": ev[-6:], "findings": findings}
