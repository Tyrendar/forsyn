"""Raw SVI fit of one expiry's smile in total variance, with arbitrage diagnostics.

w(k) = a + b (rho (k - m) + sqrt((k - m)^2 + sigma^2)),  w = IV^2 T,  k = ln(K/F)
(Gatheral 2004). Constraints: b >= 0, |rho| < 1, sigma > 0, a + b sigma sqrt(1 - rho^2) >= 0
(non-negative variance). Fitted by bounded least squares on IV errors from several starts
(deterministic grid); one outlier pass drops points with |IV error| > max(3 MAD, 2 vol
points) and refits.

Coverage required: at least MIN_POINTS strikes and quotes on both sides of the forward;
otherwise no fit is attempted (a curve through too few points is not evidence of a shape).
Diagnostics: RMSE and max error in IV, dropped points, the fitted k-range (anything outside is
extrapolation), Gatheral's density condition g(k) >= 0 on a grid (butterfly arbitrage) and,
across expiries, non-decreasing total variance at each k (calendar arbitrage). The fit never
replaces the quotes: both are returned side by side. Status: fitted (RMSE <= 5 vol points and
no butterfly arbitrage), rejected (parameters kept for diagnosis, not for use), not_fitted
(coverage too thin) or failed.
"""

import math

import numpy as np
from scipy.optimize import least_squares

MIN_POINTS = 5
MAX_RMSE = 0.05  # IV units: worse fits are rejected
VERSION = "svi-raw-1.0"


def w_svi(k, a, b, rho, m, s):
    return a + b * (rho * (k - m) + np.sqrt((k - m) ** 2 + s * s))


def g_density(k, a, b, rho, m, s):
    """Gatheral's g(k); g < 0 means negative risk-neutral density (butterfly arbitrage)."""
    w = w_svi(k, a, b, rho, m, s)
    root = np.sqrt((k - m) ** 2 + s * s)
    w1 = b * (rho + (k - m) / root)
    w2 = b * s * s / root**3
    return (1 - k * w1 / (2 * w)) ** 2 - w1 * w1 / 4 * (1 / w + 0.25) + w2 / 2


def _fit(k: np.ndarray, iv: np.ndarray, t: float):
    w = iv * iv * t
    best = None
    for rho0 in (-0.5, 0.0, 0.5):
        for s0 in (0.05, 0.2):
            x0 = [max(w.min() * 0.5, 1e-6), 0.1, rho0, 0.0, s0]

            def resid(x):
                wf = w_svi(k, *x)
                return np.sqrt(np.clip(wf, 1e-12, None) / t) - iv

            r = least_squares(
                resid,
                x0,
                bounds=([-1, 0, -0.999, -2, 1e-4], [1, 10, 0.999, 2, 3]),
                method="trf",
                max_nfev=2000,
            )
            a, b, rho, m, s = r.x
            if a + b * s * math.sqrt(1 - rho * rho) < 0:
                continue  # negative minimum variance
            if best is None or r.cost < best.cost:
                best = r
    return best


def fit(points: list[dict], t: float) -> dict:
    """`points`: [{k, iv}] of one expiry (quotes, never modified)."""
    k = np.array([p["k"] for p in points], dtype=float)
    iv = np.array([p["iv"] for p in points], dtype=float)
    if len(k) < MIN_POINTS or not (k.min() < 0 < k.max()):
        return {
            "status": "not_fitted",
            "version": VERSION,
            "reason": f"needs >= {MIN_POINTS} strikes on both sides of the forward "
            f"(have {len(k)}, k in [{k.min() if len(k) else 0:.3f}, "
            f"{k.max() if len(k) else 0:.3f}])",
        }
    keep = np.ones(len(k), dtype=bool)
    r = _fit(k, iv, t)
    if r is None:
        return {"status": "failed", "version": VERSION, "reason": "no admissible fit"}
    err = np.sqrt(np.clip(w_svi(k, *r.x), 1e-12, None) / t) - iv
    mad = np.median(np.abs(err - np.median(err)))
    out_mask = np.abs(err) > max(3 * 1.4826 * mad, 0.02)
    if out_mask.any() and (~out_mask).sum() >= MIN_POINTS:
        keep = ~out_mask
        r2 = _fit(k[keep], iv[keep], t)
        if r2 is not None:
            r = r2
    a, b, rho, m, s = (float(x) for x in r.x)
    fitted = np.sqrt(np.clip(w_svi(k, a, b, rho, m, s), 1e-12, None) / t)
    e = fitted[keep] - iv[keep]
    grid = np.linspace(k.min() - 0.1, k.max() + 0.1, 101)
    g = g_density(grid, a, b, rho, m, s)
    flags = []
    if not r.success:
        flags.append("optimizer_not_converged")
    rmse = float(np.sqrt(np.mean(e * e)))
    if rmse > MAX_RMSE:
        flags.append("poor_fit")
    if not (g >= -1e-9).all():
        flags.append("butterfly_arbitrage")
    return {
        # usable only when it fits and has no butterfly arbitrage; otherwise kept for diagnosis
        "status": "rejected" if {"poor_fit", "butterfly_arbitrage"} & set(flags) else "fitted",
        "version": VERSION,
        "params": {"a": a, "b": b, "rho": rho, "m": m, "sigma": s},
        "n_used": int(keep.sum()),
        "dropped": [points[i] for i in np.flatnonzero(~keep)],
        "rmse_iv": float(np.sqrt(np.mean(e * e))),
        "max_abs_iv_error": float(np.abs(e).max()),
        "fit_k_range": [float(k.min()), float(k.max())],
        "fitted_iv": [{"k": float(x), "iv": float(y)} for x, y in zip(k, fitted, strict=True)],
        "butterfly_ok": bool((g >= -1e-9).all()),
        "butterfly_min_g": float(g.min()),
        "flags": flags,
        "note": "values outside fit_k_range are extrapolation",
    }


def calendar_check(fits: list[tuple[float, dict]], n: int = 41) -> dict:
    """Total variance must not decrease with maturity at any k in the common fitted range."""
    ok = [(t, f) for t, f in sorted(fits, key=lambda x: x[0]) if f.get("status") == "fitted"]
    # rejected fits are not checked: they are not used
    if len(ok) < 2:
        return {"checked": False, "reason": "fewer than two fitted expiries"}
    lo = max(f["fit_k_range"][0] for _, f in ok)
    hi = min(f["fit_k_range"][1] for _, f in ok)
    if lo >= hi:
        return {"checked": False, "reason": "fitted k-ranges do not overlap"}
    grid = np.linspace(lo, hi, n)
    viol = []
    for (t1, f1), (t2, f2) in zip(ok, ok[1:], strict=False):
        w1 = w_svi(grid, *f1["params"].values())
        w2 = w_svi(grid, *f2["params"].values())
        if (w2 < w1 - 1e-9).any():
            viol.append({"T1": t1, "T2": t2, "max_drop": float((w1 - w2).max())})
    return {"checked": True, "k_range": [float(lo), float(hi)], "ok": not viol, "violations": viol}
