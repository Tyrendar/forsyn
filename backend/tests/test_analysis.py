"""Structure/engine tests on SYNTHETIC series, plus a no-look-ahead check for every indicator."""

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.analysis import indicators as ind
from app.analysis import structure as st
from app.api.marketdata import adapter_provider
from app.main import app
from tests.test_marketdata import FakeAdapter


def frame(close, spread: float = 0.5, volume: float | None = 1000.0) -> pd.DataFrame:
    c = pd.Series(close, dtype=float)
    idx = pd.date_range("2024-01-01", periods=len(c), freq="D", tz="UTC")
    return pd.DataFrame(
        {"open": c.shift(1).fillna(c.iloc[0]).to_numpy(), "high": (c + spread).to_numpy(),
         "low": (c - spread).to_numpy(), "close": c.to_numpy(),
         "volume": volume, "turnover": np.nan}, index=idx,
    )  # fmt: skip


def test_no_lookahead_in_indicators() -> None:
    rng = np.random.default_rng(7)
    df = frame(100 + np.cumsum(rng.normal(0, 1, 400)))
    h, lo, c, v = df["high"], df["low"], df["close"], df["volume"]

    def all_series(d: pd.DataFrame) -> dict[str, pd.Series]:
        a, m, b = ind.adx(d.high, d.low, d.close), ind.macd(d.close), ind.bollinger(d.close)
        return {"sma": ind.sma(d.close, 50), "ema": ind.ema(d.close, 26),
                "rsi": ind.rsi(d.close), "atr": ind.atr(d.high, d.low, d.close),
                "adx": a["adx"], "macd": m["hist"], "bb": b["upper"], "roc": ind.roc(d.close),
                "rv": ind.realized_vol(d.close), "obv": ind.obv(d.close, d.volume)}  # fmt: skip

    full = all_series(df)
    for t in (120, 250, 399):
        part = all_series(df.iloc[: t + 1])
        for k in full:
            assert part[k].iloc[-1] == pytest.approx(full[k].iloc[t], nan_ok=True), (k, t)
    assert h is not None and lo is not None and c is not None and v is not None


def test_pivots_are_confirmed_only() -> None:
    zig = [10, 11, 12, 13, 14, 15, 14, 13, 12, 11, 10, 11, 12, 13, 14, 16, 15, 14]
    df = frame(zig, spread=0)
    ph, pl = st.pivots(df["high"], df["low"], k=3)
    assert list(ph.values) == [15.0] and list(pl.values) == [10.0]
    # the later high (16) has only 2 bars after it: not yet confirmed
    assert 16.0 not in ph.values


def test_support_resistance_clusters_touches() -> None:
    # Range between ~90 and ~110 with repeated touches.
    wave = list(np.tile(np.r_[np.linspace(90, 110, 11), np.linspace(109, 91, 9)], 6)) + [100]
    df = frame(wave, spread=0.2)
    levels = st.support_resistance(df, atr_last=2.0, k=3)
    kinds = {lv.kind: lv for lv in levels}
    assert kinds["resistance"].price == pytest.approx(110.2, abs=0.5)
    assert kinds["support"].price == pytest.approx(89.8, abs=0.5)
    assert kinds["resistance"].touches >= 5 and kinds["support"].touches >= 5


def test_breakouts_confirmed_failed_pending() -> None:
    base = [100.0] * 25
    confirmed = base + [103, 104, 105, 106]  # stays above the prior 20-bar high
    failed = base + [103, 100, 100, 100]  # back inside the range (not below it) next bar
    pending = base + [103]
    status = {name: st.breakouts(frame(s, spread=0.5), n=20, confirm=3)[-1].status
              for name, s in (("c", confirmed), ("f", failed), ("p", pending))}  # fmt: skip
    assert status == {"c": "confirmed", "f": "failed", "p": "pending"}
    ev = st.breakouts(frame(confirmed, spread=0.5))[-1]
    assert ev.direction == "up" and ev.level == pytest.approx(100.5)


