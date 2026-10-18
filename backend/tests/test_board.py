"""Investment board: bounded debate, guards against forced consensus / unsupported decisions,
reuse when reports are unchanged, and no fabricated decision when models are unavailable.
Market data is SYNTHETIC (FakeAdapter); LLM responses come from a scripted fake."""

import json

import pytest
from sqlalchemy import select

from app.agents.board import board_facts
from app.agents.board_schemas import Case, Synthesis, check_common, check_synthesis
from app.models import BoardReview
from tests.test_agents import AgentLLM, setup  # noqa: F401  (fixture)
from tests.test_llm import Resp

STAGES = ("BOARD CHAIR", "BOARD REVIEWER", "REBUTTAL", "BULL ADVOCATE", "BEAR ADVOCATE")


def cite(ids: list[str]) -> dict:
    return {"text": "Point grounded in the evidence.", "evidence": [ids[0], "technical"]}


def answer(stage: str, ids: list[str], synthesis: dict | None = None) -> dict:
    if stage in ("BULL ADVOCATE", "BEAR ADVOCATE"):
        return {
            "thesis": f"{stage.title()} view from the dossier.",
            "arguments": [cite(ids)],
            "counterpoints": [cite(ids[1:])],
            "would_be_wrong_if": ["The cited level breaks."],
            "confidence": 0.3,
        }
    if stage == "BOARD REVIEWER":
        return {
            "contradictions": [],
            "weak_assumptions": [{"description": "Few trades in backtests.", "evidence": ids[:1]}],
            "missing_evidence": ["News flow."],
            "questions": [{"to": "quantitative", "question": "How many trades support the edge?"}],
        }
    if stage == "REBUTTAL":
        return {
            "rebuttals": [cite(ids)],
            "concessions": ["Data is limited."],
            "revised_confidence": 0.3,
        }
    return {
        "decision": "WAIT",
        "confidence": 0.3,
        "horizon": "weeks",
        "summary": "Mixed, thin evidence: wait for confirmation.",
        "reasoning": [cite(ids)],
        "bull_case": "Trend is up.",
        "bear_case": "Edge is not robust.",
        "unresolved_disagreements": [],
        "key_uncertainties": ["Sample size."],
        "invalidation_conditions": ["A close below support."],
        "what_would_change_decision": ["A confirmed breakout."],
    } | (synthesis or {})


class BoardLLM(AgentLLM):
    """Analysts as in test_agents; board stages answered from the dossier's evidence ids."""

    def __init__(self, synthesis: dict | None = None, bad_first_synthesis: dict | None = None):
        super().__init__()
        self.synthesis, self.bad_first = synthesis, bad_first_synthesis
        self.board: list[tuple[str, dict]] = []

    def request(self, method, url, headers=None, timeout=None, json=None, params=None):
        if method == "GET" or self.fail:
            return super().request(method, url, headers, timeout, json, params)
        system = json["messages"][1]["content"]
        stage = next((s for s in STAGES if s in system), None)
        last = json["messages"][-1]["content"]
        if stage is None and "board reviewer asks" not in last:
            return super().request(method, url, headers, timeout, json, params)
        self.board.append((stage or "CLARIFY", json))
        if stage is None:  # clarification, answered by the analyst from its own pack
            ev = __import__("json").loads(json["messages"][2]["content"].split("\n", 1)[1])
            ids = [e["id"] for e in ev["evidence"]]
            body = {
                "answerable": True,
                "answer": "The backtests have few trades.",
                "evidence": ids[:1],
            }
        else:
            user = next(m["content"] for m in json["messages"] if m["content"].startswith("BOARD"))
            ids = [
                e["id"] for e in __import__("json").loads(user.split("\n", 1)[1])["source_evidence"]
            ]
            first_chair = stage == "BOARD CHAIR" and sum(s == stage for s, _ in self.board) == 1
            extra = self.bad_first if (first_chair and self.bad_first) else self.synthesis
            if stage == "BOARD CHAIR" and last.startswith("That output was invalid"):
                extra = self.synthesis
            body = answer(stage, ids, extra)
        payload = {
            "choices": [{"message": {"content": __import__("json").dumps(body)}}],
            "usage": {},
        }
        return Resp(200, payload)


def analysis(client, setup) -> dict:  # noqa: F811
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    assert client.get(f"/api/agent-runs/{run['id']}").json()["status"] == "completed"
    return run


# ---------- guards ----------

FACTS = {
    "biases": {"technical": "bullish", "quantitative": "neutral", "fundamental": "neutral"},
    "confidences": {"technical": 0.8, "quantitative": 0.5, "fundamental": 0.4},
    "max_confidence": 0.8,
    "shortable": False,
    "checks": [],
}
IDS = {"T1", "Q1", "F1"}
GROUND = "close 100 support 95 Sharpe 0.42"


def synth(**kw) -> Synthesis:
    base = answer("BOARD CHAIR", ["T1", "Q1"])
    base["unresolved_disagreements"] = [
        {
            "topic": "Direction",
            "positions": ["technical: bullish", "quant: neutral"],
            "evidence": ["T1"],
        }
    ]
    return Synthesis.model_validate(base | kw)


