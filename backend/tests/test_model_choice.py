"""Model choice per role: preferred model first (any tier), fallback when it fails, validation,
per-run overrides, cache separation, and board vs clarification routing. LLM is a scripted fake;
market data SYNTHETIC."""

from collections import Counter

from tests.test_agents import AgentLLM, setup  # noqa: F401  (fixture)
from tests.test_board import BoardLLM, analysis

LARGE = {"provider": "mistral", "model": "mistral-large-latest"}  # strong tier
SMALL = "mistral-small-latest"  # what automatic routing picks for analysts (fast tier)


def models_by_role(llm: AgentLLM) -> dict[str, Counter]:
    out: dict[str, Counter] = {}
    for c in llm.chats:
        sysmsg = c["messages"][1]["content"]
        for role in ("TECHNICAL", "QUANTITATIVE", "FUNDAMENTAL"):
            if f"You are the {role} ANALYST" in sysmsg:
                out.setdefault(role.lower(), Counter())[c["model"]] += 1
    return out


def test_preferences_are_validated_and_saved(client, setup) -> None:  # noqa: F811
    setup["install"](AgentLLM())
    g = client.get("/api/llm/preferences").json()
    assert g["roles"] == ["technical", "quantitative", "fundamental", "forecast", "board"]
    assert all(v is None for v in g["preferences"].values())  # automatic by default
    assert {(o["provider"], o["model"]) for o in g["options"]} >= {("mistral", SMALL)}
    r = client.put("/api/llm/preferences", json={"technical": LARGE})
    assert r.status_code == 200 and r.json()["preferences"]["technical"] == LARGE
    bad = client.put("/api/llm/preferences", json={"board": {"provider": "mistral", "model": "x"}})
    assert bad.status_code == 422 and "unknown model" in bad.json()["detail"]
    paid = client.put(
        "/api/llm/preferences", json={"board": {"provider": "zai", "model": "glm-5.3"}}
    )
    assert paid.status_code == 422 and "paid" in paid.json()["detail"]  # never silently paid


def test_each_analyst_runs_on_its_chosen_model(client, setup) -> None:  # noqa: F811
    llm = AgentLLM()
    setup["install"](llm)
    client.put("/api/llm/preferences", json={"technical": LARGE})  # a strong model for a fast role
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    full = client.get(f"/api/agent-runs/{run['id']}").json()
    assert full["status"] == "completed" and full["models"]["technical"] == LARGE
    used = models_by_role(llm)
    assert set(used["technical"]) == {"mistral-large-latest"}
    assert set(used["quantitative"]) == {SMALL} and set(used["fundamental"]) == {SMALL}
    reports = {r["agent"]: r for r in full["reports"]}
    assert reports["technical"]["model"] == "mistral-large-latest"


def test_per_run_choice_overrides_defaults_and_does_not_reuse_other_models(client, setup) -> None:  # noqa: F811
    llm = AgentLLM()
    setup["install"](llm)
    auto = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    n = len(llm.chats)
    chosen = client.post(
        f"/api/instruments/{setup['iid']}/agents/run", json={"models": {"quantitative": LARGE}}
    ).json()
    assert chosen["id"] != auto["id"]  # a different model choice is a different run
    new = llm.chats[n:]
    # Only the analyst whose model changed called an LLM; the others reused cached reports.
    assert {c["model"] for c in new} == {"mistral-large-latest"}
    reps = {r["agent"]: r for r in client.get(f"/api/agent-runs/{chosen['id']}").json()["reports"]}
    assert (
        reps["technical"]["cached_from"] is not None and reps["quantitative"]["cached_from"] is None
    )
    # Same choice again -> same run (idempotent), no new calls.
    again = client.post(
        f"/api/instruments/{setup['iid']}/agents/run", json={"models": {"quantitative": LARGE}}
    ).json()
    assert again["id"] == chosen["id"] and len(llm.chats) == n + len(new)


