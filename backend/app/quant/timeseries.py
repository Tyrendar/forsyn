"""Time-series diagnostics of one price series: stationarity, structural breaks and ARIMA
baselines against a random walk.

- Stationarity: ADF (H0 unit root, lags by AIC) and KPSS (H0 level-stationary) on the log price
  and on log returns, read jointly. KPSS p-values are interpolated in a table bounded to
  [0.01, 0.10]; values at a bound are reported as such.
- Breaks: CUSUM of OLS residuals for the mean of returns (H0 stable mean); variance regimes by
  binary segmentation of squared returns (normal likelihood, minimum segment length). A break
  is kept only when the likelihood gain beats the LWZ penalty (Liu, Wu & Zidek; recommended by
  Bai & Perron over BIC, which over-splits). A Bai-Perron-style search, not the full
  dynamic-programming estimator.
- ARIMA(p, 0, q) on log returns, (p, q) among ORDERS chosen by AIC on the training part; one-step
  forecasts over the last `oos` returns with parameters refit every `refit` returns on past data
  only. Benchmarks: zero return (random walk in price). Reported: MSE, out-of-sample R^2
  (Campbell-Thompson), Diebold-Mariano on squared errors, direction hit rate with a binomial
  test (uninformative for ARIMA(0,0,0): a constant forecast only measures the drift). All are
  gross of trading costs. Predictability claims need all of these; one good number is not
  enough.
"""

import math
import warnings

import numpy as np
import pandas as pd
from scipy.stats import binomtest
from statsmodels.stats.diagnostic import breaks_cusumolsresid
from statsmodels.tools.sm_exceptions import ConvergenceWarning, InterpolationWarning
from statsmodels.tsa.arima.model import ARIMA
from statsmodels.tsa.stattools import adfuller, kpss

from app.quant.volforecast import _dm

MIN_OBS = 250
ORDERS = [(0, 0), (1, 0), (0, 1), (1, 1), (2, 0), (0, 2)]  # (p, q): enough for daily returns


def _adf_kpss(x: np.ndarray) -> dict:
    a = adfuller(x, autolag="AIC", result_object=False)
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always", InterpolationWarning)
        k = kpss(x, regression="c", nlags="auto")
    bound = any(issubclass(x.category, InterpolationWarning) for x in w)
    adf_rej, kpss_rej = a[1] < 0.05, k[1] < 0.05
    verdict = {
        (True, False): "stationary",
        (False, True): "unit root (non-stationary)",
        (False, False): "inconclusive (neither test rejects)",
        (True, True): "conflicting (both reject: possibly trend- or break-stationary)",
    }[(adf_rej, kpss_rej)]
    return {"adf": {"stat": float(a[0]), "p": float(a[1]), "lags": int(a[2]), "n": int(a[3])},
            "kpss": {"stat": float(k[0]), "p": float(k[1]), "lags": int(k[2]),
                     "p_at_table_bound": bound},
            "verdict": verdict}  # fmt: skip


def stationarity(close: pd.Series) -> dict:
    lp = np.log(close.to_numpy(dtype=float))
    return {"log_price": _adf_kpss(lp), "log_returns": _adf_kpss(np.diff(lp))}


def _segment_ll(x2: np.ndarray) -> float:
    v = max(float(x2.mean()), 1e-18)
    return -0.5 * len(x2) * (math.log(2 * math.pi * v) + 1)


def variance_breaks(r: pd.Series, min_seg: int = 60, max_breaks: int = 5) -> list[dict]:
    """Binary segmentation of variance regimes (normal likelihood, LWZ penalty per break)."""
    x2 = (r - r.mean()).to_numpy() ** 2
    n = len(x2)
    penalty = 2 * 0.299 * math.log(n) ** 2.1 / 2  # LWZ, two parameters per extra break
    cuts = [0, n]
    for _ in range(max_breaks):
        best = None
        for a, b in zip(cuts, cuts[1:], strict=False):
            if b - a < 2 * min_seg:
                continue
            base = _segment_ll(x2[a:b])
            cs = np.cumsum(x2[a:b])
            for k in range(a + min_seg, b - min_seg):
                left = cs[k - a - 1] / (k - a)
                right = (cs[-1] - cs[k - a - 1]) / (b - k)
                ll_l = -0.5 * (k - a) * (math.log(2 * math.pi * max(left, 1e-18)) + 1)
                ll_r = -0.5 * (b - k) * (math.log(2 * math.pi * max(right, 1e-18)) + 1)
                gain = ll_l + ll_r - base
                if best is None or gain > best[0]:
                    best = (gain, k)
        if best is None or best[0] <= penalty:
            break
        cuts = sorted([*cuts, best[1]])
    out = []
    for a, b in zip(cuts, cuts[1:], strict=False):
        out.append({"start": r.index[a].isoformat(), "end": r.index[b - 1].isoformat(),
                    "n": b - a, "sd": float(np.sqrt(x2[a:b].mean()))})  # fmt: skip
    return out


