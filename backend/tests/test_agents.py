"""Specialist agents: evidence, citation checks, independence, caching, failure handling.
Market data is SYNTHETIC (FakeAdapter); LLM responses come from a scripted fake."""

import json
import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.agents.schemas import QuantReport, TechnicalReport, check_report
from app.api.llm import get_engine_runtime, get_gateway
from app.api.marketdata import adapter_provider
from app.config import Settings
from app.llm.client import OpenAICompatClient
from app.llm.gateway import Gateway
from app.main import app
from app.models import AnalystReport, LlmCall
from app.workflow.engine import Engine as WfEngine
from tests.test_llm import Resp
from tests.test_marketdata import FakeAdapter


def report_for(role: str, ids: list[str], bad_ids: bool = False) -> dict:
    cite = ["Z99"] if bad_ids else ids[:1]
    base = {
        "bias": "neutral",
        "confidence": 0.3,
        "horizon": "weeks",
        "summary": f"{role} view based only on the evidence pack.",
        "key_points": [{"text": "Main observation from the evidence.", "evidence": cite}],
        "risks": [{"text": "Data is limited.", "evidence": ids[-1:]}],
        "invalidation_conditions": ["A close below the cited level."],
        "missing_information": ["News flow."],
        "assumptions": ["Costs as stated."],
    }
    if role == "TECHNICAL":
        base |= {
            "trend_by_timeframe": {"1d": "uptrend"},
            "entry_candidates": [],
            "stop_candidates": [],
            "targets": [],
            "liquidity_concerns": [],
        }
    elif role == "QUANTITATIVE":
        base |= {
            "statistical_evidence": [{"text": "Backtest stats.", "evidence": ids[:1]}],
            "probability_statements": [],
            "robustness": "Weak out of sample.",
            "model_limitations": ["Few trades."],
        }
    elif role == "FORECAST":
        base |= {
            "forecast_summary": [{"text": "Model paths are mixed.", "evidence": cite}],
            "reliability": "none",
            "reliability_reason": "The track record shows no skill on this instrument.",
        }
    else:
        base |= {"thesis": "Insufficient fundamental data.", "catalysts": []}
    return base


class AgentLLM:
    """Fake OpenAI-compatible endpoint answering per analyst role, citing real evidence ids."""

    def __init__(self, fail: bool = False, first_bad: bool = False, always_bad: bool = False):
        self.fail, self.first_bad, self.always_bad = fail, first_bad, always_bad
        self.chats: list[dict] = []

    def request(self, method, url, headers=None, timeout=None, json=None, params=None):
        if method == "GET":
            return Resp(
                200, {"data": [{"id": "mistral-small-latest"}, {"id": "mistral-large-latest"}]}
            )
        if self.fail:
            return Resp(503, "down")
        self.chats.append(json)
        system = json["messages"][0]["content"] + json["messages"][1]["content"]
        role = re.search(r"You are the (\w+) ANALYST", system).group(1)
        user = next(
            m["content"]
            for m in json["messages"]
            if m["role"] == "user" and m["content"].startswith("EVIDENCE PACK")
        )
        ids = [e["id"] for e in __import__("json").loads(user.split("\n", 1)[1])["evidence"]]
        bad = self.always_bad or (self.first_bad and len(self.chats) == 1)
        return Resp(
            200,
            {
                "choices": [
                    {
                        "message": {
                            "content": __import__("json").dumps(report_for(role, ids, bad_ids=bad))
                        }
                    }
                ],
                "usage": {},
            },
        )


