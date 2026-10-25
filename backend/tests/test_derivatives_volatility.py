"""Q-3: realized volatility, close-based IV history with rank/percentile, smiles, term
structure, SVI fits with arbitrage checks, historical treasury-bill curves. SYNTHETIC data
with planted volatilities and smiles."""

import math
from datetime import UTC, date, datetime, time, timedelta

import numpy as np
import pytest
from sqlalchemy import select

from app.derivatives import bsm, history, rates, svi
from app.derivatives import tse_options as T
from app.derivatives import volatility as vol
from app.derivatives.quotes import TEHRAN
from app.marketdata.types import MarketDataAdapter, RawBar
from app.models import Bar, CorporateAction, Instrument, RatePoint
from tests.test_analysis import frame
from tests.test_derivatives_foundation import NOW, bill, bills_feed, fake_feed, info, row

# ---------- realized volatility and IV statistics ----------


def test_realized_vol_recovers_planted_sigma() -> None:
    rng = np.random.default_rng(1)
    df = frame(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 600))), spread=0.5)
    r = vol.realized(df, 500, 250)
    assert r["available"] and r["window_days"] == 500
    assert r["close_to_close"] == pytest.approx(0.02 * math.sqrt(250), rel=0.08)
    assert r["parkinson"] is not None and r["yang_zhang"] is not None
    assert vol.realized(df.iloc[:5], 20, 250)["available"] is False
    assert vol.realized(df, 3, 250)["window_days"] == vol.MIN_WINDOW  # never below 10 days
    assert vol.trading_days(0.5, 240) == 120


def test_iv_rank_and_percentile_are_distinct() -> None:
    daily = [
        {"date": date(2026, 1, 1) + timedelta(days=i), "iv": v}
        for i, v in enumerate([0.2, 0.6, 0.4, 0.3, 0.5] * 5)
    ]
    s = vol.iv_stats(daily)
    assert s["current"] == 0.5 and s["rank"] == pytest.approx((0.5 - 0.2) / (0.6 - 0.2))
    assert s["percentile"] == pytest.approx(
        sum(x < 0.5 for x in [d["iv"] for d in daily[:-1]]) / 24
    )
    assert s["rank"] != s["percentile"]
    assert vol.iv_stats(daily[:10])["available"] is False


# ---------- smile and term structure ----------


def chain_rows(ivs: dict[float, float], spot=100.0, t=0.25, r=0.05, width=0.04) -> list[dict]:
    """Chain-valuation-shaped rows with IVs planted per strike, both rights."""
    rows = []
    for k, iv in ivs.items():
        for right in ("call", "put"):
            rows.append(
                {
                    "id": len(rows),
                    "strike": k,
                    "right": right,
                    "spot": spot,
                    "T_years": t,
                    "rate_cc": r,
                    "iv_mid": iv,
                    "iv": {"bid": iv - width / 2, "ask": iv + width / 2, "mid": iv},
                }
            )
    return rows


def test_smile_metrics_and_quote_quality_rule() -> None:
    F = 100 * math.exp(0.05 * 0.25)
    strikes = [70, 80, 90, 95, 100, 105, 110, 120, 135]
    ivs = {k: 0.40 - 0.30 * math.log(k / F) for k in strikes}  # linear skew in k
    sm = vol.smile(chain_rows(ivs))
    assert sm["n"] == len(strikes) and sm["skew_slope"] == pytest.approx(-0.30, abs=1e-9)
    assert sm["atm_iv"] == pytest.approx(0.40, abs=2e-3) and sm["atm_basis"].startswith("interp")
    assert all(p["otm"] for p in sm["points"])  # OTM side chosen at every strike
    assert sm["rr25"] < 0 and "bf25" in sm  # downward skew: puts richer than calls
    flat = vol.smile(chain_rows({k: 0.3 for k in strikes}))
    assert flat["rr25"] == pytest.approx(0, abs=1e-9) and flat["bf25"] == pytest.approx(0, abs=1e-9)
    wide = vol.smile(chain_rows({k: 0.3 for k in strikes}, width=0.40))
    assert wide["n"] == 0 and wide["excluded"] == {"iv_spread_too_wide": 2 * len(strikes)}
    rows = chain_rows({100: 0.3})
    rows[0]["iv"]["bid"] = None
    one = vol.smile(rows)
    assert one["n"] == 1 and one["excluded"] == {"bid_or_ask_iv_missing": 1}
    assert vol.smile(chain_rows({120: 0.3, 130: 0.32}))["atm_basis"].startswith("nearest strike")


