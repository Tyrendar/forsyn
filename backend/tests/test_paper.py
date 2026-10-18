"""Paper trading and monitoring. Bars are SYNTHETIC (hand-written or FakeAdapter); board
decisions are SYNTHETIC rows inserted for the test."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import Alert, Bar
from app.paper.simulator import SimBar, SimPosition, pnl, step
from app.quant.backtest import Costs
from tests.test_agents import AgentLLM, setup  # noqa: F401  (fixture)
from tests.test_trading import FULL, decide, plan


def pos(**kw) -> SimPosition:
    base = dict(direction="long", quantity=10, entry_low=98, entry_high=100, stop=90, target=120,
                entry_valid_bars=3, max_holding_bars=5)  # fmt: skip
    return SimPosition(**(base | kw))


def bar(i: int, o: float, h: float, lo: float, c: float) -> SimBar:
    return SimBar(f"2026-01-{i:02d}", o, h, lo, c)


def run(p: SimPosition, bars: list[SimBar], skip_locked: bool = True) -> list[str]:
    return [e["kind"] for b in bars for e in step(p, b, skip_locked)]


def test_limit_fill_then_target_with_hand_computed_pnl() -> None:
    p = pos()
    assert run(
        p, [bar(1, 105, 106, 101, 104), bar(2, 103, 104, 99, 102), bar(3, 110, 125, 109, 121)]
    ) == [
        "filled",
        "target",
    ]
    assert p.fill_price == 100 and p.exit_price == 120 and p.bars_held == 1
    c = Costs(fee_bps=10, spread_bps=0, slippage_bps=0, sell_extra_bps=50)
    r = pnl(p, c)
    assert r["gross"] == 200
    assert r["costs"] == pytest.approx(10 * 100 * 0.001 + 10 * 120 * (0.001 + 0.005))
    assert r["net"] == pytest.approx(200 - r["costs"])


def test_gaps_fill_at_the_open_and_stop_beats_target_in_one_bar() -> None:
    p = pos()
    run(p, [bar(1, 97, 99, 95, 98)])  # gapped below the zone: filled at the open
    assert p.fill_price == 97
    assert run(p, [bar(2, 100, 125, 89, 110)]) == ["stop"]  # both hit: assume the worse
    assert p.exit_price == 90
    q = pos()
    run(q, [bar(1, 100, 100, 99, 99)])
    run(q, [bar(2, 85, 86, 80, 84)])  # gapped through the stop: exit at the open
    assert q.exit_reason == "stop" and q.exit_price == 85


def test_locked_sessions_block_fills_and_exits() -> None:
    p = pos()
    assert run(p, [bar(1, 99, 99, 99, 99)]) == ["no_fill"]
    assert p.status == "pending"
    run(p, [bar(2, 100, 101, 99, 100)])
    assert run(p, [bar(3, 85, 85, 85, 85)]) == ["no_exit"]  # limit-down queue: cannot exit
    assert p.status == "open"


def test_expiry_cancel_and_time_exit() -> None:
    p = pos()
    assert run(p, [bar(i, 110, 112, 105, 110) for i in (1, 2, 3)]) == ["expired"]
    q = pos()
    assert run(q, [bar(1, 101, 102, 88, 89)]) == ["filled", "stop"]
    r = pos(entry_valid_bars=None)
    assert run(r, [bar(1, 102, 103, 101, 89.5)]) == ["cancelled"]  # closed beyond stop first
    t = pos(max_holding_bars=2)
    run(t, [bar(1, 100, 101, 99, 100), bar(2, 101, 105, 99, 104), bar(3, 104, 110, 100, 108)])
    assert t.exit_reason == "time" and t.exit_price == 108


def test_short_positions_mirror() -> None:
    p = pos(direction="short", entry_low=100, entry_high=102, stop=110, target=80)
    assert run(p, [bar(1, 98, 101, 97, 100), bar(2, 95, 96, 79, 81)]) == ["filled", "target"]
    assert p.fill_price == 100 and p.exit_price == 80
    assert pnl(p, Costs(0, 0, 0))["gross"] == 200


# ---------- integration ----------


def add_bars(setup, after: str, rows: list[tuple[float, float, float, float]]) -> None:  # noqa: F811
    t0 = datetime.fromisoformat(after)
    with setup["sf"]() as db:
        for i, (o, h, lo, c) in enumerate(rows, start=1):
            db.add(Bar(instrument_id=setup["iid"], timeframe="1d", ts=t0 + timedelta(days=i),
                       open=o, high=h, low=lo, close=c, volume=1000.0, source="synthetic",
                       retrieved_at=datetime.now(UTC)))  # fmt: skip
        db.commit()


def test_paper_flow_from_approved_plan_to_closed_trade(client, setup) -> None:  # noqa: F811
    decide(client, setup, "BUY / LONG CANDIDATE")
    client.put("/api/risk/settings", json=FULL)
    tp = plan(client, setup)
    assert tp["approved"]
    r = client.post(f"/api/trade-plans/{tp['id']}/paper")
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["status"] == "pending" and p["quantity"] == tp["plan"]["size"]["quantity"]
    assert client.post(f"/api/trade-plans/{tp['id']}/paper").status_code == 409  # once per plan
    # The open order reserves exposure: the gate now sees it.
    st = client.post(f"/api/instruments/{setup['iid']}/trade-plan").json()
    exp = next(c for c in st["risk"]["checks"] if c["check"] == "total exposure")
    assert f"Open {p['notional']:,.2f}" in exp["detail"]

    lo, hi = p["entry_zone"]
    stop, target = p["stop"], p["target"]
    add_bars(setup, p["last_bar_ts"], [
        (hi * 1.01, hi * 1.02, (lo + hi) / 2, hi),  # trades into the zone -> filled at hi
        (hi, target * 1.01, hi * 0.995, target),  # reaches the target
    ])  # fmt: skip
    m = client.post("/api/monitor/run?refresh=false").json()
    assert m["events"] == 2
    done = client.get("/api/paper/positions?status=closed").json()[0]
    assert done["exit_reason"] == "target" and done["fill_price"] == pytest.approx(hi)
    assert done["net_pnl"] < done["quantity"] * (target - hi)  # costs charged
    assert done["r_multiple"] > 0 and stop < hi
    perf = client.get("/api/paper/performance").json()[0]
    assert perf["currency"] == "USDT" and perf["closed_trades"] == 1 and perf["wins"] == 1
    assert perf["exposure"] == 0
    # Re-running the monitor is idempotent: no new events or alerts.
    n = len(client.get("/api/alerts").json())
    assert client.post("/api/monitor/run?refresh=false").json()["events"] == 0
    assert len(client.get("/api/alerts").json()) == n
    kinds = {a["kind"] for a in client.get("/api/alerts").json()}
    assert {"filled", "target"} <= kinds


def test_vetoed_plans_cannot_be_paper_traded_and_orders_can_be_cancelled(client, setup) -> None:  # noqa: F811
    decide(client, setup, "BUY / LONG CANDIDATE")
    vetoed = plan(client, setup)  # no settings yet
    r = client.post(f"/api/trade-plans/{vetoed['id']}/paper")
    assert r.status_code == 409 and "approved by the risk gate" in r.json()["detail"]
    client.put("/api/risk/settings", json=FULL)
    ok = plan(client, setup)
    pid = client.post(f"/api/trade-plans/{ok['id']}/paper").json()["id"]
    # Settings tightened after approval: opening a second plan is re-checked and vetoed.
    client.put("/api/risk/settings", json=FULL | {"max_total_exposure_pct": 0.01})
    again = plan(client, setup)
    assert not again["approved"]
    c = client.post(f"/api/paper/positions/{pid}/close").json()
    assert c["status"] == "cancelled"
    assert client.post(f"/api/paper/positions/{pid}/close").status_code == 409


def test_monitor_alerts_incomplete_workflows_and_acknowledges(client, setup) -> None:  # noqa: F811
    setup["install"](AgentLLM(fail=True))
    client.post(f"/api/instruments/{setup['iid']}/agents/run")
    client.post("/api/monitor/run?refresh=false")
    client.post("/api/monitor/run?refresh=false")  # de-duplicated
    wf = [
        a for a in client.get("/api/alerts?unacknowledged=true").json() if a["kind"] == "workflow"
    ]
    assert len(wf) == 1 and "incomplete" in wf[0]["message"]
    st = client.get("/api/monitor/status").json()
    assert st["workflow_runs_7d"].get("incomplete") == 1 and st["unacknowledged_alerts"] >= 1
    assert st["llm_calls_24h"]["mistral"]["error"] >= 1
    assert (
        client.post(f"/api/alerts/acknowledge?alert_id={wf[0]['id']}").json()["acknowledged"] == 1
    )
    client.post("/api/alerts/acknowledge")
    with setup["sf"]() as db:
        assert all(a.acknowledged for a in db.scalars(select(Alert)))
