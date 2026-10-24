"""Swing structure: confirmed and provisional swings, HH/HL/LH/LL labels, BOS and CHOCH.

Confirmation rule (explicit): a swing high at bar i is the highest high of bars i-k..i+k, so it
is CONFIRMED only at the close of bar i+k (`confirmed_at`). Bars after the last confirmable one
can only hold a PROVISIONAL swing, which is reported as such and never used for breaks.

Breaks are evaluated bar by bar using only swings confirmed before that bar:
- a close above the latest confirmed, not yet broken swing high is a break up (down: mirror);
- BOS = break in the direction of the current structure bias (or the first break);
- CHOCH = the first break against it; the bias flips to the break direction.
So every event is something a trader could have seen at that bar's close.
"""

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from app.analysis.findings import Finding, Point, iso
from app.analysis.structure import pivots


@dataclass
class Swing:
    ts: pd.Timestamp
    kind: str  # high | low
    price: float
    status: str  # confirmed | provisional
    confirmed_at: pd.Timestamp | None
    label: str | None = None  # HH/LH/EH for highs, HL/LL/EL for lows (vs the previous swing)


@dataclass
class Break:
    ts: pd.Timestamp
    event: str  # BOS | CHOCH
    direction: str  # up | down
    level: float
    swing_ts: pd.Timestamp
    swing_confirmed_at: pd.Timestamp


def confirmed_swings(high: pd.Series, low: pd.Series, k: int) -> list[Swing]:
    """Raw confirmed swing highs and lows (the pivots of `structure.pivots`)."""
    ph, pl = pivots(high, low, k)
    pos = {t: i for i, t in enumerate(high.index)}
    out = [
        Swing(t, kind, float(p), "confirmed", high.index[pos[t] + k])
        for kind, s in (("high", ph), ("low", pl))
        for t, p in s.items()
    ]
    return sorted(out, key=lambda w: (w.ts, w.kind))


def provisional_swings(high: pd.Series, low: pd.Series, k: int) -> list[Swing]:
    """The latest unconfirmable extreme of each kind: the highest high (lowest low) among the
    last k bars that is also the extreme of its trailing k bars. It needs more bars to confirm."""
    n = len(high)
    out = []
    if n < k + 1:
        return out
    for kind, s, pick in (("high", high, np.argmax), ("low", low, np.argmin)):
        tail = s.to_numpy()[n - k :]
        i = n - k + (len(tail) - 1 - int(pick(tail[::-1])))  # most recent extreme of the tail
        before = s.iloc[max(0, i - k) : i]
        better = (before > s.iloc[i]).any() if kind == "high" else (before < s.iloc[i]).any()
        if not better:
            out.append(Swing(s.index[i], kind, float(s.iloc[i]), "provisional", None))
    return out


def alternate(swings: list[Swing], tol: float) -> list[Swing]:
    """Alternating high/low sequence (consecutive same-kind swings keep the more extreme one),
    labelled against the previous swing of the same kind; `tol` = equality tolerance."""
    seq: list[Swing] = []
    for w in swings:
        if seq and seq[-1].kind == w.kind:
            better = w.price >= seq[-1].price if w.kind == "high" else w.price <= seq[-1].price
            if better:
                seq[-1] = w
            continue
        seq.append(w)
    out, last = [], {}
    for w in seq:
        p = last.get(w.kind)
        label = None
        if p is not None:
            if abs(w.price - p.price) <= tol:
                label = "EH" if w.kind == "high" else "EL"
            elif w.kind == "high":
                label = "HH" if w.price > p.price else "LH"
            else:
                label = "HL" if w.price > p.price else "LL"
        out.append(Swing(w.ts, w.kind, w.price, w.status, w.confirmed_at, label))
        last[w.kind] = w
    return out


def breaks(df: pd.DataFrame, swings: list[Swing]) -> list[Break]:
    """BOS/CHOCH on closes, using at each bar only swings confirmed at earlier bars."""
    pos = {t: i for i, t in enumerate(df.index)}
    conf = sorted(
        ((pos[w.confirmed_at], w) for w in swings if w.confirmed_at is not None),
        key=lambda x: (x[0], x[1].ts),
    )
    close = df["close"].to_numpy(dtype="float64")
    active: dict[str, Swing | None] = {"high": None, "low": None}
    broken: set[tuple] = set()
    bias, j, out = None, 0, []
    for t in range(len(close)):
        while j < len(conf) and conf[j][0] < t:  # confirmed at a bar before t
            active[conf[j][1].kind] = conf[j][1]
            j += 1
        for kind, direction in (("high", "up"), ("low", "down")):
            w = active[kind]
            if w is None or (w.ts, kind) in broken:
                continue
            crossed = close[t] > w.price if kind == "high" else close[t] < w.price
            if not crossed:
                continue
            broken.add((w.ts, kind))
            new_bias = "bullish" if direction == "up" else "bearish"
            event = "CHOCH" if bias is not None and bias != new_bias else "BOS"
            out.append(Break(df.index[t], event, direction, w.price, w.ts, w.confirmed_at))
            bias = new_bias
    return out


def structure(df: pd.DataFrame, k: int, tol: float, timeframe: str, quality: str) -> dict:
    """Swing sequence, structure bias and break events as of the last bar."""
    raw = confirmed_swings(df["high"], df["low"], k)
    seq = alternate(raw, tol)
    prov = provisional_swings(df["high"], df["low"], k)
    evs = breaks(df, raw)
    highs = [w for w in seq if w.kind == "high"]
    lows = [w for w in seq if w.kind == "low"]
    if len(highs) < 2 or len(lows) < 2:
        state = "insufficient swings"
    else:
        h, lo = highs[-1].label, lows[-1].label
        state = (
            "bullish (higher high and higher low)" if (h, lo) == ("HH", "HL")
            else "bearish (lower high and lower low)" if (h, lo) == ("LH", "LL")
            else f"mixed (last high {h}, last low {lo})"
        )  # fmt: skip
    bias = None
    if evs:
        bias = "bullish" if evs[-1].direction == "up" else "bearish"

    def dump(x) -> dict:
        d = asdict(x)
        return {key: iso(v) if isinstance(v, pd.Timestamp) else v for key, v in d.items()}

    findings = [
        Finding(
            module="structure", name=f"{e.event} {e.direction}", kind="rule", timeframe=timeframe,
            status="confirmed",
            method=f"close beyond the latest swing {'high' if e.direction == 'up' else 'low'} "
            f"confirmed before that bar (pivot k={k}); CHOCH = first break against the prior "
            "break direction",
            detected_at=iso(e.ts), confirmed_at=iso(e.ts),
            direction="bullish" if e.direction == "up" else "bearish",
            points=[Point(iso(e.swing_ts), e.level, "broken swing")],
            invalidation=f"a close back {'below' if e.direction == 'up' else 'above'} "
            f"{e.level:.6g}",
            invalidation_price=e.level, data_quality=quality,
        )
        for e in evs[-5:]
    ]  # fmt: skip
    return {
        "pivot_k": k,
        "state": state,
        "bias_from_breaks": bias,
        "swings": [dump(w) for w in seq[-8:]],
        "provisional": [dump(w) for w in prov],
        "breaks": [dump(e) for e in evs[-5:]],
        "findings": findings,
        "raw": raw,  # Swing objects for other modules (popped before serialization)
        "raw_breaks": evs,
        "raw_seq": seq,
        "rule": f"swing = extreme of {2 * k + 1} bars, confirmed {k} bars later; provisional "
        "swings are never used for breaks",
    }
