"""Multi-leg option strategies: payoff at expiry, value before expiry, Greeks and scenarios.

A strategy is a list of legs on one underlying. Quantities are signed (+ long, - short):
contracts for options (value = qty x multiplier x price per unit), units for the underlying,
and a cash leg (amount accruing at the rate). Entry prices are per unit and supplied by the
caller (the market layer uses executable quotes).

- Expiry profile at the first option expiry. With one expiry it is exact: the P&L is piecewise
  linear with kinks at the strikes, so breakevens, maximum profit and maximum loss come from
  the kinks and the slope beyond the highest strike (unbounded when that slope is not zero in
  the losing or winning direction). With several expiries (calendars) the later legs are
  valued by their model at their volatility: the profile is model-dependent and computed on
  a grid.
- P&L = position value - entry cost (premiums and entry fees). Exit, exercise and settlement
  costs are not included.
- Greeks: each leg's model Greeks x qty x multiplier, summed; the underlying has delta 1.
- Scenarios: full repricing on spot shocks x parallel volatility shifts x elapsed days; a leg
  past its expiry is settled at intrinsic value at the scenario spot.
"""

import math
from dataclasses import dataclass

from app.derivatives import black76, bsm, trees

BSM, B76, TREE = bsm.MODEL, black76.MODEL, "crr-tree"
MAX_LEGS = 8
TREE_STEPS = 100
SPOT_SHOCKS = (-0.3, -0.2, -0.1, -0.05, -0.02, 0.0, 0.02, 0.05, 0.1, 0.2, 0.3)
VOL_SHIFTS = (-0.1, 0.0, 0.1)
MIN_SIGMA = 0.01

# template: (kind, right, strike index, expiry index, ratio); the underlying ratio is per
# option contract (x multiplier units)
TEMPLATES: dict[str, dict] = {
    "long_call": {"legs": [("option", "call", 0, 0, 1)], "strikes": 1},
    "long_put": {"legs": [("option", "put", 0, 0, 1)], "strikes": 1},
    "covered_call": {
        "legs": [("underlying", None, None, None, 1), ("option", "call", 0, 0, -1)],
        "strikes": 1,
    },  # fmt: skip
    "protective_put": {
        "legs": [("underlying", None, None, None, 1), ("option", "put", 0, 0, 1)],
        "strikes": 1,
    },  # fmt: skip
    "bull_call_spread": {
        "legs": [("option", "call", 0, 0, 1), ("option", "call", 1, 0, -1)],
        "strikes": 2,
    },  # fmt: skip
    "bear_call_spread": {
        "legs": [("option", "call", 0, 0, -1), ("option", "call", 1, 0, 1)],
        "strikes": 2,
    },  # fmt: skip
    "bull_put_spread": {
        "legs": [("option", "put", 0, 0, 1), ("option", "put", 1, 0, -1)],
        "strikes": 2,
    },  # fmt: skip
    "bear_put_spread": {
        "legs": [("option", "put", 0, 0, -1), ("option", "put", 1, 0, 1)],
        "strikes": 2,
    },  # fmt: skip
    "straddle": {"legs": [("option", "call", 0, 0, 1), ("option", "put", 0, 0, 1)], "strikes": 1},
    "strangle": {"legs": [("option", "put", 0, 0, 1), ("option", "call", 1, 0, 1)], "strikes": 2},
    "call_butterfly": {
        "legs": [
            ("option", "call", 0, 0, 1),
            ("option", "call", 1, 0, -2),
            ("option", "call", 2, 0, 1),
        ],
        "strikes": 3,
    },  # fmt: skip
    "iron_condor": {
        "legs": [
            ("option", "put", 0, 0, 1),
            ("option", "put", 1, 0, -1),
            ("option", "call", 2, 0, -1),
            ("option", "call", 3, 0, 1),
        ],
        "strikes": 4,
    },  # fmt: skip
    "call_calendar": {
        "legs": [("option", "call", 0, 0, -1), ("option", "call", 0, 1, 1)],
        "strikes": 1,
        "expiries": 2,
    },  # fmt: skip
    "put_calendar": {
        "legs": [("option", "put", 0, 0, -1), ("option", "put", 0, 1, 1)],
        "strikes": 1,
        "expiries": 2,
    },  # fmt: skip
}


