"""TA-6: signal families, event-study validation, confluence by family group and candidate
setups. SYNTHETIC data with planted (or absent) effects."""

import json

import numpy as np
import pandas as pd
import pytest

from app.agents.evidence import technical_pack
from app.analysis.config import TechnicalConfig
from app.analysis.confluence import confluence, family_votes
from app.analysis.setups import current_setups, lookahead_check
from app.analysis.signals import SIGNALS, signal_frame
from app.analysis.technical import technical_report
from app.analysis.validation import Market, _round_trip, _trades, holm, validate
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from app.quant.backtest import Constraints, Costs
from tests.test_analysis import frame
from tests.test_quant_evidence import markets  # noqa: F401  (fixture)

CFG = TechnicalConfig()
FREE = Costs(fee_bps=0, spread_bps=0, slippage_bps=0)
LONG = Constraints(allow_short=False)


def walk(n: int, seed: int, vol: float = 0.01) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return frame(100 * np.exp(np.cumsum(rng.normal(0, vol, n))), spread=0.4)


# ---------- signals ----------


def test_signals_use_no_future_bars() -> None:
    df, bench = walk(700, 1), walk(700, 2)["close"]
    full = signal_frame(df, CFG, bench)
    assert set(c.split(":")[0] for c in full.columns) == set(SIGNALS)
    for cut in (250, 400, 650):
        part = signal_frame(df.iloc[: cut + 1], CFG, bench.iloc[: cut + 1])
        pd.testing.assert_frame_equal(part, full.iloc[: cut + 1])
    assert lookahead_check(df, CFG, full, bench)["identical"] is True
    assert "rs_leadership:long" not in signal_frame(df, CFG)  # no benchmark, no family


def test_breakout_retest_and_reclaim_fire_on_the_expected_bars() -> None:
    base = [100 + (i % 2) for i in range(40)]  # range 100-101, highs 101.4
    up = frame(base + [103, 104, 103.5, 101.6, 102.5], spread=0.4)
    s = signal_frame(up, CFG)
    assert list(np.flatnonzero(s["breakout:long"])) == [40]  # first close beyond only
    assert list(np.flatnonzero(s["retest:long"])) == [43]  # low 101.2 within 0.25 ATR of 101.4
    failed = frame(base + [103, 100.5, 101.6], spread=0.4)  # closed back inside first
    assert not signal_frame(failed, CFG)["retest:long"].any()
    rec = frame(base + [98.5, 100.2], spread=0.4)  # closes below the 20-bar low, then back
    r = signal_frame(rec, CFG)
    assert r["breakout:short"].iloc[40] and list(np.flatnonzero(r["level_reclaim:long"])) == [41]


# ---------- event study ----------


def test_trade_mechanics_costs_and_execution_limits() -> None:
    df = walk(200, 3)
    cfg = TechnicalConfig(setup_horizon=5)
    sig = np.zeros(len(df), dtype=bool)
    sig[[50, 52, 80]] = True  # 52 overlaps the first trade and is skipped
    rows, skipped = _trades(Market(df, cfg, LONG), sig, 1, 5, cfg.setup_max_dev_atr)
    assert [r[0] for r in rows] == [50, 80]
    c, h = df["close"].to_numpy(), df["high"].to_numpy()
    t = rows[0]
    assert t[1] == pytest.approx(c[55] / c[50] - 1)  # frame(): open = previous close
    atr = Market(df, cfg, LONG).atr[50]
    assert t[2] == pytest.approx((h[51:56].max() - c[50]) / atr)
    assert _round_trip(Costs(fee_bps=10, spread_bps=4, slippage_bps=1, sell_extra_bps=50), 1,
                       5, 1.0) == pytest.approx(2 * 13e-4 + 50e-4)  # fmt: skip
    perp = Costs(fee_bps=0, spread_bps=0, slippage_bps=0, funding_bps_per_day=3)
    assert _round_trip(perp, 1, 5, 1.0) == pytest.approx(15e-4)
    assert _round_trip(perp, -1, 5, 1.0) == 0  # shorts' funding receipts are not counted

    gap = df.copy()
    gap.iloc[51, gap.columns.get_loc("open")] = c[50] + 2 * atr
    gap.iloc[81, :4] = c[80]  # locked session: open = high = low = close
    _, sk = _trades(Market(gap, cfg, Constraints(skip_locked=True)), sig, 1, 5, 0.5)
    assert sk["gap_beyond_max_deviation"] == 1 and sk["locked_entry"] == 1


def planted(seed: int, edge: float) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    n = 2500
    r = rng.normal(0, 0.01, n)
    sig = np.zeros(n, dtype=bool)
    sig[60::30] = True
    for t in np.flatnonzero(sig):
        r[t + 1 : t + 21] += edge / 20
    df = frame(100 * np.exp(np.cumsum(r)), spread=0.3)
    return df, pd.DataFrame({"planted:long": sig}, index=df.index)


