"""Support/resistance ZONES from several level sources, with their measured history.

Sources (families; levels of one family are correlated, so confluence counts FAMILIES):
- swing structure: confirmed swing highs/lows within `level_lookback` bars;
- prior period: previous completed week and month (daily charts) or day (intraday) high, low,
  and classic floor pivots (P, R1, S1, R2, S2) from that period;
- extremes: highest high / lowest low of the last 365 days and of the stored history;
- moving average: SMA50 and SMA200 (dynamic: they move every bar);
- volume-based: anchored VWAPs and estimated volume-profile POC/VAH/VAL (passed in by the
  caller; dynamic or estimated, and one family because both derive from the same volume).

Candidate prices within `level_tol_atr` x ATR of a zone's first price are merged, as are
candidates whose padded ranges overlap, up to 2 x `level_tol_atr` x ATR wide; the zone spans the
merged prices padded by `zone_pad_atr` x ATR, trimmed so zones never overlap. Over the last
`level_lookback` bars each zone records:
- touches: runs of consecutive bars whose range overlaps the zone;
- reaction: after a touch approached from one side, the furthest move away within
  `reaction_bars`, in ATR (only touches with that many later bars count); negative = price
  never got back beyond the zone edge it came from;
- breaks: closes moving from one side of the zone to the other (bars inside are skipped);
- retests: after a break, a touch within `retest_bars` that HELD (no close back through the
  far edge) or FAILED.
All statistics use bars up to the last one; they describe the past, not the future. They are
measured with TODAY's zone bounds, so they are a retrospective description (a touch can predate
the swing that defines the zone), not a record of signals available at the time.
"""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.findings import iso
from app.analysis.markets import MarketRules
from app.analysis.resample import resample
from app.analysis.structure import pivots

FAMILY = {"swing": "swing structure", "period": "prior period", "pivot": "prior period",
          "extreme": "extremes", "ma": "moving average",
          "volume": "volume-based (anchored VWAP, estimated profile)"}  # fmt: skip


def _floor_pivots(h: float, lo: float, c: float, label: str) -> list[tuple[float, str, str]]:
    p = (h + lo + c) / 3
    return [(p, "pivot", f"{label} pivot P"), (2 * p - lo, "pivot", f"{label} pivot R1"),
            (2 * p - h, "pivot", f"{label} pivot S1"), (p + (h - lo), "pivot", f"{label} pivot R2"),
            (p - (h - lo), "pivot", f"{label} pivot S2")]  # fmt: skip


def _prior_periods(df: pd.DataFrame, timeframe: str, rules: MarketRules, now: datetime) -> list:
    out = []
    if timeframe == "1d":
        for period, label in (("1w", "previous week"), ("1mo", "previous month")):
            agg = resample(df, period, now, rules.week_anchor)
            if len(agg):
                r = agg.iloc[-1]
                out += [
                    (r["high"], "period", f"{label} high"),
                    (r["low"], "period", f"{label} low"),
                ]
                if period == "1w":
                    out += _floor_pivots(r["high"], r["low"], r["close"], "weekly")
    elif timeframe in ("1h", "4h"):
        local = df.index.tz_convert(rules.timezone)
        days = pd.Series(local.date, index=df.index)
        today = pd.Timestamp(now).tz_convert(rules.timezone).date()
        done = days[days < today]
        if len(done):
            day = df[days == done.iloc[-1]]
            h, lo, c = day["high"].max(), day["low"].min(), day["close"].iloc[-1]
            out += [(h, "period", "previous day high"), (lo, "period", "previous day low")]
            out += _floor_pivots(h, lo, c, "daily")
    return out


def candidates(df: pd.DataFrame, cfg: TechnicalConfig, timeframe: str, rules: MarketRules,
               now: datetime) -> list[tuple[float, str, str]]:  # fmt: skip
    recent = df.iloc[-cfg.level_lookback :]
    ph, pl = pivots(recent["high"], recent["low"], cfg.pivot_k)
    out = [(float(p), "swing", f"swing high {iso(t)[:10]}") for t, p in ph.items()]
    out += [(float(p), "swing", f"swing low {iso(t)[:10]}") for t, p in pl.items()]
    out += _prior_periods(df, timeframe, rules, now)
    year = df[df.index > df.index[-1] - timedelta(days=365)]
    if len(year) < len(df):  # a 365-day extreme is distinct from the stored-history extreme
        out += [(year["high"].max(), "extreme", "365-day high"),
                (year["low"].min(), "extreme", "365-day low")]  # fmt: skip
    out += [(df["high"].max(), "extreme", "stored-history high"),
            (df["low"].min(), "extreme", "stored-history low")]  # fmt: skip
    for n in (50, 200):
        v = ind.sma(df["close"], n).iloc[-1]
        if np.isfinite(v):
            out.append((float(v), "ma", f"SMA{n}"))
    return [(float(p), f, s) for p, f, s in out if np.isfinite(p)]


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    out, start = [], None
    for i, m in enumerate(mask):
        if m and start is None:
            start = i
        elif not m and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(mask) - 1))
    return out


