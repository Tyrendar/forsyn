"""Iranian-market tests. All prices/volumes here are SYNTHETIC, never real market data;
response shapes mirror the TSETMC/Codal JSON observed on 2026-10-17."""

import os
from datetime import UTC, date, datetime, timedelta

import pytest
import requests
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.api.disclosures import codal_client
from app.api.marketdata import adapter_provider
from app.main import app
from app.marketdata import quality, registry
from app.marketdata.codal import CodalClient
from app.marketdata.tsetmc import TsetmcAdapter, TsetmcClient
from app.marketdata.types import AdapterError, RawBar, Timeframe
from app.models import Bar, CorporateAction, Instrument, InstrumentType
from tests.conftest import alembic_config

D1 = Timeframe.D1
NOW = datetime(2026, 10, 17, 10, 0, tzinfo=UTC)
# Synthetic trading calendar (Sat-Wed weeks): Oct 3-7 and Oct 10-14, 2026.
DAYS = [date(2026, 10, d) for d in (3, 4, 5, 6, 7, 10, 11, 12, 13, 14)]


def deven(d: date) -> int:
    return int(d.strftime("%Y%m%d"))


def tsetmc_row(d: date, close: float, ref: float, trades: int = 100) -> dict:
    return {
        "dEven": deven(d), "priceFirst": close, "priceMax": close + 10, "priceMin": close - 10,
        "pClosing": close, "pDrCotVal": close + 5, "qTotTran5J": 1000.0 * trades,
        "qTotCap": 1000.0 * trades * close, "zTotTran": float(trades), "priceYesterday": ref,
    }  # fmt: skip


def market_watch_row(isin: str, sym: str, name: str, ins: str) -> dict:
    return {"insID": isin, "lva": sym, "lvc": name, "insCode": ins}


class FakeClient:
    """Serves canned TSETMC JSON by path prefix."""

    def __init__(self, daily: list[dict] | None = None):
        self.daily = daily or []
        self.calls: list[str] = []

    def get(self, path: str, ttl: float = 0):
        self.calls.append(path)
        if path.startswith("ClosingPrice/GetMarketWatch"):
            pt = int(path.split("paperTypes%5B0%5D=")[1].split("&")[0])
            return {"marketwatch": {
                1: [market_watch_row("IRO1FOLD0001", "فولاد", "فولاد مباركه اصفهان", "111"),
                    market_watch_row("IRO3ZOBZ0001", "آواك", "شركت آواك", "222")],
                2: [market_watch_row("IRO7BTKX0001", "بتك", "بازار پايه نمونه", "333")],
                4: [market_watch_row("IRR1FOLD0101", "فولادح", "ح . فولاد", "444")],
                8: [market_watch_row("IRT1RAYK0001", "رايكا", "صندوق رايكا", "555"),
                    market_watch_row("IRTKNABX0001", "ناب2", "صندوق كالا", "666")],
            }.get(pt, [])}  # fmt: skip
        if path.startswith("ClosingPrice/GetClosingPriceDailyList/"):
            return {"closingPriceDaily": list(reversed(self.daily))}  # newest first, like TSETMC
        if path.startswith("ClosingPrice/GetPriceAdjustList/"):
            return {"priceAdjust": [{"dEven": 20261010, "pClosing": 900.0,
                                     "pClosingNotAdjusted": 1000.0}]}  # fmt: skip
        if path.startswith("Instrument/GetInstrumentShareChange/"):
            return {"instrumentShareChange": [{"dEven": 20261004, "numberOfShareOld": 1e9,
                                               "numberOfShareNew": 2e9}]}  # fmt: skip
        if path.startswith("Index/GetIndexB2History/"):
            return {"indexB2": [{"dEven": deven(d)} for d in DAYS]}
        return {}


