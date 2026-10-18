"""Volatility forecasts from log returns: EWMA (RiskMetrics) and, when it fits robustly,
GARCH(1,1). Forecasts are one-sigma sizes of the log return over the next h sessions."""

import numpy as np
import pandas as pd
from scipy import optimize
from scipy.signal import lfilter


def ewma_variance(r: np.ndarray, lam: float = 0.94, seed_n: int = 30) -> np.ndarray:
    """v[t] = variance forecast for r[t] made with returns up to r[t-1]; v[len(r)] is the next
    session's forecast. Seeded with the sample variance of the first `seed_n` returns."""
    v = np.empty(len(r) + 1)
    v[0] = np.var(r[:seed_n], ddof=1)
    for t in range(len(r)):
        v[t + 1] = lam * v[t] + (1 - lam) * r[t] ** 2
    return v


def _garch_var(p: np.ndarray, e2: np.ndarray, v0: float) -> np.ndarray:
    w, a, b = p
    x = w + a * e2[:-1]
    return np.r_[v0, lfilter([1.0], [1.0, -b], x, zi=[b * v0])[0]]


def garch11(r: np.ndarray, min_obs: int = 500) -> dict:
    """Gaussian GARCH(1,1) by maximum likelihood on demeaned returns (scaled to percent).

    Returns {"ok": False, "reason": ...} when the fit is not trustworthy."""
    if len(r) < min_obs:
        return {"ok": False, "reason": f"needs >= {min_obs} returns, have {len(r)}"}
    e = (r - r.mean()) * 100
    e2, v0 = e**2, float(np.var(e, ddof=1))

    def nll(p):
        v = _garch_var(p, e2, v0)
        if not np.all(np.isfinite(v)) or np.any(v <= 0):
            return 1e12
        return 0.5 * np.sum(np.log(v) + e2 / v)

    cons = [{"type": "ineq", "fun": lambda p: 0.999 - p[1] - p[2]}]
    best = None
    for a0, b0 in ((0.05, 0.90), (0.10, 0.80), (0.20, 0.60)):
        res = optimize.minimize(
            nll, [v0 * (1 - a0 - b0), a0, b0], method="SLSQP", constraints=cons,
            bounds=[(1e-8, None), (0.0, 1.0), (0.0, 1.0)],
        )  # fmt: skip
        if res.success and (best is None or res.fun < best.fun):
            best = res
    if best is None:
        return {"ok": False, "reason": "optimizer did not converge"}
    w, a, b = best.x
    pers = a + b
    if pers >= 0.998 or a < 1e-4:
        return {"ok": False, "reason": f"degenerate fit (alpha {a:.3g}, persistence {pers:.3g})"}
    v = _garch_var(best.x, e2, v0)
    nxt = w + a * e2[-1] + b * v[-1]
    return {"ok": True, "omega": w / 1e4, "alpha": a, "beta": b, "persistence": pers,
            "long_run_var": w / (1 - pers) / 1e4, "next_var": nxt / 1e4, "n": len(r)}  # fmt: skip


def garch_horizon_var(g: dict, h: int) -> float:
    """Sum of the per-session variance forecasts over the next h sessions."""
    k = np.arange(h)
    return float(
        np.sum(g["long_run_var"] + g["persistence"] ** k * (g["next_var"] - g["long_run_var"]))
    )


def vol_forecast(
    close: pd.Series, horizons=(1, 5, 20), lam: float = 0.94, year_bars: int = 252,
    garch_window: int = 2000,
) -> dict | None:  # fmt: skip
    r = np.log(close / close.shift(1)).dropna().to_numpy(dtype=float)
    if len(r) < 60:
        return None
    v = ewma_variance(r, lam)
    sd_next = float(np.sqrt(v[-1]))
    # Calibration: share of past sessions (after the seed) beyond the forecast 95% band.
    tail = np.abs(r[30:]) > 1.96 * np.sqrt(v[30:-1])
    g = garch11(r[-garch_window:])
    out = {
        "n": len(r),
        "lam": lam,
        "ewma": {h: sd_next * np.sqrt(h) for h in horizons},
        "realized_20": float(np.std(r[-20:], ddof=1)),
        "realized_year": float(np.std(r[-year_bars:], ddof=1)),
        "year_bars": min(year_bars, len(r)),
        "band_breach": float(tail.mean()),
        "band_n": int(len(tail)),
        "garch": g,
    }
    if g["ok"]:
        out["garch_h"] = {h: float(np.sqrt(garch_horizon_var(g, h))) for h in horizons}
    return out
