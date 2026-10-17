"""Market-data tests. All bars here are SYNTHETIC (generated), never real market data."""

import os
from datetime import UTC, datetime, timedelta

import ccxt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.marketdata import adapter_provider
from app.main import app
from app.marketdata import quality, registry, service
from app.marketdata.ccxt_adapter import CcxtAdapter
from app.marketdata.types import (
    AdapterError,
    InstrumentSpec,
    MarketDataAdapter,
    RawBar,
    Timeframe,
)
from app.models import AssetClass, Bar, DataFetch, Instrument, InstrumentType

NOW = datetime(2026, 10, 17, 9, 30, tzinfo=UTC)
H1 = Timeframe.H1


def synthetic_bar(ts: datetime, price: float = 100.0, volume: float | None = 1.0) -> RawBar:
    return RawBar(ts, price, price + 2, price - 2, price + 1, volume)


class FakeAdapter(MarketDataAdapter):
    """Deterministic in-memory venue producing synthetic hourly bars up to (and including)
    the still-forming candle at `now`, like a real exchange does."""

    source = "kucoin"

    def __init__(self, now: datetime = NOW, fail_after_calls: int | None = None):
        self.now = now
        self.calls = 0
        self.fail_after_calls = fail_after_calls
        self.specs = [
            InstrumentSpec("BTC-USDT", "BTC/USDT", "BTC/USDT spot", AssetClass.CRYPTO,
                           InstrumentType.SPOT, "BTC", "USDT", True),
            InstrumentSpec("ETH-USDT", "ETH/USDT", "ETH/USDT spot", AssetClass.CRYPTO,
                           InstrumentType.SPOT, "ETH", "USDT", True),
        ]  # fmt: skip

    def list_instruments(self) -> list[InstrumentSpec]:
        return self.specs

    def fetch_bars(self, external_id, symbol, timeframe, since, limit):
        self.calls += 1
        if self.fail_after_calls is not None and self.calls > self.fail_after_calls:
            raise AdapterError("unreachable", "simulated network failure")
        step = timedelta(seconds=timeframe.seconds)
        epoch = int(self.now.timestamp())
        forming = datetime.fromtimestamp(epoch - epoch % timeframe.seconds, UTC)
        out, ts = [], since
        while ts <= forming and len(out) < limit:
            out.append(synthetic_bar(ts, 100 + len(out) * 0.1))
            ts += step
        return out

    def ping(self) -> None:
        if self.fail_after_calls == 0:
            raise AdapterError("unreachable", "simulated network failure")


def make_instrument(session: Session) -> Instrument:
    venue = registry.ensure_venue(session, "kucoin")
    inst = Instrument(
        venue=venue, external_id="BTC-USDT", symbol="BTC/USDT", name="BTC/USDT spot",
        asset_class=AssetClass.CRYPTO, instrument_type=InstrumentType.SPOT,
        base_currency="BTC", quote_currency="USDT",
    )  # fmt: skip
    session.add(inst)
    session.commit()
    return inst


# ---------- quality ----------


def test_last_closed_open_and_freshness() -> None:
    assert quality.last_closed_open(H1, NOW) == datetime(2026, 10, 17, 8, tzinfo=UTC)
    assert quality.last_closed_open(Timeframe.D1, NOW) == datetime(2026, 10, 16, tzinfo=UTC)
    assert quality.freshness(datetime(2026, 10, 17, 8, tzinfo=UTC), H1, NOW) == ("fresh", 0)
    assert quality.freshness(datetime(2026, 10, 17, 5, tzinfo=UTC), H1, NOW) == ("stale", 3)
    assert quality.freshness(None, H1, NOW) == ("missing", 0)


def test_check_bars_drops_forming_and_rejects_invalid() -> None:
    t = datetime(2026, 10, 17, 6, tzinfo=UTC)
    bars = [
        synthetic_bar(t),
        synthetic_bar(t),  # duplicate
        RawBar(t + timedelta(hours=1), 100, 90, 95, 99, 1),  # high below open
        RawBar(t + timedelta(hours=2), -1, 1, -2, 1, 1),  # negative price
        synthetic_bar(t + timedelta(hours=3)),  # 09:00 candle, still forming at 09:30
        synthetic_bar(t.replace(minute=30)),  # misaligned
        synthetic_bar(t - timedelta(hours=1), volume=None),  # missing volume is valid
    ]
    r = quality.check_bars(bars, H1, NOW)
    assert [b.ts.hour for b in r.valid] == [5, 6]
    assert r.valid[0].volume is None
    assert (r.duplicates, r.incomplete, len(r.invalid)) == (1, 1, 3)
    assert any("not aligned" in m for m in r.invalid)


