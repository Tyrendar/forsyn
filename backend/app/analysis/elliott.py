"""Elliott Wave CANDIDATE counts from confirmed swings (optional module; never a definitive count).

Swings come from the alternating confirmed-swing sequence at several degrees: pivot window
`pivot_k` x each multiplier in `elliott_degrees` (labels "degree 1, 2, ..." are relative, not
Elliott's named degrees). Every point is a confirmed swing, so a count is known only when its last
point is confirmed (`detected_at`); its status then comes from later closes only.

Hard rules (a candidate failing any of them is discarded, never reported):
- impulse: wave 2 does not retrace beyond the start of wave 1; wave 3 ends beyond wave 1; wave 3
  is not the shortest of waves 1, 3 and 5; wave 4 does not enter wave 1 territory. A diagonal
  (leading or ending; its position in the larger structure decides) is the recognized exception
  to the overlap rule: waves contracting (3 < 1, 5 < 3, 4 < 2) or expanding (3 > 1, 5 > 3, 4 > 2);
- wave 5 in progress (waves 1-4 known): the first three rules, and wave 5 may not exceed wave 3's
  length when wave 3 is shorter than wave 1;
- zigzag: B retraces 38.2%-78.6% (+tolerance) of A, C ends beyond A and is at most 2.618 x A;
- flat: B retraces at least 90% of A; regular (B up to 105%, C 90%-110% of A), expanded (B
  105%-138.2%, C 100%-261.8% of A) or running (B 105%-138.2%, C short of A's end). The 138.2%
  and 261.8% caps are implementation bounds that keep new trends from being labelled
  corrections;
- contracting triangle: five legs A-E each shorter than the one before;
- W-X-Y: two zigzag-like corrections in the same direction joined by an X leg retracing less
  than 100% of W.
Guidelines are MEASURED and listed, never required: wave 2 retracement 50%-78.6%, wave 4
23.6%-50%, alternation of depth or duration, one extended wave (>= 1.618x the others), wave 5 ~
wave 1 or ~ 61.8% of waves 1-3, wave 5 ending near the 2-4 channel. "guidelines met" is a count,
not a probability. Fibonacci relationships are reported as measured; no count is forced to fit.

Status: complete impulse - confirmed by a close through the 2-4 line, failed by a close beyond
wave 5 (wave 5 may be extending, or the count is of another degree); wave 5 in progress - failed
by a close in wave 1 territory (or by wave 5 outgrowing a shorter wave 3), confirmed once wave 5
closes beyond wave 3; corrections - confirmed by a close beyond B, failed by a close beyond C;
triangle - confirmed by a close outside the A-E range. Elliott features are NOT validated and are
not used in trade decisions until evaluated (TA-6).
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.findings import Finding, Point, iso
from app.analysis.swings import alternate, confirmed_swings

B_MAX = 1.382  # B beyond the start of A in expanded/running flats (implementation bound)
C_MAX = 2.618  # longest C wave accepted, so a new trend is not labelled a correction


def _within(v: float, lo: float, hi: float) -> bool:
    return lo <= v <= hi


class _Deg:
    def __init__(self, df, cfg, atr_v, tf, quality, mult):
        self.df, self.cfg, self.atr, self.tf, self.q, self.mult = df, cfg, atr_v, tf, quality, mult
        self.k = cfg.pivot_k * mult
        raw = confirmed_swings(df["high"], df["low"], self.k)
        self.seq = alternate(raw, cfg.equal_tol_atr * atr_v)
        self.pos = {t: i for i, t in enumerate(df.index)}
        self.c = df["close"].to_numpy(dtype="float64")

    def resolve(self, start: int, win, lose) -> tuple[str, int | None]:
        for i in range(start + 1, len(self.c)):
            if lose(i, self.c[i]):
                return "failed", None
            if win(i, self.c[i]):
                return "confirmed", i
        return "provisional", None

    def finding(self, name, direction, pts, labels, status, ci, rules, guide, ratios, inv_text,
                inv_price, extra) -> Finding:  # fmt: skip
        idx = self.df.index
        met = sum(g["met"] for g in guide)
        return Finding(
            module="elliott", name=name, kind="interpretation", timeframe=self.tf, status=status,
            method=f"Elliott candidate from confirmed swings (pivot k={self.k}); hard rules all "
            "passed; guidelines measured, not required",
            detected_at=iso(pts[-1].confirmed_at),
            confirmed_at=iso(idx[ci]) if ci is not None else None, direction=direction,
            points=[Point(iso(p.ts), p.price, lab) for p, lab in zip(pts, labels, strict=True)],
            invalidation=inv_text, invalidation_price=inv_price, data_quality=self.q,
            details={"degree": self.mult, "pivot_k": self.k, "hard_rules": rules,
                     "guidelines": guide, "guidelines_met": f"{met} of {len(guide)}",
                     "fibonacci": ratios, **extra},
        )  # fmt: skip


def _rule(name: str, ok: bool) -> dict:
    return {"rule": name, "passed": bool(ok)}


def _guide(name: str, ok: bool, value=None) -> dict:
    return {"guideline": name, "met": bool(ok), "value": value}


def _impulses(d: _Deg, out: list) -> None:
    seq = d.seq
    for j in range(5, len(seq)):
        p = seq[j - 5 : j + 1]
        s = 1 if p[0].kind == "low" else -1
        w = [s * (p[i + 1].price - p[i].price) * (1 if i % 2 == 0 else -1) for i in range(5)]
        w1, w2, w3, w4, w5 = w
        if min(w) <= 0:
            continue
        r_w2 = s * (p[2].price - p[0].price) > 0
        r_beyond = s * (p[3].price - p[1].price) > 0
        r_short = not (w3 < w1 and w3 < w5)
        r_overlap = s * (p[4].price - p[1].price) > 0
        rules = [_rule("wave 2 stays beyond the start of wave 1", r_w2),
                 _rule("wave 3 ends beyond wave 1", r_beyond),
                 _rule("wave 3 is not the shortest of 1, 3, 5", r_short)]  # fmt: skip
        if not all(r["passed"] for r in rules):
            continue
        contracting = w3 < w1 and w5 < w3 and w4 < w2
        expanding = w3 > w1 and w5 > w3 and w4 > w2
        if r_overlap:
            kind = "impulse"
            rules.append(_rule("wave 4 stays out of wave 1 territory", True))
        elif contracting or expanding:
            kind = f"{'contracting' if contracting else 'expanding'} diagonal"
            rules.append(_rule("overlap allowed: diagonal geometry", True))
        else:
            continue
        trunc = s * (p[5].price - p[3].price) <= 0
        i = [d.pos[x.ts] for x in p]
        dur = [i[k + 1] - i[k] for k in range(5)]
        ratios = {"w2/w1": w2 / w1, "w3/w1": w3 / w1, "w4/w3": w4 / w3, "w5/w1": w5 / w1,
                  "w5/(w1..w3)": w5 / abs(p[3].price - p[0].price)}  # fmt: skip
        ext = max(w1, w3, w5) >= 1.618 * sorted((w1, w3, w5))[1]
        slope = (p[4].price - p[2].price) / (i[4] - i[2])
        chan = p[3].price + slope * (i[5] - i[3])
        guide = [
            _guide("wave 2 retraces 50%-78.6% of wave 1", _within(w2 / w1, 0.5, 0.786), w2 / w1),
            _guide("wave 4 retraces 23.6%-50% of wave 3", _within(w4 / w3, 0.236, 0.5), w4 / w3),
            _guide("alternation of waves 2 and 4 (depth or duration)",
                   (w2 / w1 >= 0.5) != (w4 / w3 >= 0.5) or max(dur[1], dur[3])
                   >= 1.5 * min(dur[1], dur[3])),  # fmt: skip
            _guide("one wave extended (>= 1.618x the next longest)", ext),
            _guide("wave 5 ~ wave 1 or ~ 61.8% of waves 1-3",
                   _within(w5 / w1, 0.9, 1.1) or _within(ratios["w5/(w1..w3)"], 0.55, 0.68)),
            _guide("wave 5 ends near the channel parallel to 2-4 through 3",
                   abs(p[5].price - chan) <= d.atr, float(p[5].price - chan)),
        ]  # fmt: skip
        det = d.pos[p[5].confirmed_at]
        line = lambda t: p[2].price + slope * (t - i[2])  # noqa: E731
        st, ci = d.resolve(det, lambda t, cl: s * (line(t) - cl) > 0,
                           lambda t, cl: s * (cl - p[5].price) > 0)  # fmt: skip
        name = f"{'bullish' if s > 0 else 'bearish'} {kind}" + (
            " (truncated fifth)" if trunc else ""
        )
        out.append(d.finding(
            name, "bearish" if s > 0 else "bullish",  # a completed motive wave implies a correction
            p, ["0", "1", "2", "3", "4", "5"], st, ci, rules, guide, ratios,
            f"a close beyond wave 5 ({p[5].price:.6g}) means wave 5 is extending or the count is "
            "wrong", p[5].price, {"structure": "complete 5-wave motive",
                                  "completion_rule": "close through the 2-4 line",
                                  "implication": "a completed motive wave is normally "
                                  "followed by a correction (direction field)"},
        ))  # fmt: skip


def _wave5(d: _Deg, out: list) -> None:
    """Every 5-swing window read as waves 0-4 with wave 5 still to come (historical windows
    are kept too; later closes decide their status)."""
    for j in range(4, len(d.seq)):
        _wave5_at(d, d.seq[j - 4 : j + 1], out)


def _wave5_at(d: _Deg, p: list, out: list) -> None:
    s = 1 if p[0].kind == "low" else -1
    w1 = s * (p[1].price - p[0].price)
    w2 = s * (p[1].price - p[2].price)
    w3 = s * (p[3].price - p[2].price)
    w4 = s * (p[3].price - p[4].price)
    if min(w1, w2, w3, w4) <= 0:
        return
    rules = [
        _rule("wave 2 stays beyond the start of wave 1", s * (p[2].price - p[0].price) > 0),
        _rule("wave 3 ends beyond wave 1", s * (p[3].price - p[1].price) > 0),
        _rule("wave 4 stays out of wave 1 territory", s * (p[4].price - p[1].price) > 0),
    ]
    if not all(r["passed"] for r in rules):
        return
    cap = p[4].price + s * w3 if w3 < w1 else None  # wave 3 may not end up the shortest
    det = d.pos[p[4].confirmed_at]
    st, ci = d.resolve(
        det, lambda t, cl: s * (cl - p[3].price) > 0,
        lambda t, cl: s * (p[1].price - cl) > 0 or (cap is not None and s * (cl - cap) > 0),
    )  # fmt: skip
    span13 = abs(p[3].price - p[0].price)
    targets = {"w5 = 0.618 x w1": p[4].price + s * 0.618 * w1,
               "w5 = w1": p[4].price + s * w1,
               "w5 = 0.618 x (w1..w3)": p[4].price + s * 0.618 * span13}  # fmt: skip
    guide = [
        _guide("wave 2 retraces 50%-78.6% of wave 1", _within(w2 / w1, 0.5, 0.786), w2 / w1),
        _guide("wave 4 retraces 23.6%-50% of wave 3", _within(w4 / w3, 0.236, 0.5), w4 / w3),
        _guide("wave 3 is the longest so far", w3 > w1),
    ]
    out.append(d.finding(
        f"{'bullish' if s > 0 else 'bearish'} impulse, wave 5 in progress",
        "bullish" if s > 0 else "bearish", p, ["0", "1", "2", "3", "4"], st, ci, rules, guide,
        {"w2/w1": w2 / w1, "w3/w1": w3 / w1, "w4/w3": w4 / w3},
        f"a close in wave 1 territory (beyond {p[1].price:.6g})"
        + (f" or beyond {cap:.6g} (wave 3 would be the shortest)" if cap else ""),
        p[1].price, {"structure": "waves 1-4 confirmed", "wave5_targets": targets,
                     "wave5_max": cap},
    ))  # fmt: skip


def _abc(d: _Deg, p: list, tol: float):
    """Classify a 3-leg correction p[0..3]; None when no rule set matches."""
    s = 1 if p[1].price > p[0].price else -1
    wa = s * (p[1].price - p[0].price)
    wb = s * (p[1].price - p[2].price)
    wc = s * (p[3].price - p[2].price)
    if min(wa, wb, wc) <= 0:
        return None
    b, c = wb / wa, wc / wa
    beyond = s * (p[3].price - p[1].price) > 0
    if _within(b, 0.382 - tol, 0.786 + tol) and beyond and c <= C_MAX:
        return "zigzag", s, b, c
    if b >= 0.9:
        if b <= 1.05 and _within(c, 0.9, 1.1 + tol):
            return "regular flat", s, b, c
        if 1.05 < b <= B_MAX + tol and _within(c, 1.0, C_MAX):
            return "expanded flat", s, b, c
        if 1.05 < b <= B_MAX + tol and c < 1.0:
            return "running flat", s, b, c
    return None


def _corrections(d: _Deg, out: list) -> None:
    seq, tol = d.seq, d.cfg.harmonic_tol
    for j in range(3, len(seq)):
        p = seq[j - 3 : j + 1]
        got = _abc(d, p, tol)
        if not got:
            continue
        kind, s, b, c = got
        det = d.pos[p[3].confirmed_at]
        st, ci = d.resolve(det, lambda t, cl: -s * (cl - p[2].price) > 0,
                           lambda t, cl: s * (cl - p[3].price) > 0)  # fmt: skip
        guide = [_guide("C ~ A or ~ 1.618 x A", _within(c, 0.9, 1.1) or _within(c, 1.5, 1.7), c)]
        rules = [_rule(f"{kind} geometry (B {b:.3f} x A, C {c:.3f} x A)", True)]
        out.append(d.finding(
            f"{kind} ({'up' if s > 0 else 'down'})", "bearish" if s > 0 else "bullish",
            p, ["start", "A", "B", "C"], st, ci, rules, guide, {"b/a": b, "c/a": c},
            f"a close beyond C ({p[3].price:.6g}) extends the correction", p[3].price,
            {"structure": "3-leg correction", "completion_rule": "close beyond B",
             "implication": "after the correction the larger trend would resume (direction field)"},
        ))  # fmt: skip
    for j in range(7, len(seq)):
        p = seq[j - 7 : j + 1]
        w, y = _abc(d, p[:4], tol), _abc(d, p[4:], tol)
        if not (w and y and w[0] == "zigzag" and y[0] == "zigzag" and w[1] == y[1]):
            continue
        s = w[1]
        xr = s * (p[3].price - p[4].price) / abs(p[3].price - p[0].price)
        if not _within(xr, 0.0, 1.0):
            continue
        det = d.pos[p[7].confirmed_at]
        st, ci = d.resolve(det, lambda t, cl: -s * (cl - p[6].price) > 0,
                           lambda t, cl: s * (cl - p[7].price) > 0)  # fmt: skip
        out.append(d.finding(
            f"W-X-Y double zigzag ({'up' if s > 0 else 'down'})",
            "bearish" if s > 0 else "bullish", p,
            ["start", "W-a", "W-b", "W", "X", "Y-a", "Y-b", "Y"], st, ci,
            [_rule("W and Y zigzags in the same direction; X retraces < 100% of W", True)], [],
            {"x/w": xr}, f"a close beyond Y ({p[7].price:.6g})", p[7].price,
            {"structure": "combination"},
        ))  # fmt: skip


def _triangles(d: _Deg, out: list) -> None:
    seq = d.seq
    for j in range(5, len(seq)):
        p = seq[j - 5 : j + 1]
        legs = [abs(p[i + 1].price - p[i].price) for i in range(5)]
        if not all(legs[i + 1] < legs[i] for i in range(4)):
            continue
        hi = max(x.price for x in p[1:])
        lo = min(x.price for x in p[1:])
        det = d.pos[p[5].confirmed_at]
        st, ci = d.resolve(det, lambda t, cl: cl > hi or cl < lo, lambda t, cl: False)
        out.append(d.finding(
            "contracting triangle", "neutral", p, ["start", "A", "B", "C", "D", "E"], st, ci,
            [_rule("each leg A-E shorter than the previous one", True)], [],
            {f"leg{i + 2}/leg{i + 1}": legs[i + 1] / legs[i] for i in range(4)},
            "a close outside the A-E range ends the triangle (thrust)", None,
            {"structure": "triangle (usually wave 4, B or X)", "range": [lo, hi]},
        ))  # fmt: skip


def elliott_report(df: pd.DataFrame, cfg: TechnicalConfig, timeframe: str,
                   quality: str) -> tuple[dict, list[Finding]]:  # fmt: skip
    if not cfg.elliott_enabled:
        return {"availability": "unavailable", "reason": "disabled in configuration"}, []
    atr_v = float(ind.atr(df["high"], df["low"], df["close"], 14).iloc[-1])
    if len(df) < 60 or not np.isfinite(atr_v) or atr_v <= 0:
        return {"availability": "insufficient", "reason": "needs at least 60 bars"}, []
    degrees, findings = [], []
    for mult in cfg.elliott_degrees:
        d = _Deg(df, cfg, atr_v, timeframe, quality, mult)
        found: list[Finding] = []
        for fn in (_impulses, _wave5, _corrections, _triangles):
            fn(d, found)
        start = df.index[max(0, len(df) - cfg.pattern_lookback * mult)].isoformat()
        found = [f for f in found if (f.detected_at or "") >= start]
        kept: list[Finding] = []
        for kind in ("impulse", "diagonal", "wave 5", "zigzag", "flat", "W-X-Y", "triangle"):
            same = [f for f in found if kind in f.name]
            kept += sorted(same, key=lambda f: f.detected_at or "", reverse=True)[
                : cfg.elliott_max_counts
            ]
        uniq = {(f.name, f.detected_at): f for f in kept}
        kept = sorted(uniq.values(), key=lambda f: f.detected_at or "", reverse=True)
        live = [f for f in kept if f.status != "failed"]
        degrees.append({"degree": mult, "pivot_k": d.k, "swings": len(d.seq),
                        "candidates": len(kept), "viable": len(live)})  # fmt: skip
        findings += kept
    # Nesting: lower-degree candidates whose span lies inside a higher-degree candidate.
    for f in findings:
        lo_t, hi_t = f.points[0].ts, f.points[-1].ts
        f.details["contains"] = [
            g.name for g in findings
            if g.details["degree"] < f.details["degree"]
            and lo_t <= g.points[0].ts and g.points[-1].ts <= hi_t
        ][:5]  # fmt: skip
    viable = [f for f in findings if f.status != "failed"]
    summary = (
        "no viable candidate count" if not viable
        else f"{len(viable)} viable candidate counts across degrees: no single definitive count"
        if len(viable) > 1 else "one viable candidate count (still a candidate, not a fact)"
    )  # fmt: skip
    return {
        "availability": "available", "degrees": degrees, "summary": summary,
        "note": "Candidates only; Elliott features are not validated and do not drive decisions.",
    }, findings  # fmt: skip
