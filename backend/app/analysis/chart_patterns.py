"""Rule-based chart patterns from CONFIRMED swings (alternating high/low sequence).

Every candidate is detected when its last swing is confirmed (`detected_at`), so nothing uses
bars that were not yet known. Its status then comes from closes AFTER detection only:
- provisional: no decisive close yet;
- confirmed: the defined breakout close happened (its bar is `confirmed_at`);
- failed: the invalidation close happened first.
Several overlapping candidates are kept as alternatives; none is a "best" pattern. Tolerances are
in ATR (`pattern_tol_atr`, `pattern_depth_atr`, `fit_tol_atr`, `flat_slope_atr`); ratios for
ABCD/harmonics use `harmonic_tol`. Targets are the conventional measured-move methods, stated per
pattern, not forecasts. Geometry per pattern:
- double/triple top (bottom): 2/3 swing highs (lows) within tolerance, separated by at least
  `pattern_min_bars` bars and a trough (peak) at least `pattern_depth_atr` deep; neckline = the
  trough (lowest trough); breakout = close beyond the neckline; target = neckline -/+ height;
  invalidation = close beyond the highest (lowest) peak;
- head and shoulders (inverse): shoulders within 2 x tolerance, head beyond both by more than the
  tolerance; neckline = line through the two troughs, evaluated at each bar; target = head
  height projected from the neckline;
- trendline patterns from the last 3 swing highs and lows (at least 5 points): least-squares
  lines with residuals within `fit_tol_atr`; slopes classify rectangle, ascending/descending/
  symmetrical triangle, rising/falling wedge, rising/falling channel, broadening; breakout = close
  outside a line (either side); target = height at the first point projected from the breakout;
- diamond: four swings broadening (higher highs, lower lows) then four contracting;
- flag/pennant: a pole of at least `pole_atr` ATR within `pole_bars` bars, then up to
  `flag_max_bars` bars of consolidation retracing at most half the pole; parallel lines = flag,
  converging = pennant; breakout = close beyond the consolidation in the pole direction;
- cup and handle (inverse): rims within 2 x tolerance, depth >= 3 x `pattern_depth_atr`, at
  least 20 bars wide, closes between the rims fit a U (quadratic, R^2 >= 0.6); optional handle
  retracing at most half the depth; breakout = close beyond the higher rim;
- rounded top/bottom: quadratic fit of the last 60 closes with R^2 >= 0.8, vertex in the middle
  60% and curvature height >= 3 ATR; breakout = close beyond the first close of the window;
- ABCD: BC/AB in 0.382-0.886 and CD/AB within 1 +- 2 x `harmonic_tol`;
- harmonics XABCD (Gartley, Bat, Butterfly, Crab) with the published ratio windows below;
- Wolfe wave (approximation): five alternating swings with 3 beyond 1, 5 beyond 3, 4 beyond 1
  but short of 2, and 5 at or beyond the 1-3 line; target = the 1-4 line.
ABCD/harmonic/Wolfe candidates are confirmed when price retraces 38.2% of the CD leg and fail on
a close more than 10% of the XA (AB) leg beyond D.
"""

import numpy as np
import pandas as pd

from app.analysis.config import TechnicalConfig
from app.analysis.findings import Finding, Point, iso

HARMONICS = {  # ratio windows: AB/XA, BC/AB, CD/BC, AD/XA
    "Gartley": ((0.618, 0.618), (0.382, 0.886), (1.13, 1.618), (0.786, 0.786)),
    "Bat": ((0.382, 0.5), (0.382, 0.886), (1.618, 2.618), (0.886, 0.886)),
    "Butterfly": ((0.786, 0.786), (0.382, 0.886), (1.618, 2.24), (1.27, 1.618)),
    "Crab": ((0.382, 0.618), (0.382, 0.886), (2.24, 3.618), (1.618, 1.618)),
}