def test_find_gaps() -> None:
    t = datetime(2026, 10, 1, tzinfo=UTC)
    ts = [t, t + timedelta(hours=1), t + timedelta(hours=4), t + timedelta(hours=5)]
    assert quality.find_gaps(ts, H1) == [(t + timedelta(hours=1), 2)]
    assert quality.find_gaps([], H1) == []


# ---------- service ----------


def _count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Bar))


def test_refresh_backfills_closed_bars_only_and_is_incremental(session: Session) -> None:
    inst = make_instrument(session)
    fake = FakeAdapter()
    r = service.refresh_bars(session, inst, H1, fake, now=NOW)
    assert r.status == "ok" and r.stored == service.BACKFILL
    assert service.last_bar_ts(session, inst.id, H1) == datetime(2026, 10, 17, 8, tzinfo=UTC)

    # Same moment again: nothing new to fetch, nothing duplicated.
    calls = fake.calls
    r2 = service.refresh_bars(session, inst, H1, fake, now=NOW)
    assert (r2.stored, fake.calls, _count(session)) == (0, calls, service.BACKFILL)

    # Two hours later: exactly the two newly closed bars are added.
    fake.now = later = NOW + timedelta(hours=2)
    r3 = service.refresh_bars(session, inst, H1, fake, now=later)
    assert r3.stored == 2 and _count(session) == service.BACKFILL + 2
    assert r3.incomplete_dropped == 1  # the 11:00 candle, still forming at 11:30
    bar = session.scalars(select(Bar).order_by(Bar.ts.desc())).first()
    assert bar.source == "kucoin" and bar.retrieved_at is not None


def test_refresh_failure_midway_keeps_stored_bars_and_logs(session: Session) -> None:
    inst = make_instrument(session)
    fake = FakeAdapter(fail_after_calls=0)
    r = service.refresh_bars(session, inst, H1, fake, now=NOW)
    assert (r.status, r.error_kind, r.stored) == ("error", "unreachable", 0)

    service.PAGE, old_page = 300, service.PAGE
    try:
        r = service.refresh_bars(session, inst, H1, FakeAdapter(fail_after_calls=2), now=NOW)
    finally:
        service.PAGE = old_page
    assert (r.status, r.stored) == ("partial", 600)
    assert _count(session) == 600
    statuses = session.scalars(select(DataFetch.status).order_by(DataFetch.id)).all()
    assert statuses == ["error", "partial"]


def test_sync_creates_updates_and_deactivates(session: Session) -> None:
    venue = registry.ensure_venue(session, "kucoin")
    fake = FakeAdapter()
    assert vars(service.sync_instruments(session, venue, fake)) == dict(
        venue="kucoin", total=2, created=2, updated=0, deactivated=0
    )
    fake.specs = fake.specs[:1]  # ETH delisted
    r = service.sync_instruments(session, venue, fake)
    assert (r.created, r.updated, r.deactivated) == (0, 0, 1)
    eth = session.scalar(select(Instrument).where(Instrument.external_id == "ETH-USDT"))
    assert eth.is_active is False


# ---------- CCXT adapter (no network: fake exchange object) ----------


class FakeExchange:
    has = {"spot": True}

    def __init__(self, exc: Exception | None = None):
        self.exc = exc

    def load_markets(self, reload=False):
        if self.exc:
            raise self.exc
        m = lambda i, s, spot, swap: dict(  # noqa: E731
            id=i, symbol=s, base="BTC", quote="USDT", spot=spot, swap=swap, active=True
        )
        return {
            "BTC/USDT": m("BTC-USDT", "BTC/USDT", True, False),
            "BTC/USDT:USDT": m("XBTUSDTM", "BTC/USDT:USDT", False, True),
            "BTC/USDT:USDT-261225": m("XBTMZ26", "BTC/USDT:USDT-261225", False, False),
        }

    def fetch_ohlcv(self, symbol, tf, since, limit):
        if self.exc:
            raise self.exc
        return [[1_760_000_400_000, 1, 2, 0.5, 1.5, None]]