@pytest.fixture
def setup(client: TestClient, engine):
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    fake = FakeAdapter(now=datetime.now(UTC))
    app.dependency_overrides[adapter_provider] = lambda: (
        lambda code: fake if code == "kucoin" else (_ for _ in ()).throw(KeyError(code))
    )
    client.post("/api/marketdata/venues/kucoin/sync")
    iid = client.get("/api/instruments?q=BTC").json()["items"][0]["id"]
    for tf in ("1d", "1h"):
        client.post(f"/api/instruments/{iid}/bars/refresh?timeframe={tf}")

    def install(llm: AgentLLM) -> Gateway:
        gw = Gateway(
            Settings(_env_file=None),
            sf,
            lambda p, k, a: OpenAICompatClient(p, k, a, session=llm),
            sleep=lambda s: None,
            env={"MISTRAL_API_KEY": "mk"},
        )

        class SyncEngine(WfEngine):
            def submit(self, run_id):
                self.execute(run_id)
                return True

        app.dependency_overrides[get_gateway] = lambda: gw
        app.dependency_overrides[get_engine_runtime] = lambda: SyncEngine(sf, gw)
        return gw

    return {"iid": iid, "sf": sf, "install": install}


# ---------- schema checks ----------


EV = "[1d] last close 100 USDT\n[1d] support level 95 (-5.0% from close)\n[1d] resistance 110"


def test_check_report_rejects_fabricated_citations_and_implausible_levels() -> None:
    ok = TechnicalReport.model_validate(report_for("TECHNICAL", ["T1", "T2"]))
    check_report(ok, {"T1", "T2"}, EV, 100.0)
    with pytest.raises(ValueError, match="not in the pack"):
        check_report(
            TechnicalReport.model_validate(report_for("TECHNICAL", ["T1"], True)), {"T1"}, EV, 100
        )
    weak = TechnicalReport.model_validate(
        {**report_for("TECHNICAL", ["T1"]), "bias": "insufficient_evidence", "confidence": 0.9}
    )
    with pytest.raises(ValueError, match="confidence"):
        check_report(weak, {"T1"}, EV, 100)
    far = TechnicalReport.model_validate(
        {
            **report_for("TECHNICAL", ["T1"]),
            "targets": [{"price": 1000.0, "description": "resistance 110", "evidence": ["T1"]}],
        }
    )
    with pytest.raises(ValueError, match="implausible"):
        check_report(far, {"T1"}, EV, 100)
    with pytest.raises(ValidationError):  # every key point must cite something
        QuantReport.model_validate(
            {
                **report_for("QUANTITATIVE", ["Q1"]),
                "key_points": [{"text": "no cite", "evidence": []}],
            }
        )


def test_check_report_rejects_invented_numbers() -> None:
    rep = TechnicalReport.model_validate(
        {
            **report_for("TECHNICAL", ["T1"]),
            "key_points": [
                {
                    "text": "Support at 95 holds; RSI(14) and SMA200 confirm (T2).",
                    "evidence": ["T2"],
                }
            ],
        }
    )
    check_report(rep, {"T1", "T2"}, EV + "\nRSI(14) 61", 100)  # 95, 14 grounded; ids ignored
    fake = TechnicalReport.model_validate(
        {
            **report_for("TECHNICAL", ["T1"]),
            "key_points": [
                {"text": "Win probability is 73.4% with a target of 131.", "evidence": ["T1"]}
            ],
        }
    )
    with pytest.raises(ValueError, match=r"do not appear in the evidence: \[73.4, 131.0\]"):
        check_report(fake, {"T1"}, EV, 100)


def test_levels_must_match_bias_direction() -> None:
    base = {**report_for("TECHNICAL", ["T1", "T2"]), "bias": "bullish", "confidence": 0.6}
    lvl = lambda p, d: {"price": p, "description": d, "evidence": ["T2"]}  # noqa: E731
    good = TechnicalReport.model_validate(
        {
            **base,
            "targets": [lvl(110, "resistance 110")],
            "stop_candidates": [lvl(95, "below support 95")],
        }
    )
    check_report(good, {"T1", "T2"}, EV, 100)
    below = TechnicalReport.model_validate({**base, "targets": [lvl(95, "support 95")]})
    with pytest.raises(ValueError, match="targets must be above"):
        check_report(below, {"T1", "T2"}, EV, 100)
    stop_above = TechnicalReport.model_validate(
        {**base, "stop_candidates": [lvl(110, "resistance 110")]}
    )
    with pytest.raises(ValueError, match="stops must be below"):
        check_report(stop_above, {"T1", "T2"}, EV, 100)
    unpriced = TechnicalReport.model_validate(
        {
            **base,
            "targets": [{"price": None, "description": "somewhere higher", "evidence": ["T1"]}],
        }
    )
    with pytest.raises(ValueError, match="needs a numeric price"):
        check_report(unpriced, {"T1", "T2"}, EV, 100)


