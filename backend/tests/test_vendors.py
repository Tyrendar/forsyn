"""Yahoo and TGJU tests. Prices are SYNTHETIC; response shapes mirror those observed live on
2026-10-17."""

import os
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.marketdata import adapter_provider
from app.main import app
from app.marketdata import quality
from app.marketdata.tgju import TgjuAdapter
from app.marketdata.types import AdapterError, RawBar, Timeframe
from app.marketdata.yahoo import YahooAdapter, YahooClient
from app.models import AssetClass, InstrumentType

D1, H1 = Timeframe.D1, Timeframe.H1
NY = "America/New_York"


def epoch(y, m, d, h=0, mi=0) -> int:
    return int(datetime(y, m, d, h, mi, tzinfo=UTC).timestamp())


def chart(meta: dict, stamps: list[int], closes: list, volume=None, events=None) -> dict:
    n = len(stamps)
    c = [x if x is None else float(x) for x in closes]
    q = {"open": c, "high": [None if x is None else x + 1 for x in c],
         "low": [None if x is None else x - 1 for x in c], "close": c,
         "volume": volume or [1000] * n}  # fmt: skip
    return {"meta": meta, "timestamp": stamps, "indicators": {"quote": [q]}, "events": events or {}}


AAPL_META = {"symbol": "AAPL", "instrumentType": "EQUITY", "exchangeName": "NMS",
             "fullExchangeName": "NasdaqGS", "currency": "USD", "longName": "Apple Inc.",
             "exchangeTimezoneName": NY}  # fmt: skip
META = {
    "AAPL": AAPL_META,
    "SPY": {**AAPL_META, "symbol": "SPY", "instrumentType": "ETF", "exchangeName": "PCX",
            "longName": "SPDR S&P 500"},
    "EURUSD=X": {"symbol": "EURUSD=X", "instrumentType": "CURRENCY", "exchangeName": "CCY",
                 "fullExchangeName": "CCY", "currency": "USD",
                 "exchangeTimezoneName": "Europe/London"},
    "GC=F": {"symbol": "GC=F", "instrumentType": "FUTURE", "exchangeName": "CMX",
             "fullExchangeName": "COMEX", "currency": "USD", "exchangeTimezoneName": NY},
    "^GSPC": {**AAPL_META, "symbol": "^GSPC", "instrumentType": "INDEX", "exchangeName": "SNP"},
    "SAP.DE": {**AAPL_META, "symbol": "SAP.DE", "exchangeName": "GER", "currency": "EUR",
               "fullExchangeName": "XETRA", "exchangeTimezoneName": "Europe/Berlin"},
    "CL=F": {"symbol": "CL=F", "instrumentType": "FUTURE", "exchangeName": "NYM",
             "currency": "USD"},
    "BTC-USD": {"symbol": "BTC-USD", "instrumentType": "CRYPTOCURRENCY", "currency": "USD"},
}  # fmt: skip


class FakeYahoo(YahooClient):
    def __init__(self):
        super().__init__(min_interval=0)
        self.calls: list[tuple[str, dict]] = []

    def chart(self, symbol: str, **params) -> dict:
        self.calls.append((symbol, params))
        if symbol not in META:
            raise AdapterError("bad_request", f"Yahoo has no symbol '{symbol}'")
        meta = META[symbol]
        if params.get("interval") == "60m":
            # Session grid at :30 plus a zero-volume closing snapshot at 20:00 UTC.
            stamps = [epoch(2026, 10, 15, 13 + i, 30) for i in range(7)] + [epoch(2026, 10, 15, 20)]
            return chart(meta, stamps, [100 + i for i in range(8)], [10] * 7 + [0])
        if params.get("events"):
            return chart(meta, [], [], events={
                "dividends": {"1": {"amount": 1.0, "date": epoch(2026, 10, 7, 13, 30)}},
                "splits": {"2": {"date": epoch(2026, 10, 2, 13, 30), "numerator": 4.0,
                                 "denominator": 1.0}},
            })  # fmt: skip
        days = [date(2026, 10, d) for d in (1, 2, 5, 6, 7, 8, 9, 12, 13, 14)]
        if symbol == "EURUSD=X":  # stamped 23:00 UTC = London midnight (BST); null-price row
            stamps = [epoch(d.year, d.month, d.day) - 3600 for d in days]
            return chart(meta, stamps, [1.1] * 9 + [None], [0] * 10)
        stamps = [epoch(d.year, d.month, d.day, 13, 30) for d in days]  # NY session open
        return chart(meta, stamps, [100, 100, 100, 100, 100, 99, 99, 99, 99, 99])


