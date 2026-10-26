"""Portfolio weights and their out-of-sample comparison.

Covariance: Ledoit-Wolf (2004) shrinkage of the sample covariance toward a scaled identity, with
the data-driven intensity reported. Methods (fully invested, long-only, optional per-asset cap):
- equal: 1/N;
- inverse_vol: weights proportional to 1/sigma;
- min_variance: minimum w' S w;
- risk_parity: equal risk contributions w_i (S w)_i;
- mean_variance: maximum mu'w - (lambda/2) w' S w with sample means mu. It needs the caller's
  risk aversion lambda (never assumed) and is the method most exposed to estimation error.
Out of sample: weights are re-estimated every `rebalance` periods from the previous `window`
returns, drift with returns in between, and each rebalance pays per-side costs on traded weight
(per asset, from the venue presets: fee + half spread + slippage, plus sales tax on sells).
"""

import numpy as np
import pandas as pd
from scipy.optimize import minimize

METHODS = ("equal", "inverse_vol", "min_variance", "risk_parity", "mean_variance")


class ConstructionError(ValueError):
    pass


def ledoit_wolf(X: np.ndarray) -> tuple[np.ndarray, float]:
    """Shrunk covariance of returns X (T x N) and the shrinkage intensity in [0, 1]."""
    T, N = X.shape
    Xc = X - X.mean(axis=0)
    S = Xc.T @ Xc / T
    mu = np.trace(S) / N
    F = mu * np.eye(N)
    d2 = np.sum((S - F) ** 2)
    b2 = sum(np.sum((np.outer(x, x) - S) ** 2) for x in Xc) / T**2
    delta = 0.0 if d2 == 0 else min(b2, d2) / d2
    return delta * F + (1 - delta) * S, float(delta)


def _bounds(n: int, cap: float | None) -> list[tuple[float, float]]:
    if cap is not None and cap * n < 1 - 1e-12:
        raise ConstructionError(f"a cap of {cap:.0%} cannot hold {n} assets fully invested")
    return [(0.0, cap if cap is not None else 1.0)] * n


def _solve(obj, w0: np.ndarray, cap: float | None) -> np.ndarray:
    res = minimize(obj, w0, method="SLSQP", bounds=_bounds(len(w0), cap),
                   constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}],
                   options={"maxiter": 500, "ftol": 1e-12})  # fmt: skip
    if not res.success:
        raise ConstructionError(f"optimizer failed: {res.message}")
    w = np.clip(res.x, 0, None)
    return w / w.sum()


def _capped(w: np.ndarray, cap: float | None) -> np.ndarray:
    """Clip to the cap and redistribute the excess pro rata to uncapped weights."""
    if cap is None:
        return w
    w = w.copy()
    for _ in range(len(w)):
        over = w > cap + 1e-12
        if not over.any():
            break
        excess = (w[over] - cap).sum()
        w[over] = cap
        free = w < cap - 1e-12
        w[free] += excess * w[free] / w[free].sum()
    return w


def weights(method: str, R: np.ndarray, cap: float | None = None,
            risk_aversion: float | None = None) -> tuple[np.ndarray, dict]:  # fmt: skip
    """Weights from returns R (T x N) and diagnostics."""
    if method not in METHODS:
        raise ConstructionError(f"method must be one of {METHODS}")
    T, N = R.shape
    if T < max(2 * N, 20):
        raise ConstructionError(f"{T} observations are too few for {N} assets")
    S, delta = ledoit_wolf(R)
    _bounds(N, cap)
    vol = np.sqrt(np.diag(S))
    if method == "equal":
        w = _capped(np.full(N, 1 / N), cap)
    elif method == "inverse_vol":
        w = _capped((1 / vol) / (1 / vol).sum(), cap)
    elif method == "min_variance":
        w = _solve(lambda w: w @ S @ w, np.full(N, 1 / N), cap)
    elif method == "risk_parity":

        def obj(w):
            rc = w * (S @ w)
            return np.sum((rc - rc.mean()) ** 2) / (w @ S @ w) ** 2

        w = _solve(obj, (1 / vol) / (1 / vol).sum(), cap)
    else:
        if risk_aversion is None or not risk_aversion > 0:
            raise ConstructionError("mean_variance needs your risk aversion (> 0); none is assumed")
        mu = R.mean(axis=0)
        w = _solve(lambda w: -(mu @ w - risk_aversion / 2 * w @ S @ w), np.full(N, 1 / N), cap)
    return w, {"shrinkage": delta, "cov": S}


def risk_contributions(w: np.ndarray, S: np.ndarray) -> np.ndarray:
    tot = w @ S @ w
    return w * (S @ w) / tot if tot > 0 else np.zeros_like(w)


def _metrics(r: pd.Series, ppy: float) -> dict:
    eq = (1 + r).cumprod()
    vol = float(r.std(ddof=1) * np.sqrt(ppy))
    years = len(r) / ppy
    ann = float(eq.iloc[-1] ** (1 / years) - 1) if years > 0 and eq.iloc[-1] > 0 else None
    mean_ann = float(r.mean() * ppy)
    return {"annual_return": ann, "volatility": vol,
            "sharpe": mean_ann / vol if vol > 0 else None,
            "max_drawdown": float((1 - eq / eq.cummax()).max()), "periods": len(r)}  # fmt: skip


def backtest(R: pd.DataFrame, ppy: float, methods=METHODS, window: int = 104, rebalance: int = 4,
             costs: np.ndarray | None = None, sell_extra: np.ndarray | None = None,
             cap: float | None = None, risk_aversion: float | None = None) -> dict:  # fmt: skip
    """Rolling re-estimation; see the module docstring. costs/sell_extra: per-side fractions."""
    T, N = R.shape
    if T < window + 2 * rebalance:
        raise ConstructionError(f"need more than {window + 2 * rebalance} periods, have {T}")
    costs = np.zeros(N) if costs is None else costs
    sell_extra = np.zeros(N) if sell_extra is None else sell_extra
    X = R.to_numpy()
    out = {}
    for m in methods:
        if m == "mean_variance" and risk_aversion is None:
            out[m] = {"available": False, "reason": "needs your risk aversion"}
            continue
        w = np.zeros(N)
        rets, turn, paid, fails = [], [], 0.0, 0
        for t in range(window, T, rebalance):
            try:
                target, _ = weights(m, X[t - window : t], cap, risk_aversion)
            except ConstructionError:
                fails += 1
                target = w if w.sum() > 0 else np.full(N, 1 / N)
            dw = target - w
            cost = float(np.abs(dw) @ costs + np.clip(-dw, 0, None) @ sell_extra)
            turn.append(float(np.abs(dw).sum()))
            paid += cost
            w = target
            for k, x in enumerate(X[t : t + rebalance]):
                g = float(w @ x)
                rets.append(g - (cost if k == 0 else 0.0))
                w = w * (1 + x) / (1 + g)  # drift
        r = pd.Series(rets, index=R.index[window : window + len(rets)])
        out[m] = {"available": True, **_metrics(r, ppy), "avg_turnover": float(np.mean(turn)),
                  "costs_paid": paid, "failed_rebalances": fails,
                  "returns": r}  # fmt: skip
    return {"window": window, "rebalance": rebalance, "start": R.index[window].isoformat(),
            "methods": out}  # fmt: skip
