"""TA-3: volume flow, VWAP, estimated volume profile, tradability and order-flow availability.
Hand-computed values, `ta` cross-checks after warm-up, no-look-ahead checks, SYNTHETIC data."""

import numpy as np
import pandas as pd
import pytest
import ta

from app.agents.evidence import technical_pack
from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.profile import acceptance, histogram, levels, profile_report
from app.analysis.swings import confirmed_swings
from app.analysis.technical import technical_report
from app.analysis.tradability import feasibility, tradability
from app.analysis.vwap import _events, anchored, bar_price, vwap_report
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from tests.test_analysis import frame
from tests.test_indicators import close_enough, ohlc  # noqa: F401  (fixture)
from tests.test_quant_evidence import markets  # noqa: F401  (fixture)
from tests.test_ta_foundation import rules

CFG = TechnicalConfig()
COSTS = {"fee_bps": 10, "spread_bps": 2, "slippage_bps": 3, "note": "assumption"}


def bars(rows: list[tuple]) -> pd.DataFrame:
    """rows: (open, high, low, close, volume[, turnover])."""
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="D", tz="UTC")
    cols = ["open", "high", "low", "close", "volume", "turnover"]
    data = [r + (np.nan,) * (6 - len(r)) for r in rows]
    return pd.DataFrame(data, columns=cols, index=idx, dtype="float64")


# ---------- volume flow ----------


def test_volume_flow_by_hand() -> None:
    df = bars([(10, 12, 8, 11, 100), (11, 13, 11, 13, 200), (13, 13, 13, 13, 50),
               (13, 14, 10, 10, 300)])  # fmt: skip
    h, lo, c, v = df["high"], df["low"], df["close"], df["volume"]
    assert ind.clv(h, lo, c).tolist() == pytest.approx([0.5, 1.0, 0.0, -1.0])  # no-range bar: 0
    assert ind.ad_line(h, lo, c, v).tolist() == pytest.approx([50, 250, 250, -50])
    assert ind.cmf(h, lo, c, v, 4).iloc[-1] == pytest.approx(-50 / 650)
    assert ind.vpt(c, v).tolist() == pytest.approx([0, 200 * 2 / 11, 200 * 2 / 11,
                                                    200 * 2 / 11 + 300 * (-3 / 13)])  # fmt: skip
    nvi = ind.volume_index(c, v, negative=True)
    assert nvi.tolist() == pytest.approx(
        [1000, 1000, 1000, 1000]
    )  # volume fell only on bar 2 (flat)
    pvi = ind.volume_index(c, v, negative=False)
    assert pvi.tolist() == pytest.approx([1000, 1000 * 13 / 11, 1000 * 13 / 11,
                                          1000 * 13 / 11 * 10 / 13])  # fmt: skip
    assert ind.up_volume_share(c, v, 3).iloc[-1] == pytest.approx(200 / 500)
    # MFI: typical prices 31/3, 37/3, 13, 34/3 -> up, up, down
    tp = (h + lo + c) / 3
    pos = (tp * v).iloc[1] + (tp * v).iloc[2]
    neg = (tp * v).iloc[3]
    assert ind.mfi(h, lo, c, v, 3).iloc[-1] == pytest.approx(100 - 100 / (1 + pos / neg))


def test_missing_volume_never_becomes_zero() -> None:
    df = bars([(10, 11, 9, 10, 100), (10, 11, 9, 11, np.nan), (11, 12, 10, 12, 100)])
    h, lo, c, v = df["high"], df["low"], df["close"], df["volume"]
    for s in (ind.ad_line(h, lo, c, v), ind.vpt(c, v), ind.volume_index(c, v, True)):
        assert np.isfinite(s.iloc[0]) and s.iloc[1:].isna().all()
    assert np.isnan(ind.cmf(h, lo, c, v, 2).iloc[-1])
    assert np.isnan(ind.mfi(h, lo, c, v, 2).iloc[-1])


