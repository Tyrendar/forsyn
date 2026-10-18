"""Locked-session statistics for markets with price limits (or single-quote reference series).

A locked session trades at one price (high == low). Up/down is the close vs the previous close.
For a holder, a locked-down session means sellers queue without buyers: the position cannot be
exited that day."""

import numpy as np
import pandas as pd

from app.quant import stats as qs


def _longest(flags: np.ndarray, index: pd.Index) -> tuple[int, str | None]:
    best, end, run = 0, None, 0
    for i, f in enumerate(flags):
        run = run + 1 if f else 0
        if run > best:
            best, end = run, str(index[i].date())
    return best, end


def lock_stats(df: pd.DataFrame, recent: int = 250) -> dict:
    c, h, lo = (df[k].to_numpy(dtype=float) for k in ("close", "high", "low"))
    n = len(c)
    locked = h == lo
    prev = np.r_[np.nan, c[:-1]]
    up, down = locked & (c > prev), locked & (c < prev)
    longest_up, up_end = _longest(up, df.index)
    longest_down, down_end = _longest(down, df.index)
    # P(locked down tomorrow | locked down today): over days that have a next session.
    k = int((down[:-1] & down[1:]).sum())
    m = int(down[:-1].sum())
    cur, run = "not locked", 0
    if n and locked[-1]:
        flag = up if up[-1] else down if down[-1] else locked
        cur = "locked up" if up[-1] else "locked down" if down[-1] else "locked (unchanged)"
        while run < n and flag[n - 1 - run]:
            run += 1
    return {
        "n": n,
        "locked_share": float(locked.mean()) if n else None,
        "up_share": float(up.mean()) if n else None,
        "down_share": float(down.mean()) if n else None,
        "recent_n": min(recent, n),
        "recent_locked_share": float(locked[-recent:].mean()) if n else None,
        "longest_up": longest_up, "longest_up_end": up_end,
        "longest_down": longest_down, "longest_down_end": down_end,
        "p_down_after_down": k / m if m else None,
        "p_down_after_down_ci95": qs.wilson(k, m),
        "down_after_down_n": m,
        "current": cur, "current_streak": run,
    }  # fmt: skip
