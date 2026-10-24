"""TA-2: indicator library, swing structure, zones, regime and the multi-timeframe matrix.
Hand-computed values, cross-checks against the independent `ta` library after warm-up,
no-look-ahead checks and SYNTHETIC series with known structure."""

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest
import ta

from app.agents.evidence import technical_pack
from app.analysis import indicators as ind
from app.analysis.config import CALC_VERSION, TechnicalConfig
from app.analysis.regime import regime, trend_labels
from app.analysis.swings import alternate, breaks, confirmed_swings, provisional_swings, structure
from app.analysis.technical import FAMILIES, alignment, technical_report
from app.analysis.zones import zones
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from tests.test_analysis import frame
from tests.test_indicators import close_enough, ohlc  # noqa: F401  (fixture)
from tests.test_quant_evidence import markets  # noqa: F401  (fixture)
from tests.test_ta_foundation import rules

CFG = TechnicalConfig()
NOW = datetime(2026, 10, 24, tzinfo=UTC)


def ramp(n: int = 300, a: float = 5.0, b: float = 2.0) -> pd.Series:
    return pd.Series(a + b * np.arange(n, dtype=float))


# ---------- indicators: hand-computed and exact properties ----------


def test_weighted_and_lag_free_averages_by_hand() -> None:
    x = pd.Series([1.0, 2, 3, 4, 5])
    assert ind.wma(x, 3).tolist()[2:] == pytest.approx([14 / 6, 20 / 6, 26 / 6])
    assert np.isnan(ind.wma(x, 3).iloc[1])
    # EMA seeded with the SMA lags a straight line by exactly (n-1)/2, so DEMA and TEMA are exact.
    r = ramp()
    for f in (ind.dema, ind.tema):
        y = f(r, 10).dropna()
        np.testing.assert_allclose(y, r.loc[y.index], atol=1e-9)
    w = np.exp(-((np.arange(9) - 0.85 * 8) ** 2) / (2 * (9 / 6) ** 2))
    v = pd.Series(np.arange(20, dtype=float) ** 2)
    assert ind.alma(v).iloc[-1] == pytest.approx(np.dot(v.iloc[-9:], w) / w.sum())
    h = ind.hma(v, 16)
    expect = ind.wma(2 * ind.wma(v, 8) - ind.wma(v, 16), 4)
    pd.testing.assert_series_equal(h, expect)
    c = pd.Series([10.0, 11, 12, 11, 13]) * 0 + 7.0
    assert ind.kama(c).dropna().eq(7.0).all()  # constant in, constant out


def test_vwma_and_missing_volume() -> None:
    c, v = pd.Series([10.0, 20, 30]), pd.Series([1.0, 1, 2])
    assert ind.vwma(c, v, 3).iloc[-1] == pytest.approx((10 + 20 + 60) / 4)
    assert np.isnan(ind.vwma(c, pd.Series([1.0, np.nan, 2]), 3).iloc[-1])
    assert np.isnan(ind.vwma(c, pd.Series([0.0, 0, 0]), 3).iloc[-1])


def test_regression_efficiency_and_slopes() -> None:
    r = ramp(100, 5, 2)
    lr = ind.linreg(r, 20)
    assert lr["slope"].iloc[-1] == pytest.approx(2.0)
    assert lr["value"].iloc[-1] == pytest.approx(r.iloc[-1])
    assert lr["r2"].iloc[-1] == pytest.approx(1.0) and lr["sd"].iloc[-1] == pytest.approx(0.0)
    assert ind.efficiency_ratio(r, 10).iloc[-1] == pytest.approx(1.0)
    zig = pd.Series([1.0, 2] * 20)
    assert ind.efficiency_ratio(zig, 9).iloc[-1] == pytest.approx(1 / 9)  # 1 net / 9 path
    assert ind.efficiency_ratio(zig, 10).iloc[-1] == pytest.approx(0.0)  # back where it was
    assert ind.slope_pct(pd.Series([100.0, 110]), 1).iloc[-1] == pytest.approx(10.0)