# ---------- workflow ----------


def test_agents_run_independently_with_valid_cited_reports(client, setup) -> None:
    llm = AgentLLM(first_bad=True)
    setup["install"](llm)
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    full = client.get(f"/api/agent-runs/{run['id']}").json()
    assert full["status"] == "completed"
    reports = {r["agent"]: r for r in full["reports"]}
    assert set(reports) == {"technical", "quantitative", "fundamental", "forecast"}
    # The optional forecast analyst is skipped (model unavailable), never guessed.
    assert reports["forecast"]["status"] == "skipped" and reports["forecast"]["report"] is None
    for agent, prefix in (("technical", "T"), ("quantitative", "Q"), ("fundamental", "F")):
        r = reports[agent]
        assert r["status"] == "ok" and r["provider"] == "mistral"
        assert all(e["id"].startswith(prefix) for e in r["evidence"]["items"])
        cited = {i for kp in r["report"]["key_points"] for i in kp["evidence"]}
        assert cited <= {e["id"] for e in r["evidence"]["items"]}
    # The first answer cited a non-existent id ("Z99"): it was repaired, not accepted.
    assert any("not in the pack" in json.dumps(m) for c in llm.chats for m in c["messages"])
    # Independence: each request carries only one analyst role and one evidence family.
    for c in llm.chats:
        text = json.dumps(c["messages"])
        assert len(re.findall(r"You are the (\w+) ANALYST", text)) == 1
    tech_msgs = [c for c in llm.chats if "TECHNICAL ANALYST" in c["messages"][0]["content"]]
    assert all('"Q1"' not in json.dumps(c) and '"F1"' not in json.dumps(c) for c in tech_msgs)


def test_identical_inputs_reuse_reports_without_llm_calls(client, setup) -> None:
    llm = AgentLLM()
    setup["install"](llm)
    first = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    calls = len(llm.chats)
    assert client.post(f"/api/instruments/{setup['iid']}/agents/run").json()["id"] == first["id"]
    second = client.post(f"/api/instruments/{setup['iid']}/agents/run?force=true").json()
    assert second["id"] != first["id"] and len(llm.chats) == calls  # no new LLM calls
    reps = client.get(f"/api/agent-runs/{second['id']}").json()["reports"]
    core = [r for r in reps if r["agent"] != "forecast"]
    assert len(core) == 3 and all(r["cached_from"] is not None for r in core)


def test_unavailable_llm_marks_analysis_incomplete_and_keeps_evidence(client, setup) -> None:
    setup["install"](AgentLLM(fail=True))
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    full = client.get(f"/api/agent-runs/{run['id']}").json()
    assert full["status"] == "incomplete"
    tasks = {t["name"]: t for t in full["tasks"]}
    assert tasks["evidence"]["status"] == "completed"
    assert all(tasks[a]["status"] == "failed" for a in ("technical", "quantitative", "fundamental"))
    core = [r for r in full["reports"] if r["agent"] != "forecast"]
    assert len(core) == 3 and all(
        r["status"] == "failed" and r["report"] is None and r["evidence"]["items"] for r in core
    )
    with setup["sf"]() as db:
        assert db.scalars(select(LlmCall)).first() is not None
        assert db.scalars(select(AnalystReport).where(AnalystReport.status == "ok")).first() is None


def test_api_validation_and_listing(client, setup) -> None:
    setup["install"](AgentLLM())
    assert client.post("/api/instruments/999999/agents/run").status_code == 404
    client.post(f"/api/instruments/{setup['iid']}/agents/run")
    runs = client.get(f"/api/instruments/{setup['iid']}/agent-runs").json()
    assert len(runs) == 1 and runs[0]["status"] == "completed"
    assert client.get("/api/agent-runs/999999").status_code == 404


