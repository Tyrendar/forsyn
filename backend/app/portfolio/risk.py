"""Value at risk and expected shortfall of a return series, their backtests, and stress windows.

VaR/ES are one-period losses as positive fractions at confidence `level`:
- historical: empirical quantile of losses and the mean beyond it;
- parametric: normal with the sample mean and standard deviation;
- filtered historical (FHS): returns standardized by an EWMA volatility (lambda 0.94), rescaled
  by the next-period EWMA forecast, then the historical quantile (responds to current risk).
Backtest: one-step-ahead VaR from the previous `window` returns, exceptions counted, and
Kupiec's unconditional coverage, Christoffersen's independence and conditional coverage tests
(likelihood ratios, chi-square p-values). Expected shortfall is reported, not backtested.
"""

import math

import numpy as np
import pandas as pd
from scipy.stats import chi2, norm

from app.quant.volatility import ewma_variance

VAR_METHODS = ("historical", "parametric", "filtered_historical")
# Named market episodes (date windows); evaluated only when every asset has data in them.
EPISODES = (
    ("Global financial crisis (Lehman to the S&P 500 low)", "2008-09-12", "2009-03-09"),
    ("COVID-19 crash (S&P 500 peak to trough)", "2020-02-19", "2020-03-23"),
    ("FTX collapse (crypto)", "2022-11-06", "2022-11-21"),
)


def var_es(r: np.ndarray, level: float = 0.99, method: str = "historical") -> tuple[float, float]:
    if method not in VAR_METHODS:
        raise ValueError(f"method must be one of {VAR_METHODS}")
    r = np.asarray(r, dtype=float)
    need = 60 if method == "filtered_historical" else 30
    if len(r) < need:
        raise ValueError(f"{method} VaR needs >= {need} returns, have {len(r)}")
    if method == "parametric":
        m, s = r.mean(), r.std(ddof=1)
        z = norm.ppf(level)
        return float(-(m - z * s)), float(-(m - s * norm.pdf(z) / (1 - level)))
    if method == "filtered_historical":
        v = ewma_variance(r, 0.94)
        z = r / np.sqrt(v[:-1])
        r = z[30:] * math.sqrt(v[-1])  # skip the EWMA seed period
    loss = -r
    q = float(np.quantile(loss, level))
    tail = loss[loss >= q]
    return q, float(tail.mean()) if len(tail) else q


def _lr_pvalue(lr: float, dof: int = 1) -> float:
    return float(1 - chi2.cdf(max(lr, 0.0), dof))


def _ll(x: int, n: int, p: float) -> float:
    if p <= 0 or p >= 1:
        return 0.0 if x in (0, n) else -math.inf
    return x * math.log(p) + (n - x) * math.log(1 - p)


def backtest(r: pd.Series, level: float = 0.99, method: str = "historical",
             window: int = 250) -> dict:  # fmt: skip
    x = r.to_numpy(dtype=float)
    n = len(x) - window
    if n < 50:
        return {"available": False, "reason": f"needs > {window + 50} returns, have {len(x)}"}
    hits = np.array([-x[t] > var_es(x[t - window : t], level, method)[0]
                     for t in range(window, len(x))])  # fmt: skip
    k, p = int(hits.sum()), 1 - level
    lr_uc = -2 * (_ll(k, n, p) - _ll(k, n, k / n))
    # Christoffersen: transitions between exception states
    a, b = hits[:-1], hits[1:]
    n00, n01 = int(np.sum(~a & ~b)), int(np.sum(~a & b))
    n10, n11 = int(np.sum(a & ~b)), int(np.sum(a & b))
    p01 = n01 / (n00 + n01) if n00 + n01 else 0.0
    p11 = n11 / (n10 + n11) if n10 + n11 else 0.0
    p1 = (n01 + n11) / (n00 + n01 + n10 + n11)
    lr_ind = -2 * (_ll(n01 + n11, n00 + n01 + n10 + n11, p1)
                   - _ll(n01, n00 + n01, p01) - _ll(n11, n10 + n11, p11))  # fmt: skip
    return {"available": True, "method": method, "level": level, "window": window, "n": n,
            "exceptions": k, "expected": n * p, "rate": k / n,
            "kupiec": {"lr": lr_uc, "p": _lr_pvalue(lr_uc)},
            "christoffersen_independence": {"lr": lr_ind, "p": _lr_pvalue(lr_ind)},
            "conditional_coverage": {"lr": lr_uc + lr_ind, "p": _lr_pvalue(lr_uc + lr_ind, 2)},
            "first": r.index[window].isoformat()}  # fmt: skip


def worst_windows(r: pd.Series, horizons=(1, 4, 13), top: int = 3) -> list[dict]:
    """Worst non-overlapping compounded returns over each horizon (in periods)."""
    out = []
    lr = np.log1p(r)
    for h in horizons:
        if len(r) < h + 1:
            continue
        roll = lr.rolling(h).sum().dropna().sort_values()
        taken: list[tuple[int, int]] = []
        for end, v in roll.items():
            j = r.index.get_loc(end)
            if any(not (j < s or j - h + 1 > e) for s, e in taken):
                continue
            taken.append((j - h + 1, j))
            out.append({"periods": h, "start": r.index[j - h + 1].isoformat(),
                        "end": end.isoformat(), "return": float(np.expm1(v))})  # fmt: skip
            if len(taken) == top:
                break
    return out


def episodes(R: pd.DataFrame, w: np.ndarray, labels: list[str]) -> list[dict]:
    """Compounded portfolio and asset returns over the named episodes the data covers."""
    out = []
    for name, a, b in EPISODES:
        lo, hi = pd.Timestamp(a, tz="UTC"), pd.Timestamp(b, tz="UTC")
        sub = R[(R.index > lo) & (R.index <= hi + pd.Timedelta(days=6))]
        if R.index[0] > lo or sub.empty:
            out.append({"episode": name, "window": [a, b], "covered": False})
            continue
        assets = (1 + sub).prod() - 1
        port = float((1 + sub @ w).prod() - 1)
        per = dict(zip(labels, assets.round(6).tolist(), strict=True))
        out.append({"episode": name, "window": [a, b], "covered": True, "portfolio": port,
                    "assets": per})  # fmt: skip
    return out
