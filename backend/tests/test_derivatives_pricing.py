"""Q-2: Black-Scholes-Merton prices, bounds, parity, Greeks (vs finite differences), implied
volatility, contract-aware model selection and valuation of stored contracts. Known values from
Hull (Options, Futures and Other Derivatives) and Haug (Option Pricing Formulas); market data
is SYNTHETIC."""

import itertools
import math
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.agents.evidence import quant_pack
from app.derivatives import bsm, rates
from app.derivatives import tse_options as T
from app.derivatives import valuation as V
from app.derivatives.iv import implied_vol
from app.derivatives.selection import Terms
from app.derivatives.selection import select as select_model
from app.models import Bar, Instrument
from tests.test_derivatives_foundation import fake_feed, row

GRID = list(
    itertools.product(
        (70.0, 100.0, 130.0),
        (100.0,),
        (0.02, 0.5, 3.0),
        (0.0, 0.3),
        (0.0, 0.05),
        (0.05, 0.3, 1.2),
        ("call", "put"),
    )
)


# ---------- prices, bounds, parity ----------


def test_known_values() -> None:
    assert bsm.price(42, 40, 0.5, 0.1, 0, 0.2, "call").price == pytest.approx(4.7594, abs=1e-4)
    assert bsm.price(42, 40, 0.5, 0.1, 0, 0.2, "put").price == pytest.approx(0.8086, abs=1e-4)
    assert bsm.price(60, 65, 0.25, 0.08, 0, 0.3, "call").price == pytest.approx(2.1334, abs=1e-4)
    assert bsm.price(100, 95, 0.5, 0.1, 0.05, 0.2, "put").price == pytest.approx(2.4648, abs=1e-4)


def test_parity_bounds_and_finite_everywhere() -> None:
    for S, K, t, r, q, s, right in GRID:
        p = bsm.price(S, K, t, r, q, s, right)
        assert math.isfinite(p.price) and p.lower_bound - 1e-12 <= p.price <= p.upper_bound + 1e-12
        if right == "call":
            put = bsm.price(S, K, t, r, q, s, "put").price
            assert bsm.parity_gap(p.price, put, S, K, t, r, q) == pytest.approx(0, abs=1e-9)
    for S in (1e-6, 1e6):  # very low / high underlying prices stay finite and bounded
        assert math.isfinite(bsm.price(S, 100, 0.5, 0.05, 0, 0.3, "call").price)


def test_monotonicity_under_the_right_conditions() -> None:
    base = dict(S=100, K=100, T=0.5, r=0.05, q=0.02, s=0.3)

    def p(right, **kw):
        a = base | kw
        return bsm.price(a["S"], a["K"], a["T"], a["r"], a["q"], a["s"], right).price

    for lo, hi in ((90, 110),):
        assert p("call", S=lo) < p("call", S=hi) and p("put", S=lo) > p("put", S=hi)
        assert p("call", K=lo) > p("call", K=hi) and p("put", K=lo) < p("put", K=hi)
    assert p("call", s=0.2) < p("call", s=0.4) and p("put", s=0.2) < p("put", s=0.4)
    assert p("call", r=0.01) < p("call", r=0.1) and p("put", r=0.01) > p("put", r=0.1)
    assert p("call", q=0.0) > p("call", q=0.05) and p("put", q=0.0) < p("put", q=0.05)
    assert p("call", q=0.0, T=0.25) < p("call", q=0.0, T=1.0)  # no dividends: calls gain time
    # A deep in-the-money European put under a high rate LOSES value with more time: time
    # monotonicity is not universal, so it is not imposed.
    assert p("put", S=20, r=0.3, q=0.0, T=1.0) < p("put", S=20, r=0.3, q=0.0, T=0.25)


def test_degenerate_and_invalid_inputs() -> None:
    e = bsm.price(110, 100, 0, 0.05, 0, 0.3, "call")
    assert (e.price, e.regime) == (10, "expired")
    g = bsm.greeks(110, 100, 0, 0.05, 0, 0.3, "call")
    assert g["delta"] == 1 and g["gamma"] is None and g["defined"] is False
    z = bsm.price(110, 100, 1, 0.05, 0, 0, "put")
    assert z.regime == "zero_vol" and z.price == 0  # forward ITM call side: put worthless
    assert bsm.price(90, 100, 1, 0.2, 0, 0, "call").price == pytest.approx(
        max(90 - 100 * math.exp(-0.2), 0)
    )
    for bad in [
        dict(S=0),
        dict(K=-1),
        dict(T=-1),
        dict(s=-0.1),
        dict(r=math.nan),
        dict(s=11),
        dict(right="straddle"),
    ]:
        a = dict(S=100, K=100, T=1, r=0.05, q=0, s=0.2, right="call") | bad
        with pytest.raises(bsm.InvalidInput):
            bsm.price(a["S"], a["K"], a["T"], a["r"], a["q"], a["s"], a["right"])