def test_volume_flow_matches_ta_library(ohlc: pd.DataFrame) -> None:  # noqa: F811
    h, lo, c, v = ohlc["high"], ohlc["low"], ohlc["close"], ohlc["volume"]
    close_enough(ind.ad_line(h, lo, c, v), ta.volume.acc_dist_index(h, lo, c, v))
    close_enough(ind.cmf(h, lo, c, v), ta.volume.chaikin_money_flow(h, lo, c, v))
    close_enough(ind.mfi(h, lo, c, v), ta.volume.money_flow_index(h, lo, c, v))
    close_enough(ind.force_index(c, v), ta.volume.force_index(c, v))
    close_enough(ind.ease_of_movement(h, lo, v), ta.volume.sma_ease_of_movement(h, lo, v))
    close_enough(ind.vpt(c, v), ta.volume.volume_price_trend(c, v))
    close_enough(ind.volume_index(c, v, True), ta.volume.negative_volume_index(c, v))


def test_no_lookahead_in_volume_flow(ohlc: pd.DataFrame) -> None:  # noqa: F811
    df = ohlc.iloc[:300]

    def series(d: pd.DataFrame) -> dict[str, pd.Series]:
        h, lo, c, v = d["high"], d["low"], d["close"], d["volume"]
        return {"ad": ind.ad_line(h, lo, c, v), "cmf": ind.cmf(h, lo, c, v),
                "chaikin": ind.chaikin_osc(h, lo, c, v), "mfi": ind.mfi(h, lo, c, v),
                "eom": ind.ease_of_movement(h, lo, v), "pvi": ind.volume_index(c, v, False),
                "vo": ind.volume_osc(v), "up": ind.up_volume_share(c, v)}  # fmt: skip

    full = series(df)
    for t in (60, 199, 299):
        part = series(df.iloc[: t + 1])
        for k, s in full.items():
            assert part[k].iloc[-1] == pytest.approx(s.iloc[t], nan_ok=True), (k, t)


# ---------- VWAP ----------


def test_anchored_vwap_and_bands_by_hand() -> None:
    price, vol = pd.Series([10.0, 12, 11, 13]), pd.Series([100.0, 300, 100, 100])
    a = anchored(price, vol, 1)
    assert np.isnan(a["vwap"].iloc[0])
    assert a["vwap"].iloc[2] == pytest.approx((12 * 300 + 11 * 100) / 400)
    vw = (12 * 300 + 11 * 100 + 13 * 100) / 500
    assert a["vwap"].iloc[3] == pytest.approx(vw)
    var = (300 * (12 - vw) ** 2 + 100 * (11 - vw) ** 2 + 100 * (13 - vw) ** 2) / 500
    assert a["sd"].iloc[3] == pytest.approx(np.sqrt(var))
    gap = anchored(price, pd.Series([100.0, 300, np.nan, 100]), 1)
    assert np.isfinite(gap["vwap"].iloc[1]) and gap["vwap"].iloc[2:].isna().all()


def test_bar_price_uses_exchange_value_and_rescales_adjusted_series() -> None:
    df = bars([(10, 12, 9, 11, 100, 1050), (11, 13, 10, 12, 100, 99999), (5, 6, 4, 5.5, 0, 0)])
    raw_close = pd.Series([22.0, 24, 11], index=df.index)  # adjusted = raw x 0.5 (first bars)
    p, exact = bar_price(df, raw_close)
    assert p.iloc[0] == pytest.approx(10.5 * 0.5) or not exact.iloc[0]
    df2 = bars([(10, 12, 9, 11, 100, 1050), (11, 13, 10, 12, 100, 99999)])
    p2, ex2 = bar_price(df2, df2["close"])
    assert ex2.tolist() == [True, False]  # 999.99 is outside the bar's range: implausible
    assert p2.iloc[0] == pytest.approx(10.5)
    assert p2.iloc[1] == pytest.approx((13 + 10 + 12) / 3)  # typical price fallback
    adj = bars([(5, 6, 4.5, 5.5, 100, 1050)])  # adjusted bar, raw close 11 -> factor 0.5
    p3, ex3 = bar_price(adj, pd.Series([11.0], index=adj.index))
    assert ex3.iloc[0] and p3.iloc[0] == pytest.approx(10.5 * 0.5)


def test_vwap_events_use_closes_only() -> None:
    line = pd.Series([10.0] * 6)
    c = pd.Series([9.0, 11, 9, 9.5, 10.5, 10.6])
    h = pd.Series([9.5, 11.2, 9.8, 10.2, 10.9, 10.9])
    lo = pd.Series([8.8, 10.5, 8.9, 9.2, 9.9, 10.1])
    ev = [(int(t), e) for t, e, _ in _events(c, h, lo, line, 5)]
    assert ev == [(1, "reclaim"), (2, "loss"), (3, "rejection from below"), (4, "reclaim")]