def synthetic_daily() -> list[dict]:
    """Oct 3-14: no trades on Oct 6 (suspension); adjustment on Oct 10 (ref 900 vs close 1000);
    no data at all on Oct 12; the Oct 14 bar is the latest."""
    return [
        tsetmc_row(date(2026, 10, 3), 1000, 1000),
        tsetmc_row(date(2026, 10, 4), 1000, 1000),
        tsetmc_row(date(2026, 10, 5), 1000, 1000),
        tsetmc_row(date(2026, 10, 6), 1000, 1000, trades=0),
        tsetmc_row(date(2026, 10, 7), 1000, 1000),
        tsetmc_row(date(2026, 10, 10), 950, 900),
        tsetmc_row(date(2026, 10, 11), 960, 950),
        tsetmc_row(date(2026, 10, 13), 970, 960),
        tsetmc_row(date(2026, 10, 14), 980, 970),
    ]


# ---------- quality: calendar + adjustments ----------


def ts(d: date) -> datetime:
    return quality.day_ts(d)


def test_calendar_freshness_counts_trading_days_only() -> None:
    # Oct 14 (Wed) closes at Oct 15 00:00 UTC; Oct 15-16 are not trading days.
    assert quality.calendar_freshness(ts(date(2026, 10, 14)), DAYS, NOW) == ("fresh", 0)
    assert quality.calendar_freshness(ts(date(2026, 10, 11)), DAYS, NOW) == ("stale", 3)
    assert quality.calendar_freshness(None, DAYS, NOW) == ("missing", 0)


def test_calendar_gaps_report_missing_trading_days() -> None:
    have = [ts(date(2026, 10, d)) for d in (3, 4, 5, 7, 10, 11, 13, 14)]
    assert quality.calendar_gaps(have, DAYS) == [
        (ts(date(2026, 10, 5)), 1),  # Oct 6 missing
        (ts(date(2026, 10, 11)), 1),  # Oct 12 missing
    ]


def test_infer_and_apply_adjustments_chain() -> None:
    rows = [
        (ts(date(2026, 10, 3)), 1000.0, 1000.0),
        (ts(date(2026, 10, 4)), 800.0, 900.0),  # ref 900 vs prev close 1000: factor 0.9
        (ts(date(2026, 10, 5)), 400.0, 400.0),  # ref 400 vs prev close 800: factor 0.5
        (ts(date(2026, 10, 7)), 400.0, 400.4),  # within rounding tolerance: not an event
    ]
    adj = quality.infer_adjustments(rows)
    assert [(a.ts.day, round(a.factor, 4)) for a in adj] == [(4, 0.9), (5, 0.5)]
    factors = quality.cumulative_factors([r[0] for r in rows], adj)
    assert [round(f, 4) for f in factors] == [0.45, 0.5, 1.0, 1.0]


def test_no_trade_sessions_are_not_stored() -> None:
    b = RawBar(ts(date(2026, 10, 6)), 1, 1, 1, 1, 0.0, trades=0)
    checked = quality.check_bars([b], D1, NOW)
    assert (checked.valid, checked.no_trade, checked.invalid) == ([], 1, [])


# ---------- TSETMC adapter ----------


def test_tsetmc_instruments_split_by_venue_and_normalized() -> None:
    client = FakeClient()
    tse = {s.external_id: s for s in TsetmcAdapter("TSE", client).list_instruments()}
    ifb = {s.external_id: s for s in TsetmcAdapter("IFB", client).list_instruments()}
    assert set(tse) == {"111", "444", "555"}
    assert set(ifb) == {"222", "333"}  # IRTK (commodity fund, flow 7) excluded everywhere
    assert tse["111"].name == "فولاد مبارکه اصفهان"  # Arabic ك normalized to Persian ک
    assert tse["111"].name_fa == "فولاد مبارکه اصفهان"  # drives the RTL layout in the UI
    assert ifb["222"].symbol == "آواک"
    assert tse["444"].instrument_type == InstrumentType.RIGHTS
    assert tse["555"].instrument_type == InstrumentType.FUND
    assert tse["111"].quote_currency == "IRR" and tse["111"].isin == "IRO1FOLD0001"