def test_technical_pack_has_atr_reference_levels_and_missing_side(client, setup) -> None:
    from sqlalchemy.orm import joinedload

    from app.agents.evidence import technical_pack
    from app.models import Instrument

    with setup["sf"]() as db:
        pack = technical_pack(
            db, db.get(Instrument, setup["iid"], options=[joinedload(Instrument.venue)])
        )
    texts = [e.statement for e in pack.items]
    atr = [t for t in texts if "ATR(14) reference levels" in t]
    assert atr and "+2 ATR =" in atr[0] and "-2 ATR =" in atr[0]
    # The synthetic series only rises: no resistance above the close exists and that is stated.
    assert any("no confirmed resistance level above the close" in t for t in texts)


def test_failed_agent_stores_rejection_reasons(client, setup) -> None:
    setup["install"](AgentLLM(always_bad=True))
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    full = client.get(f"/api/agent-runs/{run['id']}").json()
    assert full["status"] == "incomplete"
    errs = [r["error"] for r in full["reports"] if r["status"] == "failed"]
    assert errs and all("Rejected outputs:" in e and "not in the pack" in e for e in errs)


def test_validator_accepts_legitimate_outputs_seen_live() -> None:
    """Regression for false rejections observed with GLM on 2026-10-17."""
    lvl = lambda p, d: {"price": p, "description": d, "evidence": ["T2"]}  # noqa: E731
    base = {**report_for("TECHNICAL", ["T1", "T2"]), "bias": "bullish", "confidence": 0.6}
    # Several entries (95 and 90): a stop below the higher entry is valid.
    rep = TechnicalReport.model_validate(
        {
            **base,
            "entry_candidates": [lvl(95, "support 95"), lvl(90, "deeper support 90")],
            "stop_candidates": [lvl(92, "below support 95")],
            "targets": [lvl(110, "resistance 110")],
        }
    )
    check_report(rep, {"T1", "T2"}, EV + "\n90 92", 100)
    # Citing the pack's notes is allowed; numbers from notes are grounded.
    noted = TechnicalReport.model_validate(
        {
            **base,
            "risks": [
                {"text": "16 of the last 100 bars are single-quote days.", "evidence": ["notes"]}
            ],
        }
    )
    check_report(noted, {"T1", "T2"}, EV + "\n16 of the last 100 bars have high = low", 100)


def test_trend_map_limited_to_timeframes_in_evidence() -> None:
    ok = TechnicalReport.model_validate(
        {**report_for("TECHNICAL", ["T1"]), "trend_by_timeframe": {"1d": "uptrend"}}
    )
    check_report(ok, {"T1"}, EV, 100)
    invented = TechnicalReport.model_validate(
        {**report_for("TECHNICAL", ["T1"]), "trend_by_timeframe": {"1d": "up", "1w": "up"}}
    )
    with pytest.raises(ValueError, match=r"no evidence: \['1w'\]"):
        check_report(invented, {"T1"}, EV, 100)


def test_evidence_wording_is_unambiguous(client, setup) -> None:
    """Seen live: 'close above SMA50 (4540 vs 3068)' was read as SMA50 = 4540, and historical
    regime averages were read as the current regime."""
    from sqlalchemy.orm import joinedload

    from app.agents.evidence import quant_pack, technical_pack
    from app.models import Instrument

    with setup["sf"]() as db:
        inst = db.get(Instrument, setup["iid"], options=[joinedload(Instrument.venue)])
        tech, quant = technical_pack(db, inst), quant_pack(db, inst)
    trend = next(e.statement for e in tech.items if "trend:" in e.statement)
    assert re.search(r"close [\d.]+ is (above|below) SMA50 [\d.]+", trend)
    q = [e.statement for e in quant.items]
    assert any(t.startswith("CURRENT regime: bull") for t in q)  # synthetic series only rises
    assert all("HISTORICAL" in t or not t.startswith("Buy-and-hold in regime") for t in q)
    assert any(t.startswith("Historical buy-and-hold in regime") for t in q)
