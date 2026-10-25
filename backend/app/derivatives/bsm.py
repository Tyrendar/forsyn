"""Black-Scholes-Merton for European options with a continuous dividend yield.

Inputs: spot S > 0, strike K > 0, time to expiry T >= 0 in years (ACT/365F by the caller),
continuously compounded rate r and dividend yield q, volatility sigma >= 0 (annualized).

    d1 = (ln(S/K) + (r - q + sigma^2/2) T) / (sigma sqrt T),  d2 = d1 - sigma sqrt T
    C = S e^{-qT} N(d1) - K e^{-rT} N(d2),  P = K e^{-rT} N(-d2) - S e^{-qT} N(-d1)

N is scipy.special.ndtr (accurate in both tails). Degenerate cases are explicit, not limits of
the formula: T = 0 gives intrinsic value; sigma sqrt T below 1e-12 gives the discounted
forward intrinsic max(S e^{-qT} - K e^{-rT}, 0) (call; put mirrored). Greeks are not defined in
those cases and are reported as None (delta excepted, where it is 0 or +-e^{-qT}).

Greek conventions (all analytic, per option on one unit of the underlying):
- delta dV/dS; gamma d2V/dS2; vega dV/dsigma per 1.00 vol (vega_pct = per 1 vol point);
- theta = -dV/dT per year (theta_day = per calendar day, /365); rho dV/dr per 1.00
  (rho_pct per 1 rate point); epsilon dV/dq;
- vanna d2V/dS dsigma; volga d2V/dsigma2; charm dDelta/dT; speed dGamma/dS;
  zomma dGamma/dsigma; color dGamma/dT; veta dVega/dT; vera d2V/dr dsigma.
"dT" means with respect to time to expiry (so theta = -dV/dT is the decay as time passes).
"""

import math
from dataclasses import dataclass

from scipy.special import ndtr

MODEL = "black-scholes-merton"
VERSION = "bsm-1.0"
LIMITS = {"rate": 5.0, "sigma": 10.0, "years": 100.0}  # plausibility bounds for inputs


class InvalidInput(ValueError):
    pass