def test_tsetmc_bars_map_fields_and_filter_since() -> None:
    a = TsetmcAdapter("TSE", FakeClient(synthetic_daily()))
    bars = a.fetch_bars("111", "فولاد", D1, None, 0)
    assert bars[0].ts == ts(date(2026, 10, 14))  # source order preserved (newest first)
    b = next(x for x in bars if x.ts == ts(date(2026, 10, 10)))
    assert (b.close, b.official_close, b.ref_price, b.trades) == (955, 950, 900, 100)
    assert b.turnover == 1000.0 * 100 * 950
    assert len(a.fetch_bars("111", "فولاد", D1, ts(date(2026, 10, 13)), 0)) == 2
    with pytest.raises(AdapterError):
        a.fetch_bars("111", "فولاد", Timeframe.H1, None, 0)


class _Resp:
    def __init__(self, status: int, body: str = "{}"):
        self.status_code, self._body = status, body

    def json(self):
        import json

        return json.loads(self._body)


@pytest.mark.parametrize(
    ("behaviour", "kind"),
    [
        (requests.ConnectionError("down"), "unreachable"),
        (requests.Timeout("slow"), "unreachable"),
        (_Resp(429), "rate_limited"),
        (_Resp(404), "bad_request"),
        (_Resp(503), "provider_error"),
        (_Resp(200, "<html>"), "provider_error"),
    ],
)
def test_tsetmc_client_classifies_errors(monkeypatch, behaviour, kind) -> None:
    c = TsetmcClient(min_interval=0)

    def fake_get(*_a, **_k):
        if isinstance(behaviour, Exception):
            raise behaviour
        return behaviour

    monkeypatch.setattr(c.http, "get", fake_get)
    with pytest.raises(AdapterError) as info:
        c.get("x")
    assert info.value.kind == kind


# ---------- service + API (fake adapters injected) ----------


@pytest.fixture
def fake_iran(client: TestClient):
    fake_client = FakeClient(synthetic_daily())
    adapters = {"TSE": TsetmcAdapter("TSE", fake_client), "IFB": TsetmcAdapter("IFB", fake_client)}

    def provider(code: str):
        if code not in adapters:
            raise KeyError(code)
        return adapters[code]

    app.dependency_overrides[adapter_provider] = lambda: provider
    return fake_client


def _sync_and_refresh(client: TestClient) -> int:
    r = client.post("/api/marketdata/venues/TSE/sync").json()
    assert (r["created"], r["calendar_days"]) == (3, len(DAYS))
    inst = client.get("/api/instruments", params={"q": "فولاد مبارکه"}).json()["items"][0]
    assert inst["name_fa"] == "فولاد مبارکه اصفهان" and inst["isin"] == "IRO1FOLD0001"
    rep = client.post(f"/api/instruments/{inst['id']}/bars/refresh?timeframe=1d").json()
    assert (rep["status"], rep["stored"], rep["no_trade"]) == ("ok", 8, 1)
    assert rep["corporate_actions"] == 2
    return inst["id"]


def test_persian_search_variants(client: TestClient, fake_iran) -> None:
    client.post("/api/marketdata/venues/TSE/sync")
    for q in ("فولاد مبارکه", "فولاد مباركه", "فولادمبارکه", "FOLD"):
        items = client.get("/api/instruments", params={"q": q}).json()["items"]
        assert items, q
    # exact symbol ranks first among several matches
    items = client.get("/api/instruments", params={"q": "فولاد"}).json()["items"]
    assert items[0]["symbol"] == "فولاد"