class _Ctx:
    def __init__(self, df: pd.DataFrame, cfg: TechnicalConfig, atr_v: float, tf: str, q: str):
        self.df, self.cfg, self.atr, self.tf, self.q = df, cfg, atr_v, tf, q
        self.pos = {t: i for i, t in enumerate(df.index)}
        self.c = df["close"].to_numpy(dtype="float64")

    def resolve(self, start: int, win, lose) -> tuple[str, int | None]:
        """First close after `start` meeting win(i, close) or lose(i, close)."""
        for i in range(start + 1, len(self.c)):
            if lose(i, self.c[i]):
                return "failed", None
            if win(i, self.c[i]):
                return "confirmed", i
        return "provisional", None

    def finding(self, name: str, direction: str, pts: list, det: int, status, conf, method: str,
                inv: str, inv_price: float | None, details: dict) -> Finding:  # fmt: skip
        idx = self.df.index
        return Finding(
            module="chart_patterns", name=name, kind="rule", timeframe=self.tf, status=status,
            method=method, detected_at=iso(idx[det]),
            confirmed_at=iso(idx[conf]) if conf is not None else None, direction=direction,
            points=[Point(iso(w.ts), w.price, lab) for w, lab in pts], invalidation=inv,
            invalidation_price=inv_price, data_quality=self.q, details=details,
        )  # fmt: skip


def _tops(x: _Ctx, seq: list, out: list) -> None:
    tol, depth = x.cfg.pattern_tol_atr * x.atr, x.cfg.pattern_depth_atr * x.atr
    for n_peaks in (2, 3):
        span = 2 * n_peaks - 1
        for j in range(span - 1, len(seq)):
            w = seq[j - span + 1 : j + 1]
            peaks, troughs = w[0::2], w[1::2]
            top = peaks[0].kind == "high"
            prices = [p.price for p in peaks]
            if max(prices) - min(prices) > tol:
                continue
            seps = [x.pos[b.ts] - x.pos[a.ts] for a, b in zip(peaks, peaks[1:], strict=False)]
            if min(seps) < x.cfg.pattern_min_bars:
                continue
            neck = min(t.price for t in troughs) if top else max(t.price for t in troughs)
            extreme = max(prices) if top else min(prices)
            height = float(abs(np.mean(prices) - neck))
            if min(abs(p - neck) for p in prices) < depth:
                continue
            det = x.pos[w[-1].confirmed_at]
            sgn = -1 if top else 1
            st, ci = x.resolve(det, lambda i, cl: sgn * (cl - neck) > 0,
                               lambda i, cl: -sgn * (cl - extreme) > 0)  # fmt: skip
            kind = {2: "double", 3: "triple"}[n_peaks] + (" top" if top else " bottom")
            labels = [(p, f"peak {k + 1}") for k, p in enumerate(peaks)]
            labels += [(t, "neckline trough") for t in troughs]
            out.append(x.finding(
                kind, "bearish" if top else "bullish", labels, det, st, ci,
                f"{n_peaks} swing {'highs' if top else 'lows'} within {x.cfg.pattern_tol_atr} ATR; "
                "breakout = close beyond the neckline",
                f"a close {'above' if top else 'below'} {extreme:.6g}", extreme,
                {"neckline": neck, "target": neck + sgn * height, "height": height},
            ))  # fmt: skip


def _head_shoulders(x: _Ctx, seq: list, out: list) -> None:
    tol, depth = x.cfg.pattern_tol_atr * x.atr, x.cfg.pattern_depth_atr * x.atr
    for j in range(4, len(seq)):
        ls, t1, hd, t2, rs = seq[j - 4 : j + 1]
        top = ls.kind == "high"
        s = 1 if top else -1
        beyond = (
            (hd.price - max(ls.price, rs.price)) if top else (min(ls.price, rs.price) - hd.price)
        )
        if beyond <= tol or abs(ls.price - rs.price) > 2 * tol:
            continue
        i1, i2 = x.pos[t1.ts], x.pos[t2.ts]
        slope = (t2.price - t1.price) / (i2 - i1)
        neck = lambda i: t1.price + slope * (i - i1)  # noqa: E731
        ih = x.pos[hd.ts]
        height = abs(hd.price - neck(ih))
        if height < depth:
            continue
        det = x.pos[rs.confirmed_at]
        st, ci = x.resolve(det, lambda i, cl: s * (neck(i) - cl) > 0,
                           lambda i, cl: s * (cl - hd.price) > 0)  # fmt: skip
        name = "head and shoulders" if top else "inverse head and shoulders"
        out.append(x.finding(
            name, "bearish" if top else "bullish",
            [(ls, "left shoulder"), (t1, "neckline 1"), (hd, "head"), (t2, "neckline 2"),
             (rs, "right shoulder")], det, st, ci,
            "head beyond both shoulders by more than the tolerance; shoulders within 2x tolerance; "
            "breakout = close beyond the sloped neckline",
            f"a close {'above' if top else 'below'} the head {hd.price:.6g}", hd.price,
            {"neckline_slope_per_bar": slope, "height": height,
             "target_from_breakout": f"neckline {'-' if top else '+'} {height:.6g}"},
        ))  # fmt: skip


