"""Cycles, seasonality and swing/trend durations, each with an out-of-sample stability check.

- Return autocorrelation, lags 1-10, with the +-1.96/sqrt(n) band and the Ljung-Box test.
- Periodogram of standardized log returns: the dominant period between `cycle_min_period` and
  n/4 bars, with Fisher's g test against white noise. STABLE only when the dominant period is
  significant in both halves of the history and the two periods agree within 20%.
- Hilbert phase of the dominant cycle: only for a stable cycle. The band-pass filter is
  zero-phase (it uses later bars inside the window), so the phase at the last bar is
  RETROSPECTIVE and edge-affected, never a real-time signal.
- Seasonality: mean return by weekday and month (daily bars) or hour (intraday, exchange time).
  A group is an effect only when its Welch t-test vs the other remaining groups passes the
  Bonferroni-corrected `seasonality_alpha` in the first half (tested step-wise, strongest first)
  AND keeps its sign in the second half.
- Post-closure effect (session markets, daily bars): returns after closures longer than the usual
  weekend vs other returns. Expiry effects: unavailable (no expiry calendar).
- Durations: bars per confirmed swing leg (up and down) and per trend-label run.
Results describe the past; a stable pattern here is still not a validated forecast.
"""

import numpy as np
import pandas as pd
from scipy import signal, stats

from app.analysis.config import TechnicalConfig
from app.analysis.markets import MarketRules
from app.analysis.regime import trend_labels


def autocorrelation(r: pd.Series, lags: int = 10) -> dict:
    x = r.dropna().to_numpy()
    n = len(x)
    if n < 4 * lags:
        return {"available": False, "reason": f"needs {4 * lags} returns"}
    x = x - x.mean()
    den = (x * x).sum()
    rho = [float((x[k:] * x[:-k]).sum() / den) for k in range(1, lags + 1)]
    q = n * (n + 2) * sum(p * p / (n - k) for k, p in enumerate(rho, start=1))
    band = 1.96 / np.sqrt(n)
    return {"available": True, "n": n, "rho": rho, "band95": band,
            "significant_lags": [k for k, p in enumerate(rho, start=1) if abs(p) > band],
            "ljung_box_q": q, "ljung_box_p": float(stats.chi2.sf(q, lags))}  # fmt: skip


def dominant_period(x: np.ndarray, min_period: int) -> dict | None:
    n = len(x)
    if n < 8 * min_period:
        return None
    z = (x - x.mean()) / (x.std() or 1.0)
    f, p = signal.periodogram(z, detrend="linear")
    keep = (f > 0) & (1 / np.where(f > 0, f, np.inf) >= min_period) & (
        1 / np.where(f > 0, f, np.inf) <= n / 4
    )  # fmt: skip
    if not keep.any():
        return None
    pos = p[f > 0]
    m = len(pos)
    i = int(np.argmax(np.where(keep, p, -1)))
    g = p[i] / pos.sum()
    pval = min(1.0, m * (1 - g) ** (m - 1))  # Fisher's g, first-term approximation
    return {"period": float(1 / f[i]), "share_of_power": float(g), "fisher_p": float(pval)}


def _phase(x: np.ndarray, period: float) -> float | None:
    w = int(min(len(x), round(6 * period)))
    if w < 3 * period:
        return None
    y = signal.detrend(x[-w:])
    lo, hi = 1 / (period * 1.3), min(0.49, 1 / (period * 0.7))
    b, a = signal.butter(2, [lo * 2, hi * 2], btype="band")
    try:
        band = signal.filtfilt(b, a, y)
    except ValueError:
        return None
    return float(np.angle(signal.hilbert(band))[-1])


