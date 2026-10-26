"""Volatility forecasts with out-of-sample evaluation: EWMA, GARCH(1,1), GJR-GARCH(1,1,1),
EGARCH(1,1,1) (all via `arch`) and HAR on daily range-based variance.

Returns are daily log returns in percent. Forecast t+1 uses data through t only.

Evaluation (rolling, out of sample): the last `oos` returns are forecast one step ahead; the
arch models are refit every `refit` returns on the preceding `window` returns (a failed or
non-converged refit keeps the previous parameters, or EWMA when there are none: counted).
Target: the squared return, an unbiased but noisy proxy of the conditional variance; QLIKE
(log h + r^2/h) and MSE ranks are robust to that noise (Patton 2011). Each model is compared
with EWMA by a Diebold-Mariano test on QLIKE differences (Newey-West variance). A model is
preferred over EWMA only when it is significantly better (p < 0.05); otherwise EWMA stays.

Markets with daily price limits (TSE/IFB): a log return beyond `LIMIT_JUMP` cannot come from
one normal session, so it is treated as a data break (an unadjusted corporate action, a
reopening or an error), excluded from the models and listed. Limit-locked sessions (high =
low) understate variance; their share is reported.

HAR here is not intraday realized variance: its regressors are daily, weekly and monthly means
of the Garman-Klass range variance and its target is the next squared return (so overnight
gaps are absorbed into the coefficients). It forecasts one day only.
"""

import math
import warnings

import numpy as np
import pandas as pd
from arch import arch_model
from scipy.stats import norm

from app.quant import stats as qs
from app.quant.volatility import ewma_variance

SPECS = {
    "garch": {"vol": "GARCH", "p": 1, "o": 0, "q": 1},
    "gjr": {"vol": "GARCH", "p": 1, "o": 1, "q": 1},
    "egarch": {"vol": "EGARCH", "p": 1, "o": 1, "q": 1},
}
LABELS = {"ewma": "EWMA (lambda 0.94)", "garch": "GARCH(1,1)", "gjr": "GJR-GARCH(1,1,1)",
          "egarch": "EGARCH(1,1,1)", "har": "HAR (range-based)"}  # fmt: skip
LAMBDA = 0.94
MIN_FIT = 500  # returns needed for one fit
MIN_OOS = 100
LIMIT_JUMP = qs.LIMIT_JUMP * 100  # percent log return: the shared data-break rule
SEED = 7


def log_returns_pct(close: pd.Series) -> pd.Series:
    return (np.log(close / close.shift(1)) * 100).dropna()


def returns(df: pd.DataFrame, price_limits: bool = False) -> tuple[pd.Series, pd.Series, dict]:
    """Percent log returns, the matching Garman-Klass variances, and data-quality notes."""
    y = log_returns_pct(df["close"])
    gk = gk_variance_pct(df).iloc[1:] if {"open", "high", "low"} <= set(df.columns) else None
    notes = {"excluded": []}
    if price_limits:
        bad = y.abs() > LIMIT_JUMP
        notes["excluded"] = [{"date": d.isoformat(), "log_return_pct": float(v)}
                             for d, v in y[bad].items()]  # fmt: skip
        y = y[~bad]
        gk = gk[~bad] if gk is not None else None
        if "high" in df.columns:
            notes["locked_share"] = float((df["high"] == df["low"]).iloc[-500:].mean())
    return y, gk, notes


def gk_variance_pct(df: pd.DataFrame) -> pd.Series:
    """Garman-Klass daily variance in percent^2 (open-to-close range; excludes overnight gaps)."""
    hl = np.log(df["high"] / df["low"])
    co = np.log(df["close"] / df["open"])
    return (0.5 * hl**2 - (2 * math.log(2) - 1) * co**2).clip(lower=0) * 1e4


def _persistence(name: str, p: pd.Series) -> float:
    if name == "garch":
        return float(p["alpha[1]"] + p["beta[1]"])
    if name == "gjr":
        return float(p["alpha[1]"] + p["gamma[1]"] / 2 + p["beta[1]"])
    return float(p["beta[1]"])  # EGARCH: persistence of log variance