def _fit(points: list, pos: dict) -> tuple[float, float, float]:
    xs = np.array([pos[p.ts] for p in points], dtype=float)
    ys = np.array([p.price for p in points], dtype=float)
    slope, icpt = np.polyfit(xs, ys, 1)
    return slope, icpt, float(np.max(np.abs(ys - (slope * xs + icpt))))


def _trendline(x: _Ctx, seq: list, out: list) -> None:
    cfg = x.cfg
    win = seq[-6:]
    highs, lows = [w for w in win if w.kind == "high"], [w for w in win if w.kind == "low"]
    if len(highs) < 2 or len(lows) < 2 or len(highs) + len(lows) < 5:
        return
    su, iu, ru = _fit(highs, x.pos)
    sl, il, rl = _fit(lows, x.pos)
    if max(ru, rl) > cfg.fit_tol_atr * x.atr:
        return
    flat = cfg.flat_slope_atr * x.atr
    det = x.pos[win[-1].confirmed_at]
    upper = lambda i: su * i + iu  # noqa: E731
    lower = lambda i: sl * i + il  # noqa: E731
    if upper(det) <= lower(det):
        return  # lines already crossed: no pattern left
    fu, fl = abs(su) <= flat, abs(sl) <= flat
    conv, par = sl - su > flat, abs(su - sl) <= flat
    if fu and fl:
        name = "rectangle"
    elif fu and sl > flat:
        name = "ascending triangle"
    elif fl and su < -flat:
        name = "descending triangle"
    elif su < -flat and sl > flat:
        name = "symmetrical triangle"
    elif su > flat and sl > flat:
        name = "rising wedge" if conv else "rising channel" if par else "broadening (rising)"
    elif su < -flat and sl < -flat:
        name = "falling wedge" if conv else "falling channel" if par else "broadening (falling)"
    elif su > flat and sl < -flat:
        name = "broadening formation"
    else:
        return
    i0 = x.pos[win[0].ts]
    height = upper(i0) - lower(i0)
    brk = {}

    def win_(i, cl):
        if cl > upper(i):
            brk["dir"] = "up"
            return True
        if cl < lower(i):
            brk["dir"] = "down"
            return True
        return False

    st, ci = x.resolve(det, win_, lambda i, cl: False)
    d = brk.get("dir")
    bias = {"rising wedge": "bearish", "falling wedge": "bullish", "ascending triangle": "bullish",
            "descending triangle": "bearish"}.get(name)  # fmt: skip
    out.append(x.finding(
        name if d is None else f"{name} (broke {d})",
        "bullish" if d == "up" else "bearish" if d == "down" else "neutral",
        [(w, w.kind) for w in win], det, st, ci,
        f"least-squares lines through the last {len(highs)} swing highs and {len(lows)} lows "
        f"(residual <= {cfg.fit_tol_atr} ATR); breakout = close outside a line",
        "a close back inside the pattern" if d else "no breakout yet", None,
        {"upper_slope_per_bar": float(su), "lower_slope_per_bar": float(sl),
         "height_at_start": float(height), "upper_now": float(upper(len(x.c) - 1)),
         "lower_now": float(lower(len(x.c) - 1)),
         "conventional_bias": bias, "target": "height projected from the breakout point"},
    ))  # fmt: skip


def _diamond(x: _Ctx, seq: list, out: list) -> None:
    if len(seq) < 8:
        return
    a, b = seq[-8:-4], seq[-4:]
    hi_a = [w.price for w in a if w.kind == "high"]
    lo_a = [w.price for w in a if w.kind == "low"]
    hi_b = [w.price for w in b if w.kind == "high"]
    lo_b = [w.price for w in b if w.kind == "low"]
    if not (len(hi_a) == len(lo_a) == len(hi_b) == len(lo_b) == 2):
        return
    if not (hi_a[1] > hi_a[0] and lo_a[1] < lo_a[0] and hi_b[1] < hi_b[0] and lo_b[1] > lo_b[0]):
        return
    det = x.pos[seq[-1].confirmed_at]
    top, bot = max(hi_b), min(lo_b)
    st, ci = x.resolve(det, lambda i, cl: cl > top or cl < bot, lambda i, cl: False)
    out.append(x.finding(
        "diamond", "neutral", [(w, w.kind) for w in seq[-8:]], det, st, ci,
        "four broadening swings (higher high, lower low) then four contracting",
        "a close back inside the contracting swings", None,
        {"breakout_levels": [bot, top], "note": "rare and subjective; low reliability"},
    ))  # fmt: skip


