"""Q-4: Black-76, CRR and trinomial lattices (American exercise, cash dividends), seeded Monte
Carlo with variance reduction, model selection by contract terms, and valuation of stored
contracts with the selected engine. Known values: Haug (Option Pricing Formulas), Hull
(Options, Futures and Other Derivatives), Longstaff & Schwartz (2001) Table 1. Market data is
SYNTHETIC."""

import math
from datetime import timedelta

import pytest
from scipy.special import ndtr

from app.derivatives import black76, bsm, trees
from app.derivatives import montecarlo as mc
from app.derivatives import valuation as V
from app.derivatives.iv import implied_vol, implied_vol_lattice
from app.models import Instrument, InstrumentType
from tests.test_derivatives_pricing import NOW, SIGMA, R, market

# ---------- Black-76 ----------


def test_black76_known_values_parity_and_greeks() -> None:
    # Haug: F = K = 19, T = 0.75, r = 10%, sigma = 28% -> call = put = 1.7011
    assert black76.price(19, 19, 0.75, 0.1, 0.28, "call").price == pytest.approx(1.7011, abs=1e-4)
    assert black76.price(19, 19, 0.75, 0.1, 0.28, "put").price == pytest.approx(1.7011, abs=1e-4)
    # Hull: European put on futures, F = K = 20, r = 9%, T = 4 months, sigma = 25% -> 1.12
    assert black76.price(20, 20, 4 / 12, 0.09, 0.25, "put").price == pytest.approx(1.12, abs=5e-3)
    for F, K in ((80, 100), (100, 100), (125, 100)):
        c = black76.price(F, K, 0.5, 0.06, 0.3, "call").price
        p = black76.price(F, K, 0.5, 0.06, 0.3, "put").price
        assert black76.parity_gap(c, p, F, K, 0.5, 0.06) == pytest.approx(0, abs=1e-10)
    g = black76.greeks(105, 100, 0.5, 0.06, 0.3, "call")
    v = black76.price(105, 100, 0.5, 0.06, 0.3, "call").price
    assert g["rho"] == pytest.approx(-0.5 * v, rel=1e-10)  # F held fixed: dV/dr = -T V
    h = 1e-4
    fd = (
        black76.price(105 + h, 100, 0.5, 0.06, 0.3, "call").price
        - black76.price(105 - h, 100, 0.5, 0.06, 0.3, "call").price
    ) / (2 * h)
    assert g["delta"] == pytest.approx(fd, rel=1e-6) and g["epsilon"] is None
    px = black76.price(105, 100, 0.5, 0.06, 0.3, "put").price  # IV through BSM with q = r
    assert implied_vol(px, 105, 100, 0.5, 0.06, 0.06, "put")["iv"] == pytest.approx(0.3)


# ---------- lattices ----------

LS = [  # Longstaff & Schwartz (2001) Table 1: K = 40, r = 6%; finite-difference American put
    (36, 0.2, 1, 4.478),
    (36, 0.2, 2, 4.840),
    (36, 0.4, 1, 7.101),
    (36, 0.4, 2, 8.508),
    (38, 0.2, 1, 3.250),
    (40, 0.2, 1, 2.314),
    (44, 0.2, 1, 1.110),
]


@pytest.mark.parametrize(("S", "s", "T", "ref"), LS)
def test_american_put_matches_published_values(S, s, T, ref) -> None:
    crr = trees.price(S, 40, T, 0.06, 0, s, "put", steps=1000, greeks=False)
    tri = trees.price(S, 40, T, 0.06, 0, s, "put", steps=600, method="trinomial", greeks=False)
    # the published values have 3 decimals from a finite-difference grid: allow 0.01; the two
    # independent lattices must agree much more closely
    assert crr["price"] == pytest.approx(ref, abs=0.01)
    assert tri["price"] == pytest.approx(crr["price"], abs=2e-3)
    assert crr["early_exercise_premium"] > 0 and crr["price"] >= 40 - S
    assert crr["error_estimate"] < 5e-3
    b = crr["exercise_boundary"]
    assert b and all(x["stock_price"] < 40 for x in b)
    later = [x["stock_price"] for x in b]  # the put's critical price rises toward K at expiry
    assert later[-1] > later[0]


