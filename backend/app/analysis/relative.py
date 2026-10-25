"""Relative strength vs a benchmark, on common dates only (no forward-filling across gaps).

Both series are loaded the same way (adjusted where the market supports it), aligned on shared
bar dates, and compared through:
- the ratio line (instrument / benchmark, 100 at the window start), its 20/60/120-bar change
  (relative momentum) and its position vs its 50-bar average;
- leadership: "leader" when the ratio is above its 50-bar average and up over 60 bars,
  "laggard" when below and down, otherwise "mixed" (rule labels);
- beta and downside beta (benchmark returns < 0) of log returns over the last 250 common bars;
- volatility ratio (60 bars) and the change in correlation (last 60 vs the 250 before, with a
  Fisher z test);
- cross-asset confirmation: whether the benchmark's own trend label points the same way.
Sector/peer comparisons and market breadth are unavailable (no sector data or full-universe
sync).
"""

import numpy as np
import pandas as pd
from scipy import stats

from app.analysis import structure as st


def _beta(a: pd.Series, b: pd.Series) -> float | None:
    if len(a) < 30 or b.var() == 0:
        return None
    return float(np.cov(a, b, ddof=1)[0, 1] / b.var(ddof=1))


def relative_report(df: pd.DataFrame, bench: pd.DataFrame | None,
                    bench_name: str | None) -> dict:  # fmt: skip
    if bench is None:
        return {"availability": "unavailable", "reason": bench_name or "no benchmark"}
    j = pd.concat([df["close"], bench["close"]], axis=1, join="inner", keys=["a", "b"]).dropna()
    if len(j) < 130:
        return {"availability": "insufficient", "reason": f"only {len(j)} common bars"}
    ratio = j["a"] / j["b"]
    w = ratio.iloc[-250:]
    line = 100 * w / w.iloc[0]
    sma = ratio.rolling(50).mean()
    ch = {f"{n}": float(100 * (ratio.iloc[-1] / ratio.iloc[-1 - n] - 1)) for n in (20, 60, 120)}
    above = ratio.iloc[-1] > sma.iloc[-1]
    lead = ("leader" if above and ch["60"] > 0 else "laggard" if not above and ch["60"] < 0
            else "mixed")  # fmt: skip
    ra, rb = (np.log(j[k] / j[k].shift(1)).dropna() for k in ("a", "b"))
    ra, rb = ra.iloc[-250:], rb.iloc[-250:]
    down = rb < 0
    c_now, c_before = ra.iloc[-60:].corr(rb.iloc[-60:]), ra.iloc[:-60].corr(rb.iloc[:-60])
    n1, n2 = 60, len(ra) - 60
    z = (np.arctanh(c_now) - np.arctanh(c_before)) / np.sqrt(1 / (n1 - 3) + 1 / max(n2 - 3, 1))
    bt = st.trend_state(bench)
    own = st.trend_state(df)
    same = {own.label, bt.label} <= {"uptrend"} or {own.label, bt.label} <= {"downtrend"}
    return {
        "availability": "available", "benchmark": bench_name, "common_bars": len(j),
        "ratio_now": float(line.iloc[-1]), "ratio_vs_sma50": "above" if above else "below",
        "relative_momentum_pct": ch, "leadership": lead,
        "beta": _beta(ra, rb), "downside_beta": _beta(ra[down], rb[down]),
        "vol_ratio_60": float(ra.iloc[-60:].std() / rb.iloc[-60:].std()),
        "correlation_last_60": float(c_now), "correlation_prior": float(c_before),
        "correlation_change_p": float(2 * stats.norm.sf(abs(z))),
        "benchmark_trend": bt.label,
        "cross_asset": "confirms" if same else "does not confirm",
        "sector_peers": "unavailable (no sector data)",
    }  # fmt: skip