def test_vwap_report_anchors_known_from_and_unavailable_without_volume() -> None:
    zig = [10, 12, 14, 16, 18, 16, 14, 12, 14, 16, 18, 20, 22, 20, 18, 16, 18, 20, 22, 24]
    df = frame(zig * 3, spread=0.2)
    raw = confirmed_swings(df["high"], df["low"], 3)
    rep = vwap_report(df, df["close"], "1d", rules(), CFG, raw, [], 1.0, "valid")
    lines = {ln["anchor"]: ln for ln in rep["lines"]}
    assert lines["last swing high"]["known_from"] == raw[-1 if raw[-1].kind == "high" else -2]\
        .confirmed_at.isoformat()  # fmt: skip
    assert set(lines["week to date"]["bands"]) == {"-2sd", "-1sd", "+1sd", "+2sd"}
    assert rep["price_basis"] == "typical price (approximation)"
    none = vwap_report(df.assign(volume=np.nan), df["close"], "1d", rules(volume_expected=False),
                       CFG, raw, [], 1.0, "valid")  # fmt: skip
    assert none["availability"] == "unavailable"


# ---------- volume profile ----------


def test_profile_histogram_poc_and_value_area_by_hand() -> None:
    df = bars([(10, 12, 10, 11, 100), (11.5, 11.5, 11.5, 11.5, 40)])
    edges, vol = histogram(df, 2)
    assert edges.tolist() == pytest.approx([10, 11, 12])
    assert vol.tolist() == pytest.approx([50, 90])  # uniform split + single-price bar
    lv = levels(edges, vol, 11.0, TechnicalConfig(vp_bins=10))
    assert lv["poc"] == pytest.approx(11.5)
    assert (lv["val"], lv["vah"]) == pytest.approx((10, 12))  # 90/140 < 70%: add the other bin
    plateau = np.array([1, 1, 5, 5, 5, 1, 1, 1, 9, 1, 1], dtype=float)
    lv2 = levels(np.arange(12, dtype=float), plateau, 0.0, TechnicalConfig(hvn_x=1.2))
    assert len(lv2["hvn"]) == 1  # the 5-5-5 plateau is one node, not three


def test_profile_acceptance_rules() -> None:
    def closes(c, h=None, lo=None):
        c = np.array(c, dtype=float)
        return bars([(x, (h or {}).get(i, x + 0.1), (lo or {}).get(i, x - 0.1), x, 1)
                     for i, x in enumerate(c)])  # fmt: skip

    assert acceptance(closes([10, 10, 10, 12.5, 12.6]), 9, 12).startswith("accepted above")
    assert acceptance(closes([10, 10, 10, 10, 8.5, 8.4]), 9, 12).startswith("accepted below")
    assert acceptance(closes([10, 10, 11, 11, 11], h={3: 12.4}), 9, 12).startswith("rejected above")
    assert acceptance(closes([10] * 5), 9, 12) == "inside value"
    assert acceptance(closes([10, 10, 10, 10, 12.5]), 9, 12).startswith("outside value")


def test_profile_report_periods_and_unavailable() -> None:
    df = frame(100 + np.cumsum(np.random.default_rng(2).normal(0, 1, 120)))
    rep = profile_report(df, "1d", rules(), CFG)
    names = [p["profile"] for p in rep["profiles"]]
    assert names[0] == f"last {CFG.level_lookback} bars"
    assert {"prior week", "week to date", "prior month", "month to date"} <= set(names)
    assert all(p["developing"] == p["profile"].endswith("to date") for p in rep["profiles"])
    assert rep["coarse"] and "estimated" in rep["method"]
    no = profile_report(df.assign(volume=np.nan), "1d", rules(volume_expected=False), CFG)
    assert no["availability"] == "unavailable"


# ---------- tradability ----------