def test_european_lattices_converge_to_bsm_with_reported_error() -> None:
    a = (100, 100, 1, 0.05, 0.02, 0.3)
    exact = bsm.price(*a, "call").price
    for method in trees.METHODS:
        errs = [
            abs(trees.price(*a, "call", style="european", steps=n, method=method)["price"] - exact)
            for n in (50, 200, 800)
        ]
        assert errs[0] > errs[1] > errs[2] and errs[2] < 5e-3  # first-order convergence
        r = trees.price(*a, "call", style="european", steps=800, method=method)
        assert r["lattice_error_european"] == pytest.approx(r["price"] - exact)
        assert r["early_exercise_premium"] == 0
    g, gb = trees.price(*a, "put", style="european", steps=1000)["greeks"], bsm.greeks(*a, "put")
    for k, tol in (("delta", 1e-3), ("gamma", 1e-3), ("theta", 0.05), ("vega", 0.1), ("rho", 0.1)):
        assert g[k] == pytest.approx(gb[k], abs=tol), k


def test_american_call_and_cash_dividends() -> None:
    # no dividends: early exercise of a call is never optimal
    c = trees.price(100, 100, 1, 0.05, 0, 0.3, "call", steps=500)
    assert abs(c["early_exercise_premium"]) < 1e-9 and not c["exercise_boundary"]
    # a cash dividend just before expiry: European = BSM on the escrowed spot; American exercises
    # only immediately before the ex-date
    d = trees.price(100, 95, 0.5, 0.05, 0, 0.25, "call", dividends=[(0.4, 5)], steps=1000)
    s_star = 100 - 5 * math.exp(-0.05 * 0.4)
    assert d["escrowed_spot"] == pytest.approx(s_star)
    assert d["european_analytic"] == pytest.approx(
        bsm.price(s_star, 95, 0.5, 0.05, 0, 0.25, "call").price
    )
    assert abs(d["lattice_error_european"]) < 2e-3
    assert d["early_exercise_premium"] > 1.0
    assert {round(x["t_years"], 2) for x in d["exercise_boundary"]} == {0.4}
    # dividends after expiry are ignored; invalid inputs are refused
    later = trees.price(100, 95, 0.5, 0.05, 0, 0.25, "call", dividends=[(0.8, 5)], steps=200)
    assert later["dividends"] == [] and later["escrowed_spot"] == 100
    for kw in ({"dividends": [(0.1, 150)]}, {"steps": 5}, {"method": "pde"}, {"style": "bermudan"}):
        with pytest.raises(bsm.InvalidInput):
            trees.price(100, 95, 0.5, 0.05, 0, 0.25, "call", **kw)
    with pytest.raises(bsm.InvalidInput):  # drift too large for the step: p outside (0, 1)
        trees.price(100, 95, 10, 3.0, 0, 0.05, "call", steps=10)
    assert trees.price(110, 100, 0, 0.05, 0, 0.3, "put")["price"] == 0  # expired: intrinsic


def test_american_implied_vol_inverts_the_lattice() -> None:
    px = trees.price(36, 40, 1, 0.06, 0, 0.3, "put", steps=200, greeks=False)["price"]
    r = implied_vol_lattice(px, 36, 40, 1, 0.06, 0, "put")
    assert r["status"] == "converged" and r["iv"] == pytest.approx(0.3, abs=1e-5)
    assert implied_vol_lattice(3.9, 36, 40, 1, 0.06, 0, "put")["status"] == "below_lower_bound"
    assert implied_vol_lattice(4.0, 36, 40, 1, 0.06, 0, "put")["status"] == "no_extrinsic_value"
    assert implied_vol_lattice(41, 36, 40, 1, 0.06, 0, "put")["status"] == "above_upper_bound"
    # a European IV of an American price overstates volatility
    assert implied_vol(px, 36, 40, 1, 0.06, 0, "put")["iv"] > 0.3


# ---------- Monte Carlo ----------