# ---------- Greeks ----------

FD = {
    "delta": ("S", "price", 1),
    "gamma": ("S", "price", 2),
    "vega": ("s", "price", 1),
    "rho": ("r", "price", 1),
    "epsilon": ("q", "price", 1),
    "vanna": ("s", "delta", 1),
    "volga": ("s", "vega", 1),
    "charm": ("T", "delta", 1),
    "speed": ("S", "gamma", 1),
    "zomma": ("s", "gamma", 1),
    "color": ("T", "gamma", 1),
    "veta": ("T", "vega", 1),
    "vera": ("s", "rho", 1),
}


@pytest.mark.parametrize("S, K, t, r, q, s, right", GRID[::3])
def test_greeks_match_finite_differences(S, K, t, r, q, s, right) -> None:
    a = dict(S=S, T=t, r=r, q=q, s=s)
    g = bsm.greeks(S, K, t, r, q, s, right)

    def f(what: str, **kw) -> float:
        b = a | kw
        if what == "price":
            return bsm.price(b["S"], K, b["T"], b["r"], b["q"], b["s"], right).price
        return bsm.greeks(b["S"], K, b["T"], b["r"], b["q"], b["s"], right)[what]

    for name, (var, of, order) in FD.items():
        # central differences: O(h^2) truncation vs O(eps/h^order) rounding
        h = {"S": (1e-3 if order == 2 else 1e-5) * S, "T": min(1e-6, t / 1000)}.get(var, 1e-6)
        up, dn = f(of, **{var: a[var] + h}), f(of, **{var: a[var] - h})
        num = (up - 2 * f(of) + dn) / h**2 if order == 2 else (up - dn) / (2 * h)
        scale = max(abs(num), abs(g[name]), 1e-6 * S)
        assert abs(g[name] - num) <= 2e-3 * scale + 1e-7, (name, g[name], num)
    assert g["theta"] == pytest.approx(
        -(f("price", T=t + 1e-5) - f("price", T=t - 1e-5)) / 2e-5, rel=2e-3, abs=1e-6
    )
    assert g["vega_pct"] == pytest.approx(g["vega"] / 100)
    assert g["theta_day"] == pytest.approx(g["theta"] / 365)


# ---------- implied volatility ----------


def test_iv_recovers_volatility_and_reports_unsolvable_prices() -> None:
    solved = 0
    for S, K, t, r, q, s, right in GRID:
        px = bsm.price(S, K, t, r, q, s, right).price
        res = implied_vol(px, S, K, t, r, q, right)
        if res["status"] == "converged":
            solved += 1
            assert res["iv"] == pytest.approx(s, abs=1e-7) and abs(res["residual"]) < 1e-8
            assert res["iterations"] > 0 and res["method"] == "brent"
        else:  # only prices indistinguishable from their lower bound (or zero) may fail
            assert res["status"] in ("no_extrinsic_value", "invalid_input") and res["iv"] is None
            lo = bsm.bounds(S, K, t, r, q, right)[0]
            assert px - lo <= 1e-6 * S, (S, t, s, right, px - lo)  # no real time value
    assert solved > 100
    lo, hi = bsm.bounds(100, 90, 0.5, 0.05, 0, "call")
    assert implied_vol(lo - 1, 100, 90, 0.5, 0.05, 0, "call")["status"] == "below_lower_bound"
    assert implied_vol(hi + 1, 100, 90, 0.5, 0.05, 0, "call")["status"] == "above_upper_bound"
    assert implied_vol(lo, 100, 90, 0.5, 0.05, 0, "call")["status"] == "no_extrinsic_value"
    assert implied_vol(5, 100, 90, 0, 0.05, 0, "call")["status"] == "expired"
    assert implied_vol(math.nan, 100, 90, 0.5, 0.05, 0, "call")["status"] == "invalid_input"
    wild = implied_vol(
        bsm.price(100, 100, 0.5, 0.05, 0, 4.0, "call").price, 100, 100, 0.5, 0.05, 0, "call"
    )
    assert wild["iv"] == pytest.approx(4.0, abs=1e-6) and "implausible_level" in wild["flags"]