def test_parabolic_sar_by_hand() -> None:
    h = pd.Series([10.0, 11, 12, 13, 12, 11])
    lo = pd.Series([9.0, 10, 11, 12, 10, 9])
    s = ind.psar(h, lo).tolist()
    # Wilder: SAR may not rise above the prior two lows; reversal resets it to the extreme.
    assert np.isnan(s[0])
    assert s[1:5] == pytest.approx([9.0, 9.0, 9.18, 9.4856])
    assert s[5] == pytest.approx(13.0)  # low 9 < SAR 9.766752: flips short at the high


def test_supertrend_flips_on_a_reversal() -> None:
    up = list(100 + np.arange(60.0))
    df = frame(up + [up[-1] - 3 * i for i in range(1, 15)], spread=0.5)
    sp = ind.supertrend(df["high"], df["low"], df["close"], 10, 3)
    assert (sp["direction"].iloc[11:60] == 1).all()
    assert (sp["line"].iloc[11:60] < df["close"].iloc[11:60]).all()
    assert sp["direction"].iloc[-1] == -1 and sp["line"].iloc[-1] > df["close"].iloc[-1]


def test_ichimoku_cloud_uses_only_past_data() -> None:
    df = frame(100 + np.cumsum(np.random.default_rng(1).normal(0, 1, 200)))
    ic = ind.ichimoku(df["high"], df["low"])
    t = 150
    past = df.iloc[t - 26 - 51 : t - 26 + 1]
    assert ic["span_b"].iloc[t] == pytest.approx((past["high"].max() + past["low"].min()) / 2)


def test_constant_prices_give_undefined_not_fake_oscillator_values() -> None:
    df = frame([50.0] * 80, spread=0.0)
    h, lo, c = df["high"], df["low"], df["close"]
    assert ind.stochastic(h, lo, c)["k"].isna().all()
    assert ind.williams_r(h, lo, c).isna().all()
    assert ind.cci(h, lo, c).isna().all()
    assert ind.tsi(c).isna().all()
    assert ind.efficiency_ratio(c).isna().all()
    assert ind.parkinson(h, lo).dropna().eq(0).all()


def test_range_volatility_estimators_by_hand() -> None:
    n = 30
    idx = pd.date_range("2024-01-01", periods=n, freq="D", tz="UTC")
    o = c = pd.Series(100.0, index=idx)
    h, lo = pd.Series(101.0, index=idx), pd.Series(99.0, index=idx)
    hl = np.log(101 / 99)
    assert ind.parkinson(h, lo).iloc[-1] == pytest.approx(hl / (2 * np.sqrt(np.log(2))))
    assert ind.garman_klass(o, h, lo, c).iloc[-1] == pytest.approx(np.sqrt(0.5) * hl)
    rs = np.log(1.01) ** 2 + np.log(0.99) ** 2
    assert ind.rogers_satchell(o, h, lo, c).iloc[-1] == pytest.approx(np.sqrt(rs))
    k = 0.34 / (1.34 + 21 / 19)
    assert ind.yang_zhang(o, h, lo, c).iloc[-1] == pytest.approx(np.sqrt((1 - k) * rs))
    alt = pd.Series(100 * np.cumprod([1.0] + [1.01, 0.99] * 15))
    r = np.log(alt / alt.shift(1))
    assert ind.downside_vol(alt, 20).iloc[-1] == pytest.approx(
        np.sqrt((r.clip(upper=0) ** 2).iloc[-20:].mean())
    )
    assert ind.gap_vol(o, c).iloc[-1] == pytest.approx(0.0)


def test_percentile_rank_jumps_and_autocorrelation() -> None:
    x = pd.Series([1.0, 2, 3, 4, 5, 0])
    assert ind.percentile_rank(x, 3).tolist()[3:] == pytest.approx([100, 100, 0])
    assert ind.percentile_rank(x, 3).iloc[:3].isna().all()
    rng = np.random.default_rng(3)
    c = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 200))))
    c.iloc[150:] *= 1.2  # one +18% log jump
    j = ind.jumps(c)
    assert j.iloc[150] and j.sum() == 1
    ar = pd.Series(np.sin(np.arange(300) / 5))
    assert ind.autocorr(ar, 100).iloc[-1] > 0.9