# ---------- Yahoo adapter ----------


def test_yahoo_lookup_maps_types_and_symbols() -> None:
    a = YahooAdapter(FakeYahoo())
    aapl, spy, fx, gold, idx = (a.lookup(s) for s in ("aapl", "SPY", "EURUSD=X", "GC=F", "^GSPC"))
    assert (aapl.asset_class, aapl.instrument_type, aapl.calendar) == (
        AssetClass.EQUITY, InstrumentType.STOCK, "XNYS")  # fmt: skip
    assert aapl.exchange == "NasdaqGS" and aapl.quote_currency == "USD"
    assert spy.asset_class == AssetClass.ETF
    assert (fx.symbol, fx.external_id, fx.base_currency, fx.calendar) == (
        "EUR/USD", "EURUSD=X", "EUR", "FX")  # fmt: skip
    assert (gold.asset_class, gold.instrument_type) == (AssetClass.METAL, InstrumentType.FUTURE)
    assert "not roll-adjusted" in gold.name and gold.calendar == "CMX"
    assert idx.asset_class == AssetClass.INDEX
    assert a.lookup("SAP.DE").calendar is None  # no reference calendar for XETRA yet
    for unsupported in ("CL=F", "BTC-USD", "NOPE"):
        with pytest.raises(AdapterError):
            a.lookup(unsupported)


def test_yahoo_daily_bars_keyed_by_local_date() -> None:
    a = YahooAdapter(FakeYahoo())
    bars = a.fetch_bars("AAPL", "AAPL", D1, None, 0)
    assert bars[0].ts == datetime(2026, 10, 1, tzinfo=UTC)  # 13:30 UTC session open -> date
    fx = a.fetch_bars("EURUSD=X", "EUR/USD", D1, None, 0)
    assert fx[0].ts == datetime(2026, 10, 1, tzinfo=UTC)  # 23:00 UTC previous day = London 00:00
    assert {b.volume for b in fx} == {None}  # Yahoo FX volume 0 means "not provided"
    checked = quality.check_bars(fx, D1, datetime(2026, 10, 20, tzinfo=UTC), aligned=False)
    assert len(checked.invalid) == 1  # the null-price row is rejected, not filled


def test_yahoo_hourly_keeps_session_grid() -> None:
    bars = YahooAdapter(FakeYahoo()).fetch_bars("AAPL", "AAPL", H1, None, 0)
    assert len(bars) == 7 and all(b.ts.minute == 30 for b in bars)  # 20:00 snapshot dropped
    checked = quality.check_bars(bars, H1, datetime(2026, 10, 16, tzinfo=UTC), aligned=False)
    assert len(checked.valid) == 7
    # 24/7 venues keep the strict UTC-hour grid
    assert len(quality.check_bars(bars, H1, datetime(2026, 10, 16, tzinfo=UTC)).invalid) == 7


def test_yahoo_requests_respect_history_limits() -> None:
    fake = FakeYahoo()
    YahooAdapter(fake).fetch_bars("AAPL", "AAPL", H1, None, 0)
    _, params = fake.calls[-1]
    assert params["period1"] >= int((datetime.now(UTC) - timedelta(days=730)).timestamp())
    with pytest.raises(AdapterError):
        YahooAdapter(fake).fetch_bars("AAPL", "AAPL", Timeframe.H4, None, 0)


def test_yahoo_corporate_actions() -> None:
    acts = {a.kind: a for a in YahooAdapter(FakeYahoo()).fetch_corporate_actions("AAPL")}
    assert (acts["dividend"].ex_date, acts["dividend"].amount) == (date(2026, 10, 7), 1.0)
    assert (acts["split"].ex_date, acts["split"].ratio) == (date(2026, 10, 2), 4.0)


# ---------- quality ----------


