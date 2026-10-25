"""Binomial (Cox-Ross-Rubinstein) and trinomial lattices for European and American options.

Lattices (time step dt = T / steps, discount e^{-r dt}):
- crr: u = e^{sigma sqrt dt}, d = 1/u, p = (e^{(r-q) dt} - d) / (u - d);
- trinomial (Hull's form of Boyle's tree): u = e^{sigma sqrt(3 dt)}, middle move 1,
  p_m = 2/3, p_u,d = 1/6 +- sqrt(dt / (12 sigma^2)) (r - q - sigma^2/2).
Probabilities outside [0, 1] (too few steps for the drift) are rejected, not clipped.

Known discrete cash dividends use the escrowed model: the lattice is built on
S* = S - PV(dividends paid before expiry) with volatility sigma applying to S*, and the stock
price at a node is S* plus the PV of the dividends still to come. Exercise decisions use that
stock price. With no dividends S* = S.

Every result carries its own error estimates:
- the European value on the same lattice against BSM on S* (exact for the escrowed model);
- the change from steps/2 to steps (CRR prices oscillate between odd and even steps);
- a control-variate price (Hull): American lattice + (BSM - European lattice).
Greeks: delta, gamma and theta from the lattice's first nodes; vega and rho by
bump-and-reprice at the same number of steps (lattice noise included).
"""

import math

import numpy as np

from app.derivatives import bsm

METHODS = ("crr", "trinomial")
VERSION = "trees-1.0"
MIN_STEPS, MAX_STEPS = 10, 5000
MAX_BOUNDARY_POINTS = 60


def _escrow(S: float, T: float, r: float, dividends) -> tuple[float, list[tuple[float, float]]]:
    divs = sorted((float(t), float(d)) for t, d in dividends if 0 < t <= T)
    if any(d < 0 for _, d in divs):
        raise bsm.InvalidInput("dividends must be non-negative")
    s_star = S - sum(d * math.exp(-r * t) for t, d in divs)
    if s_star <= 0:
        raise bsm.InvalidInput("dividends exceed the spot price in present value")
    return s_star, divs


def _run(S_star, K, T, r, q, sigma, right, steps, method, american, divs, boundary=None):
    """Backward induction. Returns the value and (stock prices, values) at steps 0-2."""
    dt = T / steps
    disc = math.exp(-r * dt)
    if method == "crr":
        u = math.exp(sigma * math.sqrt(dt))
        p = (math.exp((r - q) * dt) - 1 / u) / (u - 1 / u)
        if not 0 < p < 1:
            raise bsm.InvalidInput(f"CRR probability {p:.4g} outside (0, 1): use more steps")

        def nodes(j: int) -> np.ndarray:
            return S_star * u ** (j - 2 * np.arange(j + 1.0))
    else:
        u = math.exp(sigma * math.sqrt(3 * dt))
        a = math.sqrt(dt / (12 * sigma * sigma)) * (r - q - 0.5 * sigma * sigma)
        pu, pm, pd = 1 / 6 + a, 2 / 3, 1 / 6 - a
        if min(pu, pd) < 0:
            raise bsm.InvalidInput("trinomial probability negative: use more steps")

        def nodes(j: int) -> np.ndarray:
            return S_star * u ** (j - np.arange(2 * j + 1.0))

    def stock(j: int) -> np.ndarray:  # S* nodes plus the PV of dividends still to come
        t = j * dt
        return nodes(j) + sum(d * math.exp(-r * (ti - t)) for ti, d in divs if ti > t)

    sign = 1.0 if right == "call" else -1.0
    V = np.maximum(sign * (nodes(steps) - K), 0.0)
    first = {}
    for j in range(steps - 1, -1, -1):
        if method == "crr":
            V = disc * (p * V[:-1] + (1 - p) * V[1:])
        else:
            V = disc * (pu * V[:-2] + pm * V[1:-1] + pd * V[2:])
        if american or j <= 2:
            s = stock(j)
        if american:
            ex = np.maximum(sign * (s - K), 0.0)
            hit = ex - V > 1e-12 * K
            if boundary is not None and j > 0 and hit.any():
                boundary.append((j * dt, float(s[hit].max() if sign < 0 else s[hit].min())))
            V = np.where(hit, ex, V)
        if j <= 2:
            first[j] = (s, V.copy())
    return float(V[0]), first, dt