def test_monte_carlo_is_seeded_and_reports_variance_reduction() -> None:
    a = (100, 100, 1, 0.05, 0.02, 0.3, "call")
    exact = bsm.price(*a).price
    one = mc.simulate(*a, seed=7, reduction="none")
    assert one == mc.simulate(*a, seed=7, reduction="none")  # reproducible
    assert one["price"] != mc.simulate(*a, seed=8, reduction="none")["price"]
    se = {}
    for red in mc.REDUCTIONS:
        r = mc.simulate(*a, seed=11, reduction=red)
        assert r["ci95"][0] <= exact <= r["ci95"][1] and abs(r["analytic"]["z"]) < 3
        se[red] = r["se"]
        factor = r["variance_reduction_factor"]
        assert factor == pytest.approx((r["plain"]["se"] / r["se"]) ** 2)
    assert se["none"] > se["antithetic"] > se["antithetic+control"]
    assert se["none"] > se["control"]
    assert mc.simulate(*a, seed=11, reduction="antithetic+control")["variance_reduction_factor"] > 5
    with pytest.raises(bsm.InvalidInput):
        mc.simulate(*a, seed=None)  # type: ignore[arg-type]
    with pytest.raises(bsm.InvalidInput):
        mc.simulate(*a, seed=1, payoff="asian", paths=1_000_000, steps=200)  # too much work


def test_asian_and_barrier_research_payoffs() -> None:
    # the geometric Asian closed form with one date is BSM
    assert mc.geometric_asian(100, 95, 1, 0.05, 0.01, 0.3, "put", 1) == pytest.approx(
        bsm.price(100, 95, 1, 0.05, 0.01, 0.3, "put").price
    )
    a = (100, 100, 1, 0.05, 0, 0.3, "call")
    cv = mc.simulate(*a, payoff="asian", steps=12, seed=1)
    plain = mc.simulate(*a, payoff="asian", steps=12, seed=2, paths=400_000, reduction="none")
    assert abs(cv["price"] - plain["price"]) < 4 * math.hypot(cv["se"], plain["se"])
    assert cv["variance_reduction_factor"] > 50  # geometric Asian control
    assert cv["price"] > mc.geometric_asian(*a, 12)  # arithmetic >= geometric average
    # knock-in + knock-out = vanilla on the same paths
    kw = dict(payoff="barrier", steps=50, seed=5, barrier=85.0, reduction="none")
    out = mc.simulate(*a, barrier_type="down-out", **kw)
    inn = mc.simulate(*a, barrier_type="down-in", **kw)
    van = mc.simulate(*a, seed=5, reduction="none", payoff="barrier", steps=50, barrier=1e-9,
                      barrier_type="down-out")  # fmt: skip
    assert out["price"] + inn["price"] == pytest.approx(van["price"], rel=1e-12)
    # continuous down-and-out call (Hull, H <= K) vs BGK-shifted discrete monitoring
    S, K, T, r, s, H = 100, 100, 1, 0.05, 0.3, 85
    lam = (r + s * s / 2) / (s * s)
    y = math.log(H * H / (S * K)) / (s * math.sqrt(T)) + lam * s * math.sqrt(T)
    c_di = S * (H / S) ** (2 * lam) * ndtr(y) - K * math.exp(-r * T) * (H / S) ** (
        2 * lam - 2
    ) * ndtr(y - s * math.sqrt(T))
    exact = bsm.price(S, K, T, r, 0, s, "call").price - c_di
    b = mc.simulate(S, K, T, r, 0, s, "call", payoff="barrier", steps=100, seed=3, barrier=H,
                    barrier_type="down-out", continuous=True)  # fmt: skip
    assert abs(b["price"] - exact) < 4 * b["se"]
    assert b["barrier"]["simulated_level"] > H  # moved toward the spot
    with pytest.raises(bsm.InvalidInput):
        mc.simulate(*a, payoff="barrier", seed=1, barrier=90.0, barrier_type="sideways")


# ---------- valuation with the selected engine ----------


def test_valuation_reports_american_premium_for_unverified_exercise(session, seeded) -> None:
    call, put, _ = market(session, seeded)
    v = V.value(session, put, NOW + timedelta(minutes=5)).to_dict()
    assert v["model"] == "black-scholes-merton"
    sens = v["value"]["exercise_sensitivity"]
    assert sens["american_premium"] > 0 and "unverified" in sens["note"]
    c = V.value(session, call, NOW + timedelta(minutes=5)).to_dict()["value"]
    assert abs(c["exercise_sensitivity"]["american_premium"]) < 1e-6  # q = 0: never exercised
    rows = V.chain(session, seeded["foolad"], NOW + timedelta(minutes=5))["contracts"]
    assert {r["right"]: r["american_premium"] > 0 for r in rows} == {"call": False, "put": True}


