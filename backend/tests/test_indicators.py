"""Indicator validation: hand-computed examples, mathematical properties, and cross-checks
against the independent `ta` library after warm-up (its seeding conventions differ, but
recursive smoothers converge). All series are SYNTHETIC (seeded random walk)."""

import numpy as np
import pandas as pd
import pytest
import ta

from app.analysis import indicators as ind


@pytest.fixture(scope="module")
def ohlc() -> pd.DataFrame:
    rng = np.random.default_rng(42)
    n = 1500
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    spread = np.abs(rng.normal(0, 0.006, n)) * close
    open_ = close * np.exp(rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    vol = rng.integers(1_000, 10_000, n).astype(float)
    idx = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol},
                        index=idx)  # fmt: skip


WARM = 500  # compare only after seeding differences have decayed (< 1e-9 relative)


def close_enough(a: pd.Series, b: pd.Series, tol: float = 1e-7) -> None:
    a, b = a.iloc[WARM:], b.iloc[WARM:]
    assert a.notna().all() and b.notna().all()
    np.testing.assert_allclose(a.to_numpy(), b.to_numpy(), rtol=tol, atol=tol)


# ---------- hand-computed ----------


def test_sma_and_ema_by_hand() -> None:
    x = pd.Series([1.0, 2, 3, 4, 5])
    assert ind.sma(x, 3).tolist()[2:] == [2.0, 3.0, 4.0]
    # seed = mean(1,2,3) = 2 at t=2; alpha = 0.5: 2 + .5*(4-2) = 3; 3 + .5*(5-3) = 4
    e = ind.ema(x, 3)
    assert e.isna().tolist()[:2] == [True, True] and e.tolist()[2:] == [2.0, 3.0, 4.0]


def test_wilder_rsi_by_hand() -> None:
    # diffs: +1, +1, -1, +1 ; n=2 -> seed gain = mean(1,1)=1, loss = 0 at t=2 -> RSI 100
    # t=3: gain = 1 + .5*(0-1) = .5, loss = 0 + .5*(1-0) = .5 -> RSI 50
    # t=4: gain = .5 + .5*(1-.5) = .75, loss = .25 -> RS 3 -> RSI 75
    r = ind.rsi(pd.Series([10.0, 11, 12, 11, 12]), 2)
    assert r.isna().tolist()[:2] == [True, True]
    assert r.tolist()[2:] == pytest.approx([100.0, 50.0, 75.0])


def test_true_range_and_roc_by_hand() -> None:
    h, lo, c = pd.Series([10.0, 12, 11]), pd.Series([9.0, 10, 8]), pd.Series([9.5, 11, 9])
    assert ind.true_range(h, lo, c).tolist() == [1.0, 2.5, 3.0]  # max(H-L, |H-Cp|, |L-Cp|)
    assert ind.roc(pd.Series([100.0, 110, 99]), 1).tolist()[1:] == pytest.approx([10.0, -10.0])


def test_bollinger_population_std_by_hand() -> None:
    b = ind.bollinger(pd.Series([1.0, 2, 3]), 3, 2)
    sd = np.std([1, 2, 3])  # ddof=0
    assert b["mid"].iloc[-1] == 2 and b["upper"].iloc[-1] == pytest.approx(2 + 2 * sd)
    assert b["pct_b"].iloc[-1] == pytest.approx((3 - (2 - 2 * sd)) / (4 * sd))


# ---------- properties ----------


def test_properties(ohlc: pd.DataFrame) -> None:
    c = ohlc["close"]
    r = ind.rsi(c).dropna()
    assert ((r >= 0) & (r <= 100)).all()
    const = pd.Series([5.0] * 50)
    assert ind.ema(const, 10).dropna().eq(5).all()
    assert ind.rsi(const, 14).dropna().eq(50).all()
    assert ind.bollinger(const, 20)["bandwidth"].dropna().eq(0).all()
    assert ind.bollinger(const, 20)["pct_b"].dropna().empty  # undefined, not invented
    a = ind.adx(ohlc["high"], ohlc["low"], c).dropna()
    assert ((a["adx"] >= 0) & (a["adx"] <= 100)).all()
    assert (ind.atr(ohlc["high"], ohlc["low"], c).dropna() > 0).all()
    # monotonic rise: RSI 100, +DI dominates, MACD positive
    up = pd.Series(np.linspace(1, 100, 200))
    assert ind.rsi(up).dropna().eq(100).all()
    assert ind.macd(up)["macd"].dropna().gt(0).all()


def test_insufficient_history_yields_nan_not_values() -> None:
    x = pd.Series([1.0, 2, 3])
    assert ind.sma(x, 5).isna().all() and ind.ema(x, 5).isna().all()
    assert ind.rsi(x, 14).isna().all()


def test_missing_volume_is_never_zero() -> None:
    c = pd.Series([1.0, 2, 3, 2, 4])
    v = pd.Series([10.0, 10, np.nan, 10, 10])
    o = ind.obv(c, v)
    assert o.tolist()[:2] == [0.0, 10.0] and o.iloc[2:].isna().all()


# ---------- cross-checks against the `ta` library ----------


def test_matches_ta_library(ohlc: pd.DataFrame) -> None:
    h, lo, c, v = ohlc["high"], ohlc["low"], ohlc["close"], ohlc["volume"]
    close_enough(ind.sma(c, 20), ta.trend.sma_indicator(c, 20))
    close_enough(ind.ema(c, 20), ta.trend.ema_indicator(c, 20))
    close_enough(ind.rsi(c, 14), ta.momentum.rsi(c, 14))
    m = ind.macd(c)
    close_enough(m["macd"], ta.trend.macd(c))
    close_enough(m["signal"], ta.trend.macd_signal(c))
    close_enough(ind.roc(c, 10), ta.momentum.roc(c, 10))
    bb = ind.bollinger(c, 20, 2)
    close_enough(bb["upper"], ta.volatility.bollinger_hband(c, 20, 2))
    close_enough(bb["pct_b"], ta.volatility.bollinger_pband(c, 20, 2))
    close_enough(ind.atr(h, lo, c, 14), ta.volatility.average_true_range(h, lo, c, 14))
    # OBV's level is arbitrary: `ta` starts at +volume[0], Granville's OBV at 0. Compare changes.
    ours, theirs = ind.obv(c, v), ta.volume.on_balance_volume(c, v)
    assert (theirs - ours).nunique() == 1 and (theirs - ours).iloc[0] == v.iloc[0]


def test_adx_matches_ta_library(ohlc: pd.DataFrame) -> None:
    h, lo, c = ohlc["high"], ohlc["low"], ohlc["close"]
    a = ind.adx(h, lo, c, 14)
    t = ta.trend.ADXIndicator(h, lo, c, 14)
    close_enough(a["plus_di"], t.adx_pos(), tol=1e-6)
    close_enough(a["minus_di"], t.adx_neg(), tol=1e-6)
    close_enough(a["adx"], t.adx(), tol=1e-6)