# ---------- model selection ----------


def terms(**kw) -> Terms:
    base = dict(
        instrument_type="option",
        right="call",
        strike=100.0,
        expiry=date(2026, 12, 1),
        multiplier=1000.0,
        exercise_style="european",
        exercise_verified=True,
        settlement="physical",
        underlying_type="stock",
        dividends="none_expected",
    )
    return Terms(**base | kw)


TODAY = date(2026, 10, 25)


def test_model_selection_is_contract_aware_and_deterministic() -> None:
    s = select_model(terms(), TODAY)
    assert (s.model, s.status) == ("black-scholes-merton", "valid")
    assert select_model(terms(), TODAY) == s  # same inputs, same decision
    tse = select_model(terms(exercise_verified=False, settlement=None, dividends="unknown"), TODAY)
    assert tse.status == "indicative" and len(tse.assumptions) == 3
    am_put = select_model(terms(exercise_style="american", right="put"), TODAY)
    assert (am_put.model, am_put.status) == ("crr-tree", "valid")
    assert am_put.rejected[0]["model"] == "black-scholes-merton"
    am_call = select_model(terms(exercise_style="american"), TODAY)
    assert am_call.model == "black-scholes-merton" and "never optimal" in am_call.reasons[0]
    am_div = select_model(terms(exercise_style="american", dividends="known"), TODAY)
    assert am_div.model == "crr-tree"
    fut = select_model(terms(underlying_type="future", dividends="unknown"), TODAY)
    assert (fut.model, fut.status, fut.carry) == ("black-76", "valid", "futures")
    assert fut.rejected[0]["model"] == "black-scholes-merton"  # no dividend caveat on futures
    fut_am = select_model(terms(underlying_type="future", exercise_style="american"), TODAY)
    assert (fut_am.model, fut_am.carry) == ("crr-tree", "futures")
    assert select_model(terms(exercise_style=None), TODAY).status == "unavailable"
    assert select_model(terms(expiry=date(2026, 10, 1)), TODAY).reasons[0].startswith("expired")
    assert "strike" in select_model(terms(strike=None), TODAY).reasons[0]
    assert select_model(terms(instrument_type="stock"), TODAY).status == "unavailable"


# ---------- valuation of stored contracts ----------

NOW = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)
SIGMA, R = 0.45, 0.30


def market(session, seeded, spread: float = 0.02, put_shift: float = 0.0, curve: bool = True):
    """Store a rate curve and one call/put pair whose quotes are BSM prices at SIGMA."""
    if curve:
        d = NOW.date()
        rates.store(
            session,
            [
                rates._point(
                    "IRR-TBILL", "IRR", "market", d, d + timedelta(days=n), R, "test", NOW, {}
                )
                for n in (10, 400)
            ],
        )
    probe = Instrument(expiry_date=date(2026, 11, 18), quote_currency="IRR")
    t = V.years(probe, NOW)
    c = bsm.price(31000, 30000, t, R, 0, SIGMA, "call").price
    p = bsm.price(31000, 30000, t, R, 0, SIGMA, "put").price + put_shift
    q = row(
        pMeDem_C=c * (1 - spread),
        pMeOf_C=c * (1 + spread),
        pDrCotVal_C=c,
        pMeDem_P=p * (1 - spread),
        pMeOf_P=p * (1 + spread),
        pDrCotVal_P=p,
        qTotTran5J_P=10,
    )
    T.sync(session, fake_feed([q], []), now=NOW)
    get = lambda ext: session.scalar(select(Instrument).where(Instrument.external_id == ext))  # noqa: E731
    return get("C1"), get("P1"), t


