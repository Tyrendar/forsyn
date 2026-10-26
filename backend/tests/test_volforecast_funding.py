"""Q-6: volatility forecasts (planted GARCH recovered, out-of-sample comparison, no look-ahead,
data breaks on price-limited markets, seeded EGARCH) and perpetual funding (paged sync,
statistics, snapshots, basis, step isolation, funding history in backtests). All data is
SYNTHETIC; the KuCoin API is replaced by a fake getter."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import requests
from sqlalchemy import select

from app.agents.evidence import quant_pack
from app.api.derivatives import kucoin_fetch
from app.derivatives import perpetuals as P
from app.main import app
from app.marketdata import service
from app.models import AssetClass, Bar, FundingRate, Instrument, InstrumentType, Venue
from app.quant import backtest as bt
from app.quant import volforecast as F

OMEGA, ALPHA, BETA = 0.02, 0.08, 0.90  # percent^2 per day


def planted(n=2500, seed=1, ohlc=False) -> pd.DataFrame:
    """GARCH(1,1) returns in percent -> a price frame."""
    rng = np.random.default_rng(seed)
    v, r = OMEGA / (1 - ALPHA - BETA), np.empty(n)
    for t in range(n):
        r[t] = np.sqrt(v) * rng.standard_normal()
        v = OMEGA + ALPHA * r[t] ** 2 + BETA * v
    close = 100 * np.exp(np.cumsum(r / 100))
    idx = pd.date_range("2018-01-01", periods=n, freq="D", tz="UTC")
    df = pd.DataFrame({"close": close}, index=idx)
    if ohlc:
        prev = np.r_[100.0, close[:-1]]
        wig = np.abs(rng.normal(0, 0.004, n))
        df["open"] = prev
        df["high"] = np.maximum(prev, close) * (1 + wig)
        df["low"] = np.minimum(prev, close) * (1 - wig)
    return df


# ---------- volatility forecasts ----------


def test_planted_garch_is_recovered_and_beats_ewma_out_of_sample() -> None:
    df = planted()
    ts = F.term_structure(df, [1, 21], 365)
    p = ts["fits"]["garch"]["params"]
    assert p["alpha[1]"] == pytest.approx(ALPHA, abs=0.03)
    assert p["beta[1]"] == pytest.approx(BETA, abs=0.04)
    assert ts["fits"]["garch"]["persistence"] == pytest.approx(ALPHA + BETA, abs=0.02)
    assert not any(f.get("implausible") for f in ts["fits"].values())
    ev = F.evaluate(df)
    m = ev["models"]
    assert ev["available"] and ev["oos"] == 500 and m["har"]["status"] == "unavailable"
    assert m["garch"]["qlike"] < m["ewma"]["qlike"]
    assert m["garch"]["failed_refits"] == 0 and m["garch"]["refits"] == 24
    assert m["garch"]["persistence"]["min"] > 0.9
    # EWMA stays preferred unless a model is significantly better (DM p < 0.05)
    dm = m[ev["best_by_qlike"]]["vs_ewma"]
    significant = dm and dm["p"] < 0.05 and dm["mean_diff"] < 0
    assert ev["preferred"] == (ev["best_by_qlike"] if significant else "ewma")


def test_forecasts_use_no_future_data_and_egarch_is_seeded() -> None:
    df = planted(1200)
    y = F.log_returns_pct(df["close"])
    full, _ = F._fit(y, "gjr", 0, 1000)
    cut, _ = F._fit(y.iloc[:1000], "gjr", 0, 1000)
    a = full.forecast(horizon=1, start=999, reindex=False).variance.iloc[0, 0]
    b = cut.forecast(horizon=1, start=999, reindex=False).variance.iloc[0, 0]
    assert a == pytest.approx(b)  # the forecast made at t ignores data after t
    one = F.term_structure(df, [5, 21], 252)
    two = F.term_structure(df, [5, 21], 252)
    assert one["fits"]["egarch"]["method"] == "simulation (seeded)"
    assert one["horizons"] == two["horizons"]
    assert one["horizons"][0]["ewma"]["sigma_annual"] == pytest.approx(
        one["horizons"][1]["ewma"]["sigma_annual"]
    )  # EWMA is flat


def test_dm_test_and_short_or_broken_series() -> None:
    rng = np.random.default_rng(3)
    base = rng.normal(2, 1, 500)
    assert F._dm(base, base)["p"] is None  # identical losses: no variance
    better = F._dm(base - 0.5 + rng.normal(0, 0.1, 500), base)
    assert better["mean_diff"] < 0 and better["p"] < 0.001
    assert not F.evaluate(planted(400))["available"]
    assert "needs >= 600" in F.evaluate(planted(400))["reason"]
    df = planted(900, ohlc=True)
    df.iloc[500, df.columns.get_loc("close")] *= 0.4  # an unadjusted corporate action
    q = F.evaluate(df, price_limits=True)["data_quality"]
    assert len(q["excluded"]) == 2 and q["excluded"][0]["log_return_pct"] < -50  # down and back
    assert F.evaluate(df)["data_quality"]["excluded"] == []  # no limits: kept
    assert F.evaluate(planted(900, ohlc=True))["models"]["har"]["status"] == "ok"


# ---------- perpetual funding ----------

NOW = datetime(2026, 10, 25, 20, 0, tzinfo=UTC)


@pytest.fixture
def perp(session):
    fut = Venue(code="kucoin-futures", name="KuCoin Futures", timezone="UTC")
    spot_v = Venue(code="kucoin", name="KuCoin", timezone="UTC")
    p = Instrument(venue=fut, external_id="XBTUSDTM", symbol="BTC/USDT:USDT", name="BTC perp",
                   asset_class=AssetClass.CRYPTO, instrument_type=InstrumentType.PERPETUAL,
                   base_currency="BTC", quote_currency="USDT")  # fmt: skip
    s = Instrument(venue=spot_v, external_id="BTC-USDT", symbol="BTC/USDT", name="BTC",
                   asset_class=AssetClass.CRYPTO, instrument_type=InstrumentType.SPOT,
                   base_currency="BTC", quote_currency="USDT")  # fmt: skip
    session.add_all([p, s])
    session.commit()
    return {"perp": p, "spot": s}


def fake_kucoin(rate=1e-4, days=120, fail=(), last=datetime(2026, 10, 25, 16, 0, tzinfo=UTC)):
    """Settlements every 8h up to NOW, newest first in pages of 100; daily candles."""
    t_last = int(last.timestamp() * 1000)
    points = [t_last - i * 8 * 3_600_000 for i in range(days * 3)]
    calls = []

    def get(path: str):
        calls.append(path)
        if any(f in path for f in fail):
            raise requests.ConnectionError("unreachable")
        if path.startswith("contract/funding-rates"):
            q = dict(x.split("=") for x in path.split("?")[1].split("&"))
            sel = [t for t in points if int(q["from"]) <= t <= int(q["to"])][:100]
            return [{"symbol": "XBTUSDTM", "fundingRate": rate, "timepoint": t} for t in sel]
        if path.startswith("contracts/"):
            return {"multiplier": 0.001, "markPrice": 100.5, "indexPrice": 100.0,
                    "lastTradePrice": 100.4, "openInterest": "2000", "volumeOf24h": 50,
                    "fundingFeeRate": rate, "currentFundingRateGranularity": 28_800_000,
                    "fundingRateCap": 0.003, "fundingRateFloor": -0.003,
                    "nextFundingRateTime": 3_600_000}  # fmt: skip
        if path.startswith("kline/query"):
            return [[int((NOW - timedelta(days=d)).replace(hour=0, minute=0).timestamp() * 1000),
                     101, 102, 100, 101.0, 10] for d in range(1, 11)]  # fmt: skip
        if path.startswith("spot:market/candles"):
            return [[int((NOW - timedelta(days=d)).replace(hour=0, minute=0).timestamp()),
                     100, 100.0, 101, 99, 5] for d in range(1, 11)]  # fmt: skip
        raise AssertionError(path)

    get.calls = calls
    return get


def test_funding_sync_pages_back_and_is_incremental(session, perp) -> None:
    get = fake_kucoin()
    out = P.refresh(session, perp["perp"], get, NOW, days=100)
    assert out["funding"]["stored"] == 300 and out["funding"]["pages"] == 4  # last one empty
    rows = session.scalars(select(FundingRate).order_by(FundingRate.ts)).all()
    assert len(rows) == 300 and {r.interval_hours for r in rows[1:]} == {8.0}
    assert out["contract"]["multiplier"] == 0.001 and perp["perp"].contract_multiplier == 0.001
    assert out["daily_bars"] == 10 and out["spot_daily_bars"] == 10
    again = P.refresh(session, perp["perp"], get, NOW + timedelta(hours=1), days=100)
    assert again["funding"]["stored"] == 0 and again["funding"]["pages"] == 1


def test_funding_report_windows_snapshot_and_basis(session, perp) -> None:
    P.refresh(session, perp["perp"], fake_kucoin(rate=1e-4), NOW, days=100)
    r = P.report(session, perp["perp"], NOW)
    f = r["funding"]
    assert f["interval_hours"] == 8 and f["gaps"] == 0 and f["n"] == 300
    w = {x["days"]: x for x in f["windows"]}
    assert w[30]["n"] == 90 and w[30]["sum"] == pytest.approx(90e-4)
    assert w[30]["annualized"] == pytest.approx(90e-4 * 365 / 30) and w[30]["positive_share"] == 1
    assert w[90]["complete"] and not w[365]["complete"] and w[365]["annualized"] is None
    lt = r["latest"]
    assert lt["premium_mark_vs_index"] == pytest.approx(0.005)
    assert lt["open_interest_value"] == pytest.approx(2000 * 0.001 * 100.5)
    b = r["basis"]
    assert b["available"] and b["spot"] == "BTC/USDT" and b["last"]["basis"] == pytest.approx(0.01)
    assert not b["stale"]
    with pytest.raises(P.PerpError):
        P.check(perp["spot"])


def test_refresh_steps_fail_independently(session, perp) -> None:
    out = P.refresh(session, perp["perp"], fake_kucoin(fail=("kline/",)), NOW, days=30)
    assert "unreachable" in out["daily_bars"]["error"]
    assert out["funding"]["stored"] == 90 and out["spot_daily_bars"] == 10


def test_funding_history_replaces_the_constant_in_backtests(session, perp) -> None:
    idx = pd.date_range("2026-09-01", periods=30, freq="D", tz="UTC")
    rates = pd.Series(2e-4, index=pd.date_range("2026-09-01 08:00", periods=90, freq="8h",
                                                tz="UTC"))  # fmt: skip
    f = P.per_bar_funding(rates, idx)
    assert np.isnan(f).sum() == 0 and f[5] == pytest.approx(6e-4)  # three settlements per day
    df = pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0}, index=idx)
    costs = bt.Costs(fee_bps=0, spread_bps=0, slippage_bps=0, funding_bps_per_day=1)
    cons = bt.Constraints(allow_short=True)
    hold = pd.Series(1.0, index=idx)
    with_hist = bt.simulate(df.assign(funding=f), hold, costs, cons)
    const = bt.simulate(df, hold, costs, cons)
    assert with_hist.equity.iloc[-1] == pytest.approx(np.prod(1 - f[1:]))  # entry bar is flat
    assert const.equity.iloc[-1] == pytest.approx((1 - 1e-4) ** 29)
    short = bt.simulate(df.assign(funding=f), -hold, costs, cons)
    assert short.equity.iloc[-1] > 1  # shorts receive positive funding
    part = f.copy()
    part[:10] = np.nan  # before the history: the constant assumption applies
    mixed = bt.simulate(df.assign(funding=part), hold, costs, cons)
    assert mixed.equity.iloc[-1] == pytest.approx((1 - 1e-4) ** 9 * np.prod(1 - f[10:]))


# ---------- API and evidence ----------


def _bars(session, inst, n=700):
    df = planted(n + 1, ohlc=True)
    rows = [{"instrument_id": inst.id, "timeframe": "1d", "ts": t, "open": r.open,
             "high": r.high, "low": r.low, "close": r.close, "volume": 1.0, "source": "test",
             "retrieved_at": NOW} for t, r in df.iterrows()]  # fmt: skip
    service.upsert(session, Bar, rows, ["instrument_id", "timeframe", "ts"])
    session.commit()


def test_api_and_evidence(client, session, perp, seeded) -> None:
    # the API syncs back from the real clock: end the fake feed at the last 8h settlement
    now = datetime.now(UTC)
    last = now.replace(hour=now.hour // 8 * 8, minute=0, second=0, microsecond=0)
    app.dependency_overrides[kucoin_fetch] = lambda: fake_kucoin(last=last)
    pid = perp["perp"].id
    sync = client.post(f"/api/instruments/{pid}/perpetual/sync", params={"days": 30}).json()
    assert sync["funding"]["stored"] == 90
    rep = client.get(f"/api/instruments/{pid}/perpetual").json()
    assert rep["funding"]["available"] and rep["latest"]["mark"] == 100.5
    assert client.get(f"/api/instruments/{perp['spot'].id}/perpetual").status_code == 422
    assert (
        client.post(f"/api/instruments/{pid}/perpetual/sync", params={"days": 0}).status_code == 422
    )
    pack = quant_pack(session, session.get(Instrument, pid))
    line = next(e.statement for e in pack.items if e.source == "calc:funding")
    assert "90 settlements every 8h" in line and "not a forecast" in line
    _bars(session, seeded["btc_kraken"])
    vf = client.get(f"/api/instruments/{seeded['btc_kraken'].id}/analysis/volatility-forecast")
    out = vf.json()
    assert out["evaluation"]["available"] and out["term_structure"]["available"]
    assert out["options"] == [] and out["price_limits"] is False
    again = client.get(f"/api/instruments/{seeded['btc_kraken'].id}/analysis/volatility-forecast")
    assert again.json() == out  # cached
    pack = quant_pack(session, seeded["btc_kraken"])
    vl = next(e.statement for e in pack.items if e.source == "calc:volforecast")
    assert vl.startswith("Volatility models out of sample") and "Preferred:" in vl
