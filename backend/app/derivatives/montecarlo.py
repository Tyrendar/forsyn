"""Seeded Monte Carlo under geometric Brownian motion, for research payoffs.

Paths are exact GBM log increments on `steps` equally spaced dates (t_i = i T / steps):
    ln S_i = ln S_{i-1} + (r - q - sigma^2/2) dt + sigma sqrt(dt) Z_i.
Payoffs:
- european: max(+-(S_T - K), 0) (one step is exact);
- asian: arithmetic average of S_1..S_n (discrete monitoring, S_0 excluded);
- barrier: down/up and in/out on the monitoring dates, including t = 0. `continuous=True`
  approximates a continuously monitored barrier with the Broadie-Glasserman-Kou shift
  H e^{+-0.5826 sigma sqrt dt}: the monitored level moves toward the spot, because discrete
  monitoring misses crossings between dates.
No listed contract has an Asian or barrier payoff; these are research tools only.

Variance reduction (`antithetic`, `control`, both, or none). Controls with known means:
european: the discounted terminal price (mean S e^{-qT}); asian: the geometric-average Asian
option (closed form, same dates); barrier: the vanilla option (BSM). The control coefficient
beta is estimated from the same sample (a small, disclosed bias). Each result also reports
the plain estimator from the same draws and the measured variance-reduction factor at equal
payoff evaluations: (SE_plain / SE_method)^2.
"""

import math

import numpy as np
from scipy.special import ndtr

from app.derivatives import bsm

VERSION = "mc-1.0"
PAYOFFS = ("european", "asian", "barrier")
BARRIERS = ("down-out", "down-in", "up-out", "up-in")
REDUCTIONS = ("none", "antithetic", "control", "antithetic+control")
LIMITS = {"paths": 2_000_000, "steps": 1000, "work": 100_000_000}  # work = paths x steps
BGK = 0.5826  # -zeta(1/2) / sqrt(2 pi)
CHUNK = 4_000_000  # normals drawn per chunk


def geometric_asian(S, K, T, r, q, sigma, right, n) -> float:
    """Closed form for the geometric average of S at t_i = i T / n, i = 1..n."""
    m = math.log(S) + (r - q - 0.5 * sigma * sigma) * T * (n + 1) / (2 * n)
    v = sigma * sigma * T * (n + 1) * (2 * n + 1) / (6 * n * n)
    sv = math.sqrt(v)
    d1 = (m - math.log(K) + v) / sv
    d2 = d1 - sv
    f = math.exp(m + v / 2)
    if right == "call":
        return math.exp(-r * T) * (f * ndtr(d1) - K * ndtr(d2))
    return math.exp(-r * T) * (K * ndtr(-d2) - f * ndtr(-d1))


def _validate(S, K, T, r, q, sigma, right, payoff, paths, steps, seed, reduction, barrier, kind):
    bsm.validate(S, K, T, r, q, sigma, right)
    if T <= 0 or sigma <= 0:
        raise bsm.InvalidInput("Monte Carlo needs T > 0 and sigma > 0")
    if payoff not in PAYOFFS:
        raise bsm.InvalidInput(f"payoff must be one of {PAYOFFS}")
    if reduction not in REDUCTIONS:
        raise bsm.InvalidInput(f"variance reduction must be one of {REDUCTIONS}")
    if not isinstance(seed, int):
        raise bsm.InvalidInput("a seed is required (results must be reproducible)")
    if not 1_000 <= paths <= LIMITS["paths"] or not 1 <= steps <= LIMITS["steps"]:
        raise bsm.InvalidInput(f"paths in [1000, {LIMITS['paths']}], steps in [1, 1000]")
    if paths * steps > LIMITS["work"]:
        raise bsm.InvalidInput(f"paths x steps must be <= {LIMITS['work']:,}")
    if payoff == "barrier" and (kind not in BARRIERS or not barrier or barrier <= 0):
        raise bsm.InvalidInput(f"a barrier payoff needs barrier > 0 and type in {BARRIERS}")


def _estimate(y: np.ndarray, x: np.ndarray | None, mu: float | None) -> dict:
    """Mean and standard error, optionally with control x of known mean mu."""
    n = len(y)
    if x is None:
        return {"price": float(y.mean()), "se": float(y.std(ddof=1) / math.sqrt(n))}
    cov = np.cov(y, x, ddof=1)
    beta = cov[0, 1] / cov[1, 1] if cov[1, 1] > 0 else 0.0
    adj = y - beta * (x - mu)
    return {
        "price": float(adj.mean()),
        "se": float(adj.std(ddof=1) / math.sqrt(n)),
        "beta": float(beta),
        "correlation": float(cov[0, 1] / math.sqrt(cov[0, 0] * cov[1, 1]))
        if cov[0, 0] > 0 and cov[1, 1] > 0
        else None,
    }


