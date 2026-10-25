"""TA-5: Elliott Wave candidates (hard rules vs guidelines), cycles and seasonality with
out-of-sample checks, relative strength, and explicit unavailability of breadth. SYNTHETIC data."""

import json

import numpy as np
import pandas as pd
import pytest

from app.agents.evidence import technical_pack
from app.analysis.config import TechnicalConfig
from app.analysis.cycles import autocorrelation, cycle_report, dominant_period
from app.analysis.elliott import elliott_report
from app.analysis.relative import relative_report
from app.analysis.technical import technical_report
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from tests.test_analysis import frame
from tests.test_quant_evidence import markets  # noqa: F401  (fixture)
from tests.test_ta_foundation import rules
from tests.test_ta_patterns import path

EW = TechnicalConfig(pivot_k=2, elliott_degrees=(1,))


def counts(points: list[float], cfg: TechnicalConfig = EW, leg: int = 6, lead: int = 40):
    df = path([points[0]] * 1 + points, leg=leg)
    df = pd.concat(
        [
            frame([points[0]] * lead, spread=0.3).set_axis(
                pd.date_range(end=df.index[0] - pd.Timedelta(days=1), periods=lead, tz="UTC")
            ),
            df,
        ]
    )
    rep, found = elliott_report(df, cfg, "1d", "valid")
    return rep, found, df


def names(found) -> list[str]:
    return [f.name for f in found]


# ---------- Elliott: hard rules ----------


def test_clean_impulse_passes_rules_and_reports_measured_guidelines() -> None:
    _, found, _ = counts([100, 120, 110, 150, 140, 165, 160])
    imp = [f for f in found if f.name == "bullish impulse"]
    assert imp, names(found)
    d = imp[0].details
    assert all(r["passed"] for r in d["hard_rules"])
    assert [p.label for p in imp[0].points] == ["0", "1", "2", "3", "4", "5"]
    assert d["fibonacci"]["w3/w1"] == pytest.approx(2.0, abs=0.1)
    assert d["fibonacci"]["w2/w1"] == pytest.approx(0.5, abs=0.06)
    assert d["guidelines_met"].endswith("of 6") and imp[0].kind == "interpretation"


@pytest.mark.parametrize(
    "points, why",
    [
        ([100, 120, 95, 150, 140, 165, 160], "wave 2 beyond the start of wave 1"),
        ([100, 130, 115, 135, 125, 160, 155], "wave 3 the shortest"),
        ([100, 120, 110, 150, 115, 150, 145], "wave 4 overlaps wave 1 without diagonal shape"),
    ],
)
def test_hard_rule_violations_are_never_reported(points, why) -> None:
    _, found, _ = counts(points)
    bad = [f for f in found if "impulse" in f.name and "wave 5" not in f.name
           and [round(p.price) for p in f.points][0] in (100, 99, 100)]  # fmt: skip
    assert not bad, (why, names(found))


def test_overlap_allowed_only_as_a_diagonal() -> None:
    _, found, _ = counts([100, 130, 110, 135, 120, 140, 136])
    diag = [f for f in found if "contracting diagonal" in f.name]
    assert diag and any("diagonal" in r["rule"] for r in diag[0].details["hard_rules"])


def test_wave5_in_progress_invalidates_in_wave1_territory() -> None:
    _, found, df = counts([100, 120, 110, 150, 140, 145])
    w5 = [f for f in found if "wave 5 in progress" in f.name]
    assert w5 and w5[0].invalidation_price == pytest.approx(120.3)
    assert w5[0].status == "provisional"
    _, found2, _ = counts([100, 120, 110, 150, 140, 145, 112])
    later = [f for f in found2 if "wave 5 in progress" in f.name
             and f.detected_at == w5[0].detected_at]  # fmt: skip
    assert later and later[0].status == "failed"  # closed in wave 1 territory


def test_corrections_and_implausible_proportions() -> None:
    _, zz, _ = counts([100, 80, 92, 70, 75])
    assert any(n.startswith("zigzag (down)") for n in names(zz))
    _, exp, _ = counts([100, 80, 103, 75, 80])
    assert any(n.startswith("expanded flat (down)") for n in names(exp))
    _, run, _ = counts([100, 80, 103, 85, 90])
    assert any(n.startswith("running flat (down)") for n in names(run))
    _, absurd, _ = counts([100, 80, 140, 60, 70])  # B = 3 x A: a new trend, not a flat
    assert not any("flat" in n for n in names(absurd))


def test_triangle_and_configuration() -> None:
    _, tri, _ = counts([90, 120, 100, 115, 104, 112, 107, 110])
    assert any(n == "contracting triangle" for n in names(tri))
    rep, found, _ = counts([100, 120, 110, 150, 140, 165, 160],
                           TechnicalConfig(pivot_k=2, elliott_enabled=False))  # fmt: skip
    assert rep["availability"] == "unavailable" and found == []
    with pytest.raises(ValueError, match="elliott_degrees"):
        TechnicalConfig(elliott_degrees=(0,))


def test_multiple_counts_are_never_presented_as_definitive_and_no_lookahead() -> None:
    pts = [100, 120, 110, 150, 140, 165, 150, 158, 135, 145, 130, 150, 140, 175, 165]
    rep, found, df = counts(pts, TechnicalConfig(pivot_k=2, elliott_degrees=(1, 2)))
    viable = [f for f in found if f.status != "failed"]
    if len(viable) > 1:
        assert "no single definitive count" in rep["summary"]
    assert all("contains" in f.details for f in found)
    full = {(f.name, f.detected_at) for f in found}
    for t in range(60, len(df), 9):
        cfg = TechnicalConfig(pivot_k=2, elliott_degrees=(1, 2))
        _, part = elliott_report(df.iloc[: t + 1], cfg, "1d", "valid")
        cut = df.index[t].isoformat()
        assert {(f.name, f.detected_at) for f in part} <= {x for x in full if x[1] <= cut}


