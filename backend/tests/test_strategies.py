"""Q-5: option strategies. Known payoffs of standard templates (exact, piecewise linear),
model-dependent calendars, Greek aggregation, scenario repricing, executable entry prices and
TSE constraints on a SYNTHETIC chain, and the API."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.api.strategies import tsetmc_get_or_none
from app.derivatives import bsm, rates
from app.derivatives import strategies as E
from app.derivatives import strategy_market as M
from app.derivatives import tse_options as T
from app.derivatives import valuation as V
from app.main import app
from app.models import Instrument
from tests.test_derivatives_foundation import fake_feed, row
from tests.test_derivatives_pricing import NOW, SIGMA, R


def opt(qty, entry, right, strike, T=0.25, sigma=0.3, mult=1.0, r=0.05) -> E.Leg:
    return E.Leg("option", qty, entry, right, strike, T, mult, sigma, r)


# ---------- known payoffs ----------


def test_vertical_spreads_and_condor_have_exact_breakevens_and_limits() -> None:
    bull = E.expiry_profile([opt(1, 6, "call", 100), opt(-1, 2, "call", 110)])
    assert bull["exact"] and bull["breakevens"] == [104.0]
    assert (bull["max_profit"], bull["max_loss"]) == (6.0, -4.0)
    bear_put = E.expiry_profile([opt(-1, 2, "put", 90), opt(1, 5, "put", 100)])
    assert bear_put["breakevens"] == [97.0] and (bear_put["max_profit"], bear_put["max_loss"]) == (
        7.0,
        -3.0,
    )
    # iron condor 80/90/110/120 for a 4 credit: max loss = width 10 - credit 4
    ic = [opt(1, 1, "put", 80), opt(-1, 3, "put", 90), opt(-1, 3, "call", 110),
          opt(1, 1, "call", 120)]  # fmt: skip
    p = E.expiry_profile(ic)
    assert E.premium(ic)["net_option_premium"] == 4 and E.premium(ic)["type"] == "credit"
    assert p["breakevens"] == [86.0, 114.0] and (p["max_profit"], p["max_loss"]) == (4.0, -6.0)
    # butterfly 90/100/110 for a 2 debit: max profit 10 - 2 at the middle strike
    fly = E.expiry_profile(
        [opt(1, 12, "call", 90), opt(-2, 6, "call", 100), opt(1, 2, "call", 110)]
    )
    assert fly["breakevens"] == [92.0, 108.0] and (fly["max_profit"], fly["max_loss"]) == (
        8.0,
        -2.0,
    )


def test_unbounded_legs_and_stock_combinations() -> None:
    long_call = E.expiry_profile([opt(1, 5, "call", 100)])
    assert long_call["unbounded_profit"] and long_call["max_profit"] is None
    assert long_call["max_loss"] == -5 and long_call["breakevens"] == [105.0]
    straddle = E.expiry_profile([opt(-1, 5, "call", 100), opt(-1, 4, "put", 100)])
    assert straddle["unbounded_loss"] and straddle["max_loss"] is None
    assert straddle["breakevens"] == [91.0, 109.0] and straddle["max_profit"] == 9
    # covered call: 100 shares at 100, one call (x100) at 105 for 3
    cc = [E.Leg("underlying", 100, 100.0), opt(-1, 3, "call", 105, mult=100)]
    p = E.expiry_profile(cc)
    assert p["breakevens"] == [97.0] and p["max_profit"] == 800 and p["max_loss"] == -9700
    assert not p["unbounded_profit"] and p["slope_above_highest_strike"] == 0
    # protective put: loss capped at (100 - 95) + 2 per share
    pp = E.expiry_profile([E.Leg("underlying", 1, 100.0), opt(1, 2, "put", 95)])
    assert pp["max_loss"] == -7 and pp["unbounded_profit"] and pp["breakevens"] == [102.0]
    # cash accrues at its rate to the expiry
    cash = E.expiry_profile([opt(-1, 4, "put", 100), E.Leg("cash", 1, 100.0, r=0.1)])
    assert cash["max_profit"] == pytest.approx(4 + 100 * (2.718281828459045**0.025 - 1))


def test_calendar_is_model_dependent() -> None:
    cal = [opt(-1, 3, "call", 100, T=0.1), opt(1, 5, "call", 100, T=0.3)]
    p = E.expiry_profile(cal)
    assert not p["exact"] and p["basis"].startswith("model-dependent")
    assert p["max_loss"] == pytest.approx(-2, abs=1e-3)  # far from the strike: the debit
    later = bsm.price(100, 100, 0.2, 0.05, 0, 0.3, "call").price
    assert p["max_profit"] == pytest.approx(later - 2, abs=0.05)  # at the strike
    assert len(p["breakevens"]) == 2 and not p["unbounded_loss"]


def test_templates_and_validation() -> None:
    legs = E.template_legs("iron_condor", [80, 90, 110, 120], [date(2026, 12, 1)], qty=2)
    assert [(x["right"], x["strike"], x["qty"]) for x in legs] == [
        ("put", 80, 2), ("put", 90, -2), ("call", 110, -2), ("call", 120, 2)]  # fmt: skip
    short = E.template_legs("straddle", [100], [date(2026, 12, 1)], direction="short")
    assert all(x["qty"] == -1 for x in short)
    cal = E.template_legs("put_calendar", [100], [date(2026, 12, 1), date(2027, 1, 1)])
    assert [x["expiry"].month for x in cal] == [12, 1]
    bad = [("nope", [100], 1), ("bull_call_spread", [110, 100], 1), ("straddle", [100, 110], 1),
           ("call_calendar", [100], 1)]  # fmt: skip
    for name, ks, n in bad:
        with pytest.raises(E.InvalidStrategy):
            E.template_legs(name, ks, [date(2026, 12, 1)] * n)
    with pytest.raises(E.InvalidStrategy):
        E.template_legs("long_call", [100], [date(2026, 12, 1)], qty=0)
    for legs in ([opt(0.5, 1, "call", 100)], [opt(1, 1, "call", 100, mult=0)],
                 [opt(1, 1, "call", 100, T=0)], [opt(1, 1, "call", 100)] * 9,
                 [opt(1, -1, "call", 100)]):  # fmt: skip
        with pytest.raises(E.InvalidStrategy):
            E.validate(legs)


def test_greeks_aggregate_and_scenarios_reprice() -> None:
    a = (100, 100, 0.25, 0.05, 0, 0.3)
    c, p = bsm.price(*a, "call").price, bsm.price(*a, "put").price
    legs = [opt(2, c, "call", 100, mult=10), opt(2, p, "put", 100, mult=10),
            E.Leg("underlying", -5, 100.0)]  # fmt: skip
    g = E.greeks(legs, 100)
    gc, gp = bsm.greeks(*a, "call"), bsm.greeks(*a, "put")
    assert g["delta_units"] == pytest.approx(20 * (gc["delta"] + gp["delta"]) - 5)
    assert g["vega_per_vol_point"] == pytest.approx(20 * (gc["vega_pct"] + gp["vega_pct"]))
    assert g["theta_per_day"] == pytest.approx(20 * (gc["theta_day"] + gp["theta_day"]))
    out = E.analyze(legs, 100)
    assert out["pnl_now_at_model"] == pytest.approx(0, abs=1e-9)  # entered at model prices
    sc = out["scenarios"]
    i0 = sc["spot_shocks"].index(0.0)
    row0 = next(r for r in sc["rows"] if r["day"] == 0 and r["vol_shift"] == 0)
    assert row0["pnl"][i0] == pytest.approx(0, abs=1e-9)
    up = next(r for r in sc["rows"] if r["day"] == 0 and r["vol_shift"] > 0)
    assert up["pnl"][i0] > 0  # long straddle gains from higher volatility
    last = next(r for r in sc["rows"] if r["day"] == sc["days"][-1] and r["vol_shift"] == 0)
    j = sc["spot_shocks"].index(0.2)
    T1 = 0.25 - sc["days"][-1] / 365  # the last row is the expiry day (rounded down)
    straddle_120 = (bsm.price(120, 100, T1, 0.05, 0, 0.3, "call").price
                    + bsm.price(120, 100, T1, 0.05, 0, 0.3, "put").price)  # fmt: skip
    assert last["pnl"][j] == pytest.approx(20 * (straddle_120 - c - p) - 5 * 20, rel=1e-9)
    no_vol = E.analyze([opt(1, 5, "call", 100, sigma=None)], 100)
    assert no_vol["greeks"] is None and no_vol["expiry"]["breakevens"] == [105.0]
    assert no_vol["chart"]["today"] is None and "volatility" in no_vol["chart"]["today_reason"]


# ---------- stored chain: executable prices and TSE constraints ----------

STRIKES = (29000, 30000, 31000, 32000)
SPREAD = 0.02


@pytest.fixture
def chain(session, seeded):
    d = NOW.date()
    rates.store(session, [rates._point("IRR-TBILL", "IRR", "market", d, d + timedelta(days=n), R,
                                       "test", NOW, {}) for n in (10, 400)])  # fmt: skip
    t = V.years(Instrument(expiry_date=date(2026, 11, 18), quote_currency="IRR"), NOW)
    rows = []
    for k in STRIKES:
        c = bsm.price(31000, k, t, R, 0, SIGMA, "call").price
        p = bsm.price(31000, k, t, R, 0, SIGMA, "put").price
        rows.append(row(strike=k, insCode_C=f"C{k}", insCode_P=f"P{k}",
                        pMeDem_C=round(c * (1 - SPREAD)), pMeOf_C=round(c * (1 + SPREAD)),
                        qTitMeDem_C=10, qTitMeOf_C=5, pDrCotVal_C=round(c),
                        pMeDem_P=round(p * (1 - SPREAD)), pMeOf_P=round(p * (1 + SPREAD)),
                        qTitMeDem_P=10, qTitMeOf_P=5, pDrCotVal_P=round(p)))  # fmt: skip
    T.sync(session, fake_feed(rows, []), now=NOW)
    return {k: session.scalar(select(Instrument).where(Instrument.external_id == k))
            for k in [f"{r}{s}" for s in STRIKES for r in "CP"]}  # fmt: skip


def bands(under=(30000.0, 32000.0), opt_band=(1.0, 100000.0), fail=False):
    def get(path: str):
        if fail:
            raise ConnectionError("unreachable")
        lo, hi = under if path.endswith("TEST-0001") else opt_band
        return {"instrumentInfo": {"staticThreshold": {"psGelStaMin": lo, "psGelStaMax": hi}}}

    return get


AT = NOW + timedelta(minutes=5)
EXP = [date(2026, 11, 18)]


def test_executable_entry_prices_and_disclosed_status(session, seeded, chain) -> None:
    u = seeded["foolad"]
    legs = M.build(session, u, "bull_call_spread", [30000, 32000], EXP)
    assert [x["instrument_id"] for x in legs] == [chain["C30000"].id, chain["C32000"].id]
    r = M.analyze(session, u, legs, AT)
    v = r["value"]
    buy, sell = v["legs"]
    assert buy["entry"] == buy["quotes"]["ask"] and buy["entry_basis"] == "ask"
    assert sell["entry"] == sell["quotes"]["bid"] and sell["entry_basis"] == "bid"
    assert v["premium"]["net_option_premium"] == -(buy["entry"] - sell["entry"]) * 1000
    assert r["status"] == "indicative" and v["expiry"]["max_profit"] == pytest.approx(
        2000 * 1000 + v["premium"]["net_option_premium"]
    )
    assert any("commissions not modelled" in w for w in r["warnings"])
    assert any("exercise style" in a for a in r["assumptions"])
    assert v["limits"]["checked"] is False  # no getter: bands not fetched
    assert v["pnl_now_at_model"] < 0  # crossing the spread costs money at entry
    mid = M.analyze(session, u, legs, AT, basis="mid", option_fee_bps=10)["value"]
    assert mid["legs"][0]["entry"] == mid["legs"][0]["quotes"]["mid"]
    assert mid["premium"]["fees"] > 0 and mid["premium"]["entry_cost"] == pytest.approx(
        -mid["premium"]["net_option_premium"] + mid["premium"]["fees"]
    )


def test_missing_quote_size_and_venue_constraints(session, seeded, chain) -> None:
    u = seeded["foolad"]
    snap = V.latest_snapshots(session, [chain["C32000"].id], AT)[chain["C32000"].id]
    snap.ask = None
    session.commit()
    buy_missing = [{"instrument_id": chain["C32000"].id, "kind": "option", "qty": 1}]
    r = M.analyze(session, u, buy_missing, AT)
    assert r["status"] == "unavailable" and "no ask (to buy)" in r["reason"]
    assert "premium" not in r["value"]  # never priced silently at the midpoint
    expiring = [{"instrument_id": chain["C30000"].id, "kind": "option", "qty": 1}]
    late = M.analyze(session, u, expiring, datetime(2026, 11, 18, 10, 0, tzinfo=UTC))
    assert late["status"] == "unavailable" and "intrinsic value only" in late["reason"]
    big = M.analyze(session, u, [{"instrument_id": chain["C30000"].id, "kind": "option",
                                  "qty": 20}], AT)  # fmt: skip
    assert any("exceed the 5 shown" in w for w in big["warnings"])
    cc = M.build(session, u, "covered_call", [31000], EXP, qty=2)
    assert cc[0] == {"instrument_id": u.id, "kind": "underlying", "qty": 2000}
    out = M.analyze(session, u, cc, AT)["value"]
    assert out["legs"][0]["fee"] > 0 and out["legs"][0]["entry"] == 31000
    with pytest.raises(E.InvalidStrategy, match="not allowed"):
        M.analyze(session, u, M.build(session, u, "covered_call", [31000], EXP,
                                      direction="short"), AT)  # fmt: skip
    with pytest.raises(E.InvalidStrategy, match="no listed contract"):
        M.build(session, u, "bull_call_spread", [30000, 33000], EXP)
    with pytest.raises(E.InvalidStrategy, match="not an option"):
        M.analyze(session, u, [{"instrument_id": seeded["btc_kraken"].id, "kind": "option",
                                "qty": 1}], AT)  # fmt: skip


def test_daily_price_band_counts_sessions(session, seeded, chain) -> None:
    u = seeded["foolad"]
    legs = M.build(session, u, "straddle", [31000], EXP)
    lim = M.analyze(session, u, legs, AT, get=bands())["value"]["limits"]
    assert lim["checked"] and lim["band_pct"] == pytest.approx(1000 / 31000)
    sessions = dict(zip(E.SPOT_SHOCKS, lim["sessions_needed_per_shock"], strict=True))
    assert sessions[0.0] == 0 and sessions[0.02] == 1 and sessions[0.1] == 4
    assert all(o["entry_within_band"] for o in lim["options"].values())
    tight = M.analyze(session, u, legs, AT, get=bands(opt_band=(1.0, 10.0)))
    assert any("outside today's band" in w for w in tight["warnings"])
    at_limit = M.analyze(session, u, legs, AT, get=bands(under=(29000.0, 31000.0)))
    assert any("daily price limit" in w for w in at_limit["warnings"])
    down = M.analyze(session, u, legs, AT, get=bands(fail=True))["value"]["limits"]
    assert down["checked"] is False and "unreachable" in down["reason"]


# ---------- API ----------


def test_strategy_api(client, session, seeded, chain) -> None:
    assert len(client.get("/api/strategies/templates").json()) == len(E.TEMPLATES)
    calc = client.post("/api/strategies/analyze", json={
        "spot": 100, "rate": 0.05, "legs": [
            {"kind": "option", "qty": 1, "entry": 6, "right": "call", "strike": 100,
             "years": 0.25, "sigma": 0.3},
            {"kind": "option", "qty": -1, "entry": 2, "right": "call", "strike": 110,
             "years": 0.25, "sigma": 0.3}]}).json()  # fmt: skip
    assert calc["status"] == "valid" and calc["value"]["expiry"]["breakevens"] == [104.0]
    bad = {
        "spot": 100,
        "rate": 0.05,
        "legs": [
            {"kind": "option", "qty": 0.5, "entry": 1, "right": "call", "strike": 100, "years": 1}
        ],
    }
    assert client.post("/api/strategies/analyze", json=bad).status_code == 422
    app.dependency_overrides[tsetmc_get_or_none] = lambda: bands()
    u = seeded["foolad"].id
    body = {"template": "iron_condor", "strikes": list(STRIKES), "expiries": ["2026-11-18"],
            "as_of": AT.isoformat()}  # fmt: skip
    out = client.post(f"/api/instruments/{u}/strategies", json=body).json()
    assert out["status"] == "indicative" and out["value"]["template"]["name"] == "iron_condor"
    assert out["value"]["limits"]["checked"] and len(out["value"]["legs"]) == 4
    off = client.post(f"/api/instruments/{u}/strategies", json=body | {"check_limits": False})
    assert off.json()["value"]["limits"]["checked"] is False
    both = body | {"legs": [{"instrument_id": chain["C30000"].id, "qty": 1}]}
    assert client.post(f"/api/instruments/{u}/strategies", json=both).status_code == 422
    opt_id = chain["C30000"].id
    assert client.post(f"/api/instruments/{opt_id}/strategies", json=body).status_code == 422
    missing = body | {"strikes": [1, 2, 3, 4]}
    assert client.post(f"/api/instruments/{u}/strategies", json=missing).status_code == 422
