"""Quant/backtest API tests with fake adapters (SYNTHETIC data)."""

import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.api.marketdata import adapter_provider
from app.main import app
from tests.test_marketdata import FakeAdapter


@pytest.fixture
def ids(client: TestClient) -> dict[str, int]:
    fake = FakeAdapter(now=datetime.now(UTC))
    app.dependency_overrides[adapter_provider] = lambda: (
        lambda code: fake if code == "kucoin" else (_ for _ in ()).throw(KeyError(code))
    )
    client.post("/api/marketdata/venues/kucoin/sync")
    out = {}
    for sym in ("BTC", "ETH"):
        iid = client.get(f"/api/instruments?q={sym}").json()["items"][0]["id"]
        client.post(f"/api/instruments/{iid}/bars/refresh?timeframe=1h")
        out[sym] = iid
    return out


def test_strategies_and_defaults(client: TestClient, ids) -> None:
    names = {s["name"] for s in client.get("/api/backtest/strategies").json()}
    assert names == {"buy_and_hold", "sma_cross", "donchian", "rsi_reversion"}
    d = client.get(f"/api/instruments/{ids['BTC']}/backtest/defaults").json()
    assert d["costs"]["fee_bps"] == 10 and d["constraints"]["allow_short"] is False
    assert any("assumptions" in n for n in d["notes"])


def test_backtest_round_trip_and_policy(client: TestClient, ids) -> None:
    body = {
        "instrument_id": ids["BTC"],
        "timeframe": "1h",
        "strategy": "sma_cross",
        "params": {"fast": 10, "slow": 50, "mode": "long_short"},
        "allow_short": True,
    }
    r = client.post("/api/backtests", json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["constraints"]["allow_short"] is False  # spot: request cannot override policy
    assert res["params"] == {"fast": 10, "slow": 50, "mode": "long_short"}
    assert res["bars"] == 1000 and res["periods_per_year"] == 8760
    assert res["metrics"]["sharpe"]["n"] == 999 and "walk_forward" in res
    assert res["benchmark"]["trades_open"] == 1 and res["equity"][0]["strategy"] == 1.0
    assert any("assumptions" in w for w in res["warnings"])
    json.dumps(res, allow_nan=False)  # strict JSON, no NaN/inf anywhere

    again = client.get(f"/api/backtests/{res['id']}").json()
    assert again["metrics"] == res["metrics"] and again["code_version"] == res["code_version"]
    (row,) = client.get(f"/api/backtests?instrument_id={ids['BTC']}").json()
    assert row["id"] == res["id"] and "equity" not in row

    custom = {**body, "costs": {"fee_bps": 50, "spread_bps": 0, "slippage_bps": 0}}
    worse = client.post("/api/backtests", json=custom).json()
    assert worse["costs"]["fee_bps"] == 50
    assert worse["metrics"]["total_return"] <= res["metrics"]["total_return"]


@pytest.mark.parametrize(
    ("change", "msg"),
    [
        ({"strategy": "magic"}, "unknown strategy"),
        ({"params": {"fast": 50, "slow": 20}}, "fast must be smaller"),
        ({"params": {"bogus": 1}}, "unknown parameter"),
        ({"params": {"fast": -5}}, "must be an integer"),
        ({"params": {"fast": 2.5}}, "must be an integer"),
        ({"params": {"fast": True}}, "must be an integer"),
        ({"timeframe": "1d"}, "need at least 100"),
    ],
)
def test_backtest_validation(client: TestClient, ids, change, msg) -> None:
    body = {"instrument_id": ids["BTC"], "timeframe": "1h", "strategy": "sma_cross", **change}
    r = client.post("/api/backtests", json=body)
    assert r.status_code == 422 and msg in r.text


def test_quant_stats_and_correlation(client: TestClient, ids) -> None:
    q = client.get(f"/api/instruments/{ids['BTC']}/analysis/quant?timeframe=1h").json()
    assert q["bars"] == 1000 and q["periods_per_year"] == 8760
    assert q["distribution"]["n"] == 999 and len(q["tail_risk"]) == 2
    assert q["beta"]["benchmark"] is None  # BTC is its own benchmark
    json.dumps(q, allow_nan=False)
    c = client.post(
        "/api/analysis/correlation",
        json={"instrument_ids": [ids["BTC"], ids["ETH"]], "timeframe": "1h"},
    ).json()
    btc, eth = str(ids["BTC"]), str(ids["ETH"])
    assert c["matrix"][btc][eth]["n"] == 999 and c["labels"][btc].startswith("BTC/USDT")
    assert c["matrix"][btc][btc]["rho"] == pytest.approx(1.0)
