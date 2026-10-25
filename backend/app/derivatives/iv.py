"""Implied volatility by inverting Black-Scholes-Merton (or, for American exercise, a lattice).

The BSM price is strictly increasing in sigma for T > 0, so the root is unique when it exists.
Steps: validate inputs; check the price against the no-arbitrage bounds (below the lower bound
or at/above the upper bound: no solution); treat a price within `tol_price` of the lower bound
as having no identifiable extrinsic value; then bracket [SIGMA_MIN, SIGMA_MAX] and solve with
Brent's method (bracketed, so it cannot diverge). No value is returned without convergence.
"""

import math

import numpy as np
from scipy.optimize import brentq

from app.derivatives import bsm, trees

SIGMA_MIN, SIGMA_MAX = 1e-4, 10.0
RTOL = 4 * np.finfo(float).eps  # the smallest relative tolerance brentq accepts
PLAUSIBLE = (0.01, 3.0)  # outside: returned, but flagged as implausible


def implied_vol(px: float, S: float, K: float, T: float, r: float, q: float, right: str,
                tol: float = 1e-10, tol_price: float | None = None) -> dict:  # fmt: skip
    out = {"iv": None, "method": "brent", "tolerance": tol, "iterations": 0, "residual": None,
           "flags": []}  # fmt: skip
    try:
        bsm.validate(S, K, max(T, 0.0), r, q, 0.0, right)
    except bsm.InvalidInput as exc:
        return out | {"status": "invalid_input", "reason": str(exc)}
    if not isinstance(px, int | float) or not math.isfinite(px) or px <= 0:
        return out | {"status": "invalid_input", "reason": "price must be positive and finite"}
    if T <= 0:
        return out | {"status": "expired", "reason": "no time value at expiry"}
    lo, hi = bsm.bounds(S, K, T, r, q, right)
    tol_price = tol_price if tol_price is not None else max(1e-12, 1e-9 * max(S, K))
    if px < lo - tol_price:
        return out | {"status": "below_lower_bound", "reason": f"price {px:.6g} is below the "
                      f"no-arbitrage lower bound {lo:.6g}", "bound": lo}  # fmt: skip
    if px >= hi - tol_price:
        return out | {"status": "above_upper_bound", "reason": f"price {px:.6g} is at or above "
                      f"the upper bound {hi:.6g}", "bound": hi}  # fmt: skip
    if px - lo <= tol_price:
        why = "price equals the lower bound: volatility is not identifiable"
        return out | {"status": "no_extrinsic_value", "reason": why}

    def f(s: float) -> float:
        return bsm.price(S, K, T, r, q, s, right).price - px

    f_lo, f_hi = f(SIGMA_MIN), f(SIGMA_MAX)
    if f_lo > 0:
        return out | {"status": "below_min_vol", "reason": f"price implies sigma < {SIGMA_MIN}"}
    if f_hi < 0:
        return out | {"status": "above_max_vol", "reason": f"price implies sigma > {SIGMA_MAX}"}
    try:
        root, info = brentq(f, SIGMA_MIN, SIGMA_MAX, xtol=tol, rtol=RTOL, maxiter=200,
                            full_output=True)  # fmt: skip
    except (RuntimeError, ValueError) as exc:
        return out | {"status": "not_converged", "reason": str(exc)}
    if not info.converged:
        return out | {"status": "not_converged", "iterations": info.iterations,
                      "reason": info.flag}  # fmt: skip
    res = f(root)
    flags = []
    if not PLAUSIBLE[0] <= root <= PLAUSIBLE[1]:
        flags.append("implausible_level")
    vega = bsm.greeks(S, K, T, r, q, root, right)["vega"]
    if vega is not None and vega * 0.01 < 10 * tol_price:
        flags.append("low_vega")  # a tiny price change moves the IV a lot
    return out | {"status": "converged", "iv": root, "iterations": info.iterations,
                  "residual": res, "flags": flags}  # fmt: skip


def implied_vol_lattice(px: float, S: float, K: float, T: float, r: float, q: float, right: str,
                        steps: int = 200, tol: float = 1e-6) -> dict:  # fmt: skip
    """IV of an American option by inverting a CRR lattice (early exercise allowed).

    Bounds: lower max(intrinsic, European lower bound), upper S (call) or K (put). The
    lattice value is monotone in sigma up to discretization noise, so the tolerance is
    looser than for BSM; the lattice cannot run below sigma ~ |r - q| sqrt(dt).
    """
    out = {"iv": None, "method": f"brent on crr lattice ({steps} steps)", "tolerance": tol,
           "iterations": 0, "residual": None, "flags": []}  # fmt: skip
    try:
        bsm.validate(S, K, max(T, 0.0), r, q, 0.0, right)
    except bsm.InvalidInput as exc:
        return out | {"status": "invalid_input", "reason": str(exc)}
    if not isinstance(px, int | float) or not math.isfinite(px) or px <= 0:
        return out | {"status": "invalid_input", "reason": "price must be positive and finite"}
    if T <= 0:
        return out | {"status": "expired", "reason": "no time value at expiry"}
    lo = max(bsm.intrinsic(S, K, right), bsm.bounds(S, K, T, r, q, right)[0])
    hi = S if right == "call" else K
    tol_price = max(1e-12, 1e-9 * max(S, K))
    if px < lo - tol_price:
        return out | {"status": "below_lower_bound", "bound": lo,
                      "reason": f"price {px:.6g} is below the lower bound {lo:.6g}"}  # fmt: skip
    if px >= hi - tol_price:
        why = f"price {px:.6g} is at or above the upper bound {hi:.6g}"
        return out | {"status": "above_upper_bound", "bound": hi, "reason": why}
    if px - lo <= tol_price:
        why = "price equals the lower bound: volatility is not identifiable"
        return out | {"status": "no_extrinsic_value", "reason": why}
    s_min = max(SIGMA_MIN, 1.5 * abs(r - q) * math.sqrt(T / steps))

    def f(s: float) -> float:
        return trees.value(S, K, T, r, q, s, right, steps=steps) - px

    f_lo, f_hi = f(s_min), f(SIGMA_MAX)
    if f_lo > 0:
        return out | {"status": "below_min_vol", "reason": f"price implies sigma < {s_min:.3g}"}
    if f_hi < 0:
        return out | {"status": "above_max_vol", "reason": f"price implies sigma > {SIGMA_MAX}"}
    try:
        root, info = brentq(f, s_min, SIGMA_MAX, xtol=tol, maxiter=100, full_output=True)
    except (RuntimeError, ValueError) as exc:
        return out | {"status": "not_converged", "reason": str(exc)}
    if not info.converged:
        return out | {"status": "not_converged", "iterations": info.iterations,
                      "reason": info.flag}  # fmt: skip
    flags = [] if PLAUSIBLE[0] <= root <= PLAUSIBLE[1] else ["implausible_level"]
    return out | {"status": "converged", "iv": root, "iterations": info.iterations,
                  "residual": f(root), "flags": flags}  # fmt: skip
