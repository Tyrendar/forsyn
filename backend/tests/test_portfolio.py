"""Q-7: portfolio construction (known analytic weights), out-of-sample comparison with costs,
VaR/ES and their backtests, stress windows, aligned multi-currency inputs, holdings risk with
full option repricing, and portfolio limits in the risk gate. Data is SYNTHETIC."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm
from sqlalchemy.orm import joinedload

from app.marketdata import service
from app.models import AssetClass, Bar, Instrument, InstrumentType, Venue
from app.portfolio import construct as C
from app.portfolio import data as D
from app.portfolio import holdings as H
from app.portfolio import risk as K
from app.trading import risk
from app.trading.settings import RiskSettings
from tests.test_agents import setup  # noqa: F401  (fixture)
from tests.test_strategies import chain  # noqa: F401  (fixture)
from tests.test_trading import FULL, decide, plan

RNG = np.random.default_rng(11)

# ---------- construction ----------


def test_ledoit_wolf_and_analytic_weights() -> None:
    vols = np.array([0.01, 0.02, 0.04])
    R = RNG.standard_normal((2000, 3)) * vols
    S, delta = C.ledoit_wolf(R)
    assert 0 <= delta < 0.1 and np.all(np.linalg.eigvalsh(S) > 0)
    _, d_small = C.ledoit_wolf(R[:30])
    assert d_small > delta  # fewer observations: more shrinkage
    w, diag = C.weights("min_variance", R)
    inv = 1 / np.diag(diag["cov"])
    assert w == pytest.approx(inv / inv.sum(), abs=0.02)  # uncorrelated: w ~ 1/sigma^2
    rp, d = C.weights("risk_parity", R)
    assert C.risk_contributions(rp, d["cov"]) == pytest.approx(np.full(3, 1 / 3), abs=1e-4)
    iv, _ = C.weights("inverse_vol", R)
    assert iv == pytest.approx((1 / vols) / (1 / vols).sum(), abs=0.02)
    # two correlated assets: closed-form minimum variance on the same covariance
    X = RNG.multivariate_normal([0, 0], [[1e-4, 6e-5], [6e-5, 4e-4]], 3000)
    w2, d2 = C.weights("min_variance", X)
    S2 = d2["cov"]
    a = (S2[1, 1] - S2[0, 1]) / (S2[0, 0] + S2[1, 1] - 2 * S2[0, 1])
    assert w2[0] == pytest.approx(a, abs=1e-4)


def test_caps_and_inputs_that_are_refused() -> None:
    R = RNG.standard_normal((500, 3)) * np.array([0.01, 0.02, 0.04])
    w, _ = C.weights("min_variance", R, cap=0.5)
    assert w.max() <= 0.5 + 1e-9 and w.sum() == pytest.approx(1)
    eq, _ = C.weights("inverse_vol", R, cap=0.4)
    assert eq.max() <= 0.4 + 1e-9 and eq.sum() == pytest.approx(1)
    with pytest.raises(C.ConstructionError, match="cannot hold"):
        C.weights("equal", R, cap=0.2)
    with pytest.raises(C.ConstructionError, match="risk aversion"):
        C.weights("mean_variance", R)
    with pytest.raises(C.ConstructionError, match="too few"):
        C.weights("equal", R[:5])
    mv, _ = C.weights("mean_variance", R + np.array([0.002, 0, 0]), risk_aversion=10)
    assert mv[0] > 0.5  # the asset with the clearly higher mean gets the most weight


def test_out_of_sample_backtest_charges_costs_and_drifts() -> None:
    idx = pd.date_range("2015-01-02", periods=400, freq="W-FRI", tz="UTC")
    R = pd.DataFrame(RNG.standard_normal((400, 3)) * [0.01, 0.03, 0.02], index=idx)
    free = C.backtest(R, 52, ["equal", "min_variance"], window=104, rebalance=4)
    paid = C.backtest(R, 52, ["equal", "min_variance"], window=104, rebalance=4,
                      costs=np.full(3, 0.005), sell_extra=np.full(3, 0.005))  # fmt: skip
    for m in ("equal", "min_variance"):
        f, p = free["methods"][m], paid["methods"][m]
        assert p["costs_paid"] > 0 and f["costs_paid"] == 0
        assert p["returns"].sum() < f["returns"].sum()
        assert len(f["returns"]) == 400 - 104
    assert free["methods"]["equal"]["avg_turnover"] > 0  # drift away from 1/3 is traded back
    assert C.backtest(R, 52, ["mean_variance"])["methods"]["mean_variance"]["available"] is False


# ---------- VaR / ES ----------


def test_var_es_methods_and_backtests() -> None:
    r = RNG.standard_normal(5000) * 0.01
    v, e = K.var_es(r, 0.99, "parametric")
    assert v == pytest.approx(0.01 * norm.ppf(0.99) - r.mean(), rel=0.05)
    assert e == pytest.approx(0.01 * norm.pdf(norm.ppf(0.99)) / 0.01 - r.mean(), rel=0.05)
    hv, he = K.var_es(np.arange(-100, 0) / 100.0, 0.95, "historical")
    assert hv == pytest.approx(0.9505) and he > hv
    calm_then_wild = np.r_[RNG.standard_normal(500) * 0.01, RNG.standard_normal(100) * 0.03]
    assert (
        K.var_es(calm_then_wild, 0.99, "filtered_historical")[0]
        > K.var_es(calm_then_wild, 0.99, "historical")[0]
    )  # fmt: skip  responds to current volatility
    with pytest.raises(ValueError):
        K.var_es(r[:10], 0.99, "historical")
    s = pd.Series(r[:1500], index=pd.date_range("2018-01-01", periods=1500, tz="UTC"))
    ok = K.backtest(s, 0.99, "parametric", 250)
    assert ok["n"] == 1250 and ok["kupiec"]["p"] > 0.05 and ok["expected"] == pytest.approx(12.5)
    # volatility clusters: exceptions bunch together under historical VaR
    v, x = 1e-4, []
    for _ in range(3000):
        x.append(np.sqrt(v) * RNG.standard_normal())
        v = 2e-6 + 0.15 * x[-1] ** 2 + 0.83 * v
    g = pd.Series(x, index=pd.date_range("2010-01-01", periods=3000, tz="UTC"))
    bad = K.backtest(g, 0.99, "historical", 250)
    assert bad["christoffersen_independence"]["p"] < 0.05 or bad["kupiec"]["p"] < 0.05
    assert K.backtest(s[:200], 0.99)["available"] is False


def test_stress_windows_and_episodes() -> None:
    idx = pd.date_range("2020-01-03", periods=60, freq="W-FRI", tz="UTC")
    r = pd.Series(0.001, index=idx)
    r.iloc[10:13] = [-0.05, -0.08, -0.02]
    w = K.worst_windows(r, horizons=(1, 3), top=2)
    one = [x for x in w if x["periods"] == 1]
    assert one[0]["return"] == pytest.approx(-0.08) and one[1]["return"] == pytest.approx(-0.05)
    three = [x for x in w if x["periods"] == 3]
    assert three[0]["return"] == pytest.approx(0.95 * 0.92 * 0.98 - 1)
    R = pd.DataFrame({"a": r, "b": -r})
    eps = {e["episode"][:5]: e for e in K.episodes(R, np.array([0.5, 0.5]), ["a", "b"])}
    assert eps["COVID"]["covered"] and not eps["Globa"]["covered"]
    assert set(eps["COVID"]["assets"]) == {"a", "b"}


# ---------- aligned inputs (database) ----------

T0 = datetime(2023, 1, 2, tzinfo=UTC)


def _store(session, inst, closes, days):
    rows = [{"instrument_id": inst.id, "timeframe": "1d", "ts": T0 + timedelta(days=d),
             "open": c, "high": c * 1.001, "low": c * 0.999, "close": c, "volume": 1.0,
             "source": "test", "retrieved_at": T0}
            for c, d in zip(closes, days, strict=True)]  # fmt: skip
    service.upsert(session, Bar, rows, ["instrument_id", "timeframe", "ts"])
    session.commit()


@pytest.fixture
def market(session, seeded):
    yahoo = Venue(code="yahoo", name="Yahoo", timezone="UTC")
    eurusd = Instrument(venue=yahoo, external_id="EURUSD=X", symbol="EUR/USD", name="EUR/USD",
                        asset_class=AssetClass.FOREX, instrument_type=InstrumentType.SPOT,
                        base_currency="EUR", quote_currency="USD", calendar="FX")  # fmt: skip
    sap = Instrument(venue=yahoo, external_id="SAP.DE", symbol="SAP.DE", name="SAP",
                     asset_class=AssetClass.EQUITY, instrument_type=InstrumentType.STOCK,
                     quote_currency="EUR", exchange="XETRA")  # fmt: skip
    session.add_all([eurusd, sap])
    session.commit()
    n = 400
    days = list(range(n))
    _store(session, eurusd, list(1.1 * 1.001 ** np.arange(n)), days)
    _store(session, sap, [100.0] * n, days)  # flat in EUR
    btc = seeded["btc_kraken"]
    _store(session, btc, list(30000 * np.exp(np.cumsum(RNG.normal(0, 0.02, n)))), days)
    foolad = seeded["foolad"]
    closes = 1000 * np.exp(np.cumsum(RNG.normal(0, 0.015, n)))
    closes[200:] *= 0.5  # an unadjusted capital increase
    _store(session, foolad, list(closes), days)
    get = lambda i: session.get(Instrument, i.id, options=[joinedload(Instrument.venue)])  # noqa: E731
    return {"eurusd": get(eurusd), "sap": get(sap), "btc": get(btc), "foolad": get(foolad)}


def test_aligned_returns_convert_currency_and_drop_breaks(session, market) -> None:
    sap_usd, info = D.asset_returns(session, market["sap"], "USD")
    assert np.exp(sap_usd).to_numpy() == pytest.approx(1.001)  # flat in EUR = the FX move
    assert info["fx"] == ["EUR->USD via EUR/USD"]
    f, finfo = D.asset_returns(session, market["foolad"], "IRR")
    assert finfo["excluded_breaks"] == [(T0 + timedelta(days=200)).date().isoformat()]
    assert f.abs().max() < 0.2
    a = D.aligned(session, [market["btc"], market["sap"]], "USD")
    assert a.frequency == "weekly" and a.ppy == 52 and len(a.returns) >= 52
    assert any("USDT treated as USD" in n for x in a.assets for n in x["fx"])
    with pytest.raises(D.PortfolioError, match="not stored"):
        D.aligned(session, [market["btc"], market["foolad"]], "USD")  # no USD/IRR stored
    with pytest.raises(D.PortfolioError, match="2 to 30"):
        D.aligned(session, [market["btc"]], "USD")


def test_construct_api(client, market) -> None:
    body = {"instrument_ids": [market["btc"].id, market["sap"].id], "base_currency": "USD"}
    r = client.post("/api/portfolio/construct", json=body).json()
    assert r["frequency"] == "weekly" and set(r["full_sample"]) == set(C.METHODS) - {
        "mean_variance"
    }
    assert r["out_of_sample"]["window"] == r["periods"] // 2
    m = r["out_of_sample"]["methods"]["equal"]
    assert m["available"] and "var_es" in m["risk"] and m["costs_paid"] > 0
    bad = client.post("/api/portfolio/construct", json=body | {"methods": ["magic"]})
    assert bad.status_code == 422


# ---------- holdings and the gate ----------


def test_holdings_full_repricing_with_options(session, seeded, chain) -> None:  # noqa: F811
    days = list(range(-399, 1))
    walk = np.exp(np.cumsum(RNG.normal(0, 0.015, 400)))
    closes = list(31000 * walk / walk[-1])  # ends at the snapshot's underlying price
    rows = [{"instrument_id": seeded["foolad"].id, "timeframe": "1d",
             "ts": datetime(2026, 10, 25, tzinfo=UTC) + timedelta(days=d), "open": c,
             "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1.0, "source": "test",
             "retrieved_at": T0} for c, d in zip(closes, days, strict=True)]  # fmt: skip
    service.upsert(session, Bar, rows, ["instrument_id", "timeframe", "ts"])
    session.commit()
    call, put = chain["C31000"], chain["P31000"]
    straddle = [{"instrument_id": call.id, "qty": 1}, {"instrument_id": put.id, "qty": 1}]
    as_of = datetime(2026, 10, 25, 7, 5, tzinfo=UTC)
    up = H.analyze(session, straddle, "IRR", shocks={call.id: 0.2}, as_of=as_of)
    down = H.analyze(session, straddle, "IRR", shocks={call.id: -0.2}, as_of=as_of)
    assert up["user_shock"]["total"] > 0 and down["user_shock"]["total"] > 0  # convexity
    assert {h["model"] for h in up["holdings"]} == {"black-scholes-merton"}
    assert up["concentration"][0]["factor"] == "FOOLAD"
    sc = up["scenarios"]
    assert (
        sc["available"] and sc["frequency"] == "daily" and sc["var"] > 0 and sc["es"] >= sc["var"]
    )
    assert sc["theta_effect"] < 0  # a long straddle loses time value
    vol = H.analyze(session, straddle, "IRR", vol_shift=0.1, as_of=as_of)["user_shock"]["total"]
    assert vol > 0
    with pytest.raises(D.PortfolioError, match="no non-zero"):
        H.analyze(session, [{"instrument_id": call.id, "qty": 0}], "IRR", as_of=as_of)


def test_gate_portfolio_limits_only_when_set(client, setup) -> None:  # noqa: F811
    decide(client, setup, "BUY / LONG CANDIDATE")
    client.put("/api/risk/settings", json=FULL)
    good = plan(client, setup)["plan"]
    with setup["sf"]() as db:
        inst = db.get(Instrument, setup["iid"], options=[joinedload(Instrument.venue)])
        none = risk.evaluate(db, inst, good, RiskSettings.model_validate(FULL))
        c = {x["check"]: x for x in none["checks"]}
        assert c["portfolio limits"]["passed"] and c["portfolio limits"]["severity"] == "warn"
        strict = RiskSettings.model_validate(FULL | {"max_concentration_pct": 50,
                                                     "max_portfolio_var_pct": 50})  # fmt: skip
        out = risk.evaluate(db, inst, good, strict)
        c = {x["check"]: x for x in out["checks"]}
        assert not c["concentration"]["passed"] and "100.0%" in c["concentration"]["detail"]
        assert not out["approved"]
        assert "portfolio VaR" in c or not c["portfolio risk measurable"]["passed"]