def test_ccxt_adapter_maps_markets_and_bars() -> None:
    a = CcxtAdapter("kucoin", "kucoin", exchange=FakeExchange())
    specs = {s.external_id: s for s in a.list_instruments()}
    assert set(specs) == {"BTC-USDT", "XBTUSDTM"}  # dated future skipped
    assert specs["XBTUSDTM"].instrument_type == InstrumentType.PERPETUAL
    spot_only = CcxtAdapter("kucoin", "kucoin", market_types=frozenset({"spot"}),
                            exchange=FakeExchange())  # fmt: skip
    assert [s.external_id for s in spot_only.list_instruments()] == ["BTC-USDT"]
    (bar,) = a.fetch_bars("BTC-USDT", "BTC/USDT", H1, None, 1)
    assert bar.ts == datetime.fromtimestamp(1_760_000_400, UTC) and bar.volume is None


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (ccxt.ExchangeNotAvailable("403"), "unreachable"),
        (ccxt.RequestTimeout("t"), "unreachable"),
        (ccxt.RateLimitExceeded("429"), "rate_limited"),
        (ccxt.BadSymbol("x"), "bad_request"),
        (ccxt.ExchangeError("x"), "provider_error"),
    ],
)
def test_ccxt_errors_are_classified(exc: Exception, kind: str) -> None:
    a = CcxtAdapter("kucoin", "kucoin", exchange=FakeExchange(exc))
    with pytest.raises(AdapterError) as info:
        a.list_instruments()
    assert info.value.kind == kind


def test_ccxt_proxy_configuration() -> None:
    assert CcxtAdapter("k", "kucoin", proxy="socks5://127.0.0.1:1080").ex.socks_proxy
    assert CcxtAdapter("k", "kucoin", proxy="http://127.0.0.1:8080").ex.https_proxy


# ---------- API ----------


@pytest.fixture
def fake_venue(client: TestClient):
    fake = FakeAdapter(now=datetime.now(UTC))

    def provider(code: str):
        if code != "kucoin":
            raise KeyError(code)
        return fake

    app.dependency_overrides[adapter_provider] = lambda: provider
    return fake


def test_api_sync_refresh_and_read_bars(client: TestClient, fake_venue) -> None:
    venues = {v["code"]: v for v in client.get("/api/marketdata/venues").json()}
    assert venues["kucoin"]["enabled"] and not venues["gate"]["enabled"]

    assert client.post("/api/marketdata/venues/kucoin/check").json()["ok"] is True
    assert client.post("/api/marketdata/venues/kucoin/sync").json()["created"] == 2
    inst_id = client.get("/api/instruments?q=BTC").json()["items"][0]["id"]

    empty = client.get(f"/api/instruments/{inst_id}/bars?timeframe=1h").json()
    assert (empty["freshness"], empty["bars"]) == ("missing", [])

    r = client.post(f"/api/instruments/{inst_id}/bars/refresh?timeframe=1h")
    assert r.status_code == 200 and r.json()["stored"] == service.BACKFILL

    s = client.get(f"/api/instruments/{inst_id}/bars?timeframe=1h&limit=10").json()
    assert len(s["bars"]) == 10 and s["sources"] == ["kucoin"]
    assert s["freshness"] == "fresh" and s["gaps"] == [] and s["last_fetch"]["status"] == "ok"
    assert s["bars"][0]["t"] < s["bars"][-1]["t"]


def test_api_errors(client: TestClient, fake_venue, session: Session) -> None:
    assert client.post("/api/marketdata/venues/gate/sync").status_code == 404
    inst = make_instrument(session)
    assert client.get(f"/api/instruments/{inst.id}/bars?timeframe=5m").status_code == 422
    fake_venue.fail_after_calls = 0
    assert client.post("/api/marketdata/venues/kucoin/check").json()["error_kind"] == "unreachable"
    r = client.post(f"/api/instruments/{inst.id}/bars/refresh?timeframe=1d")
    assert r.status_code == 502 and r.json()["status"] == "error"


# ---------- live (opt-in: FORSYN_LIVE_TESTS=1, needs network) ----------


@pytest.mark.skipif(not os.environ.get("FORSYN_LIVE_TESTS"), reason="live network test")
def test_live_kucoin_daily_bars() -> None:
    a = CcxtAdapter("kucoin", "kucoin")
    now = datetime.now(UTC)
    bars = a.fetch_bars("BTC-USDT", "BTC/USDT", Timeframe.D1, now - timedelta(days=10), 20)
    checked = quality.check_bars(bars, Timeframe.D1, now)
    assert len(checked.valid) >= 8 and not checked.invalid