def test_iran_bars_calendar_gaps_and_adjustment(client: TestClient, fake_iran) -> None:
    inst_id = _sync_and_refresh(client)
    caps = client.get(f"/api/instruments/{inst_id}/capabilities").json()
    assert {k: caps[k] for k in ("timeframes", "calendar", "adjustable", "adjustment")} == dict(
        timeframes=["1d"], calendar="XTEH", adjustable=True, adjustment="inferred"
    )
    assert caps["disclosures"] and caps["price_unit"] == "IRR" and caps["notes"]

    raw = client.get(f"/api/instruments/{inst_id}/bars?timeframe=1d").json()
    assert raw["gap_basis"] == "calendar"
    assert [(g["after"][:10], g["missing"]) for g in raw["gaps"]] == [
        ("2026-10-05", 1),
        ("2026-10-11", 1),
    ]
    (adj,) = raw["adjustments"]
    assert adj["date"][:10] == "2026-10-10" and adj["factor"] == pytest.approx(0.9)
    assert adj["explained_by"] == ["price_adjustment 2026-10-10"]
    first = raw["bars"][0]
    assert (first["c"], first["oc"], first["trades"]) == (1005, 1000, 100)  # c = last trade

    adjusted = client.get(f"/api/instruments/{inst_id}/bars?timeframe=1d&adjusted=true").json()
    assert adjusted["bars"][0]["c"] == pytest.approx(1005 * 0.9)  # before Oct 10: x0.9
    assert adjusted["bars"][0]["oc"] == pytest.approx(900)
    assert adjusted["bars"][-1]["c"] == 985  # after: unchanged
    assert adjusted["bars"][0]["v"] == raw["bars"][0]["v"]  # volume not adjusted


def test_refresh_is_idempotent(client: TestClient, fake_iran, session: Session) -> None:
    inst_id = _sync_and_refresh(client)
    client.post(f"/api/instruments/{inst_id}/bars/refresh?timeframe=1d")
    n = session.scalar(select(text("count(*)")).select_from(Bar))
    assert n == 8
    assert len(session.scalars(select(CorporateAction)).all()) == 2


# ---------- Codal ----------


class FakeCodal(CodalClient):
    def __init__(self):
        super().__init__(min_interval=0)

    def _get(self, params: dict) -> dict:
        assert params["Symbol"] == "فولاد"
        return {
            "Total": 2,
            "Letters": [
                {"TracingNo": 1, "Symbol": "فولاد", "CompanyName": "فولاد مباركه",
                 "Title": "گزارش ماهانه ۱۴۰۵/۰۶/۳۱", "LetterCode": "ن-۳۰",
                 "SentDateTime": "۱۴۰۵/۰۷/۰۷ ۱۸:۵۵:۳۴", "PublishDateTime": "۱۴۰۵/۰۷/۰۷ ۱۸:۵۵:۳۴",
                 "Url": "/Reports/Decision.aspx?LetterSerial=abc", "HasExcel": False},
                {"TracingNo": 2, "Symbol": "فولادح", "CompanyName": "x", "Title": "other",
                 "PublishDateTime": "1405/07/01 09:00:00"},
            ],
        }  # fmt: skip


def test_codal_disclosures(client: TestClient, fake_iran) -> None:
    inst_id = _sync_and_refresh(client)
    app.dependency_overrides[codal_client] = FakeCodal
    r = client.post(f"/api/instruments/{inst_id}/disclosures/refresh").json()
    assert r == {"stored": 1, "total_at_source": 2}  # other symbol filtered out
    (d,) = client.get(f"/api/instruments/{inst_id}/disclosures").json()["items"]
    assert d["published_at"].startswith("2026-09-29T15:25:34")
    assert d["published_at_jalali"] == "1405/07/07 18:55:34"
    assert d["company_name"] == "فولاد مبارکه" and d["letter_code"] == "ن-30"
    assert d["url"] == "https://www.codal.ir/Reports/Decision.aspx?LetterSerial=abc"


def test_disclosures_unavailable_for_crypto(client: TestClient, session: Session) -> None:
    venue = registry.ensure_venue(session, "kucoin")
    inst = Instrument(
        venue=venue,
        external_id="X",
        symbol="X/USDT",
        name="x",
        asset_class="crypto",
        instrument_type="spot",
        quote_currency="USDT",
    )
    session.add(inst)
    session.commit()
    assert client.get(f"/api/instruments/{inst.id}/disclosures").status_code == 404


# ---------- migration backfill ----------