def test_tradability_measures_and_blocking_rules() -> None:
    rng = np.random.default_rng(4)
    df = frame(100 + np.cumsum(rng.normal(0, 1, 120)), volume=1000.0)
    df["turnover"] = np.nan
    raw = df["close"]
    t = tradability(df, raw, rules(), CFG, "USDT", "valid", 0, COSTS, notional=50_000)
    tv = raw * 1000
    assert t["avg_traded_value_20"] == pytest.approx(tv.iloc[-20:].mean())
    assert t["median_traded_value_60"] == pytest.approx(tv.iloc[-60:].median())
    am = (100 * raw.pct_change().abs() / (tv / 1e6)).iloc[-60:].mean()
    assert t["amihud_pct_per_million"] == pytest.approx(am)
    assert t["capacity_per_bar"] == pytest.approx(0.1 * t["median_traded_value_60"])
    f = t["feasibility"]
    assert f["bars_to_trade"] == pytest.approx(50_000 / (0.1 * t["median_traded_value_60"]))
    assert t["tradable"] is True and t["unavailable"]["spread"]
    zero = df.copy()
    zero.iloc[-30:, zero.columns.get_loc("volume")] = 0.0
    z = tradability(zero, raw, rules(), CFG, "USDT", "valid", 0, COSTS)
    assert z["tradable"] is False and "zero-volume" in z["blocking_reasons"][0]
    ref = tradability(df, raw, rules(executable=False), CFG, "IRR", "valid", 0, COSTS)
    assert ref["tradable"] is False and "reference" in ref["blocking_reasons"][0]
    fx = tradability(df.assign(volume=np.nan), raw, rules(volume_expected=False), CFG, "USD",
                     "valid", 0, COSTS)  # fmt: skip
    assert fx["tradable"] is None and "traded_value" in fx  # not assessable, never a pass
    locked = df.copy()
    locked.iloc[-1, :4] = locked["close"].iloc[-2] * 1.05
    tse = rules(venue_kind="tsetmc", price_limits="daily price limits apply; inferred")
    lk = tradability(locked, locked["close"], tse, CFG, "IRR", "valid", 3, COSTS)
    assert lk["tradable"] is False and lk["price_limits"]["current"] == "locked up"
    assert lk["missing_sessions_recent"] == 3
    assert feasibility(1.0, None, 0.1)["bars_to_trade"] is None


def test_gap_statistics() -> None:
    df = frame([100.0] * 60, spread=1.0)
    df.iloc[40, df.columns.get_loc("open")] = 103.0  # a 3-point gap, ATR = 2
    df.iloc[40, df.columns.get_loc("high")] = 103.0
    t = tradability(df, df["close"], rules(continuous=False), CFG, "USD", "valid", 0, COSTS)
    assert t["gaps"]["max_atr"] == pytest.approx(1.5, rel=0.05)
    assert t["gaps"]["share_ge_threshold"] == pytest.approx(1 / t["gaps"]["bars"])


# ---------- integration ----------


def test_report_volume_modules_across_markets(session, markets) -> None:  # noqa: F811
    for key, inst in markets.items():
        adjusted = key in ("tse", "ifb", "us", "spy")
        r = technical_report(session, load_series(session, inst, Timeframe.D1, adjusted),
                             notional=1000.0)  # fmt: skip
        mods = {m["module"]: m for m in r["modules"]}
        assert mods["order_flow"]["availability"] == "unavailable"
        assert "order-book" in mods["order_flow"]["reason"]
        no_volume = key in ("fx", "usd_irr", "gold")
        for name in ("vwap", "volume_profile"):
            assert (mods[name]["availability"] == "unavailable") == no_volume, (key, name)
        t = r["tradability"]
        if key in ("usd_irr", "gold"):
            assert t["tradable"] is False  # reference quotes
        elif key == "fx":
            assert t["tradable"] is None
        else:
            assert t["feasibility"]["notional"] == 1000.0
        fams = {f for z in r["zones"] for f in z["families"]}
        assert ("volume-based (anchored VWAP, estimated profile)" in fams) != no_volume, key
        pack = technical_pack(session, inst)
        texts = [e.statement for e in pack.items]
        assert any("tradability:" in x for x in texts), key
        assert any("Order flow" in m and "UNAVAILABLE" in m for m in pack.missing), key
        assert any("volume profile, ESTIMATED" in x for x in texts) != no_volume, key


def test_api_notional_parameter(client, markets) -> None:  # noqa: F811
    url = f"/api/instruments/{markets['btc'].id}/analysis/technical?timeframe=1d"
    r = client.get(url + "&notional=250000").json()
    assert r["tradability"]["feasibility"]["notional"] == 250000
    assert client.get(url + "&notional=-5").status_code == 422
    assert "feasibility" not in client.get(url).json()["tradability"]
