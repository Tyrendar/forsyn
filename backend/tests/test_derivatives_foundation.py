"""Q-1: option contract terms from the TSETMC option feed, quote checks, point-in-time chains,
rate curves (treasury bills, FRED proxy, user override). Feed payloads are SYNTHETIC, shaped
like the real responses."""

import math
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.api.derivatives import fred_fetch, tsetmc_get
from app.derivatives import rates as rt
from app.derivatives import tse_options as T
from app.derivatives.quotes import check_quote, in_tse_session
from app.derivatives.results import Result
from app.main import app
from app.models import Instrument, InstrumentType, QuoteSnapshot

NOW = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)  # Sunday 10:30 Tehran: in session


def row(ua="TEST-0001", strike=30000, end="20261118", name_date="1405/08/27", **kw) -> dict:
    base = {
        "insCode_C": "C1", "insCode_P": "P1", "uaInsCode": ua, "contractSize": 1000,
        "strikePrice": strike, "endDate": end, "beginDate": "20260822", "remainedDay": 24,
        "lval30_UA": "فولاد", "pDrCotVal_UA": 31000,
        "lVal30_C": f"اختيارخ فولاد-{strike}-{name_date}", "lVal18AFC_C": "ضفلا8024",
        "lVal30_P": f"اختيارف فولاد-{strike}-{name_date}", "lVal18AFC_P": "طفلا8024",
        "pMeDem_C": 1500, "qTitMeDem_C": 10, "pMeOf_C": 1600, "qTitMeOf_C": 5,
        "pDrCotVal_C": 1550, "pClosing_C": 1540, "qTotTran5J_C": 120, "zTotTran_C": 7, "oP_C": 900,
        "pMeDem_P": 0, "qTitMeDem_P": 0, "pMeOf_P": 40, "qTitMeOf_P": 3,
        "pDrCotVal_P": 1, "pClosing_P": 1, "qTotTran5J_P": 0, "zTotTran_P": 0, "oP_P": 50,
    }  # fmt: skip
    return base | kw


# ---------- contract terms ----------


def test_name_parsing_and_cross_checked_terms() -> None:
    want = {"right": "call", "underlying": "اهرم", "strike": 30000.0, "expiry": date(2026, 11, 18)}
    assert T.parse_name("اختيارخ اهرم-30000-1405/08/27") == want
    assert T.parse_name("اختيارف توان-50000-14050929")["right"] == "put"
    assert T.parse_name("اختيارخ دارونو-22000-05/09/11")["expiry"] == date(2026, 12, 2)
    assert T.parse_name("سهام فولاد") is None
    ok = T.contracts(row())
    assert [c["right"] for c, _ in ok] == ["call", "put"] and all(w is None for _, w in ok)
    assert ok[0][0]["multiplier"] == 1000 and ok[1][0]["quote"]["bid"] is None  # 0 = no bid
    wrong = row(strike=31000, lVal30_C="اختيارخ فولاد-30000-1405/08/27")
    assert "terms_mismatch" in {w for _, w in T.contracts(wrong)}
    assert {w for _, w in T.contracts(row(end="20261119"))} == {"terms_mismatch"}
    assert {w for _, w in T.contracts(row(insCode_C=None))} >= {"bad_row"}


# ---------- quote checks ----------


def test_quote_flags() -> None:
    def f(**q):
        base = {"bid": 100.0, "ask": 110.0, "last": 105.0, "volume": 5, "underlying_price": 1000,
                "ts": NOW}  # fmt: skip
        return set(check_quote(base | q, right="call", strike=900, expiry=date(2026, 11, 18)))

    assert f() == set()
    assert f(bid=120.0) == {"crossed"} and f(bid=110.0) == {"locked"}
    assert f(bid=50.0) == {"wide_spread"}
    assert f(bid=None) == {"no_bid"} and {"no_ask"} <= f(ask=None)
    assert "at_minimum_price" in f(bid=None, ask=1.0, last=1.0)
    assert "above_upper_bound" in f(ask=1200.0)
    assert "no_trade" in f(volume=0) and "no_underlying_price" in f(underlying_price=None)
    assert "expired" in f(ts=NOW + timedelta(days=40))
    put = check_quote({"bid": 950.0, "ask": 960.0, "volume": 1, "underlying_price": 10, "ts": NOW},
                      right="put", strike=900)  # fmt: skip
    assert "above_upper_bound" in put
    assert in_tse_session(NOW)
    assert not in_tse_session(datetime(2026, 10, 29, 7, 0, tzinfo=UTC))  # Thursday
    assert not in_tse_session(datetime(2026, 10, 25, 10, 0, tzinfo=UTC))  # 13:30 Tehran


def test_result_status_only_degrades() -> None:
    r = Result("indicative", "pricing")
    r.degrade("valid", "would not upgrade")
    assert r.status == "indicative"
    r.degrade("unavailable", "no rate")
    assert r.status == "unavailable" and r.warnings == ["would not upgrade", "no rate"]