def _n(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def validate(S: float, K: float, T: float, r: float, q: float, sigma: float, right: str) -> None:
    vals = {"S": S, "K": K, "T": T, "r": r, "q": q, "sigma": sigma}
    bad = [k for k, v in vals.items() if not isinstance(v, int | float) or not math.isfinite(v)]
    if bad:
        raise InvalidInput(f"non-finite input(s): {bad}")
    if right not in ("call", "put"):
        raise InvalidInput("right must be 'call' or 'put'")
    if S <= 0 or K <= 0:
        raise InvalidInput("spot and strike must be positive")
    if T < 0 or T > LIMITS["years"]:
        raise InvalidInput(f"time to expiry must be in [0, {LIMITS['years']}] years")
    if sigma < 0 or sigma > LIMITS["sigma"]:
        raise InvalidInput(f"volatility must be in [0, {LIMITS['sigma']}]")
    if abs(r) > LIMITS["rate"] or abs(q) > LIMITS["rate"]:
        raise InvalidInput(f"|rate| and |dividend yield| must be <= {LIMITS['rate']}")


def bounds(S: float, K: float, T: float, r: float, q: float, right: str) -> tuple[float, float]:
    """No-arbitrage bounds of a European option (any volatility)."""
    fs, fk = S * math.exp(-q * T), K * math.exp(-r * T)
    if right == "call":
        return max(fs - fk, 0.0), fs
    return max(fk - fs, 0.0), fk


def intrinsic(S: float, K: float, right: str) -> float:
    return max(S - K, 0.0) if right == "call" else max(K - S, 0.0)


@dataclass
class Price:
    price: float
    intrinsic: float
    time_value: float
    lower_bound: float
    upper_bound: float
    regime: str  # normal | expired | zero_vol
    d1: float | None
    d2: float | None


def price(S: float, K: float, T: float, r: float, q: float, sigma: float, right: str) -> Price:
    validate(S, K, T, r, q, sigma, right)
    lo, hi = bounds(S, K, T, r, q, right)
    iv = intrinsic(S, K, right)
    if T == 0:
        return Price(iv, iv, 0.0, iv, iv, "expired", None, None)
    vt = sigma * math.sqrt(T)
    if vt < 1e-12:
        return Price(lo, iv, lo - iv, lo, hi, "zero_vol", None, None)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / vt
    d2 = d1 - vt
    fs, fk = S * math.exp(-q * T), K * math.exp(-r * T)
    if right == "call":
        v = fs * ndtr(d1) - fk * ndtr(d2)
    else:
        v = fk * ndtr(-d2) - fs * ndtr(-d1)
    v = min(max(float(v), lo), hi)  # clamp rounding noise in the far tails into the bounds
    return Price(v, iv, v - iv, lo, hi, "normal", d1, d2)


def greeks(S: float, K: float, T: float, r: float, q: float, sigma: float, right: str) -> dict:
    p = price(S, K, T, r, q, sigma, right)
    call = right == "call"
    if p.regime != "normal":
        dq = math.exp(-q * T)
        if p.regime == "expired":
            delta = (1.0 if S > K else 0.0) if call else (-1.0 if S < K else 0.0)
        else:
            fwd_itm = S * math.exp(-q * T) > K * math.exp(-r * T)
            delta = (dq if fwd_itm else 0.0) if call else (0.0 if fwd_itm else -dq)
        names = ("gamma", "vega", "vega_pct", "theta", "theta_day", "rho", "rho_pct", "epsilon",
                 "vanna", "volga", "charm", "speed", "zomma", "color", "veta", "vera")  # fmt: skip
        return {"delta": delta, **dict.fromkeys(names), "defined": False, "regime": p.regime}
    d1, d2 = p.d1, p.d2
    sq = math.sqrt(T)
    dq, dr = math.exp(-q * T), math.exp(-r * T)
    nd1, nd2 = _n(d1), _n(d2)
    b = r - q
    dd1_dt = (b + 0.5 * sigma * sigma) / (sigma * sq) - d1 / (2 * T)
    gamma = dq * nd1 / (S * sigma * sq)
    vega = S * dq * nd1 * sq
    if call:
        delta = dq * ndtr(d1)
        theta = -S * dq * nd1 * sigma / (2 * sq) - r * K * dr * ndtr(d2) + q * S * dq * ndtr(d1)
        rho = K * T * dr * ndtr(d2)
        eps = -S * T * dq * ndtr(d1)
        charm = -q * dq * ndtr(d1) + dq * nd1 * dd1_dt
    else:
        delta = -dq * ndtr(-d1)
        theta = -S * dq * nd1 * sigma / (2 * sq) + r * K * dr * ndtr(-d2) - q * S * dq * ndtr(-d1)
        rho = -K * T * dr * ndtr(-d2)
        eps = S * T * dq * ndtr(-d1)
        charm = q * dq * ndtr(-d1) + dq * nd1 * dd1_dt
    return {
        "delta": float(delta), "gamma": gamma, "vega": vega, "vega_pct": vega / 100,
        "theta": float(theta), "theta_day": float(theta) / 365, "rho": float(rho),
        "rho_pct": float(rho) / 100, "epsilon": float(eps),
        "vanna": -dq * nd1 * d2 / sigma,
        "volga": vega * d1 * d2 / sigma,
        "charm": float(charm),
        "speed": -gamma / S * (d1 / (sigma * sq) + 1),
        "zomma": gamma * (d1 * d2 - 1) / sigma,
        "color": gamma * (-q - d1 * dd1_dt - 1 / (2 * T)),
        "veta": vega * (-q - d1 * dd1_dt + 1 / (2 * T)),
        "vera": -K * T * dr * nd2 * d1 / sigma,
        "defined": True, "regime": "normal",
    }  # fmt: skip


def parity_gap(call: float, put: float, S: float, K: float, T: float, r: float, q: float) -> float:
    """(C - P) - (S e^{-qT} - K e^{-rT}); zero for consistent European prices."""
    return (call - put) - (S * math.exp(-q * T) - K * math.exp(-r * T))