def test_term_structure_and_calendar_condition() -> None:
    up = vol.term_structure(
        [
            {"expiry": "a", "T_years": 0.1, "atm_iv": 0.3},
            {"expiry": "b", "T_years": 0.5, "atm_iv": 0.35},
        ]
    )
    assert up["shape"] == "upward" and up["total_variance_increasing"]
    assert up["slope_per_year"] == pytest.approx(0.05 / 0.4)
    inv = vol.term_structure(
        [
            {"expiry": "a", "T_years": 0.1, "atm_iv": 0.9},
            {"expiry": "b", "T_years": 0.12, "atm_iv": 0.5},
        ]
    )
    assert inv["shape"] == "inverted" and inv["calendar_violations"] == ["b"]
    assert vol.term_structure([{"expiry": "a", "T_years": 0.1, "atm_iv": 0.3}])["n"] == 1


# ---------- SVI ----------

GOOD = dict(a=0.01, b=0.08, rho=-0.4, m=0.02, s=0.15)
# Butterfly-arbitrage example from Gatheral & Jacquier (2014), T = 1
BAD = dict(a=-0.0410, b=0.1331, rho=0.3060, m=0.3586, s=0.4153)


def svi_points(p: dict, t: float, k: np.ndarray | None = None) -> list[dict]:
    k = np.linspace(-0.4, 0.3, 9) if k is None else k
    return [{"k": float(x), "iv": float(math.sqrt(svi.w_svi(x, *p.values()) / t))} for x in k]


def test_svi_recovery_outliers_coverage_and_arbitrage() -> None:
    f = svi.fit(svi_points(GOOD, 0.25), 0.25)
    assert f["status"] == "fitted" and f["butterfly_ok"] and f["rmse_iv"] < 1e-6
    assert f["params"]["rho"] == pytest.approx(-0.4, abs=1e-3)
    pts = svi_points(GOOD, 0.25)
    pts[3] = {"k": pts[3]["k"], "iv": pts[3]["iv"] + 0.15}
    f2 = svi.fit(pts, 0.25)
    assert f2["status"] == "fitted" and len(f2["dropped"]) == 1 and f2["rmse_iv"] < 1e-4
    assert pts[3]["iv"] - f2["fitted_iv"][3]["iv"] > 0.1  # the quote itself is left as it was
    assert svi.fit(svi_points(GOOD, 0.25)[:4], 0.25)["status"] == "not_fitted"
    one_side = [p for p in svi_points(GOOD, 0.25, np.linspace(0.01, 0.3, 7))]
    assert svi.fit(one_side, 0.25)["status"] == "not_fitted"
    k = np.linspace(-1.5, 1.5, 301)
    assert svi.g_density(k, *BAD.values()).min() < 0  # the example really has arbitrage
    bad = svi.fit(svi_points(BAD, 1.0, np.linspace(-1.2, 1.2, 13)), 1.0)
    assert bad["status"] == "rejected" and "butterfly_arbitrage" in bad["flags"]


def test_svi_calendar_check() -> None:
    f1 = svi.fit(svi_points(GOOD, 0.25), 0.25)
    longer = dict(GOOD, a=0.03)
    f2 = svi.fit(svi_points(longer, 0.5), 0.5)
    assert svi.calendar_check([(0.25, f1), (0.5, f2)])["ok"] is True
    lower = dict(GOOD, a=-0.005)
    f3 = svi.fit(svi_points(lower, 0.5), 0.5)
    c = svi.calendar_check([(0.25, f1), (0.5, f3)])
    assert c["checked"] and c["ok"] is False and c["violations"][0]["max_drop"] > 0
    assert svi.calendar_check([(0.25, f1)])["checked"] is False


# ---------- historical curves and IV history ----------


def test_bill_history_builds_past_curves_without_overwriting() -> None:
    days = [20261020, 20261021, 20261022]
    feed = bills_feed(
        [
            bill("A", "اخزا301", "اسناد-060615", 738000, 742000),
            bill("B", "اخزا401", "اسناد-070606", 600000, 604000),
            bill("C", "اخزا501", "اسناد-080303", 500000, 504000),
        ],
        {
            "A": info("TreasuryBill270906", ""),
            "B": info("TreasuryBill280827", ""),
            "C": info("TreasuryBill290523", ""),
        },
    )

    def get(path: str):
        if "DailyList" in path:
            code = path.split("/")[-2]
            base = {"A": 735000, "B": 598000, "C": 495000}[code]
            n = 2 if code == "C" else 3  # bill C did not trade on the last day
            return {
                "closingPriceDaily": [
                    {"dEven": d, "pClosing": base + i} for i, d in enumerate(days[:n])
                ]
            }
        return feed(path)

    pts, skipped = rates.bill_history(get, NOW, have={date(2026, 10, 20)})
    by_day = {}
    for p in pts:
        by_day.setdefault(p["as_of"], []).append(p)
    assert set(by_day) == {date(2026, 10, 21)}  # the 20th is stored already; the 22nd has 2 bills
    assert skipped["too_few_bills"] == 1
    p = next(x for x in by_day[date(2026, 10, 21)] if x["detail"]["bill"] == "اخزا301")
    t = (date(2027, 9, 6) - date(2026, 10, 21)).days / 365
    assert p["rate_cc"] == pytest.approx(math.log(1e6 / 735001) / t)
    assert p["detail"]["basis"].startswith("official close")