def test_unavailable_choice_falls_back(client, setup) -> None:  # noqa: F811
    llm = AgentLLM()
    setup["install"](llm)
    # mistral-medium-latest is not in the fake provider's model list -> not confirmed.
    medium = {"provider": "mistral", "model": "mistral-medium-latest"}
    run = client.post(
        f"/api/instruments/{setup['iid']}/agents/run", json={"models": {"technical": medium}}
    ).json()
    full = client.get(f"/api/agent-runs/{run['id']}").json()
    assert full["status"] == "completed"
    tech = next(r for r in full["reports"] if r["agent"] == "technical")
    assert tech["model"] == SMALL  # fell back; the report shows the model that answered
    assert full["models"]["technical"] == medium  # and the run records what was chosen
    # A forced re-run with the same choice must try the chosen model again, not reuse the
    # fallback's report (seen live: a cached fallback report would hide the chosen model).
    n = len(llm.chats)
    again = client.post(
        f"/api/instruments/{setup['iid']}/agents/run?force=true",
        json={"models": {"technical": medium}},
    ).json()
    reps = {r["agent"]: r for r in client.get(f"/api/agent-runs/{again['id']}").json()["reports"]}
    assert reps["technical"]["cached_from"] is None  # not reused from the fallback
    assert reps["quantitative"]["cached_from"] is not None  # automatic roles still reuse
    assert any("TECHNICAL ANALYST" in c["messages"][1]["content"] for c in llm.chats[n:])


def test_board_uses_board_choice_and_clarifications_use_analyst_choice(client, setup) -> None:  # noqa: F811
    llm = BoardLLM()
    setup["install"](llm)
    # Board -> large; the quantitative analyst stays on automatic routing (small, fast tier).
    client.put("/api/llm/preferences", json={"board": LARGE})
    run = analysis(client, setup)
    b = client.post(f"/api/agent-runs/{run['id']}/board").json()
    full = client.get(f"/api/board-runs/{b['id']}").json()
    assert full["status"] == "completed" and full["models"]["board"] == LARGE
    stages = Counter(stage for stage, _ in llm.board)
    assert stages["CLARIFY"] == 1  # the fake reviewer asks the quantitative analyst
    for stage, req in llm.board:
        want = SMALL if stage == "CLARIFY" else "mistral-large-latest"
        assert req["model"] == want, (stage, req["model"])
    # Choosing a different board model (per run) is a different board run on the same reports.
    small = {"provider": "mistral", "model": SMALL}
    first = len(llm.board)
    b2 = client.post(f"/api/agent-runs/{run['id']}/board", json={"models": {"board": small}}).json()
    assert b2["id"] != b["id"]
    full2 = client.get(f"/api/board-runs/{b2['id']}").json()
    assert full2["status"] == "completed" and full2["models"]["board"] == small
    assert len(llm.board) > first and all(req["model"] == SMALL for _, req in llm.board[first:])


def test_long_model_ids_keep_run_keys_within_column_size(client, setup) -> None:  # noqa: F811
    """Seen live on Postgres: full model names in the idempotency key overflowed VARCHAR(200)."""
    from sqlalchemy import select

    from app.models import WorkflowRun

    setup["install"](AgentLLM())
    long = {"provider": "mistral", "model": "mistral-large-latest"}
    body = {"models": {"technical": long, "quantitative": long, "fundamental": long}}
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run?force=true", json=body)
    assert run.status_code == 200, run.text
    b = client.post(f"/api/agent-runs/{run.json()['id']}/board?force=true", json=body)
    assert b.status_code in (200, 409), b.text  # 409 only if analysts did not complete
    with setup["sf"]() as db:
        keys = [r.idempotency_key for r in db.scalars(select(WorkflowRun))]
    assert keys and max(len(k) for k in keys) <= 200
    assert all(":models=" in k for k in keys if k.startswith("analysis:"))