def zone_history(df: pd.DataFrame, lo: float, hi: float, atr_v: float,
                 cfg: TechnicalConfig) -> dict:  # fmt: skip
    w = df.iloc[-cfg.level_lookback :]
    h, low, c = (w[k].to_numpy(dtype="float64") for k in ("high", "low", "close"))
    n, m = len(c), cfg.reaction_bars
    runs = _runs((low <= hi) & (h >= lo))
    reactions = []
    for s, e in runs:
        if s == 0 or e + m >= n:
            continue
        if c[s - 1] > hi:  # came from above: support test, reaction = bounce up
            reactions.append((h[e + 1 : e + m + 1].max() - hi) / atr_v)
        elif c[s - 1] < lo:
            reactions.append((lo - low[e + 1 : e + m + 1].min()) / atr_v)
    side = np.where(c > hi, 1, np.where(c < lo, -1, 0))
    brk, last_side = [], 0
    for i, sd in enumerate(side):
        if sd and last_side and sd != last_side:
            brk.append((i, "up" if sd > 0 else "down"))
        if sd:
            last_side = sd
    held = failed = 0
    for i, d in brk:
        span = slice(i + 1, min(n, i + 1 + cfg.retest_bars))
        touched = ((low[span] <= hi) & (h[span] >= lo)).any()
        if not touched:
            continue
        back = (c[span] < lo).any() if d == "up" else (c[span] > hi).any()
        failed += int(back)
        held += int(not back)
    return {
        "touches": len(runs),
        "first_touch": iso(w.index[runs[0][0]]) if runs else None,
        "last_touch": iso(w.index[runs[-1][1]]) if runs else None,
        "bars_since_touch": n - 1 - runs[-1][1] if runs else None,
        "reaction_atr_mean": float(np.mean(reactions)) if reactions else None,
        "reactions_measured": len(reactions),
        "breaks_up": sum(d == "up" for _, d in brk),
        "breaks_down": sum(d == "down" for _, d in brk),
        "last_break": {"ts": iso(w.index[brk[-1][0]]), "direction": brk[-1][1]} if brk else None,
        "retests_held": held,
        "retests_failed": failed,
    }


def zones(df: pd.DataFrame, atr_v: float, cfg: TechnicalConfig, timeframe: str,
          rules: MarketRules, now: datetime, extra: list | None = None) -> list[dict]:  # fmt: skip
    """Nearest zones on each side of the last close (up to `max_levels` per side). `extra`:
    more (price, family, label) candidates, e.g. anchored VWAPs and profile levels."""
    if len(df) < 2 * cfg.pivot_k + 1 or not np.isfinite(atr_v) or atr_v <= 0:
        return []
    cands = sorted(candidates(df, cfg, timeframe, rules, now) + list(extra or []))
    pad = cfg.zone_pad_atr * atr_v
    clusters: list[list[tuple[float, str, str]]] = []
    for cand in cands:
        if clusters and cand[0] - clusters[-1][0][0] <= cfg.level_tol_atr * atr_v:
            clusters[-1].append(cand)
        elif (clusters and cand[0] - pad <= clusters[-1][-1][0] + pad
              and cand[0] - clusters[-1][0][0] <= 2 * cfg.level_tol_atr * atr_v):  # fmt: skip
            clusters[-1].append(cand)  # padded zones would overlap; merge up to a width cap
        else:
            clusters.append([cand])
    last = float(df["close"].iloc[-1])
    out = []
    prev_hi = -np.inf
    for cl in clusters:
        prices = [p for p, _, _ in cl]
        lo, hi = min(prices) - cfg.zone_pad_atr * atr_v, max(prices) + cfg.zone_pad_atr * atr_v
        lo = max(lo, prev_hi + 1e-6 * atr_v)  # keep zones disjoint after the width cap
        prev_hi = hi
        side = "support" if hi < last else "resistance" if lo > last else "inside"
        fams = sorted({FAMILY[f] for _, f, _ in cl})
        mid = (lo + hi) / 2
        out.append({
            "low": lo, "high": hi, "mid": mid, "side": side,
            "distance_atr": (mid - last) / atr_v, "distance_pct": (mid / last - 1) * 100,
            "sources": [s for _, _, s in cl], "families": fams, "independent_families": len(fams),
            "dynamic": any(f in ("ma", "volume") for _, f, _ in cl),
            "invalidation": (f"a close below {lo:.6g}" if side == "support" else
                             f"a close above {hi:.6g}" if side == "resistance" else
                             "price is inside the zone"),
            **zone_history(df, lo, hi, atr_v, cfg),
        })  # fmt: skip
    near = sorted(out, key=lambda z: abs(z["distance_atr"]))
    pick = [z for z in near if z["side"] == "inside"]
    for side in ("support", "resistance"):
        pick += [z for z in near if z["side"] == side][: cfg.max_levels]
    return sorted(pick, key=lambda z: z["mid"])