def _flags(x: _Ctx, out: list) -> None:
    """The most recent consolidation; among its admissible lengths, the one whose pole (the
    `pole_bars` bars before it) moved the most."""
    cfg, df = x.cfg, x.df
    h, lo, c = (df[k].to_numpy(dtype="float64") for k in ("high", "low", "close"))
    n = len(c)
    for s in range(n - 1, max(cfg.pole_bars + cfg.flag_max_bars, n - 30), -1):
        best = None
        for m in range(5, cfg.flag_max_bars + 1):
            p0, p1 = s - m - cfg.pole_bars, s - m
            if p0 < 0:
                continue
            pole = c[p1] - c[p0]
            if abs(pole) < cfg.pole_atr * x.atr:
                continue
            seg_h, seg_l = h[p1 + 1 : s + 1], lo[p1 + 1 : s + 1]
            up = pole > 0
            retr = (c[p1] - seg_l.min()) if up else (seg_h.max() - c[p1])
            if retr > 0.5 * abs(pole) or seg_h.max() - seg_l.min() > 0.5 * abs(pole):
                continue
            if best is None or abs(pole) > abs(best[2]):
                best = (m, p0, pole, seg_h, seg_l)
        if best is None:
            continue
        m, p0, pole, seg_h, seg_l = best
        p1, up = s - m, pole > 0
        t = np.arange(m, dtype=float)
        sh, sl = np.polyfit(t, seg_h, 1)[0], np.polyfit(t, seg_l, 1)[0]
        name = "pennant" if sl - sh > cfg.flat_slope_atr * x.atr else "flag"
        hi_c, lo_c = float(seg_h.max()), float(seg_l.min())
        st, ci = x.resolve(s, lambda i, cl: cl > hi_c if up else cl < lo_c,
                           lambda i, cl: cl < lo_c if up else cl > hi_c)  # fmt: skip
        idx = df.index
        out.append(Finding(
            module="chart_patterns", name=f"{'bull' if up else 'bear'} {name}", kind="rule",
            timeframe=x.tf, status=st,
            method=f"pole >= {cfg.pole_atr} ATR in {cfg.pole_bars} bars, then {m} bars "
            "retracing <= 50% of it; breakout = close beyond the consolidation",
            detected_at=iso(idx[s]), confirmed_at=iso(idx[ci]) if ci is not None else None,
            direction="bullish" if up else "bearish",
            points=[Point(iso(idx[p0]), float(c[p0]), "pole start"),
                    Point(iso(idx[p1]), float(c[p1]), "pole end")],
            invalidation=f"a close {'below' if up else 'above'} {(lo_c if up else hi_c):.6g}",
            invalidation_price=lo_c if up else hi_c, data_quality=x.q,
            details={"pole": float(pole), "consolidation_bars": m,
                     "target": (hi_c if up else lo_c) + float(pole)},
        ))  # fmt: skip
        return


def _quad(y: np.ndarray) -> tuple[float, float, float]:
    t = np.arange(len(y), dtype=float)
    a, b, c0 = np.polyfit(t, y, 2)
    fit = a * t * t + b * t + c0
    ss = ((y - y.mean()) ** 2).sum()
    r2 = 1 - ((y - fit) ** 2).sum() / ss if ss > 0 else 0.0
    return a, (-b / (2 * a) if a else np.nan), r2


