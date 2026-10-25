"""Black-76 for European options on a futures or forward price F.

    C = e^{-rT} [F N(d1) - K N(d2)],  P = e^{-rT} [K N(-d2) - F N(-d1)],
    d1 = (ln(F/K) + sigma^2 T / 2) / (sigma sqrt T),  d2 = d1 - sigma sqrt T.

This is BSM with S = F and q = r (the forward of a futures price is the futures price itself),
so pricing, the degenerate cases and most Greeks come from `bsm` with q = r. Two differ:
- delta and gamma are with respect to F (what `bsm` returns for S = F);
- rho holds F fixed: dV/dr = -T V. BSM's rho holds S fixed while q moves with r here, so it
  is replaced by rho + epsilon (= -T V); epsilon is dropped (there is no dividend yield).
Put-call parity on forwards: C - P = e^{-rT} (F - K).
"""

import math

from app.derivatives import bsm

MODEL = "black-76"
VERSION = "black76-1.0"


def price(F: float, K: float, T: float, r: float, sigma: float, right: str) -> bsm.Price:
    return bsm.price(F, K, T, r, r, sigma, right)


def bounds(F: float, K: float, T: float, r: float, right: str) -> tuple[float, float]:
    return bsm.bounds(F, K, T, r, r, right)


def greeks(F: float, K: float, T: float, r: float, sigma: float, right: str) -> dict:
    g = bsm.greeks(F, K, T, r, r, sigma, right)
    if g["defined"]:
        g["rho"] = g["rho"] + g["epsilon"]
        g["rho_pct"] = g["rho"] / 100
    g["epsilon"] = None
    g["vera"] = None  # cross-derivative under BSM's rate convention; not re-derived here
    return g


def parity_gap(call: float, put: float, F: float, K: float, T: float, r: float) -> float:
    """(C - P) - e^{-rT} (F - K); zero for consistent European prices on a forward."""
    return (call - put) - math.exp(-r * T) * (F - K)