def test_planted_edge_is_demonstrated_and_absent_edge_is_not() -> None:
    df, sig = planted(4, 0.06)
    v = validate(df, sig, CFG, Costs(), LONG, 1.0)
    r = v["results"][0]
    assert r["label"] == "demonstrated" and r["n"] >= 60
    assert r["gross_mean"] == pytest.approx(0.06, abs=0.015)
    # the unconditional baseline also holds through planted windows (2/3 of the bars)
    assert r["excess_mean"] == pytest.approx(r["gross_mean"] - r["baseline_mean"])
    assert r["net_mean_ci95"][0] > 0 and len(r["folds"]) == CFG.validation_folds
    assert {g["regime"] for g in r["by_regime"]} <= {"uptrend", "range", "downtrend", "unknown"}
    false_pos = 0
    for seed in range(20):
        rng = np.random.default_rng(100 + seed)
        null = walk(2500, 200 + seed)
        s = pd.DataFrame({"random:long": rng.random(2500) < 0.04}, index=null.index)
        false_pos += validate(null, s, CFG, FREE, LONG, 1.0)["results"][0]["label"] == (
            "demonstrated"
        )
    assert false_pos <= 2  # ~alpha x 20 under the null; Holm + stability make it rarer


def test_holm_shorts_reference_quotes_and_small_samples() -> None:
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    df = walk(800, 5)
    sigs = signal_frame(df, CFG)
    v = validate(df, sigs, CFG, Costs(), LONG, 1.0)
    shorts = [r for r in v["results"] if r["direction"] == "short"]
    assert shorts and all(r["label"] == "not_applicable" for r in shorts)
    tested = [r for r in v["results"] if r.get("tested")]
    assert v["tests"] == len(tested) and all(r["p_holm"] >= r["p"] for r in tested)
    assert all(r["label"] == "insufficient" for r in v["results"]
               if r["direction"] == "long" and not r.get("tested"))  # fmt: skip
    assert validate(df, sigs, CFG, Costs(), LONG, 1.0, executable=False)["availability"] == (
        "unavailable"
    )
    assert validate(df.iloc[:80], sigs.iloc[:80], CFG, Costs(), LONG, 1.0)["availability"] == (
        "insufficient"
    )


# ---------- confluence and setups ----------


def test_confluence_counts_groups_not_correlated_families() -> None:
    up = frame(np.linspace(50, 150, 300), spread=0.5, volume=None)
    votes = family_votes(up, CFG, "bullish", {}, [])
    by = {v["family"]: v["vote"] for v in votes}
    assert by["moving_average"] == by["trailing_stop"] == by["structure"] == "bullish"
    assert by["volume_flow"] == "unavailable" and by["relative_strength"] == "unavailable"
    c = confluence(votes)
    groups = {g["group"]: g["vote"] for g in c["groups"]}
    assert groups["trend"] == "bullish" and groups["participation"] == "unavailable"
    assert c["bullish"] + c["bearish"] + c["neutral"] + c["unavailable"] == len(c["groups"])


def test_current_setup_levels_expiry_and_failure() -> None:
    base = [100 + (i % 2) for i in range(60)]
    df = frame(base + [103.0], spread=0.4)
    sigs = signal_frame(df, CFG)
    conf = confluence(family_votes(df, CFG, None, {}, []))
    args = (CFG, "1d", "valid", [], [], conf, {}, {}, Costs(), 1.0, False)
    found = {f.name: f for f in current_setups(df, sigs, *args)}
    f = found["breakout long"]
    d = f.details
    assert f.status == "provisional" and f.kind == "rule"
    assert f.invalidation_price == pytest.approx(101.4)  # the broken 20-bar high
    assert d["entry_reference"] == 103.0 and d["expires_in_bars"] == CFG.setup_expiry
    assert [t["price"] for t in d["targets"]] == pytest.approx([103 + 2 * d["atr"],
                                                                 103 + 3 * d["atr"]])  # fmt: skip
    assert d["reward_to_risk_after_costs"] < d["reward_to_risk"]
    assert d["validation"]["label"] == "unavailable"
    assert not {"size", "quantity", "fill"} & set(d)
    later = frame(base + [103.0, 101.0], spread=0.4)  # closed back below the level
    found2 = {f.name: f for f in current_setups(later, signal_frame(later, CFG), *args)}
    assert found2["breakout long"].status == "failed"


# ---------- integration ----------


def test_report_and_evidence_across_markets(session, markets) -> None:  # noqa: F811
    for key, inst in markets.items():
        adjusted = key in ("tse", "ifb", "us", "spy")
        r = technical_report(session, load_series(session, inst, Timeframe.D1, adjusted))
        json.dumps(r)
        mods = {m["module"]: m for m in r["modules"]}
        assert {"setups", "validation", "confluence"} <= set(mods)
        v = r["validation"]
        if key in ("usd_irr", "gold"):  # TGJU reference quotes
            assert v["availability"] == "unavailable"
        elif r["bars_used"] < 2 * CFG.setup_horizon + 60:
            assert v["availability"] == "insufficient"
        else:
            assert v["availability"] == "available", (key, v)
            assert v["lookahead"]["identical"] is True
            sides = {r_["direction"]: r_["label"] for r_ in v["results"]}
            if key in ("tse", "btc", "us"):
                assert sides["short"] == "not_applicable"
        for f in mods["setups"]["findings"]:
            assert f["kind"] == "rule" and f["details"]["validation"]["label"]
        texts = [e.statement for e in technical_pack(session, inst).items]
        if v["availability"] == "available":
            assert any("event study per signal family" in t for t in texts), key