def test_new_indicators_match_ta_library(ohlc: pd.DataFrame) -> None:  # noqa: F811
    h, lo, c = ohlc["high"], ohlc["low"], ohlc["close"]
    close_enough(ind.wma(c, 20), ta.trend.wma_indicator(c, 20))
    close_enough(ind.kama(c), ta.momentum.kama(c))
    ar, t = ind.aroon(h, lo, 25), ta.trend.AroonIndicator(h, lo, 25)
    close_enough(ar["up"], t.aroon_up())
    close_enough(ar["down"], t.aroon_down())
    ic, ti = ind.ichimoku(h, lo), ta.trend.IchimokuIndicator(h, lo, visual=False)
    close_enough(ic["tenkan"], ti.ichimoku_conversion_line())
    close_enough(ic["kijun"], ti.ichimoku_base_line())
    close_enough(ic["span_a"], ti.ichimoku_a().shift(26))
    close_enough(ic["span_b"], ti.ichimoku_b().shift(26))
    close_enough(ind.donchian(h, lo, 20)["upper"], ta.volatility.donchian_channel_hband(h, lo, c))
    st = ind.stochastic(h, lo, c)
    close_enough(st["k"], ta.momentum.stoch(h, lo, c, 14, 3))
    close_enough(st["d"], ta.momentum.stoch_signal(h, lo, c, 14, 3))
    sr = ind.stoch_rsi(c)
    close_enough(sr["raw"], 100 * ta.momentum.stochrsi(c), tol=1e-6)
    close_enough(sr["k"], 100 * ta.momentum.stochrsi_k(c), tol=1e-6)
    close_enough(ind.cci(h, lo, c), ta.trend.cci(h, lo, c, 20))
    close_enough(ind.williams_r(h, lo, c), ta.momentum.williams_r(h, lo, c))
    close_enough(ind.ultimate(h, lo, c), ta.momentum.ultimate_oscillator(h, lo, c))
    close_enough(ind.tsi(c), ta.momentum.tsi(c), tol=1e-6)
    close_enough(ind.trix(c), ta.trend.trix(c), tol=1e-6)
    close_enough(ind.dpo(c), ta.trend.dpo(c))
    close_enough(ind.awesome(h, lo), ta.momentum.awesome_oscillator(h, lo))
    p = ind.ppo(c)
    close_enough(p["ppo"], ta.momentum.ppo(c), tol=1e-6)
    close_enough(p["signal"], ta.momentum.ppo_signal(c), tol=1e-6)
    kc = ind.keltner(h, lo, c)
    close_enough(kc["upper"], ta.volatility.keltner_channel_hband(h, lo, c, original_version=False))


def test_no_lookahead_in_new_indicators(ohlc: pd.DataFrame) -> None:  # noqa: F811
    df = ohlc.iloc[:400]

    def series(d: pd.DataFrame) -> dict[str, pd.Series]:
        o, h, lo, c, v = (d[k] for k in ("open", "high", "low", "close", "volume"))
        return {
            "hma": ind.hma(c, 20), "tema": ind.tema(c, 20), "kama": ind.kama(c),
            "alma": ind.alma(c), "vwma": ind.vwma(c, v), "aroon": ind.aroon(h, lo)["osc"],
            "st": ind.supertrend(h, lo, c)["line"], "psar": ind.psar(h, lo),
            "ichi": ind.ichimoku(h, lo)["span_b"], "lr": ind.linreg(c)["upper"],
            "stoch": ind.stochastic(h, lo, c)["d"], "srsi": ind.stoch_rsi(c)["d"],
            "cci": ind.cci(h, lo, c), "uo": ind.ultimate(h, lo, c), "tsi": ind.tsi(c),
            "trix": ind.trix(c), "dpo": ind.dpo(c), "fisher": ind.fisher(h, lo)["fisher"],
            "rvi": ind.rvi(o, h, lo, c)["signal"], "ppo": ind.ppo(c)["hist"],
            "yz": ind.yang_zhang(o, h, lo, c), "pct": ind.percentile_rank(c, 100),
            "jumps": ind.jumps(c).astype(float), "kelt": ind.keltner(h, lo, c)["lower"],
        }  # fmt: skip

    full = series(df)
    for t in (150, 277, 399):
        part = series(df.iloc[: t + 1])
        for k, s in full.items():
            assert part[k].iloc[-1] == pytest.approx(s.iloc[t], nan_ok=True), (k, t)