def test_migration_0003_backfills_search_text(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0002")
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("INSERT INTO venues (code, name, timezone) VALUES ('TSE', 't', 'UTC')"))
        c.execute(text(
            "INSERT INTO instruments (venue_id, external_id, symbol, name, asset_class, "
            "instrument_type, quote_currency, is_active) VALUES "
            "(1, '1', 'آواك', 'شركت', 'equity', 'stock', 'IRR', 1)"
        ))  # fmt: skip
    command.upgrade(cfg, "head")
    with eng.connect() as c:
        assert (
            c.execute(text("SELECT search_text FROM instruments")).scalar()
            == "آواک شرکت | آواکشرکت"
        )
    eng.dispose()


# ---------- live (opt-in: FORSYN_LIVE_TESTS=1) ----------

live = pytest.mark.skipif(not os.environ.get("FORSYN_LIVE_TESTS"), reason="live network test")
FOOLAD = "46348559193224090"


@live
def test_live_tsetmc_history_and_adjustments() -> None:
    a = TsetmcAdapter("TSE", TsetmcClient())
    bars = a.fetch_bars(FOOLAD, "فولاد", D1, None, 0)
    checked = quality.check_bars(bars, D1, datetime.now(UTC))
    assert len(checked.valid) > 4000 and checked.no_trade > 0
    # TSETMC occasionally serves degraded rows (observed 2026-10-17: an open of 0 on a day that
    # earlier had a valid open); they must be rejected and reported, and stay rare.
    assert len(checked.invalid) <= 0.005 * len(bars)
    valid = sorted(checked.valid, key=lambda b: b.ts)
    days = a.reference_calendars()["XTEH"]
    assert len(days) > 4000
    adj = quality.infer_adjustments([(b.ts, b.official_close, b.ref_price) for b in valid], days)
    real = [x for x in adj if x.missing_sessions == 0 or x.factor < 0.95]
    assert len(real) >= len(a.fetch_corporate_actions(FOOLAD)) // 2  # events are detected
    assert all(0 < x.factor < 1 for x in real)  # Foolad's events are dividends/capital raises


@live
def test_live_codal_search() -> None:
    letters, total = CodalClient().search("فولاد")
    assert total > 100 and letters and all(x.symbol == "فولاد" for x in letters)
    assert letters[0].published_at > datetime.now(UTC) - timedelta(days=365)


def test_moves_across_missing_sessions_are_not_treated_as_adjustments(
    client: TestClient, fake_iran
) -> None:
    # Oct 12 is missing (e.g. the source dropped it); the official close moved 960 -> 955 then.
    fake_iran.daily[-2] = tsetmc_row(date(2026, 10, 13), 970, 955)
    inst_id = _sync_and_refresh(client)
    s = client.get(f"/api/instruments/{inst_id}/bars?timeframe=1d&adjusted=true").json()
    by_day = {a["date"][:10]: a for a in s["adjustments"]}
    assert by_day["2026-10-10"]["status"] == "explained" and by_day["2026-10-10"]["applied"]
    gap = by_day["2026-10-13"]
    assert (gap["status"], gap["applied"], gap["missing_sessions"]) == ("data_gap", False, 1)
    assert s["bars"][0]["c"] == pytest.approx(1005 * 0.9)  # only the explained event applied


def test_full_refetch_fills_holes_and_incremental_refetch_stores_nothing(
    client: TestClient, fake_iran, session: Session
) -> None:
    inst_id = _sync_and_refresh(client)  # source is missing Oct 12
    again = client.post(f"/api/instruments/{inst_id}/bars/refresh?timeframe=1d").json()
    assert again["stored"] == 0
    fake_iran.daily.insert(7, tsetmc_row(date(2026, 10, 12), 965, 960))  # source recovered
    full = client.post(f"/api/instruments/{inst_id}/bars/refresh?timeframe=1d&full=true").json()
    assert full["stored"] == 9
    s = client.get(f"/api/instruments/{inst_id}/bars?timeframe=1d").json()
    assert [g["after"][:10] for g in s["gaps"]] == ["2026-10-05"]  # only the no-trade day left