class InvalidStrategy(ValueError):
    pass


@dataclass
class Leg:
    kind: str  # option | underlying | cash
    qty: float  # signed; cash: 1
    entry: float  # per unit (premium or underlying price); cash: the amount
    right: str | None = None
    strike: float | None = None
    T: float | None = None  # years to expiry at the analysis time
    multiplier: float = 1.0
    sigma: float | None = None
    r: float = 0.0
    q: float = 0.0
    model: str = BSM
    fee: float = 0.0  # entry cost in currency
    label: str = ""


def template_legs(name: str, strikes: list[float], expiries: list, qty: float = 1.0,
                  direction: str = "long") -> list[dict]:  # fmt: skip
    """Leg specifications (right, strike, expiry, signed ratio) of a template."""
    t = TEMPLATES.get(name)
    if t is None:
        raise InvalidStrategy(f"unknown template {name!r}; one of {sorted(TEMPLATES)}")
    if direction not in ("long", "short"):
        raise InvalidStrategy("direction must be 'long' or 'short'")
    if len(strikes) != t["strikes"] or len(expiries) != t.get("expiries", 1):
        raise InvalidStrategy(f"{name} needs {t['strikes']} strike(s) and "
                              f"{t.get('expiries', 1)} expiry(ies)")  # fmt: skip
    if any(b <= a for a, b in zip(strikes, strikes[1:], strict=False)):
        raise InvalidStrategy("strikes must be strictly increasing")
    if any(b <= a for a, b in zip(expiries, expiries[1:], strict=False)):
        raise InvalidStrategy("expiries must be strictly increasing")
    if not qty > 0:
        raise InvalidStrategy("quantity must be positive (use direction for short)")
    sign = 1 if direction == "long" else -1
    return [
        {
            "kind": kind,
            "right": right,
            "strike": strikes[k] if k is not None else None,
            "expiry": expiries[e] if e is not None else None,
            "qty": sign * ratio * qty,
        }
        for kind, right, k, e, ratio in t["legs"]
    ]


def validate(legs: list[Leg]) -> list[str]:
    """Raises on legs that cannot be analysed; returns warnings."""
    if not 1 <= len(legs) <= MAX_LEGS:
        raise InvalidStrategy(f"a strategy has 1 to {MAX_LEGS} legs")
    warns = []
    for i, leg in enumerate(legs):
        where = leg.label or f"leg {i + 1}"
        if leg.kind not in ("option", "underlying", "cash"):
            raise InvalidStrategy(f"{where}: kind must be option, underlying or cash")
        if leg.qty == 0 or not math.isfinite(leg.qty):
            raise InvalidStrategy(f"{where}: quantity must be non-zero")
        if leg.entry is None or not math.isfinite(leg.entry) or leg.entry < 0:
            raise InvalidStrategy(f"{where}: entry price missing or negative")
        if leg.kind == "option":
            if leg.right not in ("call", "put") or not leg.strike or leg.strike <= 0:
                raise InvalidStrategy(f"{where}: option needs a right and a positive strike")
            if leg.T is None or leg.T <= 0:
                raise InvalidStrategy(f"{where}: option expired or expiry missing")
            if not leg.multiplier or leg.multiplier <= 0:
                raise InvalidStrategy(f"{where}: contract multiplier unknown")
            if leg.qty != int(leg.qty):
                raise InvalidStrategy(f"{where}: option quantity must be whole contracts")
            if leg.model not in (BSM, B76, TREE):
                raise InvalidStrategy(f"{where}: unsupported model {leg.model}")
    if len({leg.multiplier for leg in legs if leg.kind == "option"}) > 1:
        warns.append("option legs have different contract multipliers")
    return warns