def _fit(y: pd.Series, name: str, first: int, last: int):
    am = arch_model(y, mean="Constant", dist="normal", **SPECS[name])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            res = am.fit(
                first_obs=first,
                last_obs=last,
                disp="off",
                show_warning=False,
                options={"maxiter": 500},
            )
        except (ValueError, np.linalg.LinAlgError, RuntimeError) as exc:
            return None, f"fit failed: {exc}"
    pers = _persistence(name, res.params)
    if res.convergence_flag != 0:
        return None, "optimizer did not converge"
    if not np.all(np.isfinite(res.params)) or not 0 <= pers < 1:
        return None, f"non-stationary or invalid fit (persistence {pers:.3g})"
    return res, None


def _dm(loss: np.ndarray, base: np.ndarray) -> dict:
    """Diebold-Mariano on loss differences (negative = better than the base)."""
    d = loss - base
    n = len(d)
    lag = int(4 * (n / 100) ** (2 / 9))
    dc = d - d.mean()
    lrv = dc @ dc / n
    for k in range(1, lag + 1):
        lrv += 2 * (1 - k / (lag + 1)) * (dc[k:] @ dc[:-k]) / n
    if lrv <= 0:
        return {"mean_diff": float(d.mean()), "stat": None, "p": None, "lag": lag}
    stat = d.mean() / math.sqrt(lrv / n)
    return {"mean_diff": float(d.mean()), "stat": float(stat),
            "p": float(2 * (1 - norm.cdf(abs(stat)))), "lag": lag}  # fmt: skip


def _har_design(gk: np.ndarray) -> np.ndarray:
    """Rows t: [1, v_t, mean v_{t-4..t}, mean v_{t-21..t}] (NaN for t < 21)."""
    s = pd.Series(gk)
    return np.column_stack([np.ones(len(s)), s, s.rolling(5).mean(), s.rolling(22).mean()])


def evaluate(df: pd.DataFrame, oos: int = 500, refit: int = 21, window: int = 1500,
             price_limits: bool = False) -> dict:  # fmt: skip
    """Rolling one-step out-of-sample comparison; see the module docstring."""
    y, gk_s, quality = returns(df, price_limits)
    n = len(y)
    if n < MIN_FIT + MIN_OOS:
        return {"available": False,
                "reason": f"needs >= {MIN_FIT + MIN_OOS} daily returns, have {n}"}  # fmt: skip
    oos = min(oos, n - MIN_FIT)
    s0 = n - oos
    yv = y.to_numpy()
    target = yv[s0:] ** 2
    fc = {"ewma": ewma_variance(yv, LAMBDA)[s0:n]}
    meta = {"ewma": {"status": "ok", "refits": 0}}
    for name in SPECS:
        out, prev, failed, fallback, pers = np.empty(oos), None, 0, 0, []
        for b in range(s0, n, refit):
            k = min(refit, n - b)
            res, _ = _fit(y, name, max(0, b - window), b)
            if res is None:
                failed += 1
                res = prev
            else:
                pers.append(_persistence(name, res.params))
                prev = res
            if res is None:
                out[b - s0 : b - s0 + k] = fc["ewma"][b - s0 : b - s0 + k]
                fallback += 1
                continue
            f = res.forecast(horizon=1, start=b - 1, reindex=False).variance.to_numpy()[:k, 0]
            out[b - s0 : b - s0 + k] = f
        fc[name] = out
        blocks = math.ceil(oos / refit)
        meta[name] = {
            "status": "ok" if fallback < blocks else "failed",
            "refits": blocks,
            "failed_refits": failed,
            "fallback_blocks": fallback,
            "persistence": {"min": min(pers), "median": float(np.median(pers)), "max": max(pers)}
            if pers
            else None,  # fmt: skip
        }
    if gk_s is not None and gk_s.notna().all():
        gk = gk_s.to_numpy()  # aligned with returns
        X = _har_design(gk)
        out, floored = np.empty(oos), 0
        for b in range(s0, n, refit):
            k = min(refit, n - b)
            rows = np.arange(max(21, b - window), b - 1)  # regressors at t, target y[t+1]
            beta, *_ = np.linalg.lstsq(X[rows], yv[rows + 1] ** 2, rcond=None)
            f = X[b - 1 : b - 1 + k] @ beta
            floor = 0.01 * np.mean(yv[rows + 1] ** 2)
            floored += int((f < floor).sum())
            out[b - s0 : b - s0 + k] = np.maximum(f, floor)
        fc["har"] = out
        meta["har"] = {"status": "ok", "refits": math.ceil(oos / refit), "floored": floored}
    else:
        meta["har"] = {"status": "unavailable", "reason": "needs open, high and low prices"}
    models, base = {}, None
    for name, h in fc.items():
        ql = np.log(h) + target / h
        if name == "ewma":
            base = ql
        mse = float(((target - h) ** 2).mean())
        models[name] = meta[name] | {"label": LABELS[name], "qlike": float(ql.mean()),
                                     "mse": mse, "_ql": ql}  # fmt: skip
    for name, m in models.items():
        ql = m.pop("_ql")
        m["vs_ewma"] = _dm(ql, base) if name != "ewma" else None
    for name, m in meta.items():
        if name not in models:
            models[name] = m | {"label": LABELS[name]}
    ok = {k: m for k, m in models.items() if m["status"] == "ok"}
    best = min(ok, key=lambda k: ok[k]["qlike"])
    dm = ok[best]["vs_ewma"]
    if best != "ewma" and dm and dm["p"] is not None and dm["p"] < 0.05 and dm["mean_diff"] < 0:
        preferred, why = best, f"lowest QLIKE and significantly better than EWMA (p {dm['p']:.3f})"
    elif best == "ewma":
        preferred, why = "ewma", "EWMA has the lowest out-of-sample QLIKE"
    else:
        preferred = "ewma"
        p = dm["p"] if dm else None
        why = (f"{LABELS[best]} has the lowest QLIKE but is not significantly better than EWMA"
               + (f" (p {p:.3f})" if p is not None else ""))  # fmt: skip
    return {
        "available": True,
        "n_returns": n,
        "data_quality": quality,
        "oos": oos,
        "oos_start": y.index[s0].isoformat(),
        "refit_every": refit,
        "window": window,
        "target": "squared daily log return (percent^2)",
        "models": models,
        "best_by_qlike": best,
        "preferred": preferred,
        "preferred_reason": why,
    }


