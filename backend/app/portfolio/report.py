"""The portfolio construction report: full-sample weights, out-of-sample comparison with costs,
VaR/ES with backtests, stress windows and episodes."""

import numpy as np
from sqlalchemy.orm import Session

from app.models import Instrument
from app.portfolio import construct as C
from app.portfolio import data as D
from app.portfolio import risk as K
from app.quant.presets import cost_preset

DEFAULTS = {"daily": (252, 21), "weekly": (104, 4)}  # estimation window, rebalance (periods)


def _var_es(x, level: float, method: str) -> dict:
    try:
        v, e = K.var_es(x, level, method)
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}
    return {"available": True, "var": v, "es": e}


def _risk(r, level: float, window: int) -> dict:
    x = r.to_numpy()
    return {
        "var_es": {m: _var_es(x, level, m) for m in K.VAR_METHODS},
        "backtests": {
            m: K.backtest(r, level, m, window) for m in ("historical", "filtered_historical")
        },  # fmt: skip
        "worst": K.worst_windows(r),
    }


def construct_report(session: Session, insts: list[Instrument], p: dict) -> dict:
    """p: base_currency, frequency, methods, window, rebalance, max_weight, risk_aversion, level,
    end (optional cut-off). Raises PortfolioError or ConstructionError."""
    methods = p.get("methods") or [m for m in C.METHODS if m != "mean_variance"]
    bad = [m for m in methods if m not in C.METHODS]
    if bad:
        raise C.ConstructionError(f"methods must be among {C.METHODS}")
    a = D.aligned(session, insts, p.get("base_currency", "USD"), p.get("frequency", "auto"),
                  end=p.get("end"))  # fmt: skip
    R, labels, level = a.returns, [x["label"] for x in a.assets], p.get("level", 0.99)
    window, rebalance = DEFAULTS[a.frequency]
    window = p.get("window") or min(window, len(R) // 2)  # leave at least half for testing
    rebalance = p.get("rebalance") or rebalance
    cap, aversion = p.get("max_weight"), p.get("risk_aversion")
    presets = [cost_preset(i)[0] for i in insts]
    costs = np.array([c.per_side for c in presets])
    sell = np.array([c.sell_extra_bps / 1e4 for c in presets])
    full = {}
    for m in methods:
        try:
            w, diag = C.weights(m, R.to_numpy(), cap, aversion)
        except C.ConstructionError as exc:
            full[m] = {"available": False, "reason": str(exc)}
            continue
        rc = C.risk_contributions(w, diag["cov"])
        full[m] = {"available": True, "weights": dict(zip(labels, w.tolist(), strict=True)),
                   "risk_contributions": dict(zip(labels, rc.tolist(), strict=True)),
                   "shrinkage": diag["shrinkage"],
                   "volatility": float((R @ w).std() * np.sqrt(a.ppy)),
                   "episodes": K.episodes(R, w, labels)}  # fmt: skip
    try:
        oos = C.backtest(R, a.ppy, methods, window, rebalance, costs, sell, cap, aversion)
    except C.ConstructionError as exc:
        oos = {"available": False, "reason": str(exc)}
    else:
        bt_window = 250 if a.frequency == "daily" else 104
        for m in oos["methods"].values():
            if m.get("available"):
                r = m.pop("returns")
                m["risk"] = _risk(r, level, min(bt_window, len(r) // 2))
    return {
        "base_currency": a.base, "frequency": a.frequency, "periods_per_year": a.ppy,
        "periods": len(R), "first": R.index[0].isoformat(), "last": R.index[-1].isoformat(),
        "assets": a.assets, "costs_per_side": dict(zip(labels, costs.tolist(), strict=True)),
        "full_sample": full, "out_of_sample": oos, "level": level,
        "notes": [*a.notes,
                  "Full-sample weights use all data (in-sample); compare methods out of sample.",
                  "Past returns, volatilities and correlations are estimates, not forecasts."],
    }  # fmt: skip