# ---------- swing structure ----------

ZIG_UP = [10, 12, 14, 16, 18, 16, 14, 12, 14, 16, 18, 20, 22, 20, 18, 16, 18, 20, 22, 24, 26,
          24, 22, 20, 22, 24]  # fmt: skip


def test_swings_confirmation_labels_and_provisional() -> None:
    df = frame(ZIG_UP, spread=0)
    raw = confirmed_swings(df["high"], df["low"], 3)
    assert [(w.kind, w.price) for w in raw] == [("high", 18), ("low", 12), ("high", 22),
                                                ("low", 16), ("high", 26)]  # fmt: skip
    for w in raw:  # confirmed exactly k bars after the swing bar
        assert df.index.get_loc(w.confirmed_at) - df.index.get_loc(w.ts) == 3
    seq = alternate(raw, tol=0.0)
    assert [w.label for w in seq] == [None, None, "HH", "HL", "HH"]
    prov = provisional_swings(df["high"], df["low"], 3)
    # Last 3 bars (20, 22, 24) cannot be confirmed yet: the latest extremes are provisional.
    assert [(w.kind, w.price, w.status) for w in prov] == [
        ("high", 24, "provisional"),
        ("low", 20, "provisional"),
    ]
    s = structure(df, 3, 0.0, "1d", "valid")
    assert s["state"].startswith("bullish") and s["provisional"][0]["confirmed_at"] is None
    eq = alternate(confirmed_swings(*(frame([10, 12, 14, 12, 10, 12, 14.05, 12, 10], 0)[k]
                                      for k in ("high", "low")), 2), tol=0.1)  # fmt: skip
    assert eq[-1].label == "EH"


def test_bos_and_choch_use_only_previously_confirmed_swings() -> None:
    down = [24, 22, 20, 18, 16, 14, 12, 10, 12, 14, 12, 10, 8, 6]
    df = frame(ZIG_UP + down, spread=0)
    raw = confirmed_swings(df["high"], df["low"], 3)
    ev = breaks(df, raw)
    pos = {t: i for i, t in enumerate(df.index)}
    for e in ev:
        assert pos[e.swing_confirmed_at] < pos[e.ts]  # the broken swing was known before
    kinds = [(e.event, e.direction) for e in ev]
    assert kinds[:2] == [("BOS", "up"), ("BOS", "up")]
    assert ("CHOCH", "down") in kinds
    first_down = kinds.index(("CHOCH", "down"))
    assert all(k[1] == "down" for k in kinds[first_down:])
    if len(kinds) > first_down + 1:
        assert kinds[first_down + 1] == ("BOS", "down")
    for t in range(10, len(df)):  # truncation invariance: no future bar changes a past event
        part = breaks(df.iloc[: t + 1], confirmed_swings(df["high"].iloc[: t + 1],
                                                         df["low"].iloc[: t + 1], 3))  # fmt: skip
        assert part == [e for e in ev if pos[e.ts] <= t]


# ---------- zones ----------