def _cups(x: _Ctx, seq: list, out: list) -> None:
    tol, depth = x.cfg.pattern_tol_atr * x.atr, 3 * x.cfg.pattern_depth_atr * x.atr
    for j in range(2, len(seq)):
        r1, mid, r2 = seq[j - 2 : j + 1]
        cup = r1.kind == "high"
        i1, i2 = x.pos[r1.ts], x.pos[r2.ts]
        if abs(r1.price - r2.price) > 2 * tol or abs(r1.price - mid.price) < depth or i2 - i1 < 20:
            continue
        a, _, r2_ = _quad(x.c[i1 : i2 + 1])
        if r2_ < 0.6 or (a <= 0 if cup else a >= 0):
            continue
        rim = max(r1.price, r2.price) if cup else min(r1.price, r2.price)
        d = abs(rim - mid.price)
        handle = seq[j + 1] if j + 1 < len(seq) else None
        last = r2
        if (
            handle is not None
            and abs(r2.price - handle.price) <= d / 2
            and (x.pos[handle.ts] - i2 <= (i2 - i1) / 2)
        ):
            last = handle
        else:
            handle = None
        det = x.pos[last.confirmed_at]
        sgn = 1 if cup else -1
        floor = handle.price if handle else mid.price
        st, ci = x.resolve(det, lambda i, cl: sgn * (cl - rim) > 0,
                           lambda i, cl: sgn * (floor - cl) > 0)  # fmt: skip
        pts = [(r1, "left rim"), (mid, "cup extreme"), (r2, "right rim")]
        if handle:
            pts.append((handle, "handle"))
        out.append(x.finding(
            ("cup and handle" if handle else "cup") if cup
            else ("inverse cup and handle" if handle else "inverse cup"),
            "bullish" if cup else "bearish", pts, det, st, ci,
            "rims within 2x tolerance, depth >= 3x min depth, >= 20 bars, U-shaped closes "
            "(quadratic R^2 >= 0.6); breakout = close beyond the rim",
            f"a close {'below' if cup else 'above'} {floor:.6g}", floor,
            {"rim": rim, "depth": d, "quadratic_r2": float(r2_), "target": rim + sgn * d},
        ))  # fmt: skip


def _rounding(x: _Ctx, out: list) -> None:
    w = 60
    if len(x.c) < w:
        return
    y = x.c[-w:]
    a, vertex, r2 = _quad(y)
    if r2 < 0.8 or not (0.2 * w <= vertex <= 0.8 * w) or abs(a) * (w / 2) ** 2 < 3 * x.atr:
        return
    bottom = a > 0
    det = len(x.c) - 1
    idx = x.df.index
    out.append(Finding(
        module="chart_patterns", name="rounding bottom" if bottom else "rounding top",
        kind="rule", timeframe=x.tf,
        status="confirmed" if (y[-1] > y[0] if bottom else y[-1] < y[0]) else "provisional",
        method=f"quadratic fit of the last {w} closes: R^2 >= 0.8, vertex in the middle 60%, "
        "curvature height >= 3 ATR; confirmed once the close is beyond the window's first close",
        detected_at=iso(idx[det]), direction="bullish" if bottom else "bearish",
        points=[Point(iso(idx[-w]), float(y[0]), "window start"),
                Point(iso(idx[-w + int(round(vertex))]), float(y[int(round(vertex))]), "vertex")],
        invalidation="the curve breaks: a close beyond the vertex", data_quality=x.q,
        invalidation_price=float(y[int(round(vertex))]),
        details={"quadratic_r2": float(r2), "note": "provisional by nature; re-evaluated each bar"},
    ))  # fmt: skip


def _in(v: float, lo: float, hi: float, tol: float) -> bool:
    return lo - tol <= v <= hi + tol


def _reaction(x: _Ctx, c_pt, d_pt, leg_ref: float, out_args: dict) -> tuple[str, int | None]:
    det = x.pos[d_pt.confirmed_at]
    bull = d_pt.kind == "low"
    back = d_pt.price + (0.382 if bull else -0.382) * abs(c_pt.price - d_pt.price)
    stop = d_pt.price - (0.1 if bull else -0.1) * leg_ref
    out_args.update(stop=stop)
    return x.resolve(det, lambda i, cl: cl > back if bull else cl < back,
                     lambda i, cl: cl < stop if bull else cl > stop)  # fmt: skip