def _unit(leg: Leg, S: float, t: float, dvol: float) -> float:
    """Value per unit of one leg at spot S after t years (vol shifted by dvol)."""
    if leg.kind == "underlying":
        return S
    if leg.kind == "cash":
        return leg.entry * math.exp(leg.r * t)
    tau = leg.T - t
    if tau <= 1e-12:
        return bsm.intrinsic(S, leg.strike, leg.right)
    if leg.sigma is None:
        raise InvalidStrategy(
            f"{leg.label or 'option leg'}: no volatility to value it before expiry"
        )
    sig = max(MIN_SIGMA, leg.sigma + dvol)
    if leg.model == TREE:
        return trees.value(S, leg.strike, tau, leg.r, leg.q, sig, leg.right, steps=TREE_STEPS)
    if leg.model == B76:
        return black76.price(S, leg.strike, tau, leg.r, sig, leg.right).price
    return bsm.price(S, leg.strike, tau, leg.r, leg.q, sig, leg.right).price


def _size(leg: Leg) -> float:
    return 1.0 if leg.kind == "cash" else leg.qty * leg.multiplier


def entry_cost(legs: list[Leg]) -> float:
    return sum(_size(leg) * leg.entry + leg.fee for leg in legs)


def pnl(legs: list[Leg], S: float, t: float = 0.0, dvol: float = 0.0) -> float:
    return sum(_size(leg) * _unit(leg, S, t, dvol) for leg in legs) - entry_cost(legs)


def premium(legs: list[Leg]) -> dict:
    opt = [leg for leg in legs if leg.kind == "option"]
    net = -sum(_size(leg) * leg.entry for leg in opt)
    return {
        "net_option_premium": net,  # + credit received, - debit paid
        "type": "credit" if net > 0 else "debit" if net < 0 else "zero",
        "fees": sum(leg.fee for leg in legs),
        "entry_cost": entry_cost(legs),  # everything paid (+) or received (-) at entry
    }


def expiry_profile(legs: list[Leg]) -> dict:
    opts = [leg for leg in legs if leg.kind == "option"]
    T1 = min((leg.T for leg in opts), default=0.0)
    single = len({round(leg.T, 9) for leg in opts}) <= 1
    if single:
        xs = sorted({0.0, *(leg.strike for leg in opts)})
        vs = [pnl(legs, x, T1) for x in xs]
        slope = sum(_size(leg) for leg in opts if leg.right == "call") + sum(
            _size(leg) for leg in legs if leg.kind == "underlying"
        )
        basis = "exact (piecewise linear payoff at a single expiry)"
    else:  # later legs valued by their model: numeric on a grid
        top = 3 * max(leg.strike for leg in opts)
        xs = [top * i / 3000 for i in range(1, 3001)]
        vs = [pnl(legs, x, T1) for x in xs]
        slope = (vs[-1] - vs[-2]) / (xs[-1] - xs[-2])
        slope = 0.0 if abs(slope) < 1e-6 * max(1.0, abs(vs[-1])) / top else slope
        basis = f"model-dependent: later legs valued at their volatility; grid up to {top:.6g}"
    bes = [x for x, v in zip(xs, vs, strict=True) if v == 0 and x > 0]
    for (x0, v0), (x1, v1) in zip(zip(xs, vs, strict=True), zip(xs[1:], vs[1:], strict=True),
                                  strict=False):  # fmt: skip
        if v0 * v1 < 0:
            bes.append(x0 + (x1 - x0) * v0 / (v0 - v1))
    if single and slope and vs[-1] * slope < 0:
        bes.append(xs[-1] - vs[-1] / slope)
    up_profit, up_loss = slope > 0, slope < 0
    return {
        "at_years": T1,
        "basis": basis,
        "exact": single,
        "breakevens": sorted(round(b, 10) for b in set(bes)),
        "max_profit": None if up_profit else max(vs),
        "max_loss": None if up_loss else min(vs),
        "unbounded_profit": up_profit,
        "unbounded_loss": up_loss,
        "slope_above_highest_strike": slope,
        "lowest_price": xs[0],
        "pnl_at_lowest_price": vs[0],
    }