def simulate(
    S: float,
    K: float,
    T: float,
    r: float,
    q: float,
    sigma: float,
    right: str,
    *,
    payoff: str = "european",
    paths: int = 100_000,
    steps: int = 1,
    seed: int,
    reduction: str = "antithetic+control",
    barrier: float | None = None,
    barrier_type: str | None = None,
    continuous: bool = False,
) -> dict:
    _validate(S, K, T, r, q, sigma, right, payoff, paths, steps, seed, reduction, barrier,
              barrier_type)  # fmt: skip
    if payoff == "european":
        steps = 1  # exact for a terminal payoff
    anti = reduction.startswith("antithetic")
    use_cv = reduction.endswith("control")
    dt = T / steps
    drift, vol = (r - q - 0.5 * sigma * sigma) * dt, sigma * math.sqrt(dt)
    disc = math.exp(-r * T)
    sign = 1.0 if right == "call" else -1.0
    h = barrier
    if payoff == "barrier" and continuous:
        h = barrier * math.exp((BGK if barrier_type.startswith("down") else -BGK) * vol)

    def payoffs(z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        logs = math.log(S) + np.cumsum(drift + vol * z, axis=1)
        st = np.exp(logs)
        if payoff == "european":
            y = np.maximum(sign * (st[:, -1] - K), 0.0)
            return disc * y, disc * st[:, -1]
        if payoff == "asian":
            y = np.maximum(sign * (st.mean(axis=1) - K), 0.0)
            g = np.exp(logs.mean(axis=1))
            return disc * y, disc * np.maximum(sign * (g - K), 0.0)
        vanilla = np.maximum(sign * (st[:, -1] - K), 0.0)
        if barrier_type.startswith("down"):
            hit = (st.min(axis=1) <= h) | (h >= S)
        else:
            hit = (st.max(axis=1) >= h) | (h <= S)
        alive = ~hit if barrier_type.endswith("out") else hit
        return disc * vanilla * alive, disc * vanilla

    rng = np.random.default_rng(seed)
    draws = paths // 2 if anti else paths
    per = max(1, CHUNK // steps)
    ys, xs = [], []
    for start in range(0, draws, per):
        z = rng.standard_normal((min(per, draws - start), steps))
        y, x = payoffs(z)
        if anti:
            ya, xa = payoffs(-z)
            y, x = np.stack([y, ya]), np.stack([x, xa])
        ys.append(y)
        xs.append(x)
    y_all, x_all = np.concatenate(ys, axis=-1), np.concatenate(xs, axis=-1)
    if payoff == "european":
        mu, control = S * math.exp(-q * T), "discounted terminal price (mean S e^{-qT})"
    elif payoff == "asian":
        mu = geometric_asian(S, K, T, r, q, sigma, right, steps)
        control = "geometric-average Asian option (closed form)"
    else:
        mu, control = bsm.price(S, K, T, r, q, sigma, right).price, "vanilla option (BSM)"
    plain = _estimate(y_all.ravel(), None, None)  # every evaluation, treated as independent
    y_s = y_all.mean(axis=0) if anti else y_all  # antithetic pairs averaged: iid samples
    x_s = x_all.mean(axis=0) if anti else x_all
    est = _estimate(y_s, x_s if use_cv else None, mu)
    factor = (plain["se"] / est["se"]) ** 2 if est["se"] > 0 else None
    out = {
        "model": "monte-carlo-gbm",
        "version": VERSION,
        "payoff": payoff,
        "right": right,
        "paths": draws * (2 if anti else 1),
        "steps": steps,
        "seed": seed,
        "reduction": reduction,
        "price": est["price"],
        "se": est["se"],
        "ci95": [est["price"] - 1.96 * est["se"], est["price"] + 1.96 * est["se"]],
        "plain": plain,
        "variance_reduction_factor": factor,
        "control": {
            "name": control,
            "known_mean": mu,
            "beta": est.get("beta"),
            "correlation": est.get("correlation"),
        }
        if use_cv
        else None,  # fmt: skip
        "notes": ["Seeded: the same inputs and seed reproduce the result exactly."],
    }
    if payoff == "european":
        ref = bsm.price(S, K, T, r, q, sigma, right).price
        out["analytic"] = {"model": "BSM", "price": ref, "z": (est["price"] - ref) / est["se"]}
    if payoff == "barrier":
        out["barrier"] = {
            "level": barrier,
            "type": barrier_type,
            "monitoring": "continuous (BGK-shifted)" if continuous else f"{steps} dates",
            "simulated_level": h,
        }
    if use_cv:
        out["notes"].append("Control coefficient estimated from the same paths (small bias).")
    if payoff != "european":
        out["notes"].append("Research payoff: no such contract is listed.")
    return out