def _harmonics(x: _Ctx, seq: list, out: list) -> None:
    tol = x.cfg.harmonic_tol
    for j in range(3, len(seq)):
        a, b, c_, d = seq[j - 3 : j + 1]
        ab, bc, cd = abs(b.price - a.price), abs(c_.price - b.price), abs(d.price - c_.price)
        if ab and _in(bc / ab, 0.382, 0.886, tol) and _in(cd / ab, 1 - 2 * tol, 1 + 2 * tol, 0):
            args: dict = {}
            st, ci = _reaction(x, c_, d, ab, args)
            bull = d.kind == "low"
            out.append(x.finding(
                f"{'bullish' if bull else 'bearish'} ABCD", "bullish" if bull else "bearish",
                [(a, "A"), (b, "B"), (c_, "C"), (d, "D")], x.pos[d.confirmed_at], st, ci,
                "BC/AB 0.382-0.886, CD = AB within tolerance; confirmed by a 38.2% retracement "
                "of CD", f"a close beyond {args['stop']:.6g}", args["stop"],
                {"bc_ab": bc / ab, "cd_ab": cd / ab},
            ))  # fmt: skip
        if j < 4:
            continue
        xp = seq[j - 4]
        xa = abs(a.price - xp.price)
        if not xa or not bc:
            continue
        r = (ab / xa, bc / ab, cd / bc, abs(d.price - a.price) / xa)
        for name, wins in HARMONICS.items():
            if all(_in(v, lo, hi, tol) for v, (lo, hi) in zip(r, wins, strict=True)):
                args = {}
                st, ci = _reaction(x, c_, d, xa, args)
                bull = d.kind == "low"
                out.append(x.finding(
                    f"{'bullish' if bull else 'bearish'} {name}",
                    "bullish" if bull else "bearish",
                    [(xp, "X"), (a, "A"), (b, "B"), (c_, "C"), (d, "D")],
                    x.pos[d.confirmed_at], st, ci,
                    f"XABCD ratio windows AB/XA {wins[0]}, BC/AB {wins[1]}, CD/BC {wins[2]}, "
                    f"AD/XA {wins[3]} (+-{tol}); confirmed by a 38.2% retracement of CD",
                    f"a close beyond {args['stop']:.6g}", args["stop"],
                    {"ab_xa": r[0], "bc_ab": r[1], "cd_bc": r[2], "ad_xa": r[3]},
                ))  # fmt: skip


def _wolfe(x: _Ctx, seq: list, out: list) -> None:
    for j in range(4, len(seq)):
        p1, p2, p3, p4, p5 = seq[j - 4 : j + 1]
        bull = p1.kind == "low"
        s = 1 if bull else -1
        if not (s * (p1.price - p3.price) > 0 and s * (p3.price - p5.price) > 0):
            continue
        if not (s * (p4.price - p1.price) > 0 and s * (p2.price - p4.price) > 0):
            continue
        i1, i3, i4, i5 = (x.pos[p.ts] for p in (p1, p3, p4, p5))
        line13 = p1.price + (p3.price - p1.price) / (i3 - i1) * (i5 - i1)
        if s * (p5.price - line13) > x.cfg.pattern_tol_atr * x.atr:
            continue
        slope14 = (p4.price - p1.price) / (i4 - i1)
        args: dict = {}
        st, ci = _reaction(x, p4, p5, abs(p4.price - p5.price), args)
        out.append(x.finding(
            f"{'bullish' if bull else 'bearish'} Wolfe wave (approximation)",
            "bullish" if bull else "bearish",
            [(p, str(k + 1)) for k, p in enumerate((p1, p2, p3, p4, p5))],
            x.pos[p5.confirmed_at], st, ci,
            "five alternating swings: 3 beyond 1, 5 beyond 3, 4 beyond 1 but short of 2, 5 at "
            "or beyond the 1-3 line; target = the 1-4 line",
            f"a close beyond {args['stop']:.6g}", args["stop"],
            {"target_line_slope_per_bar": slope14, "target_line_at_5": p1.price + slope14 * (
                i5 - i1)},
        ))  # fmt: skip


def chart_patterns(df: pd.DataFrame, seq: list, cfg: TechnicalConfig, atr_v: float,
                   timeframe: str, quality: str, limit: int = 12) -> list[Finding]:  # fmt: skip
    """Candidates whose last swing lies within the last `pattern_lookback` bars, newest first."""
    if not np.isfinite(atr_v) or atr_v <= 0 or len(df) < 30:
        return []
    x = _Ctx(df, cfg, atr_v, timeframe, quality)
    start = df.index[max(0, len(df) - cfg.pattern_lookback)]
    recent = [w for w in seq if w.ts >= start and w.confirmed_at is not None]
    out: list[Finding] = []
    for fn in (_tops, _head_shoulders, _trendline, _diamond, _cups, _harmonics, _wolfe):
        fn(x, recent, out)
    _flags(x, out)
    _rounding(x, out)
    out.sort(key=lambda f: f.detected_at or "", reverse=True)
    return out[:limit]
