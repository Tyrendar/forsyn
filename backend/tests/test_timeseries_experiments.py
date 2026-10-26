"""Q-8: stationarity, structural breaks, ARIMA vs random walk, cointegration with
multiple-testing adjustment and hold-out, experiment tracking with reproduction, and the new
quant evidence lines. All data is SYNTHETIC."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app import experiments as X
from app.agents.evidence import quant_pack
from app.marketdata import service
from app.models import Bar, Experiment, Instrument, PaperPosition, TradePlan
from app.quant import cointegration as K
from app.quant import timeseries as T

IDX = pd.date_range("2018-01-01", periods=1501, freq="D", tz="UTC")


def walk(seed: int, sd: float = 0.01, n: int = 1500) -> np.ndarray:
    return np.random.default_rng(seed).normal(0, sd, n)


def closes(r: np.ndarray) -> pd.Series:
    return pd.Series(100 * np.exp(np.r_[0, np.cumsum(r)]), index=IDX[: len(r) + 1])


# ---------- diagnostics ----------


def test_stationarity_reads_a_random_walk_and_its_returns() -> None:
    st = T.stationarity(closes(walk(1)))
    assert st["log_price"]["verdict"] == "unit root (non-stationary)"
    assert st["log_returns"]["verdict"] == "stationary"
    assert st["log_price"]["adf"]["p"] > 0.1 and st["log_returns"]["adf"]["p"] < 0.01


def test_variance_breaks_find_a_planted_regime_change_and_no_false_one() -> None:
    for seed in range(3):
        r = np.r_[walk(seed, 0.01, 800), walk(seed + 10, 0.03, 700)]
        regimes = T.variance_breaks(pd.Series(r, index=IDX[:1500]))
        assert len(regimes) == 2 and abs(regimes[0]["n"] - 800) <= 25
        assert regimes[1]["sd"] == pytest.approx(0.03, rel=0.1)
        assert len(T.variance_breaks(pd.Series(walk(seed + 20), index=IDX[:1500]))) == 1
    assert T.breaks(closes(walk(4)))["cusum_mean"]["stable"]


def test_arima_finds_planted_autocorrelation_and_nothing_in_a_random_walk() -> None:
    rw = T.arima_baseline(closes(walk(5)))
    assert rw["available"] and rw["oos"] == 500
    assert rw["r2_oos"] < 0.02 and rw["dm_vs_random_walk"]["p"] > 0.05
    if rw["order"] == [0, 0, 0]:
        assert rw["direction"]["informative"] is False
    rng, y = np.random.default_rng(6), np.zeros(1500)
    for t in range(1, 1500):
        y[t] = 0.45 * y[t - 1] + rng.normal(0, 0.01)
    ar = T.arima_baseline(closes(y))
    assert ar["order"][0] >= 1 and ar["r2_oos"] > 0.05
    assert (
        ar["dm_vs_random_walk"]["p"] < 0.05 and ar["direction"]["hits"] > ar["direction"]["n"] / 2
    )
    assert not T.report(closes(walk(7)[:100]))["available"]


def test_clean_close_drops_data_breaks_only_on_limited_markets() -> None:
    c = closes(walk(8, n=400))
    c.iloc[200:] *= 0.5
    df = pd.DataFrame({"close": c})
    clean, q = T.clean_close(df, price_limits=True)
    assert len(q["excluded"]) == 1 and np.abs(np.diff(np.log(clean))).max() < 0.2
    assert T.clean_close(df, price_limits=False)[1]["excluded"] == []


# ---------- cointegration ----------


def test_cointegration_finds_a_planted_pair_and_adjusts_for_multiple_tests() -> None:
    rng = np.random.default_rng(5)
    x = np.cumsum(rng.normal(0, 0.01, 1000))
    s = np.zeros(1000)
    for t in range(1, 1000):
        s[t] = 0.9 * s[t - 1] + rng.normal(0, 0.005)
    lp = pd.DataFrame({"a": 0.8 * x + s, "b": x,
                       "c": np.cumsum(rng.normal(0, 0.01, 1000)),
                       "d": np.cumsum(rng.normal(0, 0.01, 1000))}, index=IDX[:1000])  # fmt: skip
    out = K.analyze(lp.diff().dropna(), ["A", "B", "C", "D"], 252)
    assert out["tests"] == 6
    top = out["pairs"][0]
    assert {top["y"], top["x"]} == {"A", "B"} and top["credible"]
    assert top["hedge_ratio"] == pytest.approx(0.8 if top["y"] == "A" else 1.25, rel=0.1)
    assert top["half_life"] == pytest.approx(np.log(2) / -np.log(0.9), rel=0.5)
    for r in out["pairs"]:
        assert r["p_bonferroni"] == pytest.approx(min(1, r["p"] * 6))
        assert r["p"] <= r["p_bh"] + 1e-12 and r["p_bh"] <= r["p_bonferroni"] + 1e-12
        assert not r["credible"] or (r["p_bh"] < 0.05 and r["holdout"]["holds"])
    assert out["johansen"]["rank_trace"] >= 1
    bonf, bh = K._adjust([0.01, 0.04, 0.03, 0.5])
    assert bonf == pytest.approx([0.04, 0.16, 0.12, 1.0])
    assert bh == pytest.approx([0.04, 0.0533333, 0.0533333, 0.5], rel=1e-5)


# ---------- experiments (database) ----------

T0 = datetime(2019, 1, 1, tzinfo=UTC)


def _bars(session, inst, c: pd.Series, offset: int = 0) -> None:
    rows = [{"instrument_id": inst.id, "timeframe": "1d", "ts": T0 + timedelta(days=offset + i),
             "open": v, "high": v * 1.002, "low": v * 0.998, "close": v, "volume": 1.0,
             "source": "test", "retrieved_at": T0}
            for i, v in enumerate(c.to_numpy())]  # fmt: skip
    service.upsert(session, Bar, rows, ["instrument_id", "timeframe", "ts"])
    session.commit()


def _inst(session, inst):
    return session.get(Instrument, inst.id, options=[joinedload(Instrument.venue)])


def test_experiments_store_and_reproduce(session, seeded) -> None:
    btc = _inst(session, seeded["btc_kraken"])
    _bars(session, btc, closes(walk(9, 0.02, 1000)))
    exp = X.run(session, "timeseries", {"instrument_id": btc.id}, "abc1234")
    assert exp.id and exp.n_obs == 1001 and exp.code_version == "abc1234"
    assert exp.summary["returns"] == "stationary" and "arima_r2_oos" in exp.summary
    _bars(session, btc, pd.Series([150.0, 151.0]), offset=1001)  # newer data, after the run
    again, cmp = X.rerun(session, exp, "abc1234")
    assert cmp["reproduced"] and cmp["data_range_same"] and again.rerun_of == exp.id
    bar = session.scalar(select(Bar).where(Bar.instrument_id == btc.id,
                                           Bar.ts == T0 + timedelta(days=500)))  # fmt: skip
    bar.close *= 1.3  # stored history changed inside the range
    session.commit()
    _, changed = X.rerun(session, exp, "def5678")
    assert not changed["reproduced"] and changed["code_changed"] and changed["differences"]
    with pytest.raises(X.ExperimentError):
        X.run(session, "astrology", {}, None)
    with pytest.raises(X.ExperimentError, match="not found"):
        X.run(session, "timeseries", {"instrument_id": 999999}, None)


def test_experiment_api_and_evidence(client, session, seeded) -> None:
    btc = _inst(session, seeded["btc_kraken"])
    okx = _inst(session, seeded["btc_okx"])
    rng = np.random.default_rng(12)
    x = np.cumsum(rng.normal(0, 0.02, 800))
    _bars(session, btc, pd.Series(30000 * np.exp(x)))
    _bars(session, okx, pd.Series(30000 * np.exp(x + rng.normal(0, 0.002, 800))))
    pair = {"instrument_ids": [btc.id, okx.id], "base_currency": "USDT", "frequency": "daily"}
    r = client.post("/api/experiments", json={"kind": "cointegration", "params": pair}).json()
    top = r["result"]["pairs"][0]
    assert r["kind"] == "cointegration" and top["credible"]
    assert {top["y"], top["x"]} == {"BTC/USDT (kraken)", "BTC/USDT (okx)"}  # unique labels
    body = {"kind": "volforecast", "params": {"instrument_id": btc.id}}
    vf = client.post("/api/experiments", json=body).json()
    assert vf["result"]["evaluation"]["available"] and "preferred" in vf["summary"]
    pc = client.post("/api/portfolio/construct", json={"instrument_ids": [btc.id, okx.id],
                                                       "base_currency": "USDT"}).json()  # fmt: skip
    assert pc["experiment_id"]
    listed = client.get("/api/experiments").json()
    assert {e["kind"] for e in listed} >= {"cointegration", "volforecast", "portfolio"}
    assert client.get(f"/api/experiments/{r['id']}").json()["result"]["tests"] == 1
    rr = client.post(f"/api/experiments/{vf['id']}/rerun").json()
    assert rr["comparison"]["reproduced"]
    assert client.post("/api/experiments", json={"kind": "nope", "params": {}}).status_code == 422
    assert client.get("/api/experiments/999999").status_code == 404
    assert session.scalar(select(Experiment).where(Experiment.kind == "portfolio")) is not None
    # evidence: diagnostics line, and the paper book once a position exists
    pack = quant_pack(session, btc)
    line = next(e.statement for e in pack.items if e.source == "calc:timeseries")
    assert line.startswith("Time-series diagnostics (800 closes)") and "random walk" in line
    plan = TradePlan(instrument_id=btc.id, status="plan", direction="long", approved=True,
                     plan={}, risk={}, settings={})  # fmt: skip
    session.add(plan)
    session.flush()
    session.add(PaperPosition(plan_id=plan.id, instrument_id=btc.id, direction="long",
                              currency="USDT", status="open", quantity=0.1, entry_low=30000,
                              entry_high=30100, stop=29000, target=33000, risk_amount=100,
                              last_bar_ts="x", events=[]))  # fmt: skip
    session.commit()
    pack = quant_pack(session, btc)
    book = next(e.statement for e in pack.items if e.source == "calc:paperbook")
    assert book.startswith("Paper book (1 open/pending positions in USDT)") and "VaR" in book