def _groups(r: pd.Series, keys: pd.Index, alpha: float) -> dict:
    """Step-wise: test every remaining group against the other remaining groups (first half);
    take the most significant; if it passes Bonferroni, record it, remove it and repeat. This
    keeps one real effect from making every other group look different. An effect also needs the
    same sign in the second half."""
    df = pd.DataFrame({"r": r.to_numpy(), "g": np.asarray(keys)}).dropna()
    half = len(df) // 2
    first, second = df.iloc[:half], df.iloc[half:]
    groups = sorted(df["g"].unique())
    bonf = alpha / max(len(groups), 1)

    def test(g, pool: list) -> dict | None:
        a = first[first.g == g].r
        b = first[(first.g != g) & first.g.isin(pool)].r
        c = second[second.g == g].r
        d = second[(second.g != g) & second.g.isin(pool)].r
        if len(a) < 10 or len(c) < 10 or len(b) < 10 or len(d) < 10:
            return None
        p = float(stats.ttest_ind(a, b, equal_var=False).pvalue)
        return {"group": str(g), "mean_first_half": float(a.mean()),
                "mean_second_half": float(c.mean()), "p_first_half": p,
                "n_first": len(a), "n_second": len(c),
                "same_sign_second_half": bool(np.sign(a.mean() - b.mean())
                                              == np.sign(c.mean() - d.mean()))}  # fmt: skip

    rows = [x for g in groups if (x := test(g, groups))]
    pool, effects = list(groups), []
    while len(pool) > 2:
        cand = [x for g in pool if (x := test(g, pool))]
        if not cand:
            break
        best = min(cand, key=lambda x: x["p_first_half"])
        if best["p_first_half"] >= bonf:
            break
        if best["same_sign_second_half"]:
            effects.append(best)
        pool.remove(next(g for g in pool if str(g) == best["group"]))
    return {"bonferroni_alpha": bonf, "groups": rows, "effects": effects}


def _durations(seq: list, pos: dict, labels: pd.Series) -> dict:
    legs = {"up": [], "down": []}
    for a, b in zip(seq, seq[1:], strict=False):
        legs["up" if b.price > a.price else "down"].append(pos[b.ts] - pos[a.ts])
    runs: dict[str, list[int]] = {}
    lab = labels.dropna()
    if len(lab):
        grp = (lab != lab.shift()).cumsum()
        for _, s in lab.groupby(grp):
            runs.setdefault(s.iloc[0], []).append(len(s))

    def q(v: list[int]) -> dict | None:
        return ({"n": len(v), "median": float(np.median(v)), "p25": float(np.percentile(v, 25)),
                 "p75": float(np.percentile(v, 75))} if v else None)  # fmt: skip

    return {"swing_legs": {k: q(v) for k, v in legs.items()},
            "trend_label_runs": {k: q(v) for k, v in runs.items()}}  # fmt: skip


def cycle_report(df: pd.DataFrame, cfg: TechnicalConfig, rules: MarketRules, timeframe: str,
                 seq: list) -> dict:  # fmt: skip
    r = np.log(df["close"] / df["close"].shift(1))
    out: dict = {"autocorrelation": autocorrelation(r)}
    x = r.dropna().to_numpy()
    full = dominant_period(x, cfg.cycle_min_period)
    h1 = dominant_period(x[: len(x) // 2], cfg.cycle_min_period)
    h2 = dominant_period(x[len(x) // 2 :], cfg.cycle_min_period)
    a = cfg.seasonality_alpha
    stable = bool(
        full and h1 and h2 and h1["fisher_p"] < a and h2["fisher_p"] < a
        and abs(h1["period"] - h2["period"]) <= 0.2 * full["period"]
    )  # fmt: skip
    out["cycle"] = {
        "dominant": full, "first_half": h1, "second_half": h2, "stable": stable,
        "phase_radians": _phase(np.log(df["close"].to_numpy()), full["period"])
        if stable and full else None,
        "phase_note": "retrospective (zero-phase filter, edge-affected); only for stable cycles",
    }  # fmt: skip
    local = df.index.tz_convert(rules.timezone)
    seas = {}
    if timeframe in ("1h", "4h"):
        seas["hour"] = _groups(r, pd.Index(local.hour), a)
    else:
        seas["weekday"] = _groups(r, pd.Index(local.day_name()), a)
        seas["month"] = _groups(r, pd.Index(local.month_name()), a)
    out["seasonality"] = seas
    if timeframe == "1d" and not rules.continuous and len(df) > 60:
        gap = pd.Series(local.date, index=df.index).diff().dt.days
        usual = gap.mode().iloc[0] if gap.notna().any() else 1
        long_ = gap > max(usual, 3)
        a_, b_ = r[long_].dropna(), r[~long_].dropna()
        out["post_closure"] = (
            {"n_after_long_closures": len(a_), "mean_after": float(a_.mean()),
             "mean_other": float(b_.mean()),
             "welch_p": float(stats.ttest_ind(a_, b_, equal_var=False).pvalue)}
            if len(a_) >= 10 else {"available": False, "reason": "fewer than 10 long closures"}
        )  # fmt: skip
    out["expiry_effects"] = {"available": False, "reason": "no expiry calendar in the data"}
    pos = {t: i for i, t in enumerate(df.index)}
    out["durations"] = _durations(seq, pos, trend_labels(df, cfg))
    out["note"] = "Describes the past; a stable effect here is not a validated forecast."
    return out