# ---------- sync, chain, point in time ----------


def fake_feed(rows0: list[dict], rows1: list[dict]):
    def get(path: str):
        if path.endswith("GetInstrumentOptionMarketWatch/0"):
            return {"instrumentOptMarketWatch": rows0}
        if path.endswith("GetInstrumentOptionMarketWatch/1"):
            return {"instrumentOptMarketWatch": rows1}
        raise AssertionError(path)

    return get


def test_sync_links_underlying_stores_terms_and_snapshots(session, seeded) -> None:
    other = row(ua="NOT-SYNCED", insCode_C="C2", insCode_P="P2")
    r = T.sync(session, fake_feed([row(), other], [row()]), now=NOW)
    assert r["created"] == 2 and r["skipped"] == {"underlying_not_synced": 2,
                                                  "listed_in_both_feeds": 2}  # fmt: skip
    call = session.scalar(select(Instrument).where(Instrument.external_id == "C1"))
    assert call.instrument_type == InstrumentType.OPTION and call.option_right == "call"
    assert call.underlying_id == seeded["foolad"].id and call.venue_id == seeded["foolad"].venue_id
    assert (call.strike, call.contract_multiplier, call.expiry_date) == (
        30000,
        1000,
        date(2026, 11, 18),
    )
    assert call.exercise_style == "european" and call.settlement is None
    assert "unverified" in call.terms_source
    snap = session.scalar(select(QuoteSnapshot).where(QuoteSnapshot.instrument_id == call.id))
    assert snap.ts_basis == "retrieval" and (snap.bid, snap.ask, snap.open_interest) == (
        1500,
        1600,
        900,
    )
    put = session.scalar(select(Instrument).where(Instrument.external_id == "P1"))
    pflags = session.scalar(
        select(QuoteSnapshot.flags).where(QuoteSnapshot.instrument_id == put.id)
    )
    assert {"no_bid", "no_trade", "at_minimum_price"} <= set(pflags)
    later = NOW + timedelta(days=1)
    r2 = T.sync(session, fake_feed([], []), now=later)
    assert r2["deactivated"] == 2


def test_chain_endpoint_is_point_in_time(client, session, seeded) -> None:
    T.sync(session, fake_feed([row()], []), now=NOW)
    T.sync(session, fake_feed([row(pMeDem_C=1700, pMeOf_C=1800)], []), now=NOW + timedelta(hours=1))
    fid = seeded["foolad"].id
    ch = client.get(f"/api/instruments/{fid}/options", params={"as_of": NOW.isoformat()}).json()
    q = ch["expiries"][0]["contracts"][0]["quote"]
    assert q["bid"] == 1500 and q["mid"] == 1550  # the later snapshot is not visible yet
    later = (NOW + timedelta(hours=2)).isoformat()
    q2 = client.get(f"/api/instruments/{fid}/options", params={"as_of": later}).json()
    assert q2["expiries"][0]["contracts"][0]["quote"]["bid"] == 1700
    before = (NOW - timedelta(hours=1)).isoformat()
    q0 = client.get(f"/api/instruments/{fid}/options", params={"as_of": before}).json()
    assert all(c["quote"] is None for c in q0["expiries"][0]["contracts"])
    assert any("not an executable price" in n for n in ch["notes"])


# ---------- rates ----------


def info(lat: str, fa: str) -> dict:
    return {"instrumentInfo": {"lVal18": lat, "lVal30": fa}}


def bills_feed(bills: list[dict], infos: dict):
    def get(path: str):
        if "GetMarketWatch" in path:
            return {"marketwatch": bills}
        return infos[path.rsplit("/", 1)[1]]

    return get


def bill(code, lva, lvc, bid, ask, close=700000.0) -> dict:
    return {"insCode": code, "lva": lva, "lvc": lvc, "pcl": close,
            "blDs": [{"n": 1, "pmd": bid, "pmo": ask}]}  # fmt: skip


def test_treasury_bill_curve_hand_computed() -> None:
    assert rt.bill_maturity("اسناد خزانه-م1-س.قوا03-060615", "TreasuryBill270906") == (
        date(2027, 9, 6), None)  # fmt: skip
    assert rt.bill_maturity("اسناد خزانه-060615", "TreasuryBill270907")[1] == (
        "maturity_names_disagree")  # fmt: skip
    feed = bills_feed(
        [bill("A", "اخزا301", "اسناد-060615", 738000, 742000),
         bill("B", "اخزا302", "اسناد-060615", 0, 742000, close=741000),  # same maturity, 1-sided
         bill("C", "اخزا303", "اسناد-050806", 999000, 999500),  # 3 days: too short
         bill("D", "اخزا304", "اسناد-070101", 1200000, 1200500),  # above face: implausible
         bill("E", "سهام", "x", 1, 2)],
        {"A": info("TreasuryBill270906", ""), "B": info("TreasuryBill270906", ""),
         "C": info("TreasuryBill261028", ""), "D": info("TreasuryBill280320", "")},
    )  # fmt: skip
    pts, skipped = rt.bill_points(feed, datetime(2026, 10, 25, 7, 0, tzinfo=UTC))
    assert skipped == {"too_short": 1, "implausible_price": 1, "same_maturity": 1}
    (p,) = pts
    t = (date(2027, 9, 6) - date(2026, 10, 25)).days / 365
    assert p["detail"]["basis"] == "midpoint" and p["detail"]["price"] == 740000
    assert p["rate_cc"] == pytest.approx(math.log(1e6 / 740000) / t)
    assert p["rate_annual"] == pytest.approx((1e6 / 740000) ** (1 / t) - 1)
    assert p["detail"]["bid_rate_cc"] > p["rate_cc"] > p["detail"]["ask_rate_cc"]
    assert p["kind"] == "market" and p["curve"] == "IRR-TBILL"


