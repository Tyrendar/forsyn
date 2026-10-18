"""Locally computed statistics fed to the analysts: hand-checkable SYNTHETIC series."""

import numpy as np
import pandas as pd
import pytest
from scipy import stats as sps

from app.quant import conditional as qc
from app.quant import liquidity as ql
from app.quant import stats as qs
from app.quant import volatility as qv


def frame(close, high=None, low=None, open_=None, start="2020-01-01") -> pd.DataFrame:
    c = np.asarray(close, dtype=float)
    idx = pd.date_range(start, periods=len(c), freq="D", tz="UTC")
    return pd.DataFrame(
        {
            "open": c if open_ is None else open_,
            "high": c if high is None else high,
            "low": c if low is None else low,
            "close": c,
        },
        index=idx,
    )


def walk(n: int, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, n)))
    o = np.r_[100, c[:-1]]
    w = np.abs(rng.normal(0, 0.01, n))
    return frame(c, np.maximum(o, c) * (1 + w), np.minimum(o, c) * (1 - w), o)


# ---------- state and no look-ahead ----------


def test_state_features_use_only_past_data() -> None:
    df = walk(700, seed=1)
    full = qc.state_features(df, year_bars=252, locks=True)
    for k in (30, 260, 400, 699):
        part = qc.state_features(df.iloc[:k], year_bars=252, locks=True)
        pd.testing.assert_frame_equal(part, full.iloc[:k])
    # Changing the future does not change any past state.
    future = df.copy()
    future.iloc[500:] *= 3
    pd.testing.assert_frame_equal(qc.state_features(future, 252, True).iloc[:500], full.iloc[:500])


def test_lock_state_streaks() -> None:
    c = [100, 105, 110, 108, 103, 103]
    h = [101, 105, 110, 109, 103, 103]
    lo = [99, 105, 110, 107, 103, 103]
    assert qc.lock_state(frame(c, h, lo)) == [
        "not locked", "locked up 1", "locked up 2+", "not locked", "locked down 1",
        "not locked",  # one price but unchanged close: no direction
    ]  # fmt: skip


def test_thin_keeps_non_overlapping_samples() -> None:
    assert qc.thin(np.array([0, 1, 2, 5, 6, 11]), 5).tolist() == [0, 5, 11]


def test_similar_state_excludes_current_bar_and_incomplete_windows() -> None:
    df = walk(400, seed=2)
    st = qc.similar_state(df, gap=20)
    assert not st["mask"].iloc[-20:].any()  # outcome window not complete yet
    assert st["used"] and st["used"][0] == "regime"


def test_similar_state_drops_features_until_enough_matches() -> None:
    df = walk(240, seed=3)  # too short for the 52-week feature, few matches overall
    st = qc.similar_state(df, year_bars=252, gap=20, min_n=30)
    assert "high52" in st["unknown"]
    assert len(st["used"]) == 1 and st["dropped"]  # backed off to a single feature


# ---------- forward returns ----------


def test_forward_returns_on_constant_growth() -> None:
    df = frame(100 * 1.01 ** np.arange(40))
    mask = pd.Series(True, index=df.index)
    r5 = qc.forward_returns(df, mask, horizons=(5,), n_boot=200)[0]
    # 35 bars have a known 5-bar outcome; non-overlapping: bars 0, 5, ..., 30 -> 7 samples.
    assert r5["n"] == 7 and r5["n_overlapping"] == 35
    assert r5["mean"] == pytest.approx(1.01**5 - 1)
    assert r5["median"] == pytest.approx(1.01**5 - 1)
    assert r5["positive"] == 1.0 and r5["small_sample"]
    assert r5["mean_ci95"] == pytest.approx((1.01**5 - 1, 1.01**5 - 1))
    assert r5["baseline_n"] == 7


def test_forward_returns_use_only_matched_bars() -> None:
    # Up 10% then down 10%, alternating; matching only the "before an up bar" bars.
    c = [100.0]
    for i in range(60):
        c.append(c[-1] * (1.1 if i % 2 == 0 else 1 / 1.1))
    df = frame(c)
    mask = pd.Series(np.arange(len(c)) % 2 == 0, index=df.index)
    r1 = qc.forward_returns(df, mask, horizons=(1,), n_boot=100)[0]
    assert r1["mean"] == pytest.approx(0.1) and r1["positive"] == 1.0
    assert r1["baseline_mean"] == pytest.approx((0.1 + (1 / 1.1 - 1)) / 2, abs=0.01)