def test_dividend_adjustment_method() -> None:
    d = [datetime(2026, 10, x, tzinfo=UTC) for x in (5, 6, 7, 8)]
    bars = list(zip(d, [100.0, 100.0, 99.0, 99.0], strict=True))
    adj = quality.dividend_adjustments(bars, [(date(2026, 10, 7), 1.0), (date(2026, 10, 6), 200)])
    (a,) = adj  # the implausible dividend (>= previous close) is skipped
    assert a.ts == d[2] and a.factor == pytest.approx(0.99)
    assert quality.cumulative_factors(d, adj) == pytest.approx([0.99, 0.99, 1, 1])


def test_session_intraday_freshness() -> None:
    days = [date(2026, 10, 14), date(2026, 10, 15), date(2026, 10, 16)]
    now = datetime(2026, 10, 16, 15, tzinfo=UTC)
    last = datetime(2026, 10, 15, 19, 30, tzinfo=UTC)
    assert quality.session_intraday_freshness(last, days, now) == ("fresh", 0)
    assert quality.session_intraday_freshness(last - timedelta(days=1), days, now) == ("stale", 1)


# ---------- TGJU ----------


def tgju_row(d: date, o, lo, hi, c) -> list:
    f = "{:,}".format
    return [f(o), f(lo), f(hi), f(c), "<span>1</span>", "<span>1%</span>", d.strftime("%Y/%m/%d"),
            "1405/07/23"]  # fmt: skip


def test_tgju_parses_rows_and_instruments(monkeypatch) -> None:
    a = TgjuAdapter(min_interval=0)
    rows = [
        tgju_row(date(2026, 10, 15), 2674050, 2669000, 2679000, 2679000),
        tgju_row(date(2026, 10, 14), 2613700, 2599000, 2643100, 2639000),
        tgju_row(date(2026, 10, 13), 343.1, 343.0, 343.0, 343.0),
    ]  # close-only style row
    monkeypatch.setattr(a, "_rows", lambda key: rows)  # fmt: skip
    bars = a.fetch_bars("price_dollar_rl", "USD/IRR", D1, None, 0)
    assert (bars[0].ts, bars[0].open, bars[0].low, bars[0].high, bars[0].close) == (
        datetime(2026, 10, 15, tzinfo=UTC), 2674050, 2669000, 2679000, 2679000)  # fmt: skip
    assert bars[0].volume is None
    checked = quality.check_bars(bars, D1, datetime(2026, 10, 20, tzinfo=UTC))
    assert len(checked.valid) == 2 and len(checked.invalid) == 1
    specs = {s.symbol: s for s in a.list_instruments()}
    assert specs["USD/IRR"].quote_currency == "IRR" and specs["USD/IRR"].calendar == "TGJU"
    assert specs["SEKEH-EMAMI"].asset_class == AssetClass.METAL
    assert specs["XAU/USD-REF"].calendar is None  # global series: freshness unknown
    assert a.reference_calendars()["TGJU"] == [date(2026, 10, d) for d in (13, 14, 15)]


# ---------- API ----------


@pytest.fixture
def fake_yahoo(client: TestClient):
    adapter = YahooAdapter(FakeYahoo(), symbols=["SPY", "EURUSD=X"])

    def provider(code: str):
        if code != "yahoo":
            raise KeyError(code)
        return adapter

    app.dependency_overrides[adapter_provider] = lambda: provider
    return adapter


def test_yahoo_add_symbol_sync_and_dividend_adjusted_bars(client: TestClient, fake_yahoo) -> None:
    sync = client.post("/api/marketdata/venues/yahoo/sync").json()
    # XNYS 10 + CMX 10 + FX 9 days (the null-price EUR/USD day is not a trading day)
    assert sync["created"] == 2 and sync["calendar_days"] == 29

    added = client.post("/api/marketdata/venues/yahoo/instruments?symbol=aapl").json()
    assert (added["symbol"], added["exchange"]) == ("AAPL", "NasdaqGS")
    assert client.post("/api/marketdata/venues/yahoo/instruments?symbol=NOPE").status_code == 400
    assert client.post("/api/marketdata/venues/yahoo/instruments?symbol=a%20b").status_code == 422
    # A later sync of the curated list must not deactivate user-added symbols.
    assert client.post("/api/marketdata/venues/yahoo/sync").json()["deactivated"] == 0

    iid = added["id"]
    caps = client.get(f"/api/instruments/{iid}/capabilities").json()
    assert caps["timeframes"] == ["1h", "1d"] and caps["adjustment"] == "dividends"
    assert any("Unofficial" in n for n in caps["notes"])
    assert client.post(f"/api/instruments/{iid}/bars/refresh?timeframe=1d").json()["stored"] == 10

    raw = client.get(f"/api/instruments/{iid}/bars?timeframe=1d").json()
    assert raw["gap_basis"] == "calendar" and raw["gaps"] == []
    (adj,) = raw["adjustments"]
    assert adj["date"][:10] == "2026-10-07" and adj["factor"] == pytest.approx(0.99)
    assert adj["explained_by"] == ["dividend 2026-10-07 (1)"]  # the split is not double-counted
    adjusted = client.get(f"/api/instruments/{iid}/bars?timeframe=1d&adjusted=true").json()
    assert adjusted["bars"][0]["c"] == pytest.approx(99) and adjusted["bars"][-1]["c"] == 99


