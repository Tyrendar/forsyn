"""Cointegration of log price series in one currency (pairs and baskets).

Inputs are aligned log returns from `portfolio.data` (same breaks, FX and calendar rules),
cumulated into log price indices.
- Engle-Granger for each pair (both orderings; the smaller p is reported with its direction):
  OLS hedge ratio, ADF on the residual with MacKinnon p-values (statsmodels `coint`).
- Johansen (constant, lag order 1) for the whole basket: rank from trace and maximum-eigenvalue
  statistics at 95%.
- Spread diagnostics: half-life of mean reversion from an AR(1) on the spread (dS = a + b S),
  current z-score, and a hold-out check: the hedge ratio fitted on the first 70% and the
  residual tested on the last 30% with ADF.
- Multiple testing: with m pairs, Bonferroni and Benjamini-Hochberg adjusted p-values. A scan
  of many pairs finds "cointegrated" ones by chance. A pair is marked `credible` only when its
  Benjamini-Hochberg p < 0.05 AND the hold-out check passes; Johansen ranks share the same
  in-sample risk.
"""

import itertools
import math
import warnings

import numpy as np
import pandas as pd
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller, coint
from statsmodels.tsa.vector_ar.vecm import coint_johansen

HOLDOUT = 0.3
MAX_PAIRS = 105  # 15 instruments


def _half_life(spread: np.ndarray) -> float | None:
    ds, lag = np.diff(spread), spread[:-1]
    b = sm.OLS(ds, sm.add_constant(lag)).fit().params[1]
    return float(-math.log(2) / math.log(1 + b)) if -1 < b < 0 else None


def _pair(y: np.ndarray, x: np.ndarray) -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        stat, p, _ = coint(y, x)
    beta = sm.OLS(y, sm.add_constant(x)).fit().params
    spread = y - beta[1] * x - beta[0]
    cut = int(len(y) * (1 - HOLDOUT))
    b_in = sm.OLS(y[:cut], sm.add_constant(x[:cut])).fit().params
    held = y[cut:] - b_in[1] * x[cut:] - b_in[0]
    hold_p = float(adfuller(held, autolag="AIC", result_object=False)[1])
    sd = float(spread.std(ddof=1))
    return {"stat": float(stat), "p": float(p), "hedge_ratio": float(beta[1]),
            "half_life": _half_life(spread), "z_now": float(spread[-1] / sd) if sd else None,
            "holdout": {"hedge_ratio_in": float(b_in[1]), "adf_p": hold_p,
                        "holds": hold_p < 0.05}}  # fmt: skip


def _adjust(ps: list[float]) -> tuple[list[float], list[float]]:
    m = len(ps)
    bonf = [min(1.0, p * m) for p in ps]
    order = np.argsort(ps)
    bh = np.empty(m)
    prev = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        prev = min(prev, ps[i] * m / rank)
        bh[i] = prev
    return bonf, bh.tolist()


def analyze(logret: pd.DataFrame, labels: list[str], periods_per_year: float) -> dict:
    lp = logret.cumsum()
    n, k = lp.shape
    if n < 100:
        return {"available": False, "reason": f"needs >= 100 aligned observations, have {n}"}
    pairs = list(itertools.combinations(range(k), 2))
    if len(pairs) > MAX_PAIRS:
        return {"available": False, "reason": f"at most {MAX_PAIRS} pairs (15 instruments)"}
    X = lp.to_numpy()
    rows = []
    for i, j in pairs:
        a, b = _pair(X[:, i], X[:, j]), _pair(X[:, j], X[:, i])
        best, dep, ind = (a, i, j) if a["p"] <= b["p"] else (b, j, i)
        rows.append({"y": labels[dep], "x": labels[ind], **best})
    bonf, bh = _adjust([r["p"] for r in rows])
    for r, pb, ph in zip(rows, bonf, bh, strict=True):
        r["p_bonferroni"], r["p_bh"] = pb, ph
        # credible: survives the multiple-testing adjustment AND holds out of sample
        r["credible"] = ph < 0.05 and r["holdout"]["holds"]
        if r["half_life"] is not None:
            r["half_life_years"] = r["half_life"] / periods_per_year
    rows.sort(key=lambda r: r["p"])
    out = {"available": True, "n": n, "pairs": rows, "tests": len(rows),
           "first": lp.index[0].isoformat(), "last": lp.index[-1].isoformat()}  # fmt: skip
    if 2 <= k <= 12:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # complex-to-real casts inside statsmodels
            j = coint_johansen(X, det_order=0, k_ar_diff=1)
        trace_rank = int(sum(j.lr1 > j.cvt[:, 1]))
        eig_rank = int(sum(j.lr2 > j.cvm[:, 1]))
        out["johansen"] = {
            "trace": j.lr1.tolist(), "trace_crit95": j.cvt[:, 1].tolist(),
            "max_eig": j.lr2.tolist(), "max_eig_crit95": j.cvm[:, 1].tolist(),
            "rank_trace": trace_rank, "rank_max_eig": eig_rank,
            "note": "rank = number of independent cointegrating relations at 95% (sequential, "
                    "first non-rejection); constant term, one lagged difference",
        }  # fmt: skip
    return out