def test_zones_merge_sources_and_measure_touches_breaks_and_retests() -> None:
    cycle = [100, 102, 104, 106, 108, 110, 108, 106, 104, 102]
    base = cycle * 8 + [102, 104, 106, 108, 110, 112, 114, 116, 113, 111, 112, 115, 118, 120]
    df = frame(base, spread=0.3)
    atr = float(ind.atr(df["high"], df["low"], df["close"]).iloc[-1])
    cfg = TechnicalConfig(level_lookback=200, pivot_k=2)
    zs = zones(df, atr, cfg, "1d", rules(), NOW)
    assert zs and all(a["high"] < b["low"] for a, b in zip(zs, zs[1:], strict=False))  # disjoint
    top = next(z for z in zs if z["low"] <= 110.3 <= z["high"])  # swing highs: 110 + spread
    assert top["side"] == "support" and top["touches"] >= 8
    assert top["breaks_up"] == 1 and top["retests_held"] == 1 and top["retests_failed"] == 0
    assert top["reaction_atr_mean"] is not None and top["reactions_measured"] >= 6
    assert "swing structure" in top["families"]
    assert top["invalidation"] == f"a close below {top['low']:.6g}"
    for z in zs:
        assert z["independent_families"] == len(z["families"]) <= 4
        assert z["dynamic"] == any(s.startswith("SMA") for s in z["sources"])


# ---------- regime ----------


def regime_of(close, cfg: TechnicalConfig = CFG, volume=1000.0, **rule_kw) -> dict:
    df = frame(close, spread=0.4, volume=volume)
    return regime(df, cfg, rules(**rule_kw), "valid", "1d")


def test_regime_trend_range_and_configurable_thresholds() -> None:
    rng = np.random.default_rng(5)
    trend = 100 + np.arange(400) * 0.5 + rng.normal(0, 0.3, 400)
    g = regime_of(trend)
    assert g["trend"] == "strong up" and g["features"]["efficiency_ratio"] > 0.3
    assert regime_of(trend[::-1])["trend"] == "strong down"
    assert regime_of(trend, TechnicalConfig(er_trend=0.99, er_noise=0.1))["trend"] == "weak up"
    rng_ = regime_of(100 + 5 * np.sin(np.arange(400) / 3) + rng.normal(0, 0.2, 400))
    assert rng_["trend"] == "range"
    assert "not calibrated" in g["note"]
    with pytest.raises(ValueError, match="er_noise"):
        TechnicalConfig(er_noise=0.5, er_trend=0.3)
    with pytest.raises(ValueError, match="compress_pct"):
        TechnicalConfig(compress_pct=90, expand_pct=80)


def test_regime_volatility_serial_dependence_and_liquidity() -> None:
    rng = np.random.default_rng(6)
    r = np.r_[rng.normal(0, 0.02, 350), rng.normal(0, 0.002, 50)]
    calm = regime_of(100 * np.exp(np.cumsum(r)))
    assert calm["volatility"] == "compression"
    r = np.r_[rng.normal(0, 0.002, 350), rng.normal(0, 0.03, 50)]
    assert regime_of(100 * np.exp(np.cumsum(r)))["volatility"] == "expansion"
    e = rng.normal(0, 0.01, 400)
    mr = np.zeros(400)
    for i in range(1, 400):
        mr[i] = -0.6 * mr[i - 1] + e[i]
    assert regime_of(100 * np.exp(np.cumsum(mr)))["serial_dependence"] == "mean-reverting"
    pers = np.zeros(400)
    for i in range(1, 400):
        pers[i] = 0.6 * pers[i - 1] + e[i]
    assert regime_of(100 * np.exp(np.cumsum(pers)))["serial_dependence"].startswith("persistent")
    short = regime_of(100 + np.cumsum(e[:100]))
    assert short["volatility"].startswith("unknown") and short["serial_dependence"] == "unknown"
    vol = np.full(400, 1000.0)
    vol[-10:] = 0
    assert regime_of(100 + np.cumsum(e), volume=vol)["liquidity"].startswith("illiquid")
    assert "not assessable" in regime_of(100 + np.cumsum(e), volume_expected=False)["liquidity"]