# ---------- target vs stop hit rates ----------


def hit_frame(locked_bars: tuple[int, ...] = ()) -> pd.DataFrame:
    """Flat 100 with high 101 / low 99 (TR = ATR = 2) except: bar 22 high 102.5 (+1 ATR from
    the 100 entry), bar 23 low 95 (-2 ATR is 96)."""
    n = 30
    o, h, lo, c = (np.full(n, v) for v in (100.0, 101.0, 99.0, 100.0))
    h[22], lo[22] = 102.5, 99.5
    lo[23] = 95.0
    for i in locked_bars:
        o[i] = h[i] = lo[i] = c[i] = h[i] if i == 22 else c[i]
    return frame(c, h, lo, o)


def at(df: pd.DataFrame, i: int) -> pd.Series:
    m = pd.Series(False, index=df.index)
    m.iloc[i] = True
    return m


def test_hit_rates_hand_checked() -> None:
    df = hit_frame()
    res = {r["k"]: r for r in qc.hit_rates(df, at(df, 20), horizon=5)}
    assert (res[1]["target"], res[1]["stop"]) == (1, 0)  # 102 reached on bar 22
    assert (res[2]["target"], res[2]["stop"]) == (0, 1)  # 96 broken on bar 23
    assert res[3]["timeout"] == 1  # neither 106 nor 94 within 5 bars
    assert all(r["n"] == 1 and r["small_sample"] for r in res.values())
    short = {r["k"]: r for r in qc.hit_rates(df, at(df, 20), horizon=5, direction="short")}
    assert short[1]["stop"] == 1  # short stop 102 hit on bar 22 before the 98 target


def test_hit_rates_respect_locked_sessions() -> None:
    df = hit_frame(locked_bars=(22,))
    res = {r["k"]: r for r in qc.hit_rates(df, at(df, 20), horizon=5, skip_locked=True)}
    # The touch of 102.5 happened on a locked session: not executable; the stop hits next bar.
    assert (res[1]["target"], res[1]["stop"]) == (0, 1)
    locked_entry = hit_frame(locked_bars=(21,))
    res = qc.hit_rates(locked_entry, at(locked_entry, 20), horizon=5, skip_locked=True)
    assert res[0]["n"] == 0 and res[0]["unexecutable_entries"] == 1


def test_hit_rates_skip_incomplete_windows_and_count_both_hit_as_stop() -> None:
    df = hit_frame()
    assert qc.hit_rates(df, at(df, 27), horizon=5)[0]["n"] == 0  # window runs past the end
    both = df.copy()
    both.iloc[22, both.columns.get_loc("low")] = 97.0  # bar 22 touches 102 and 98
    assert qc.hit_rates(both, at(both, 20), ks=(1,), horizon=5)[0]["stop"] == 1


def test_hit_rate_study_entry_point() -> None:
    out = qc.hit_rate_study(walk(600, seed=4), horizon=20)
    assert {r["k"] for r in out["results"]} == {1, 2, 3} and out["used"]
    for r in out["results"]:
        assert r["target"] + r["stop"] + r["timeout"] == r["n"]


# ---------- volatility ----------


def test_ewma_recursion_hand_checked() -> None:
    v = qv.ewma_variance(np.array([0.01, -0.01, 0.02]), lam=0.94, seed_n=2)
    assert v.tolist() == pytest.approx([0.0002, 0.000194, 0.00018836, 0.0002010584])


def test_garch_horizon_variance_and_fit() -> None:
    g = {"long_run_var": 1.0, "persistence": 0.5, "next_var": 2.0}
    assert qv.garch_horizon_var(g, 3) == pytest.approx(2 + 1.5 + 1.25)
    assert not qv.garch11(np.zeros(100))["ok"]  # too short
    # Simulated GARCH(1,1): omega 1e-5, alpha 0.1, beta 0.85.
    rng = np.random.default_rng(0)
    n, w, a, b = 4000, 1e-5, 0.1, 0.85
    r, v = np.zeros(n), w / (1 - a - b)
    for t in range(n):
        r[t] = np.sqrt(v) * rng.standard_normal()
        v = w + a * r[t] ** 2 + b * v
    fit = qv.garch11(r, min_obs=500)
    assert fit["ok"]
    assert fit["alpha"] == pytest.approx(a, abs=0.05) and fit["beta"] == pytest.approx(b, abs=0.08)