def test_synthesis_guards_block_forced_consensus_and_unsupported_decisions() -> None:
    check_synthesis(synth(), IDS, GROUND, FACTS)
    check_synthesis(synth(decision="BUY / LONG CANDIDATE", confidence=0.6), IDS, GROUND, FACTS)
    cases = [
        (synth(unresolved_disagreements=[]), "do not force a consensus"),
        (synth(confidence=0.9), "agreement between models is not additional evidence"),
        (synth(decision="SELL / SHORT CANDIDATE"), "short selling is not available"),
        (synth(reasoning=[{"text": "All analysts agree.", "evidence": ["technical"]}]), "source"),
        (synth(summary="Expected gain 37% in two weeks."), "do not appear"),
        (synth(reasoning=[{"text": "x level", "evidence": ["T9"]}]), "do not exist"),
    ]
    for s, msg in cases:
        with pytest.raises(ValueError, match=msg):
            check_synthesis(s, IDS, GROUND, FACTS)
    neutral = FACTS | {"biases": dict.fromkeys(FACTS["biases"], "neutral")}
    with pytest.raises(ValueError, match="no analyst is bullish"):
        check_synthesis(synth(decision="BUY / LONG CANDIDATE"), IDS, GROUND, neutral)


def test_case_arguments_need_source_evidence_not_just_opinions() -> None:
    ok = Case.model_validate(answer("BULL ADVOCATE", ["T1", "Q1"]))
    check_common(ok, IDS, GROUND)
    bad = ok.model_dump() | {
        "arguments": [{"text": "Technical says so.", "evidence": ["technical"]}]
    }
    with pytest.raises(ValueError, match="source evidence"):
        check_common(Case.model_validate(bad), IDS, GROUND)


def test_board_facts_flag_contradictions_and_weak_analysts() -> None:
    class R:
        def __init__(self, bias, conf):
            self.report = {"bias": bias, "confidence": conf, "missing_information": ["News."]}

    f = board_facts({"technical": R("bullish", 0.7), "quantitative": R("bearish", 0.3)}, False)
    text = " ".join(f["checks"])
    assert "Direct contradiction" in text and "quantitative analyst has weak evidence" in text
    assert "not independent confirmation" in text and "Short selling is not available" in text
    assert f["max_confidence"] == 0.7 and f["missing_information"] == ["News."]


# ---------- workflow ----------


def test_board_runs_bounded_debate_and_stores_decision(client, setup) -> None:  # noqa: F811
    llm = BoardLLM(bad_first_synthesis={"confidence": 0.95})  # above every analyst: repaired
    setup["install"](llm)
    run = analysis(client, setup)
    b = client.post(f"/api/agent-runs/{run['id']}/board").json()
    full = client.get(f"/api/board-runs/{b['id']}").json()
    assert full["status"] == "completed", full["error"]
    d = full["decision"]
    assert d["decision"] == "WAIT" and d["confidence"] <= full["facts"]["max_confidence"]
    assert set(full["stages"]) == {
        "bull",
        "bear",
        "review",
        "clarify",
        "bull_rebuttal",
        "bear_rebuttal",
    }
    # Bounded: one case per side, one review, one clarification, one rebuttal per side, a chair
    # answer plus one repair.
    stages = [s for s, _ in llm.board]
    assert stages.count("BULL ADVOCATE") == 1 and stages.count("BEAR ADVOCATE") == 1
    assert stages.count("REBUTTAL") == 2 and stages.count("CLARIFY") == 1
    assert stages.count("BOARD CHAIR") == 2  # first one rejected (confidence above analysts)
    # Independence of the two cases: neither advocate sees the other's case.
    for s, req in llm.board:
        if s in ("BULL ADVOCATE", "BEAR ADVOCATE"):
            assert "bear_case" not in json.dumps(req) and "opposing_case" not in json.dumps(req)
    # The clarification is answered by the quantitative analyst from its own pack only.
    clar = full["stages"]["clarify"][0]
    assert clar["to"] == "quantitative" and all(e.startswith("Q") for e in clar["evidence"])
    lst = client.get(f"/api/instruments/{setup['iid']}/board-reviews").json()
    assert lst[0]["decision"] == "WAIT" and lst[0]["run_id"] == b["id"]


def test_board_reused_until_reports_change(client, setup) -> None:  # noqa: F811
    llm = BoardLLM()
    setup["install"](llm)
    run = analysis(client, setup)
    assert client.get(f"/api/agent-runs/{run['id']}/board").json() is None
    first = client.post(f"/api/agent-runs/{run['id']}/board").json()
    n = len(llm.board)
    # A forced re-analysis reuses the identical cached reports -> same board, no new LLM calls.
    again = client.post(f"/api/instruments/{setup['iid']}/agents/run?force=true").json()
    assert client.post(f"/api/agent-runs/{again['id']}/board").json()["id"] == first["id"]
    assert client.get(f"/api/agent-runs/{again['id']}/board").json()["id"] == first["id"]
    assert len(llm.board) == n
    forced = client.post(f"/api/agent-runs/{run['id']}/board?force=true").json()
    assert forced["id"] != first["id"] and len(llm.board) > n


def test_board_needs_complete_analysis(client, setup) -> None:  # noqa: F811
    setup["install"](AgentLLM(fail=True))
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    r = client.post(f"/api/agent-runs/{run['id']}/board")
    assert r.status_code == 409 and "three analyst reports" in r.json()["detail"]
    assert client.post("/api/agent-runs/99999/board").status_code == 404


def test_llm_outage_leaves_board_incomplete_then_resume(client, setup) -> None:  # noqa: F811
    llm = BoardLLM()
    setup["install"](llm)
    run = analysis(client, setup)
    llm.fail = True
    b = client.post(f"/api/agent-runs/{run['id']}/board").json()
    full = client.get(f"/api/board-runs/{b['id']}").json()
    assert full["status"] == "incomplete" and full["decision"] is None  # nothing fabricated
    with setup["sf"]() as db:
        assert db.scalar(select(BoardReview)) is None
    llm.fail = False
    assert client.post(f"/api/agent-runs/{run['id']}/board").json()["id"] == b["id"]  # resume
    full = client.get(f"/api/board-runs/{b['id']}").json()
    assert full["status"] == "completed" and full["decision"]["decision"] == "WAIT"