def term_structure(df: pd.DataFrame, horizons: list[int], ppy: float | None,
                   window: int = 1500, price_limits: bool = False) -> dict:  # fmt: skip
    """Forecast volatility over each horizon (trading days) from fits on the latest window.
    A forecast whose one-day sigma is more than 3x (or under 1/3 of) the last year's realized
    sigma is flagged implausible."""
    y, _, _ = returns(df, price_limits)
    n = len(y)
    if n < MIN_FIT:
        return {"available": False, "reason": f"needs >= {MIN_FIT} daily returns, have {n}"}
    H = max(horizons)
    paths = {"ewma": np.full(H, ewma_variance(y.to_numpy(), LAMBDA)[-1])}
    fits = {}
    for name in SPECS:
        res, why = _fit(y, name, max(0, n - window), n)
        if res is None:
            fits[name] = {"status": "failed", "reason": why}
            continue
        sim = name == "egarch" and H > 1  # EGARCH has no analytic multi-step forecast
        kw = {"method": "simulation", "simulations": 2000,
              "rng": np.random.default_rng(SEED).standard_normal} if sim else {}  # fmt: skip
        f = res.forecast(horizon=H, start=n - 1, reindex=False, **kw)
        paths[name] = f.variance.to_numpy()[-1]
        fits[name] = {"status": "ok", "params": {k: float(v) for k, v in res.params.items()},
                      "persistence": _persistence(name, res.params),
                      "method": "simulation (seeded)" if sim else "analytic"}  # fmt: skip
    realized = float(y.iloc[-250:].std(ddof=1))
    for name, path in paths.items():
        ratio = math.sqrt(path[0]) / realized if realized > 0 else None
        info = fits.setdefault(name, {"status": "ok", "method": "recursion"})
        info["one_day_vs_realized"] = ratio
        if ratio is not None and not 1 / 3 <= ratio <= 3:
            info["implausible"] = True
    rows = []
    for h in horizons:
        row = {"days": h}
        for name, path in paths.items():
            var_h = float(path[:h].sum())  # percent^2 over h days
            annual = math.sqrt(var_h / h * ppy) / 100 if ppy else None
            row[name] = {"sigma_horizon": math.sqrt(var_h) / 100, "sigma_annual": annual}
        rows.append(row)
    return {"available": True, "fits": fits, "horizons": rows, "realized_1y_daily_pct": realized,
            "fit_window": min(window, n), "periods_per_year": ppy}  # fmt: skip