def test_vol_forecast_scales_and_short_series() -> None:
    assert qv.vol_forecast(walk(50)["close"]) is None
    v = qv.vol_forecast(walk(800, seed=5)["close"])
    assert v["ewma"][20] == pytest.approx(v["ewma"][1] * np.sqrt(20))
    assert 0 <= v["band_breach"] <= 0.2 and v["band_n"] == 799 - 30


# ---------- robustness ----------


def test_wilson_interval() -> None:
    assert qs.wilson(5, 10) == pytest.approx((0.2366, 0.7634), abs=1e-4)
    assert qs.wilson(0, 10) == pytest.approx((0.0, 0.2775), abs=1e-4)
    assert qs.wilson(0, 0) is None


def test_deflated_sharpe_hand_checked() -> None:
    # Normal returns (skew 0, kurtosis 3): denominator sqrt(1 + 0.5 * 0.1^2) = 1.0025.
    d = qs.deflated_sharpe(0.1, [0.1, 0.0], t=101, skew=0.0, kurtosis=3.0)
    sr0 = np.sqrt(0.005) * qs.EULER_GAMMA * sps.norm.ppf(1 - 1 / (2 * np.e))  # Phi^-1(.5) = 0
    assert d["sr0"] == pytest.approx(sr0) and sr0 == pytest.approx(0.0368, abs=1e-4)
    assert d["psr"] == pytest.approx(0.8407, abs=1e-3)
    assert d["dsr"] == pytest.approx(0.7357, abs=1e-3)
    assert d["dsr"] < d["psr"]
    assert qs.deflated_sharpe(0.1, [0.1], t=101, skew=0, kurtosis=3) is None


def test_trade_bootstrap_total() -> None:
    assert qs.trade_bootstrap_total([0.1, 0.1, 0.1]) == pytest.approx((0.331, 0.331))
    lo, hi = qs.trade_bootstrap_total([0.1, -0.1])
    assert 0.9**2 - 1 <= lo <= hi <= 1.1**2 - 1
    assert qs.trade_bootstrap_total([0.1]) is None


# ---------- locked sessions ----------


def test_lock_stats_hand_checked() -> None:
    c = [100, 95, 90, 92, 96, 91, 93, 93]
    h = [101, 95, 90, 93, 96, 91, 94, 94]
    lo = [99, 95, 90, 91, 96, 91, 92, 92]
    s = ql.lock_stats(frame(c, h, lo))
    assert s["locked_share"] == pytest.approx(4 / 8)
    assert (s["down_share"], s["up_share"]) == pytest.approx((3 / 8, 1 / 8))
    assert (s["longest_down"], s["longest_down_end"]) == (2, "2020-01-03")
    # Locked-down days with a next session: bars 1, 2, 5; only 1 -> 2 stays locked down.
    assert s["p_down_after_down"] == pytest.approx(1 / 3) and s["down_after_down_n"] == 3
    assert s["current"] == "not locked" and s["current_streak"] == 0
    tail = ql.lock_stats(frame(c[:3], h[:3], lo[:3]))
    assert (tail["current"], tail["current_streak"]) == ("locked down", 2)


def test_lock_stats_without_locks() -> None:
    s = ql.lock_stats(walk(100))
    assert s["locked_share"] == 0 and s["p_down_after_down"] is None
    assert s["p_down_after_down_ci95"] is None


# ---------- cross-asset ----------


def test_aligned_beta_on_common_dates() -> None:
    b = walk(300, seed=6)["close"]
    a = (b**2 / 100).drop(b.index[::7])  # log-returns exactly 2x, some dates missing
    d = qs.aligned_beta(a, b)
    assert d["beta"] == pytest.approx(2.0) and d["corr"] == pytest.approx(1.0)
    assert d["dates"] == len(a) and d["n"] == len(a) - 1
    w = qs.aligned_beta(a, b, step=5)
    assert w["beta"] == pytest.approx(2.0) and w["n"] == (len(a) - 1) // 5
    few = qs.aligned_beta(a.iloc[:10], b)
    assert few["beta"] is None and few["n"] == 9