# ---------- cycles and seasonality ----------


def test_autocorrelation_detects_ar1_and_not_white_noise() -> None:
    rng = np.random.default_rng(1)
    e = rng.normal(0, 1, 1500)
    ar = np.zeros(1500)
    for i in range(1, 1500):
        ar[i] = 0.5 * ar[i - 1] + e[i]
    a = autocorrelation(pd.Series(ar))
    assert 1 in a["significant_lags"] and a["rho"][0] == pytest.approx(0.5, abs=0.07)
    assert a["ljung_box_p"] < 1e-6
    w = autocorrelation(pd.Series(e))
    assert w["ljung_box_p"] > 0.01
    assert autocorrelation(pd.Series(e[:20]))["available"] is False


def test_dominant_period_and_out_of_sample_stability() -> None:
    rng = np.random.default_rng(2)
    t = np.arange(2000)
    r = 0.01 * np.sin(2 * np.pi * t / 20) + rng.normal(0, 0.004, 2000)
    d = dominant_period(r, 5)
    assert d["period"] == pytest.approx(20, rel=0.05) and d["fisher_p"] < 0.01
    df = frame(100 * np.exp(np.cumsum(r)), spread=0.2)
    rep = cycle_report(df, TechnicalConfig(), rules(continuous=True), "1d", [])
    assert rep["cycle"]["stable"] is True and rep["cycle"]["phase_radians"] is not None
    noise = frame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 2000))), spread=0.2)
    rep2 = cycle_report(noise, TechnicalConfig(), rules(continuous=True), "1d", [])
    assert rep2["cycle"]["stable"] is False and rep2["cycle"]["phase_radians"] is None
    assert rep2["expiry_effects"]["available"] is False


def test_seasonal_effect_must_survive_both_halves() -> None:
    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2015-01-01", periods=2000, tz="UTC")
    r = rng.normal(0, 0.005, 2000) + np.where(idx.weekday == 0, 0.004, 0.0)
    df = frame(100 * np.exp(np.cumsum(r)), spread=0.2).set_axis(idx)
    rep = cycle_report(df, TechnicalConfig(), rules(continuous=False), "1d", [])
    eff = [e["group"] for e in rep["seasonality"]["weekday"]["effects"]]
    assert eff == ["Monday"]
    assert rep["seasonality"]["weekday"]["bonferroni_alpha"] == pytest.approx(0.05 / 5)
    flip = r.copy()
    half = len(r) // 2
    flip[half:] = rng.normal(0, 0.005, len(r) - half) - np.where(idx[half:].weekday == 0, 0.004, 0)
    df2 = frame(100 * np.exp(np.cumsum(flip)), spread=0.2).set_axis(idx)
    rep2 = cycle_report(df2, TechnicalConfig(), rules(continuous=False), "1d", [])
    assert rep2["seasonality"]["weekday"]["effects"] == []  # sign flipped: not an effect
    assert "post_closure" in rep2


# ---------- relative strength ----------


def test_relative_strength_beta_leadership_and_availability() -> None:
    rng = np.random.default_rng(4)
    rb = rng.normal(0.0002, 0.01, 400)
    ra = 1.5 * rb + rng.normal(0.004, 0.004, 400)
    bench = frame(100 * np.exp(np.cumsum(rb)), spread=0.2)
    inst = frame(100 * np.exp(np.cumsum(ra)), spread=0.2)
    rep = relative_report(inst, bench, "BENCH")
    assert rep["beta"] == pytest.approx(1.5, abs=0.1)
    assert rep["downside_beta"] == pytest.approx(1.5, abs=0.2)
    assert rep["leadership"] == "leader" and rep["vol_ratio_60"] > 1
    assert relative_report(inst, None, "no benchmark configured")["availability"] == ("unavailable")
    assert relative_report(inst.iloc[:100], bench.iloc[:100], "B")["availability"] == (
        "insufficient"
    )


# ---------- integration ----------


def test_report_and_evidence_across_markets(session, markets) -> None:  # noqa: F811
    for key, inst in markets.items():
        adjusted = key in ("tse", "ifb", "us", "spy")
        r = technical_report(session, load_series(session, inst, Timeframe.D1, adjusted))
        json.dumps(r)
        mods = {m["module"]: m for m in r["modules"]}
        assert mods["breadth"]["availability"] == "unavailable" and mods["breadth"]["reason"]
        assert mods["elliott"]["availability"] in ("available", "insufficient")
        for f in mods["elliott"]["findings"]:
            assert all(x["passed"] for x in f["details"]["hard_rules"])
            assert f["kind"] == "interpretation"
        assert mods["relative_strength"]["availability"] in ("available", "unavailable",
                                                             "insufficient")  # fmt: skip
        assert r["cycles"]["expiry_effects"]["available"] is False
        pack = technical_pack(session, inst)
        texts = [e.statement for e in pack.items]
        # low priority under the pack budget (TA-7): present, or dropped and recorded as such
        assert any("cycles and seasonality" in t for t in texts) or any(
            m.startswith("Omitted for length") for m in pack.missing
        ), key
        assert any("Market breadth" in m for m in pack.missing), key