def _leg_greeks(leg: Leg, S: float) -> dict:
    if leg.kind == "underlying":
        return {"delta": 1.0, "gamma": 0.0, "vega_pct": 0.0, "theta_day": 0.0, "rho_pct": 0.0}
    if leg.kind == "cash":
        return dict.fromkeys(("delta", "gamma", "vega_pct", "theta_day", "rho_pct"), 0.0)
    if leg.model == TREE:
        g = trees.price(S, leg.strike, leg.T, leg.r, leg.q, leg.sigma, leg.right, steps=200,
                        boundary=False)["greeks"]  # fmt: skip
    elif leg.model == B76:
        g = black76.greeks(S, leg.strike, leg.T, leg.r, leg.sigma, leg.right)
    else:
        g = bsm.greeks(S, leg.strike, leg.T, leg.r, leg.q, leg.sigma, leg.right)
    return {k: g.get(k) or 0.0 for k in ("delta", "gamma", "vega_pct", "theta_day", "rho_pct")}


def greeks(legs: list[Leg], S: float) -> dict:
    """Position Greeks in units of the underlying and in currency."""
    tot = dict.fromkeys(("delta", "gamma", "vega_pct", "theta_day", "rho_pct"), 0.0)
    for leg in legs:
        for k, v in _leg_greeks(leg, S).items():
            tot[k] += _size(leg) * v
    return {
        "delta_units": tot["delta"],
        "delta_value_per_1pct": tot["delta"] * S * 0.01,
        "gamma_units": tot["gamma"],
        "gamma_pnl_per_1pct": 0.5 * tot["gamma"] * (0.01 * S) ** 2,
        "vega_per_vol_point": tot["vega_pct"],
        "theta_per_day": tot["theta_day"],
        "rho_per_rate_point": tot["rho_pct"],
    }


def chart(legs: list[Leg], S: float, points: int = 81) -> dict:
    ks = [leg.strike for leg in legs if leg.kind == "option"]
    lo = 0.6 * min([S, *ks])
    hi = 1.4 * max([S, *ks])
    xs = [lo + (hi - lo) * i / (points - 1) for i in range(points)]
    T1 = min(leg.T for leg in legs if leg.kind == "option")
    out = {"spot": xs, "at_expiry": [pnl(legs, x, T1) for x in xs]}
    try:
        out["today"] = [pnl(legs, x) for x in xs]
    except InvalidStrategy as exc:
        out["today"], out["today_reason"] = None, str(exc)
    return out


def scenarios(legs: list[Leg], S: float, days: list[int] | None = None,
              spot_shocks=SPOT_SHOCKS, vol_shifts=VOL_SHIFTS) -> dict:  # fmt: skip
    T1d = int(min(leg.T for leg in legs if leg.kind == "option") * 365)
    days = days if days is not None else sorted({0, min(7, T1d), T1d // 2, T1d})
    rows = []
    for d in days:
        for dv in vol_shifts:
            rows.append({
                "day": d,
                "vol_shift": dv,
                "pnl": [pnl(legs, S * (1 + s), d / 365, dv) for s in spot_shocks],
            })  # fmt: skip
    return {"spot_shocks": list(spot_shocks), "vol_shifts": list(vol_shifts), "days": days,
            "rows": rows}  # fmt: skip


def analyze(legs: list[Leg], S: float) -> dict:
    """Everything the engine computes; the market layer adds quotes, status and limits."""
    warns = validate(legs)
    out = {"spot": S, "premium": premium(legs), "expiry": expiry_profile(legs),
           "chart": chart(legs, S), "warnings": warns}  # fmt: skip
    if all(leg.sigma is not None for leg in legs if leg.kind == "option"):
        out["greeks"] = greeks(legs, S)
        out["scenarios"] = scenarios(legs, S)
        out["pnl_now_at_model"] = pnl(legs, S)
    else:
        out["greeks"] = out["scenarios"] = None
        out["warnings"].append(
            "a leg has no volatility: Greeks, scenarios and values before expiry not computed"
        )
    return out