def _lattice_greeks(first: dict, dt: float, method: str) -> dict:
    v0 = first[0][1][0]
    if method == "crr":
        (s1, v1), (s2, v2) = first[1], first[2]
        delta = (v1[0] - v1[1]) / (s1[0] - s1[1])
        mid, theta = 1, (v2[1] - v0) / (2 * dt)
    else:
        s2, v2 = first[1]
        delta = (v2[0] - v2[2]) / (s2[0] - s2[2])
        mid, theta = 1, (v2[1] - v0) / dt
    up = (v2[mid - 1] - v2[mid]) / (s2[mid - 1] - s2[mid])
    dn = (v2[mid] - v2[mid + 1]) / (s2[mid] - s2[mid + 1])
    gamma = (up - dn) / ((s2[mid - 1] - s2[mid + 1]) / 2)
    g = {"delta": delta, "gamma": gamma, "theta": theta, "theta_day": theta / 365}
    return {k: float(v) for k, v in g.items()}


def _thin(points: list[tuple[float, float]]) -> list[dict]:
    points = sorted(points)
    if len(points) > MAX_BOUNDARY_POINTS:
        idx = np.linspace(0, len(points) - 1, MAX_BOUNDARY_POINTS).round().astype(int)
        points = [points[i] for i in sorted(set(idx))]
    return [{"t_years": t, "stock_price": s} for t, s in points]


def value(S, K, T, r, q, sigma, right, *, style="american", steps=200, method="crr", dividends=()):
    """The lattice value alone (no error estimates or Greeks): for solvers and sweeps."""
    if T == 0:
        return bsm.intrinsic(S, K, right)
    s_star, divs = _escrow(S, T, r, dividends)
    return _run(s_star, K, T, r, q, sigma, right, steps, method, style == "american", divs)[0]


def price(
    S: float,
    K: float,
    T: float,
    r: float,
    q: float,
    sigma: float,
    right: str,
    *,
    style: str = "american",
    steps: int = 500,
    method: str = "crr",
    dividends=(),
    greeks: bool = True,
    boundary: bool = True,
) -> dict:
    """Lattice value with its error estimates; see the module docstring."""
    bsm.validate(S, K, T, r, q, sigma, right)
    if style not in ("european", "american"):
        raise bsm.InvalidInput("style must be 'european' or 'american'")
    if method not in METHODS:
        raise bsm.InvalidInput(f"method must be one of {METHODS}")
    if not MIN_STEPS <= steps <= MAX_STEPS:
        raise bsm.InvalidInput(f"steps must be in [{MIN_STEPS}, {MAX_STEPS}]")
    base = {"model": f"{method}-tree", "version": VERSION, "style": style, "steps": steps}
    if T == 0:
        iv = bsm.intrinsic(S, K, right)
        return base | {"price": iv, "regime": "expired", "early_exercise_premium": 0.0}
    if sigma <= 0:
        raise bsm.InvalidInput("a lattice needs sigma > 0")
    s_star, divs = _escrow(S, T, r, dividends)
    am = style == "american"
    pts: list | None = [] if am and boundary else None
    args = (s_star, K, T, r, q, sigma, right)
    v, first, dt = _run(*args, steps, method, am, divs, pts)
    eu = _run(*args, steps, method, False, divs)[0] if am else v
    half = _run(*args, steps // 2, method, am, divs)[0]
    analytic = bsm.price(*args).price
    out = base | {
        "regime": "normal",
        "price": v,
        "european_lattice": eu,
        "european_analytic": analytic,
        "analytic_model": "BSM on the escrowed spot" if divs else "BSM",
        "lattice_error_european": eu - analytic,
        "price_control_variate": v + (analytic - eu),
        "early_exercise_premium": v - eu,
        "convergence": {"steps_half": steps // 2, "price_half": half, "change": v - half},
        "error_estimate": max(abs(eu - analytic), abs(v - half)),
        "escrowed_spot": s_star,
        "dividends": [{"t_years": t, "amount": d} for t, d in divs],
    }
    if pts is not None:
        out["exercise_boundary"] = _thin(pts)
    if greeks:
        g = _lattice_greeks(first, dt, method)
        bump = {"sigma": 0.005, "r": 1e-4}

        def px(sig: float, rate: float) -> float:
            s2, d2 = _escrow(S, T, rate, dividends)
            return _run(s2, K, T, rate, q, sig, right, steps, method, am, d2)[0]

        hs = min(bump["sigma"], sigma / 2)
        g["vega"] = (px(sigma + hs, r) - px(sigma - hs, r)) / (2 * hs)
        g["rho"] = (px(sigma, r + bump["r"]) - px(sigma, r - bump["r"])) / (2 * bump["r"])
        g["vega_pct"], g["rho_pct"] = g["vega"] / 100, g["rho"] / 100
        g["method"] = "delta/gamma/theta from lattice nodes; vega/rho bump-and-reprice"
        out["greeks"] = g
    return out
