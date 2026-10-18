"""Trade planner and independent risk gate. Market data is SYNTHETIC (FakeAdapter, a rising
series); board decisions are SYNTHETIC rows inserted for the test."""

import copy

import pytest
from sqlalchemy.orm import joinedload

from app.models import BoardReview, Instrument
from app.trading import risk
from app.trading.planner import unit_economics
from app.trading.settings import RiskSettings
from tests.test_agents import AgentLLM, setup  # noqa: F401  (fixture)

FULL = {
    "capital": {"usdt": 10_000},
    "risk_per_trade_pct": 1,
    "max_position_pct": 50,
    "max_total_exposure_pct": 100,
    "max_leverage": 1,
    "min_reward_risk": 0.5,
    "max_adv_pct": 100,
    "entry_valid_bars": 3,
    "max_holding_bars": 20,
}


def decide(client, setup, decision: str) -> None:  # noqa: F811
    """Run the (fake) analysts, then store a synthetic board decision on that analysis."""
    setup["install"](AgentLLM())
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    with setup["sf"]() as db:
        db.add(
            BoardReview(
                run_id=None,
                instrument_id=setup["iid"],
                analysis_run_id=run["id"],
                input_hash="synthetic",
                prompt_version="test",
                decision=decision,
                confidence=0.6,
                synthesis={"invalidation_conditions": ["A daily close below support."]},
                facts={},
            )
        )
        db.commit()


def plan(client, setup) -> dict:  # noqa: F811
    r = client.post(f"/api/instruments/{setup['iid']}/trade-plan")
    assert r.status_code == 200, r.text
    return r.json()


def checks(p: dict) -> dict:
    return {c["check"]: c for c in p["risk"]["checks"]}


def test_unit_economics_hand_computed(client, setup) -> None:  # noqa: F811
    with setup["sf"]() as db:
        inst = db.get(Instrument, setup["iid"], options=[joinedload(Instrument.venue)])
    # KuCoin spot preset: fee 10 + spread 2/2 + slippage 3 bps = 0.14% per side.
    e = unit_economics(inst, "long", 100, 90, 120, None)
    assert e["risk"] == 10 and e["reward"] == 20 and e["rr_before_costs"] == 2
    assert e["cost_at_target"] == pytest.approx(100 * 0.0014 + 120 * 0.0014)
    assert e["rr_after_costs"] == pytest.approx((20 - 0.308) / (10 + 0.266))
    s = unit_economics(inst, "short", 100, 110, 80, None)
    assert s["risk"] == 10 and s["reward"] == 20


def test_no_board_or_wait_means_no_plan(client, setup) -> None:  # noqa: F811
    p = plan(client, setup)
    assert p["status"] == "no_trade" and not p["approved"]
    assert "No investment-board decision" in p["plan"]["reason"]
    decide(client, setup, "WAIT")
    p = plan(client, setup)
    assert p["status"] == "no_trade" and "decided WAIT" in p["plan"]["reason"]
    assert not p["approved"]


def test_unconfigured_settings_veto_every_plan(client, setup) -> None:  # noqa: F811
    decide(client, setup, "BUY / LONG CANDIDATE")
    p = plan(client, setup)
    pl = p["plan"]
    assert p["status"] == "plan" and p["direction"] == "long"
    assert pl["stop"]["price"] < pl["entry"]["zone"][0] <= pl["entry"]["reference"]
    assert all(t["price"] > pl["entry"]["reference"] for t in pl["targets"])
    assert pl["size"] is None and not p["approved"]
    c = checks(p)
    assert not c["risk settings configured"]["passed"]
    assert "capital[USDT]" in c["risk settings configured"]["detail"]


def test_configured_plan_is_sized_within_limits_and_approved(client, setup) -> None:  # noqa: F811
    decide(client, setup, "BUY / LONG CANDIDATE")
    assert client.put("/api/risk/settings", json=FULL).status_code == 200
    p = plan(client, setup)
    size, econ = p["plan"]["size"], p["plan"]["economics"]
    vetoes = [c for c in p["risk"]["checks"] if not c["passed"] and c["severity"] == "veto"]
    assert p["approved"], vetoes
    assert size["loss_at_stop"] <= 100 + 1e-6  # 1% of 10,000 USDT
    assert size["notional"] <= 5_000 + 1e-6 and size["leverage"] <= 1
    assert econ["rr_after_costs"] < econ["rr_before_costs"]  # costs are charged
    assert size["binding_cap"] in size["caps_quantity"]
    hist = client.get(f"/api/instruments/{setup['iid']}/trade-plans").json()
    assert hist[0]["id"] == p["id"] and hist[0]["settings"]["capital"] == {"USDT": 10_000}


def test_gate_recomputes_and_vetoes_tampered_or_outdated_plans(client, setup) -> None:  # noqa: F811
    decide(client, setup, "BUY / LONG CANDIDATE")
    client.put("/api/risk/settings", json=FULL)
    good = plan(client, setup)["plan"]
    s = RiskSettings.model_validate(FULL)
    with setup["sf"]() as db:
        inst = db.get(Instrument, setup["iid"], options=[joinedload(Instrument.venue)])

        def verdict(mutate) -> dict:
            p = copy.deepcopy(good)
            mutate(p)
            return {c["check"]: c["passed"] for c in risk.evaluate(db, inst, p, s)["checks"]}

        def double(p):
            # 3x the 100 USDT risk budget: planner numbers are not trusted
            p["size"]["quantity"] = 300 / p["economics"]["loss_at_stop"]

        assert not verdict(double)["risk per trade"]
        assert not verdict(lambda p: p["stop"].update(price=p["entry"]["reference"] * 1.01))[
            "stop on the protective side"
        ]
        assert not verdict(lambda p: p.update(decision_as_of="2000-01-01T00:00:00+00:00"))[
            "board decision is current"
        ]
        assert not verdict(lambda p: p.update(direction="short"))["short selling available"]
        strict = s.model_copy(update={"min_reward_risk": 15})
        p = risk.evaluate(db, inst, good, strict)
        assert not p["approved"]
        assert any(
            c["check"] == "reward-to-risk after costs" and not c["passed"] for c in p["checks"]
        )


def test_risk_settings_validation(client) -> None:
    assert client.get("/api/risk/settings").json()["settings"]["risk_per_trade_pct"] is None
    assert client.put("/api/risk/settings", json={"capital": {"USDT": -5}}).status_code == 422
    assert client.put("/api/risk/settings", json={"risk_per_trade_pct": 50}).status_code == 422
    assert client.put("/api/risk/settings", json={"max_leverage": 0.5}).status_code == 422