def test_valuation_recovers_iv_and_scales_greeks(session, seeded) -> None:
    call, _, t = market(session, seeded)
    r = V.value(session, call, NOW + timedelta(minutes=5)).to_dict()
    v = r["value"]
    assert r["status"] == "indicative" and r["model"] == "black-scholes-merton"
    assert v["iv"]["mid"]["iv"] == pytest.approx(SIGMA, abs=2e-3)
    assert v["iv"]["bid"]["iv"] < v["iv"]["mid"]["iv"] < v["iv"]["ask"]["iv"]
    g, per = v["greeks"], v["greeks_per_contract"]
    assert per["delta"] == pytest.approx(g["delta"] * 1000)
    assert per["vega_pct"] == pytest.approx(g["vega"] / 100 * 1000)
    assert v["rate_cc"] == pytest.approx(R) and v["dividend_yield"] == 0
    kinds = {i["name"]: i["kind"] for i in r["inputs"]}
    assert kinds["dividend_yield"] == "convention" and kinds["rate_cc"] == "derived"
    assert all(c["passed"] for c in r["checks"])
    fixed = V.value(session, call, NOW + timedelta(minutes=5), sigma=0.6).to_dict()
    assert fixed["value"]["sigma"] == 0.6 and "supplied by the caller" in fixed["assumptions"][-1]


def test_valuation_refuses_without_inputs(session, seeded) -> None:
    call, _, _ = market(session, seeded, curve=False)
    r = V.value(session, call, NOW + timedelta(minutes=5))
    assert r.status == "unavailable" and "no rate curve" in r.reason
    assert V.value(session, call, NOW - timedelta(hours=1)).status == "unavailable"  # before snap
    late = V.value(session, call, datetime(2026, 12, 1, tzinfo=UTC))
    assert late.status == "unavailable" and "expired" in late.reason
    assert V.value(session, call, NOW + timedelta(minutes=5), user_rate=True).status == (
        "unavailable"
    )  # no user override set: never substituted


def test_locked_underlying_and_parity_discrepancy(session, seeded) -> None:
    call, put, _ = market(session, seeded, spread=0.01, put_shift=2000)
    session.add(
        Bar(
            instrument_id=seeded["foolad"].id,
            timeframe="1d",
            ts=NOW - timedelta(hours=2),
            open=31000,
            high=31000,
            low=31000,
            close=31000,
            volume=1e6,
            source="test",
            retrieved_at=NOW,
        )
    )
    session.commit()
    r = V.value(session, call, NOW + timedelta(minutes=5))
    assert any("one price" in w for w in r.warnings)
    ch = V.chain(session, seeded["foolad"], NOW + timedelta(minutes=5))
    (p,) = ch["parity"]
    assert p["consistent"] is False and p["gap_beyond_costs"] > 0  # put 2,000 too expensive
    assert ch["atm"][0]["strike"] == 30000 and ch["status_counts"] == {"indicative": 2}


def test_api_valuation_and_calculator(client, session, seeded) -> None:
    call, _, _ = market(session, seeded)
    one = client.get(f"/api/instruments/{call.id}/options/valuation").json()
    assert one["model"] == "black-scholes-merton" and one["value"]["iv"]["mid"]["status"] == (
        "converged"
    )
    ch = client.get(f"/api/instruments/{seeded['foolad'].id}/options/valuation").json()
    assert len(ch["contracts"]) == 2 and ch["parity"][0]["consistent"] is True
    assert (
        client.get(
            f"/api/instruments/{call.id}/options/valuation", params={"sigma": 20}
        ).status_code
        == 422
    )
    body = {
        "spot": 42,
        "strike": 40,
        "years": 0.5,
        "rate": 0.1,
        "sigma": 0.2,
        "right": "call",
        "market_price": 4.7594,
    }
    out = client.post("/api/derivatives/bsm", json=body).json()
    assert out["status"] == "valid" and out["value"]["price"] == pytest.approx(4.7594, abs=1e-4)
    assert out["value"]["implied_vol"]["iv"] == pytest.approx(0.2, abs=1e-4)
    bad = client.post("/api/derivatives/bsm", json=body | {"market_price": 50, "sigma": None})
    assert bad.json()["status"] == "analysis_incomplete"
    assert (
        client.post(
            "/api/derivatives/bsm", json=body | {"sigma": None, "market_price": None}
        ).status_code
        == 422
    )


def test_quant_pack_summarises_options_without_the_chain(session, seeded) -> None:
    market(session, seeded)
    p = quant_pack(session, seeded["foolad"])
    item, vol = [e.statement for e in p.items if e.source == "calc:options"]
    assert vol.startswith("Option volatility") and "SVI fits" in vol
    assert "2 live contracts" in item and "not forecasts" in item and "parity" in item
    assert "black-scholes-merton" in item and "If American, puts would be worth" in item
    assert len(item) < 700