SIG = {
    date(2026, 10, 18): 0.40,
    date(2026, 10, 19): 0.55,
    date(2026, 10, 20): 0.45,
    date(2026, 10, 21): 0.50,
    date(2026, 10, 22): 0.60,
}


def history_fixture(session, seeded):
    T.sync(session, fake_feed([row()], []), now=NOW)
    call = session.scalar(select(Instrument).where(Instrument.external_id == "C1"))
    ua = seeded["foolad"]
    expiry_close = datetime.combine(call.expiry_date, time(12, 30), tzinfo=TEHRAN)
    for i, (d, s) in enumerate(SIG.items()):
        spot = 30000 + 200 * i
        ts = datetime.combine(d, time(0, 0), tzinfo=UTC)
        t = (expiry_close - datetime.combine(d, time(12, 30), tzinfo=TEHRAN)).total_seconds() / (
            365 * 86400
        )
        px = bsm.price(spot, 30000, t, 0.3, 0, s, "call").price
        for inst, close in ((ua, spot), (call, px)):
            session.add(
                Bar(
                    instrument_id=inst.id,
                    timeframe="1d",
                    ts=ts,
                    open=close,
                    high=close,
                    low=close,
                    close=close,
                    volume=10,
                    source="test",
                    retrieved_at=NOW,
                )
            )
        if d != date(2026, 10, 18):  # no curve on or before that day: skipped
            rates.store(
                session,
                [
                    rates._point(
                        "IRR-TBILL", "IRR", "market", d, d + timedelta(days=n), 0.3, "t", NOW, {}
                    )
                    for n in (10, 400)
                ],
            )
    session.commit()
    return ua, call


def test_iv_history_recovers_planted_ivs_point_in_time(session, seeded) -> None:
    ua, _ = history_fixture(session, seeded)
    h = vol.iv_history(session, ua, NOW)
    got = {p["date"]: p["iv"] for p in h["daily"]}
    assert set(got) == set(SIG) - {date(2026, 10, 18)}
    for d, iv in got.items():
        assert iv == pytest.approx(SIG[d], abs=1e-6)
    assert h["skipped"] == {"no_curve_that_day": 1}
    early = vol.iv_history(session, ua, datetime(2026, 10, 19, 23, 0, tzinfo=UTC))
    assert {p["date"] for p in early["daily"]} == {date(2026, 10, 19)}
    session.add(
        CorporateAction(
            instrument_id=ua.id,
            kind="price_adjustment",
            ex_date=date(2026, 10, 20),
            price_before=1,
            price_after=1,
            source="test",
            retrieved_at=NOW,
        )
    )
    session.commit()
    h2 = vol.iv_history(session, ua, NOW)
    assert min(p["date"] for p in h2["daily"]) == date(2026, 10, 20)
    assert h2["skipped"]["before_last_adjustment"] == 2 and h2["excluded_before"] == "2026-10-20"


def test_report_and_api(client, session, seeded) -> None:
    ua, _ = history_fixture(session, seeded)
    r = vol.report(session, ua, NOW + timedelta(minutes=5))
    (e,) = r["expiries"]
    assert e["svi"]["status"] == "not_fitted" and e["realized"]["available"] is False
    assert r["iv_stats"]["available"] is False and "4 daily" in r["iv_stats"]["reason"]
    out = client.get(f"/api/instruments/{ua.id}/options/volatility").json()
    assert out["symbol"] == "FOOLAD" and len(out["iv_history"]["series"]) == 4
    opt = session.scalar(select(Instrument).where(Instrument.external_id == "C1"))
    assert client.get(f"/api/instruments/{opt.id}/options/volatility").status_code == 422


class DailyAdapter(MarketDataAdapter):
    source = "tsetmc"
    full_history = True

    def __init__(self, bars: dict[str, list[RawBar]]):
        self.bars = bars

    def list_instruments(self):
        return []

    def fetch_bars(self, external_id, symbol, timeframe, since, limit):
        return [b for b in self.bars.get(external_id, []) if since is None or b.ts >= since]

    def fetch_corporate_actions(self, external_id):
        return []

    def ping(self) -> None:
        return None


def test_history_refresh_stores_bars_and_curves(session, seeded) -> None:
    T.sync(session, fake_feed([row()], []), now=NOW)
    ts = datetime(2026, 10, 21, tzinfo=UTC)
    ad = DailyAdapter(
        {"TEST-0001": [RawBar(ts, 1, 1, 1, 1, 5)], "C1": [RawBar(ts, 2, 2, 2, 2, 3)], "P1": []}
    )
    empty_bills = bills_feed([], {})
    out = history.refresh(
        session, session.get(Instrument, seeded["foolad"].id), lambda _: ad, empty_bills, now=NOW
    )
    assert out["underlying_bars"] == 1 and out["option_bars"] == 1 and out["contracts"] == 2
    assert out["curve_points"] == 0 and session.scalar(select(RatePoint.id)) is None