def test_american_and_futures_contracts_use_the_selected_engine(session, seeded) -> None:
    call, put, _ = market(session, seeded)
    put.exercise_style, put.terms_source = "american", "test: verified"
    session.commit()
    r = V.value(session, put, NOW + timedelta(minutes=5)).to_dict()
    v = r["value"]
    assert r["model"] == "crr-tree" and "exercise_sensitivity" not in v
    assert v["iv"]["mid"]["method"].startswith("brent on crr lattice")
    # quotes are European BSM prices: the lattice IV of the same price must be lower
    assert v["iv"]["mid"]["iv"] < SIGMA
    assert v["lattice"]["early_exercise_premium"] > 0 and v["theoretical"] >= v["intrinsic"]
    assert v["greeks"]["delta"] < 0 and v["greeks_per_contract"]["delta"] == pytest.approx(
        v["greeks"]["delta"] * 1000
    )
    # a futures underlying: Black-76 with carry q = r
    under = seeded["foolad"]
    under.instrument_type = InstrumentType.FUTURE
    session.commit()
    f = V.value(session, call, NOW + timedelta(minutes=5)).to_dict()
    assert f["model"] == "black-76" and f["value"]["dividend_yield"] == pytest.approx(R)
    names = {i["name"] for i in f["inputs"]}
    assert {"futures_price", "carry_q"} <= names
    F = f["value"]["spot"]
    mid = f["value"]["quotes"]["mid"]
    assert f["value"]["iv"]["mid"]["iv"] == pytest.approx(
        implied_vol(mid, F, 30000, f["value"]["T_years"], R, R, "call")["iv"]
    )
    assert f["value"]["greeks"]["epsilon"] is None
    assert isinstance(session.get(Instrument, call.id), Instrument)


# ---------- API ----------


def test_calculator_endpoints(client) -> None:
    b76 = client.post(
        "/api/derivatives/black76",
        json={"futures_price": 19, "strike": 19, "years": 0.75, "rate": 0.1, "sigma": 0.28,
              "right": "call", "market_price": 1.7011},
    ).json()  # fmt: skip
    assert b76["model"] == "black-76" and b76["value"]["price"] == pytest.approx(1.7011, abs=1e-4)
    assert b76["value"]["implied_vol"]["iv"] == pytest.approx(0.28, abs=1e-4)
    body = {"spot": 36, "strike": 40, "years": 1, "rate": 0.06, "sigma": 0.2, "right": "put",
            "steps": 1000}  # fmt: skip
    lat = client.post("/api/derivatives/lattice", json=body).json()
    assert lat["status"] == "valid" and lat["value"]["price"] == pytest.approx(4.478, abs=0.01)
    assert lat["value"]["exercise_boundary"]
    inv = client.post(
        "/api/derivatives/lattice",
        json=body | {"sigma": None, "market_price": lat["value"]["price"]},
    ).json()
    assert inv["value"]["implied_vol"]["iv"] == pytest.approx(0.2, abs=2e-3)  # 200-step inversion
    coarse = client.post("/api/derivatives/lattice", json=body | {"steps": 10, "sigma": 0.6}).json()
    assert coarse["status"] == "indicative"
    assert client.post("/api/derivatives/lattice", json=body | {"steps": 5}).status_code == 422
    m = {"spot": 100, "strike": 100, "years": 1, "rate": 0.05, "sigma": 0.3, "right": "call",
         "seed": 42}  # fmt: skip
    out = client.post("/api/derivatives/montecarlo", json=m).json()
    assert out["status"] == "valid" and out["model"] == "monte-carlo-gbm"
    assert out["value"]["ci95"][0] <= out["value"]["analytic"]["price"] <= out["value"]["ci95"][1]
    asian = client.post(
        "/api/derivatives/montecarlo", json=m | {"payoff": "asian", "steps": 12}
    ).json()
    assert asian["status"] == "indicative" and "research payoff" in asian["warnings"][0]
    assert client.post("/api/derivatives/montecarlo", json=m | {"seed": None}).status_code == 422
    assert (
        client.post(
            "/api/derivatives/montecarlo", json=m | {"payoff": "barrier", "barrier": 90}
        ).status_code
        == 422
    )