def test_fred_proxy_curve() -> None:
    csv = {sid: f"observation_date,{sid}\n2026-10-21,4.0\n2026-10-22,{4 + i / 10}\n2026-10-23,.\n"
           for i, sid in enumerate(rt.FRED_SERIES)}  # fmt: skip
    pts, _ = rt.fred_points(lambda url: csv[url.rsplit("=", 1)[1]], NOW)
    assert len(pts) == 7 and {p["as_of"] for p in pts} == {date(2026, 10, 22)}
    p3 = next(p for p in pts if p["detail"]["series"] == "DGS3MO")
    assert p3["rate_cc"] == pytest.approx(2 * math.log(1 + 0.041 / 2))
    assert p3["kind"] == "proxy" and "approximation" in p3["detail"]["convention"]


def test_curve_interpolation_point_in_time_and_user_override(session) -> None:
    now = datetime(2026, 10, 25, tzinfo=UTC)
    old, new = date(2026, 10, 1), date(2026, 10, 25)
    pts = [rt._point("IRR-TBILL", "IRR", "market", d, d + timedelta(days=n), r, "test", now, {})
           for d, n, r in ((old, 365, 0.20), (new, 73, 0.30), (new, 365, 0.35))]  # fmt: skip
    rt.store(session, pts)
    c, why = rt.load_curve(session, "IRR")
    assert why is None and c.as_of == new and c.kind == "market"
    t0, t1 = 0.2, 1.0
    r, flags = c.zero(0.6)
    assert r == pytest.approx(((1 - 0.5) * 0.30 * t0 + 0.5 * 0.35 * t1) / 0.6) and flags == []
    assert c.zero(0.05)[1] == ["extrapolated_short"] and c.zero(3)[1] == ["extrapolated_long"]
    assert c.discount(1.0)[0] == pytest.approx(math.exp(-0.35))
    past, _ = rt.load_curve(session, "IRR", on=date(2026, 10, 10))
    assert past.as_of == old  # never a curve from after the decision date
    none, why = rt.load_curve(session, "IRR", on=date(2026, 9, 1))
    assert none is None and "user override" in why
    assert rt.load_curve(session, "EUR")[0] is None
    assert rt.load_curve(session, "IRR", user=True)[0] is None  # not set: not substituted
    rt.set_user_rate(session, "IRR", 0.30, "my funding cost", now)
    u, _ = rt.load_curve(session, "IRR", user=True)
    assert u.kind == "user" and u.zero(0.5) == (pytest.approx(math.log(1.3)), [])
    assert rt.load_curve(session, "IRR")[0].kind == "market"  # market curve still the default
    with pytest.raises(ValueError):
        rt.set_user_rate(session, "IRR", 30, "percent by mistake", now)
    assert rt.clear_user_rate(session, "IRR") == 1


def test_rates_api(client, session) -> None:
    app.dependency_overrides[tsetmc_get] = lambda: bills_feed(
        [bill("A", "اخزا301", "اسناد-060615", 738000, 742000)],
        {"A": info("TreasuryBill270906", "")})  # fmt: skip
    app.dependency_overrides[fred_fetch] = lambda: (
        lambda url: "observation_date,X\n2026-10-22,4.2\n")  # fmt: skip
    out = client.post("/api/rates/sync").json()
    assert out["IRR"]["stored"] == 1 and out["USD"]["stored"] == 7
    irr = client.get("/api/rates/IRR").json()
    assert irr["available"] and irr["kind"] == "market" and len(irr["samples"]) == 4
    assert client.get("/api/rates/EUR").json()["available"] is False
    bad = client.put("/api/rates/IRR/user", json={"rate_annual": 40, "note": "oops"})
    assert bad.status_code == 422
    ok = client.put("/api/rates/IRR/user", json={"rate_annual": 0.4, "note": "deposit rate"})
    assert ok.json()["kind"] == "user"
    assert client.get("/api/rates/IRR", params={"user": True}).json()["kind"] == "user"
    assert client.delete("/api/rates/IRR/user").json() == {"deleted": 1}
