"""Conditional studies: what happened after past bars that were in the same state as today.

The state of every bar is built only from data up to that bar's close (no look-ahead). Outcomes
are measured on later bars, and only for past bars whose whole outcome window is already known.
Overlapping windows are thinned to non-overlapping samples, so `n` counts independent outcomes.
Results describe the past; they are not forecasts.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.quant import stats as qs

MIN_N = 30  # below this many independent samples a result is flagged as a small sample


def state_features(df: pd.DataFrame, year_bars: int = 252, locks: bool = False) -> pd.DataFrame:
    """Categorical state per bar from data up to its close; None where not yet known.

    Columns in priority order (the last ones are dropped first when matches are scarce)."""
    c, h = df["close"], df["high"]
    s200, rsi = ind.sma(c, 200), ind.rsi(c, 14)
    hi52 = h.rolling(year_bars, min_periods=year_bars).max()
    prior20 = h.shift(1).rolling(20, min_periods=20).max()
    brk = (c > prior20).astype(float).where(prior20.notna()).rolling(5, min_periods=5).max()
    dist = c / hi52 - 1

    def cat(known: pd.Series, values: np.ndarray) -> pd.Series:
        return pd.Series(np.where(known, values, None), index=df.index, dtype=object)

    out = {
        "regime": cat(s200.notna(), np.where(c > s200, "above SMA200", "at/below SMA200")),
        "rsi": cat(
            rsi.notna(),
            np.select([rsi < 30, rsi > 70], ["RSI<30", "RSI>70"], "RSI 30-70"),
        ),
        "high52": cat(
            hi52.notna(),
            np.select(
                [dist >= -0.05, dist >= -0.20],
                ["within 5% of 52w high", "5-20% below 52w high"],
                ">20% below 52w high",
            ),
        ),
        "breakout": cat(
            brk.notna(), np.where(brk > 0, "20-bar breakout in last 5 bars", "no recent breakout")
        ),
    }
    if locks:
        out["lock"] = pd.Series(lock_state(df), index=df.index, dtype=object)
    return pd.DataFrame(out)


def lock_state(df: pd.DataFrame) -> list[str]:
    """'not locked', 'locked up 1', 'locked up 2+', 'locked down 1', 'locked down 2+'.

    A locked session trades at one price (high == low); its direction is the close vs the
    previous close."""
    c, h, lo = (df[k].to_numpy(dtype=float) for k in ("close", "high", "low"))
    out, run, prev = [], 0, ""
    for i in range(len(c)):
        d = ""
        if i and h[i] == lo[i] and c[i] != c[i - 1]:
            d = "up" if c[i] > c[i - 1] else "down"
        run = run + 1 if d and d == prev else (1 if d else 0)
        prev = d
        out.append(f"locked {d} {'2+' if run >= 2 else '1'}" if d else "not locked")
    return out


def thin(idx: np.ndarray, gap: int) -> np.ndarray:
    """Greedy non-overlapping subset: each kept index is at least `gap` after the previous."""
    kept, last = [], -(10**9)
    for i in idx:
        if i - last >= gap:
            kept.append(i)
            last = i
    return np.array(kept, dtype=int)


def similar_state(
    df: pd.DataFrame, year_bars: int = 252, locks: bool = False, gap: int = 20,
    min_n: int = MIN_N,
) -> dict:  # fmt: skip
    """Past bars in the same state as the last bar. Features are dropped from the end of the
    priority list until at least `min_n` non-overlapping matches (spaced `gap` bars, with a
    complete `gap`-bar outcome window) exist, or only one feature is left."""
    f = state_features(df, year_bars, locks)
    now = f.iloc[-1]
    used = [k for k in f.columns if now[k] is not None]
    unknown = [k for k in f.columns if now[k] is None]
    dropped: list[str] = []
    n = len(df)
    eligible = np.arange(n) < n - gap  # outcome window complete, current bar excluded
    while True:
        mask = eligible.copy()
        for k in used:
            mask &= (f[k] == now[k]).to_numpy()
        n_ind = len(thin(np.flatnonzero(mask), gap))
        if n_ind >= min_n or len(used) <= 1:
            break
        dropped.append(used.pop())
    return {
        "mask": pd.Series(mask, index=df.index),
        "state": {k: now[k] for k in f.columns},
        "used": used,
        "dropped": dropped,
        "unknown": unknown,
        "as_of": df.index[-1],
    }


def forward_returns(
    df: pd.DataFrame, mask: pd.Series, horizons=(5, 10, 20), min_n: int = MIN_N,
    n_boot: int = 2000, seed: int = 0,
) -> list[dict]:  # fmt: skip
    """Close-to-close returns `h` bars after each matched bar, on non-overlapping samples, with
    the same statistics over all past bars as a baseline."""
    c = df["close"].to_numpy(dtype=float)
    n, out = len(c), []
    rng = np.random.default_rng(seed)
    for hz in horizons:
        fwd = np.full(n, np.nan)
        fwd[: n - hz] = c[hz:] / c[: n - hz] - 1
        known = np.isfinite(fwd)
        m = mask.to_numpy() & known
        idx = thin(np.flatnonzero(m), hz)
        base = fwd[thin(np.flatnonzero(known), hz)]
        x = fwd[idx]
        row = {
            "horizon": hz, "n": len(x), "n_overlapping": int(m.sum()),
            "baseline_n": len(base),
            "baseline_mean": float(base.mean()) if len(base) else None,
            "baseline_positive": float((base > 0).mean()) if len(base) else None,
            "small_sample": len(x) < min_n,
        }  # fmt: skip
        if len(x):
            boot = rng.choice(x, size=(n_boot, len(x))).mean(axis=1) if len(x) >= 2 else None
            row |= {
                "median": float(np.median(x)), "mean": float(x.mean()),
                "positive": float((x > 0).mean()),
                "p10": float(np.quantile(x, 0.10)), "p90": float(np.quantile(x, 0.90)),
                "mean_ci95": (float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)))
                if boot is not None else None,
            }  # fmt: skip
        out.append(row)
    return out


def hit_rates(
    df: pd.DataFrame, mask: pd.Series, ks=(1, 2, 3), horizon: int = 20,
    direction: str = "long", skip_locked: bool = False, min_n: int = MIN_N,
) -> list[dict]:  # fmt: skip
    """How often +k ATR was reached before -k ATR (for shorts the mirror) within `horizon` bars.

    Signal at a matched bar's close; entry at the next bar's open, with ATR(14) known at the
    signal. Locked sessions (high == low) are not executable when `skip_locked`: no entry and no
    touch counts on them. A bar touching both levels counts as a stop (the worse case, since the
    intraday order is unknown). Trades do not overlap: the next one starts after the previous
    exit. Windows that are not complete yet are left out."""
    o, h, lo = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low"))
    atr = ind.atr(df["high"], df["low"], df["close"], 14).to_numpy(dtype=float)
    locked = (h == lo) if skip_locked else np.zeros(len(o), dtype=bool)
    sign = 1 if direction == "long" else -1
    n = len(o)
    cand = np.flatnonzero(mask.to_numpy() & np.isfinite(atr) & (atr > 0))
    out = []
    for k in ks:
        counts = {"target": 0, "stop": 0, "timeout": 0}
        unexec, free_from = 0, 0
        for t in cand:
            e = t + 1
            if t < free_from or e + horizon > n:
                continue
            if locked[e]:
                unexec += 1
                continue
            tgt, stp = o[e] + sign * k * atr[t], o[e] - sign * k * atr[t]
            res, j = "timeout", e + horizon - 1
            for i in range(e, e + horizon):
                if locked[i]:
                    continue
                up, dn = h[i] >= max(tgt, stp), lo[i] <= min(tgt, stp)
                hit_t, hit_s = (up, dn) if sign > 0 else (dn, up)
                if hit_s or hit_t:
                    res, j = ("stop" if hit_s else "target"), i
                    break
            counts[res] += 1
            free_from = j + 1
        tot = sum(counts.values())
        out.append(
            {
                "k": k, "n": tot, **counts, "unexecutable_entries": unexec,
                "p_target": counts["target"] / tot if tot else None,
                "p_target_ci95": qs.wilson(counts["target"], tot),
                "small_sample": tot < min_n,
            }
        )  # fmt: skip
    return out


def hit_rate_study(
    df: pd.DataFrame, year_bars: int = 252, locks: bool = False, direction: str = "long",
    ks=(1, 2, 3), horizon: int = 20, skip_locked: bool = False,
) -> dict:  # fmt: skip
    """Entry point for callers such as the trade planner: state matching plus hit rates."""
    st = similar_state(df, year_bars, locks, gap=horizon)
    return {**st, "results": hit_rates(df, st["mask"], ks, horizon, direction, skip_locked)}