def test_fx_is_not_dividend_adjustable(client: TestClient, fake_yahoo) -> None:
    iid = client.post("/api/marketdata/venues/yahoo/instruments?symbol=EURUSD=X").json()["id"]
    assert client.get(f"/api/instruments/{iid}/capabilities").json()["adjustable"] is False
    client.post(f"/api/instruments/{iid}/bars/refresh?timeframe=1d")
    s = client.get(f"/api/instruments/{iid}/bars?timeframe=1d&adjusted=true").json()
    assert "back-adjusted" not in s["note"]  # nothing was applied, so nothing is claimed


def test_freshness_unknown_without_calendar(client: TestClient, fake_yahoo) -> None:
    iid = client.post("/api/marketdata/venues/yahoo/instruments?symbol=SAP.DE").json()["id"]
    client.post(f"/api/instruments/{iid}/bars/refresh?timeframe=1d")
    s = client.get(f"/api/instruments/{iid}/bars?timeframe=1d").json()
    assert (s["freshness"], s["gap_basis"], s["gaps"]) == ("unknown", "none", [])
    assert "no trading calendar" in s["note"]


def test_raw_bar_defaults_remain_backward_compatible() -> None:
    b = RawBar(datetime(2026, 1, 1, tzinfo=UTC), 1, 1, 1, 1, None)
    assert (b.official_close, b.turnover, b.trades, b.ref_price) == (None, None, None, None)


# ---------- live (opt-in: FORSYN_LIVE_TESTS=1) ----------

live = pytest.mark.skipif(not os.environ.get("FORSYN_LIVE_TESTS"), reason="live network test")


@live
def test_live_yahoo_dividend_adjustment_matches_yahoo_adjclose() -> None:
    import time
    from zoneinfo import ZoneInfo

    a = YahooAdapter(YahooClient())
    now = datetime.now(UTC)
    daily = sorted(
        quality.check_bars(a.fetch_bars("AAPL", "AAPL", D1, None, 0), D1, now, False).valid,
        key=lambda b: b.ts,
    )
    divs = [
        (x.ex_date, x.amount) for x in a.fetch_corporate_actions("AAPL") if x.kind == "dividend"
    ]
    adj = quality.dividend_adjustments([(b.ts, b.close) for b in daily], divs)
    f = quality.cumulative_factors([b.ts for b in daily], adj)
    res = a.client.chart("AAPL", period1=0, period2=int(time.time()), interval="1d")
    tz = ZoneInfo(res["meta"]["exchangeTimezoneName"])
    ref = {
        quality.day_ts(datetime.fromtimestamp(t, tz).date()): v
        for t, v in zip(res["timestamp"], res["indicators"]["adjclose"][0]["adjclose"], strict=True)
    }
    errs = [abs(b.close * x - ref[b.ts]) / ref[b.ts] for b, x in zip(daily, f, strict=True)]
    assert len(daily) > 10000 and max(errs) < 1e-5


@live
def test_live_tgju_usd_series() -> None:
    a = TgjuAdapter()
    bars = a.fetch_bars("price_dollar_rl", "USD/IRR", D1, None, 0)
    checked = quality.check_bars(bars, D1, datetime.now(UTC))
    assert len(checked.valid) > 3000 and len(checked.invalid) <= 0.01 * len(bars)
    assert max(b.ts for b in checked.valid) > datetime.now(UTC) - timedelta(days=10)