def test_trend_and_momentum_states() -> None:
    up = st.trend_state(frame(np.linspace(50, 150, 260)))
    down = st.trend_state(frame(np.linspace(150, 50, 260)))
    assert up.label == "uptrend" and down.label == "downtrend"
    assert up.strength == "strong" and any("SMA200" in e for e in up.evidence)
    rng = np.random.default_rng(1)
    flat = st.trend_state(frame(100 + rng.normal(0, 0.3, 260), spread=1.0))
    assert flat.label == "range / no clear trend"
    assert st.trend_state(frame(range(40))).label == "insufficient data"
    mom = st.momentum_state(frame(np.linspace(50, 150, 100)))
    assert mom.label.startswith("positive") and "overbought" in mom.label


def test_annualization_uses_market_schedule() -> None:
    from datetime import date, timedelta
    from types import SimpleNamespace

    from app.analysis.technical import annualization
    from app.marketdata.types import Timeframe

    weekdays = [date(2025, 1, 1) + timedelta(days=i) for i in range(500)]
    cal = [d for d in weekdays if d.weekday() < 5]  # ~261 trading days per year
    df = frame(np.linspace(100, 200, 20))  # a suspended stock: only 20 stored bars
    session = SimpleNamespace(venue=SimpleNamespace(continuous=False), calendar_days=cal,
                              timeframe=Timeframe.D1)  # fmt: skip
    assert annualization(session, df) in (260.0, 261.0)
    crypto = SimpleNamespace(venue=SimpleNamespace(continuous=True), calendar_days=[],
                             timeframe=Timeframe.H4)  # fmt: skip
    assert annualization(crypto, df) == 365 * 6
    hourly = frame(np.ones(14)).set_axis(
        pd.DatetimeIndex([f"2026-10-{d} {h}:30" for d in (14, 15) for h in range(13, 20)], tz="UTC")
    )
    session.timeframe = Timeframe.H1
    assert annualization(session, hourly) in (260.0 * 7, 261.0 * 7)  # 7 session bars per day
    unknown = SimpleNamespace(venue=SimpleNamespace(continuous=False), calendar_days=[],
                              timeframe=Timeframe.D1)  # fmt: skip
    assert annualization(unknown, df) is None


def test_relative_strength() -> None:
    a = frame(np.linspace(100, 200, 500))
    b = frame(np.linspace(100, 150, 500))
    rs = st.relative_strength(a, b, windows=(20, 1000))
    assert rs["20"] > 0 and rs["1000"] is None


# ---------- API ----------


@pytest.fixture
def crypto(client: TestClient):
    fake = FakeAdapter(now=datetime.now(UTC))
    app.dependency_overrides[adapter_provider] = lambda: (
        lambda code: fake if code == "kucoin" else (_ for _ in ()).throw(KeyError(code))
    )
    client.post("/api/marketdata/venues/kucoin/sync")
    iid = client.get("/api/instruments?q=BTC").json()["items"][0]["id"]
    client.post(f"/api/instruments/{iid}/bars/refresh?timeframe=1h")
    return iid


def test_technical_endpoint(client: TestClient, crypto: int) -> None:
    r = client.get(f"/api/instruments/{crypto}/analysis/technical?timeframe=1h&window=100").json()
    assert r["bars_used"] == 1000 and r["freshness"] == "fresh"
    names = {i["name"] for i in r["indicators"]}
    assert {"RSI", "MACD", "ADX", "ATR", "Bollinger %B", "Relative volume"} <= names
    assert r["trend"]["label"] == "uptrend" and r["trend"]["evidence"]
    assert len(r["overlays"]["sma20"]) == 100 and r["volume"]["available"] is True
    assert r["relative_strength"]["benchmark"] is None  # benchmark is this instrument
    # 24/7 market: annualized from the schedule (8760 hourly bars), not from stored history
    assert r["volatility"]["periods_per_year"] == 8760


def test_technical_endpoint_insufficient_data(client: TestClient, crypto: int) -> None:
    r = client.get(f"/api/instruments/{crypto}/analysis/technical?timeframe=1d").json()
    assert r["bars_used"] == 0 and r["indicators"] == [] and r["warnings"]


def test_mtf_endpoint(client: TestClient, crypto: int) -> None:
    r = client.get(f"/api/instruments/{crypto}/analysis/mtf").json()
    by_tf = {row["timeframe"]: row for row in r["timeframes"]}
    assert by_tf["1h"]["trend"]["label"] == "uptrend" and by_tf["1d"]["trend"] is None
    assert r["agreement"] == "aligned: uptrend"