def breaks(close: pd.Series) -> dict:
    r = np.log(close / close.shift(1)).dropna()
    resid = (r - r.mean()).to_numpy()
    stat, p, _ = breaks_cusumolsresid(resid, ddof=1)
    regimes = variance_breaks(r)
    return {"cusum_mean": {"stat": float(stat), "p": float(p), "stable": bool(p >= 0.05)},
            "variance_regimes": regimes, "variance_breaks": len(regimes) - 1}  # fmt: skip


def _fit(y: np.ndarray, order: tuple[int, int]):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        warnings.simplefilter("ignore", UserWarning)
        return ARIMA(y, order=(order[0], 0, order[1]), trend="c").fit()


def arima_baseline(close: pd.Series, oos: int = 500, refit: int = 126, window: int = 1000) -> dict:
    r = np.log(close / close.shift(1)).dropna()
    y = r.to_numpy() * 100  # percent
    n = len(y)
    if n < MIN_OBS + 100:
        return {"available": False, "reason": f"needs >= {MIN_OBS + 100} returns, have {n}"}
    oos = min(oos, n - MIN_OBS)
    s0 = n - oos
    aics = {}
    for o in ORDERS:
        try:
            aics[o] = _fit(y[max(0, s0 - window) : s0], o).aic
        except (ValueError, np.linalg.LinAlgError):
            continue
    order = min(aics, key=aics.get)
    pred, refits = np.empty(oos), 0
    for b in range(s0, n, refit):
        k = min(refit, n - b)
        a = max(0, b - window)
        res = _fit(y[a:b], order)
        refits += 1
        # one-step predictions with these parameters, conditioning on data up to t-1 only
        f = ARIMA(y[a : b + k], order=(order[0], 0, order[1]), trend="c").filter(res.params)
        pred[b - s0 : b - s0 + k] = f.get_prediction(start=b - a, end=b - a + k - 1).predicted_mean
    act = y[s0:]
    e_m, e_0 = (act - pred) ** 2, act**2
    hits = int(np.sum(np.sign(pred) == np.sign(act)))
    nz = int(np.sum((act != 0) & (pred != 0)))
    return {
        "available": True, "order": [order[0], 0, order[1]], "aic_by_order":
        {f"{p},0,{q}": float(v) for (p, q), v in aics.items()},
        "oos": oos, "oos_start": r.index[s0].isoformat(), "refits": refits,
        "mse_model": float(e_m.mean()), "mse_random_walk": float(e_0.mean()),
        "r2_oos": float(1 - e_m.sum() / e_0.sum()),
        "dm_vs_random_walk": _dm(e_m, e_0),
        "direction": {"hits": hits, "n": nz,
                      "p": float(binomtest(hits, nz, 0.5).pvalue) if nz else None,
                      # a constant forecast's hit rate is just the share of up (or down) days
                      "informative": order != (0, 0)},
        "units": "percent log returns",
    }  # fmt: skip


def clean_close(df: pd.DataFrame, price_limits: bool) -> tuple[pd.Series, dict]:
    """Closes rebuilt from log returns with data breaks dropped (price-limited markets)."""
    from app.quant.volforecast import returns

    y, _, quality = returns(df, price_limits)
    close = pd.Series(np.exp(np.r_[0, np.cumsum(y.to_numpy() / 100)]),
                      index=[df.index[0], *y.index])  # fmt: skip
    return close, quality


def report(close: pd.Series) -> dict:
    close = close.dropna()
    if len(close) < MIN_OBS:
        return {"available": False, "reason": f"needs >= {MIN_OBS} closes, have {len(close)}"}
    return {"available": True, "n": len(close), "first": close.index[0].isoformat(),
            "last": close.index[-1].isoformat(), "stationarity": stationarity(close),
            "breaks": breaks(close), "arima": arima_baseline(close)}  # fmt: skip
