"""Return and risk statistics. Every figure states its sample size; nothing is extrapolated.

Conventions: simple returns for P&L and drawdowns, log returns for volatility; risk-free rate 0
unless given; VaR/ES are reported as positive loss fractions of one period.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy import stats as sps


def simple_returns(close: pd.Series) -> pd.Series:
    return close.pct_change().dropna()


def log_returns(close: pd.Series) -> pd.Series:
    return np.log(close / close.shift(1)).dropna()


@dataclass
class Distribution:
    n: int
    mean: float
    std: float
    skew: float
    excess_kurtosis: float
    min: float
    max: float
    positive_share: float


def distribution(r: pd.Series) -> Distribution | None:
    r = r.dropna()
    if len(r) < 3:
        return None
    return Distribution(
        n=len(r), mean=float(r.mean()), std=float(r.std(ddof=1)),
        skew=float(sps.skew(r, bias=False)), excess_kurtosis=float(sps.kurtosis(r, bias=False)),
        min=float(r.min()), max=float(r.max()), positive_share=float((r > 0).mean()),
    )  # fmt: skip


@dataclass
class Drawdown:
    max_drawdown: float  # positive fraction, e.g. 0.25 = -25% from peak
    peak: pd.Timestamp | None
    trough: pd.Timestamp | None
    recovery: pd.Timestamp | None  # None if not yet recovered
    longest_days: float  # longest time below a previous peak (calendar days)


def drawdown(equity: pd.Series) -> Drawdown:
    if len(equity) < 2:
        return Drawdown(0.0, None, None, None, 0.0)
    peak = equity.cummax()
    dd = 1 - equity / peak
    trough = dd.idxmax()
    pk = equity.loc[:trough].idxmax()
    after = equity.loc[trough:]
    rec = after[after >= equity.loc[pk]]
    # Longest stretch from a peak until equity regains it (or until the end, if it never does).
    longest, peak_t, peak_v, under = 0.0, equity.index[0], float(equity.iloc[0]), False
    for t, v in equity.items():
        if v >= peak_v:
            if under:
                longest = max(longest, (t - peak_t).total_seconds() / 86400)
            peak_t, peak_v, under = t, float(v), False
        else:
            under = True
    if under:
        longest = max(longest, (equity.index[-1] - peak_t).total_seconds() / 86400)
    return Drawdown(float(dd.max()), pk, trough, rec.index[0] if len(rec) else None, longest)


@dataclass
class Sharpe:
    value: float | None  # annualized
    std_error: float | None  # annualized, Lo (2002) iid approximation
    ci95: tuple[float, float] | None
    n: int


def sharpe(r: pd.Series, periods_per_year: float | None, rf_per_period: float = 0.0) -> Sharpe:
    r = r.dropna() - rf_per_period
    n = len(r)
    sd = r.std(ddof=1) if n > 1 else 0.0
    # Zero (or float-noise) variance: Sharpe is undefined, not huge.
    if n < 2 or sd <= 1e-12 * max(1.0, abs(r.mean())) or not periods_per_year:
        return Sharpe(None, None, None, n)
    sr = r.mean() / sd  # per period
    se = np.sqrt((1 + 0.5 * sr**2) / n)
    k = np.sqrt(periods_per_year)
    v, s = float(sr * k), float(se * k)
    return Sharpe(v, s, (v - 1.96 * s, v + 1.96 * s), n)


@dataclass
class TailRisk:
    level: float
    var_historical: float | None
    es_historical: float | None
    var_normal: float | None
    n: int
    tail_obs: int  # observations beyond the historical VaR (small = unreliable ES)


def tail_risk(r: pd.Series, level: float = 0.95) -> TailRisk:
    """One-period VaR/ES as positive loss fractions (historical and Gaussian)."""
    r = r.dropna()
    n = len(r)
    if n < 20:
        return TailRisk(level, None, None, None, n, 0)
    q = float(np.quantile(r, 1 - level))
    tail = r[r <= q]
    var_n = float(-(r.mean() + r.std(ddof=1) * sps.norm.ppf(1 - level)))
    return TailRisk(level, -q, float(-tail.mean()), var_n, n, len(tail))


def annualized_return(equity: pd.Series) -> float | None:
    if len(equity) < 2 or equity.iloc[0] <= 0:
        return None
    years = (equity.index[-1] - equity.index[0]).total_seconds() / (365.25 * 86400)
    if years < 0.25:  # too short to annualize meaningfully
        return None
    return float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1)


def beta(r: pd.Series, bench: pd.Series) -> tuple[float | None, float | None, int]:
    """(beta, correlation, n) over common timestamps."""
    j = pd.concat([r, bench], axis=1, join="inner").dropna()
    if len(j) < 20:
        return None, None, len(j)
    cov = np.cov(j.iloc[:, 0], j.iloc[:, 1], ddof=1)
    return float(cov[0, 1] / cov[1, 1]), float(j.corr().iloc[0, 1]), len(j)


def correlation_matrix(returns: dict[str, pd.Series], min_obs: int = 30) -> dict:
    """Pairwise correlations on common timestamps; pairs with too few overlaps are None."""
    names = list(returns)
    out = {a: {} for a in names}
    for a in names:
        for b in names:
            j = pd.concat([returns[a], returns[b]], axis=1, join="inner").dropna()
            out[a][b] = (
                {"rho": float(j.corr().iloc[0, 1]), "n": len(j)}
                if len(j) >= min_obs
                else {"rho": None, "n": len(j)}
            )
    return out


def bootstrap_ci(
    r: pd.Series, stat, n_boot: int = 1000, block: int = 10, seed: int = 0, level: float = 0.95
) -> tuple[float, float] | None:
    """Moving-block bootstrap CI for `stat(returns)`; blocks keep short-range dependence."""
    x = r.dropna().to_numpy()
    n = len(x)
    if n < 2 * block:
        return None
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n - block + 1, size=(n_boot, int(np.ceil(n / block))))
    idx = (starts[:, :, None] + np.arange(block)).reshape(n_boot, -1)[:, :n]
    vals = np.array([stat(pd.Series(x[i])) for i in idx], dtype=float)
    vals = vals[np.isfinite(vals)]
    if not len(vals):
        return None
    a = (1 - level) / 2
    return float(np.quantile(vals, a)), float(np.quantile(vals, 1 - a))
