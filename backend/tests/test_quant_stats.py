"""Statistics validated by hand and against closed forms (SYNTHETIC data)."""

import numpy as np
import pandas as pd
import pytest

from app.quant import stats as qs


def idx(n: int) -> pd.DatetimeIndex:
    return pd.date_range("2024-01-01", periods=n, freq="D", tz="UTC")


def test_drawdown_by_hand() -> None:
    eq = pd.Series([100, 120, 90, 60, 80, 130, 120.0], index=idx(7))
    d = qs.drawdown(eq)
    assert d.max_drawdown == pytest.approx(0.5)  # 120 -> 60
    assert (d.peak, d.trough, d.recovery) == (eq.index[1], eq.index[3], eq.index[5])
    assert d.longest_days == pytest.approx(4)  # under water from day 1 until day 5
    still_down = qs.drawdown(pd.Series([100, 50, 60.0], index=idx(3)))
    assert still_down.recovery is None and still_down.max_drawdown == pytest.approx(0.5)


def test_sharpe_and_standard_error_closed_form() -> None:
    r = pd.Series([0.01, -0.005, 0.02, 0.0, 0.005] * 50)
    s = qs.sharpe(r, 252)
    sr = r.mean() / r.std(ddof=1)
    assert s.value == pytest.approx(sr * np.sqrt(252))
    assert s.std_error == pytest.approx(np.sqrt((1 + 0.5 * sr**2) / len(r)) * np.sqrt(252))
    assert s.ci95[0] < s.value < s.ci95[1] and s.n == 250
    assert qs.sharpe(pd.Series([0.01] * 10), 252).value is None  # zero variance: undefined
    assert qs.sharpe(r, None).value is None  # no annualization basis: not reported


def test_tail_risk_historical_and_normal() -> None:
    r = pd.Series(np.r_[np.full(95, 0.001), np.linspace(-0.05, -0.01, 5)])
    t = qs.tail_risk(r, 0.95)
    assert t.var_historical == pytest.approx(-np.quantile(r, 0.05))
    assert t.es_historical >= t.var_historical and t.tail_obs >= 5
    rng = np.random.default_rng(0)
    g = pd.Series(rng.normal(0, 0.01, 200_000))
    tn = qs.tail_risk(g, 0.99)
    assert tn.var_normal == pytest.approx(0.02326, rel=0.02)  # 2.326 sigma
    assert tn.var_historical == pytest.approx(tn.var_normal, rel=0.03)
    assert qs.tail_risk(r.iloc[:10]).var_historical is None  # too few observations


def test_distribution_and_annualized_return() -> None:
    d = qs.distribution(pd.Series([0.01, -0.01, 0.02, 0.0]))
    assert d.n == 4 and d.positive_share == 0.5
    eq = pd.Series([100.0, 121.0], index=pd.DatetimeIndex(["2020-01-01", "2022-01-01"], tz="UTC"))
    assert qs.annualized_return(eq) == pytest.approx(0.1, abs=1e-3)
    short = pd.Series([100.0, 110.0], index=idx(2))
    assert qs.annualized_return(short) is None  # < 3 months: not annualized


def test_beta_and_correlation_matrix() -> None:
    rng = np.random.default_rng(1)
    m = pd.Series(rng.normal(0, 0.01, 500), index=idx(500))
    a = 2 * m + pd.Series(rng.normal(0, 0.001, 500), index=idx(500))
    b, rho, n = qs.beta(a, m)
    assert b == pytest.approx(2, rel=0.02) and rho > 0.99 and n == 500
    cm = qs.correlation_matrix({"a": a, "m": m, "short": m.iloc[:10]})
    assert cm["a"]["m"]["rho"] > 0.99 and cm["a"]["short"]["rho"] is None


def test_bootstrap_ci_contains_estimate_and_is_reproducible() -> None:
    rng = np.random.default_rng(2)
    r = pd.Series(rng.normal(0.001, 0.01, 750))
    ci = qs.bootstrap_ci(r, lambda x: x.mean(), n_boot=500, seed=3)
    assert ci[0] < r.mean() < ci[1]
    assert ci == qs.bootstrap_ci(r, lambda x: x.mean(), n_boot=500, seed=3)
    assert qs.bootstrap_ci(r.iloc[:5], lambda x: x.mean()) is None