def test_regime_reports_transitions_without_lookahead() -> None:
    rng = np.random.default_rng(8)
    up = 100 + np.arange(300) * 0.5 + rng.normal(0, 0.3, 300)
    down = up[-1] - np.arange(1, 41) * 0.8 + rng.normal(0, 0.3, 40)
    close = np.r_[up, down]
    g = regime_of(close)
    t = g["transition"]
    assert g["trend"].endswith("down") and t is not None and t["to"] == g["trend"]
    assert t["from"] != t["to"] and t["last_change"] >= frame(close).index[300].isoformat()
    full = trend_labels(frame(close, spread=0.4), CFG)
    for cut in (250, 310, 339):  # labels at a bar never depend on later bars
        part = trend_labels(frame(close[: cut + 1], spread=0.4), CFG)
        assert part.iloc[-1] == full.iloc[cut]


# ---------- multi-timeframe alignment ----------


def test_alignment_dominant_countertrend_and_conflicts() -> None:
    rows = [
        {"timeframe": "1h", "direction": "down", "structure": {"bias_from_breaks": "bearish"}},
        {"timeframe": "1d", "direction": "up", "structure": {"bias_from_breaks": "bearish"}},
        {"timeframe": "1w", "direction": "up", "structure": {"bias_from_breaks": "bullish"}},
        {"timeframe": "1mo", "direction": "neutral"},
    ]
    a = alignment(rows)
    assert a["dominant"] == {"timeframe": "1w", "direction": "up"}
    assert a["countertrend"] == ["1h"]
    assert a["conflicts"] == ["1d: trend up but last structure break bearish"]
    assert alignment([{"timeframe": "1d", "direction": "neutral"}])["dominant"] is None


# ---------- integration across markets ----------


def test_report_has_library_structure_zones_and_regime_across_markets(session, markets) -> None:  # noqa: F811
    for key, inst in markets.items():
        adjusted = key in ("tse", "ifb", "us", "spy")
        r = technical_report(session, load_series(session, inst, Timeframe.D1, adjusted))
        lib = {x["name"]: x for x in r["indicator_library"]}
        assert len(lib) >= 45 and all(x["family"] in FAMILIES for x in lib.values())
        assert all(x["value"] is None or np.isfinite(x["value"]) for x in lib.values())
        assert (lib["VWMA"]["value"] is None) == (key in ("fx", "usd_irr", "gold")), key
        mods = {m["module"]: m for m in r["modules"]}
        assert {"breakout", "structure", "regime"} <= set(mods)
        assert all(f["kind"] == "interpretation" for f in mods["regime"]["findings"])
        for f in mods["structure"]["findings"]:
            assert f["status"] == "confirmed" and f["invalidation_price"] is not None
        assert r["regime"]["trend"] in ("strong up", "strong down", "weak up", "weak down",
                                        "range", "unknown")  # fmt: skip
        assert r["zones"], key
        sides = [z["side"] for z in r["zones"]]
        assert sides == sorted(sides, key=["support", "inside", "resistance"].index), key
        assert r["methodology"]["calc_version"] == CALC_VERSION
        texts = [e.statement for e in technical_pack(session, inst).items]
        assert any("regime (rule labels" in t for t in texts), key
        assert any("structure (confirmed swings" in t for t in texts), key
        assert any(" zone " in t for t in texts), key


def test_mtf_endpoint_returns_matrix_and_alignment(client, markets) -> None:  # noqa: F811
    body = client.get(f"/api/instruments/{markets['btc'].id}/analysis/mtf").json()
    rows = {r["timeframe"]: r for r in body["timeframes"]}
    assert list(rows) == ["1h", "4h", "1d", "1w", "1mo"]  # adapter timeframes + derived
    assert rows["1h"]["bars"] == 0 and rows["1h"]["direction"] is None
    assert {"structure", "regime", "direction", "nearest_support"} <= set(rows["1d"])
    assert set(body["alignment"]) == {"directions", "dominant", "countertrend", "conflicts"}
