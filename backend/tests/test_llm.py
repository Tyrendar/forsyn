"""LLM gateway and workflow tests with a programmable fake HTTP layer (no real calls, no keys)."""

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.api.llm import get_engine_runtime, get_gateway
from app.config import Settings
from app.llm.client import LlmError, OpenAICompatClient, parse_retry_after
from app.llm.gateway import Gateway, LlmUnavailable, extract_json
from app.main import app
from app.models import LlmCall, WorkflowRun, WorkflowTask
from app.workflow import selftest  # noqa: F401
from app.workflow.engine import Engine as WfEngine
from app.workflow.engine import create_run

FAKE_KEYS = {
    "MISTRAL_API_KEY": "mk-secret-1",
    "GEMINI_API_KEY": "gk-secret-2",
    "GROQ_API_KEY": "qk-secret-3",
}
LIVE = {
    "mistral": ["mistral-large-latest", "mistral-medium-latest", "mistral-small-latest"],
    "gemini": ["models/gemini-2.5-pro", "models/gemini-2.5-flash"],
    "groq": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"],
}


class Resp:
    def __init__(self, status: int, body, headers: dict | None = None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


def completion(content: str) -> dict:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


GOOD = json.dumps({"sum": 42, "capital_of_iran": "Tehran", "confidence": 0.9})


class FakeHttp:
    """Per-provider scripted behaviour. `chat[provider]` is a list consumed per call; the last
    entry repeats. Entries: a JSON string (200 completion) or (status, body, headers)."""

    def __init__(self):
        self.models: dict[str, object] = dict(LIVE)
        self.chat: dict[str, list] = defaultdict(lambda: [GOOD])
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method, url, headers=None, timeout=None, json=None, params=None):
        prov = next(
            p
            for p in (
                "mistral",
                "googleapis",
                "groq",
                "cloudflare",
                "github",
                "openrouter",
                "11434",
                "z.ai",
                "deepseek",
                "moonshot",
                "example.test",
            )
            if p in url
        )
        prov = {
            "googleapis": "gemini",
            "11434": "ollama",
            "z.ai": "zai",
            "example.test": "acme",
        }.get(prov, prov)
        self.calls.append((prov, url, dict(headers or {})))
        if method == "GET":
            live = self.models.get(prov, [])
            if isinstance(live, tuple):
                return Resp(*live)
            return Resp(200, {"data": [{"id": i} for i in live]})
        script = self.chat[prov]
        step = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(step, tuple):
            return Resp(*step)
        return Resp(200, completion(step))


@pytest.fixture
def sf(engine: Engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


def make_gateway(sf, http: FakeHttp, keys=FAKE_KEYS, settings: dict | None = None,
                 **kw) -> tuple[Gateway, list[float]]:  # fmt: skip
    settings = Settings(_env_file=None, **(settings or {}))
    slept: list[float] = []
    gw = Gateway(
        settings,
        sf,
        lambda p, k, a: OpenAICompatClient(p, k, a, session=http),
        sleep=slept.append,
        env=dict(keys),
        **kw,
    )
    return gw, slept


MSG = [{"role": "user", "content": "hi"}]


# ---------- helpers ----------


def test_retry_after_parsing() -> None:
    assert parse_retry_after({"Retry-After": "7"}) == 7
    assert parse_retry_after({"x-ratelimit-reset-requests": "1m2.5s"}) == pytest.approx(62.5)
    assert parse_retry_after({"x-ratelimit-reset-tokens": "450ms"}) == pytest.approx(0.45)
    assert parse_retry_after({"x-ratelimit-reset-requests": "2h"}) == 7200
    future = (datetime.now(UTC) + timedelta(seconds=30)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert 25 < parse_retry_after({"retry-after": future}) <= 30
    assert parse_retry_after({}) is None


def test_extract_json_variants() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('Sure! {"a": 3} hope that helps') == {"a": 3}
    with pytest.raises(ValueError):
        extract_json("no json here")


# ---------- probing & routing ----------


def test_probe_statuses_and_verification(sf) -> None:
    http = FakeHttp()
    http.models["groq"] = (403, {"error": {"message": "Forbidden"}})  # geo-blocked
    http.models["mistral"] = ["mistral-small-latest"]  # only one candidate actually served
    gw, _ = make_gateway(sf, http)
    assert gw.probe("groq").status == "forbidden"
    m = gw.probe("mistral")
    assert m.status == "ok" and m.verified_models == ["mistral-small-latest"]
    assert gw.probe("gemini").verified_models == ["gemini-2.5-pro", "gemini-2.5-flash"]
    assert gw.probe("cloudflare").status == "not_configured"  # no token
    calls = len(http.calls)
    gw.probe("mistral")  # cached within TTL
    assert len(http.calls) == calls
    gw.probe("mistral", force=True)
    assert len(http.calls) == calls + 1


def test_routes_to_best_reachable_model_and_falls_back_when_blocked(sf) -> None:
    http = FakeHttp()
    gw, _ = make_gateway(sf, http)
    out = gw.complete("t", "strong", MSG)
    assert (out.result.provider, out.result.model) == ("gemini", "gemini-2.5-pro")
    # Without VPN: Gemini and Groq geo-blocked -> best reachable strong model (Mistral Large).
    http.models["gemini"] = (403, "Forbidden")
    http.models["groq"] = (403, "Forbidden")
    for code in ("gemini", "groq"):
        gw.probe(code, force=True)
    out = gw.complete("t", "strong", MSG)
    assert (out.result.provider, out.result.model) == ("mistral", "mistral-large-latest")
    skipped = {a["provider"]: a["skipped"] for a in out.attempts if "skipped" in a}
    assert skipped["gemini"] == "provider forbidden"


def test_failover_on_server_errors_with_bounded_retries(sf) -> None:
    http = FakeHttp()
    http.chat["gemini"] = [(500, "boom")]
    gw, slept = make_gateway(sf, http)
    out = gw.complete("t", "strong", MSG)
    errors = [a for a in out.attempts if a.get("error")]
    assert [e["model"] for e in errors] == ["gemini-2.5-pro"] * 3  # 3 tries then move on
    assert out.result.model == "openai/gpt-oss-120b"  # next best: Groq
    assert len(slept) == 2 and all(1 <= s <= 3 for s in slept)  # backoff + jitter
    with sf() as db:
        rows = db.scalars(select(LlmCall).order_by(LlmCall.id)).all()
    assert [r.status for r in rows] == ["error", "error", "error", "ok"]
    assert rows[0].http_status == 500 and rows[-1].latency_ms is not None


def test_rate_limit_respects_retry_after_or_moves_on(sf) -> None:
    http = FakeHttp()
    http.chat["gemini"] = [(429, "slow down", {"Retry-After": "3"}), GOOD]
    gw, slept = make_gateway(sf, http)
    out = gw.complete("t", "strong", MSG)
    assert out.result.provider == "gemini" and 3 <= slept[0] < 4
    http.chat["gemini"] = [(429, "daily cap", {"Retry-After": "3600"})]
    out = gw.complete("t", "strong", MSG)
    assert out.result.provider == "groq"  # did not wait an hour


def test_auth_error_opens_circuit_and_reprobe_is_needed(sf) -> None:
    http = FakeHttp()
    http.chat["gemini"] = [(401, "bad key")]
    gw, slept = make_gateway(sf, http)
    gw.complete("t", "strong", MSG)
    assert slept == []  # auth errors are not retried
    out = gw.complete("t", "strong", MSG)
    skipped = {(a["provider"], a["model"]): a["skipped"] for a in out.attempts if "skipped" in a}
    assert skipped[("gemini", "gemini-2.5-pro")] == "circuit open"


def test_budget_exhaustion_skips_model(sf) -> None:
    http = FakeHttp()
    gw, _ = make_gateway(sf, http)
    with sf() as db:  # gemini-2.5-pro: 5 RPM documented
        for _ in range(5):
            db.add(
                LlmCall(
                    created_at=datetime.now(UTC),
                    provider="gemini",
                    model="gemini-2.5-pro",
                    task="x",
                    status="ok",
                    http_status=200,
                )
            )
        db.commit()
    out = gw.complete("t", "strong", MSG)
    assert out.result.model != "gemini-2.5-pro"
    assert any(a.get("skipped") == "budget exhausted (rpm)" for a in out.attempts)


def test_all_failing_raises_and_never_fabricates(sf) -> None:
    http = FakeHttp()
    for p in ("gemini", "groq", "mistral"):
        http.chat[p] = [(503, "down")]
    gw, _ = make_gateway(sf, http, max_attempts=6)
    with pytest.raises(LlmUnavailable) as info:
        gw.complete("t", "strong", MSG)
    tried = [a for a in info.value.attempts if a.get("error")]
    assert len(tried) == 6  # global attempt cap respected


def test_fast_tier_never_escalates_and_strong_falls_back_to_fast(sf) -> None:
    http = FakeHttp()
    gw, _ = make_gateway(sf, http, keys={"MISTRAL_API_KEY": "k"})
    http.models["mistral"] = ["mistral-small-latest"]  # no strong model available
    assert gw.complete("t", "strong", MSG).result.model == "mistral-small-latest"
    assert gw.complete("t", "fast", MSG).result.model == "mistral-small-latest"


class Answer(BaseModel):
    sum: int
    capital_of_iran: str
    confidence: float


def test_structured_output_repair_then_next_provider(sf) -> None:
    http = FakeHttp()
    http.chat["gemini"] = ['{"sum": "forty-two"}', GOOD]  # invalid, then repaired
    gw, _ = make_gateway(sf, http)
    ans, out = gw.structured("t", "strong", MSG, Answer)
    assert ans.sum == 42 and out.result.provider == "gemini"
    assert any(a.get("error") == "malformed_output" for a in out.attempts)
    http.chat["gemini"] = ["not json at all"]  # stays invalid even after repair
    ans, out = gw.structured("t", "strong", MSG, Answer)
    assert out.result.provider == "groq" and ans.capital_of_iran == "Tehran"


def test_rate_limited_repair_waits_and_keeps_the_model(sf) -> None:
    """Seen live on Z.ai's one-request free tier: the model answered, the repair hit 429 and the
    model was dropped. Now the repair waits once and retries on the same model."""
    http = FakeHttp()
    http.chat["gemini"] = ['{"sum": "forty-two"}', (429, "busy", {"Retry-After": "1"}), GOOD]
    gw, _ = make_gateway(sf, http)
    ans, out = gw.structured("t", "strong", MSG, Answer)
    assert ans.sum == 42 and out.result.provider == "gemini"
    http.chat["gemini"] = ['{"sum": "x"}', (429, "busy"), (429, "busy"), GOOD]  # bounded: 1 retry
    ans, out = gw.structured("t", "strong", MSG, Answer)
    assert out.result.provider == "groq"


def test_preferred_model_goes_first_even_from_another_tier(sf) -> None:
    http = FakeHttp()
    gw, _ = make_gateway(sf, http)
    out = gw.complete("t", "fast", MSG, prefer=("gemini", "gemini-2.5-pro"))
    assert (out.result.provider, out.result.model) == ("gemini", "gemini-2.5-pro")
    out = gw.complete("t", "fast", MSG, prefer=("gemini", "no-such-model"))
    assert any(a.get("skipped") == "unknown" for a in out.attempts) and out.result.model


def test_keys_never_leak_into_records_or_errors(sf) -> None:
    http = FakeHttp()
    http.chat["gemini"] = [(401, "invalid")]
    gw, _ = make_gateway(sf, http)
    out = gw.complete("t", "strong", MSG)
    blob = json.dumps(out.attempts)
    with sf() as db:
        blob += json.dumps([vars(r) for r in db.scalars(select(LlmCall))], default=str)
    for secret in FAKE_KEYS.values():
        assert secret not in blob
    sent = [h.get("Authorization") for p, _, h in http.calls if p == "gemini"]
    assert sent and all(h == "Bearer gk-secret-2" for h in sent)  # only sent to its provider


def test_client_classifies_transport_errors() -> None:
    import requests

    class Boom:
        def request(self, *a, **k):
            raise requests.ConnectionError("x")

    from app.llm.catalog import PROVIDERS

    c = OpenAICompatClient(PROVIDERS["mistral"], "k", session=Boom())
    with pytest.raises(LlmError) as info:
        c.chat("m", MSG)
    assert info.value.kind == "unreachable" and info.value.retryable


# ---------- workflows ----------


def test_selftest_workflow_completes_and_resumes_after_outage(sf) -> None:
    http = FakeHttp()
    for p in ("gemini", "groq", "mistral"):
        http.chat[p] = [(503, "down")]
    gw, _ = make_gateway(sf, http)
    eng = WfEngine(sf, gw)
    with sf() as db:
        run, created = create_run(db, "llm_selftest", "k1", "test")
        again, created2 = create_run(db, "llm_selftest", "k1", "test")
        assert created and not created2 and again.id == run.id  # no duplicate runs
    assert eng.execute(run.id) == "incomplete"
    with sf() as db:
        tasks = {t.name: t for t in db.scalars(select(WorkflowTask))}
    assert tasks["probe"].status == "completed"
    assert tasks["fast_check"].status == "failed" and "no LLM provider" in tasks["fast_check"].error
    assert tasks["fast_check"].attempts == 1  # one try per execution, not a retry storm

    for p in ("gemini", "groq", "mistral"):  # providers recover
        http.chat[p] = [GOOD]
    gw.breakers.clear()
    assert eng.execute(run.id) == "completed"
    with sf() as db:
        tasks = {t.name: t for t in db.scalars(select(WorkflowTask))}
    assert tasks["probe"].attempts == 1  # completed stage was not re-run
    assert tasks["strong_check"].output["sum_correct"] is True
    assert tasks["strong_check"].provider == "gemini"


def test_recover_marks_interrupted_runs_resumable(sf) -> None:
    gw, _ = make_gateway(sf, FakeHttp())
    eng = WfEngine(sf, gw)
    with sf() as db:
        run, _ = create_run(db, "llm_selftest", "k2")
        run.status = "running"
        run.tasks[0].status = "running"
        db.commit()
    assert eng.recover() == 1
    with sf() as db:
        r = db.get(WorkflowRun, run.id)
        assert r.status == "incomplete" and r.tasks[0].status == "pending"


# ---------- API ----------


def test_api_providers_never_expose_keys_and_selftest(client, sf) -> None:
    http = FakeHttp()
    gw, _ = make_gateway(sf, http)

    class SyncEngine(WfEngine):
        def submit(self, run_id):
            self.execute(run_id)
            return True

    app.dependency_overrides[get_gateway] = lambda: gw
    app.dependency_overrides[get_engine_runtime] = lambda: SyncEngine(sf, gw)
    r = client.post("/api/llm/providers/check")
    body = r.text
    assert r.status_code == 200 and all(v not in body for v in FAKE_KEYS.values())
    by = {p["code"]: p for p in r.json()}
    assert by["mistral"]["configured"] and by["mistral"]["status"] == "ok"
    assert by["cloudflare"]["status"] == "not_configured" and by["cloudflare"]["key_env"]
    run = client.post("/api/workflows/selftest").json()
    full = client.get(f"/api/workflows/{run['id']}").json()
    assert full["status"] == "completed"
    log = client.get("/api/llm/calls").json()
    assert log and log[0]["provider"] in ("gemini", "groq")
    assert client.post(f"/api/workflows/{run['id']}/resume").json()["status"] == "completed"


def test_failover_summary_is_readable() -> None:
    from app.workflow.engine import summarize

    att = [{"provider": "a", "model": "x", "error": "server"}] * 2 + [
        {"provider": "b", "model": "y", "skipped": "not configured"}
    ] * 3
    assert summarize(att) == "tried 2 (server x2); skipped 3 (not configured x3)"
    assert summarize([]) == "no candidates"


# ---------- paid models, policy, custom providers ----------

PAID_KEYS = {"DEEPSEEK_API_KEY": "dk-1", "ZAI_API_KEY": "zk-2", "MISTRAL_API_KEY": "mk-3"}


def _live(http: FakeHttp) -> None:
    http.models["deepseek"] = ["deepseek-reasoner", "deepseek-chat"]
    http.models["zai"] = ["glm-5.3", "glm-4.7-flash"]


def test_paid_models_blocked_by_default(sf) -> None:
    http = FakeHttp()
    _live(http)
    gw, _ = make_gateway(sf, http, keys=PAID_KEYS)
    out = gw.complete("t", "strong", MSG)
    assert out.result.model == "mistral-large-latest"  # free; DeepSeek/GLM-5.3 never touched
    reasons = {a["model"]: a["skipped"] for a in out.attempts if "skipped" in a}
    assert reasons["deepseek-reasoner"] == "paid model (free-only mode)"
    assert not any("deepseek" in url for _, url, _ in http.calls if "chat" in url)


def test_paid_requires_both_opt_ins(sf) -> None:
    http = FakeHttp()
    _live(http)
    only_flag, _ = make_gateway(sf, http, keys=PAID_KEYS, settings={"FORSYN_LLM_FREE_ONLY": False})
    out = only_flag.complete("t", "strong", MSG)
    assert out.result.provider == "mistral"
    assert any(a.get("skipped") == "paid provider not enabled" for a in out.attempts)


def test_prefer_free_vs_best_answers_ordering(sf) -> None:
    http = FakeHttp()
    _live(http)
    opt_in = {"FORSYN_LLM_FREE_ONLY": False, "FORSYN_LLM_PAID_PROVIDERS": ["deepseek", "zai"]}
    gw, _ = make_gateway(sf, http, keys=PAID_KEYS, settings=opt_in)
    assert gw.complete("t", "strong", MSG).result.model == "mistral-large-latest"  # free first
    http.chat["mistral"] = [(503, "down")]
    gw2, _ = make_gateway(sf, http, keys=PAID_KEYS, settings=opt_in)
    assert gw2.complete("t", "strong", MSG).result.provider in ("deepseek", "zai")  # paid fallback
    best, _ = make_gateway(
        sf, http, keys=PAID_KEYS, settings={**opt_in, "FORSYN_LLM_PREFER_FREE": False}
    )
    assert best.complete("t", "strong", MSG).result.model == "deepseek-reasoner"  # quality 90


def test_paid_daily_token_cap(sf) -> None:
    http = FakeHttp()
    _live(http)
    opt_in = {
        "FORSYN_LLM_FREE_ONLY": False,
        "FORSYN_LLM_PAID_PROVIDERS": ["deepseek"],
        "FORSYN_LLM_PREFER_FREE": False,
        "FORSYN_LLM_PAID_DAILY_TOKENS": 1000,
    }
    gw, _ = make_gateway(sf, http, keys={"DEEPSEEK_API_KEY": "dk"}, settings=opt_in)
    with sf() as db:
        db.add(
            LlmCall(
                created_at=datetime.now(UTC),
                provider="deepseek",
                model="deepseek-chat",
                task="x",
                status="ok",
                http_status=200,
                prompt_tokens=900,
                completion_tokens=200,
            )
        )
        db.commit()
    with pytest.raises(LlmUnavailable) as info:
        gw.complete("t", "strong", MSG)
    assert {a.get("skipped") for a in info.value.attempts if a["provider"] == "deepseek"} == {
        "paid daily token cap reached"
    }


def test_custom_openai_compatible_provider(sf) -> None:
    custom = [
        {
            "code": "acme",
            "name": "Acme LLM",
            "base_url": "https://api.example.test/v1",
            "key_env": "ACME_API_KEY",
            "models": [{"id": "acme-1", "tier": "strong", "quality": 99, "paid": False}],
        },
        {
            "code": "mistral",
            "name": "clash",
            "base_url": "https://x",
            "key_env": "X_KEY",
            "models": [{"id": "m"}],
        },
        {"code": "Bad Code!", "name": "bad", "base_url": "ftp://x", "key_env": "k", "models": []},
    ]
    http = FakeHttp()
    http.models["acme"] = ["acme-1"]
    gw, _ = make_gateway(
        sf, http, keys={"ACME_API_KEY": "ak"}, settings={"FORSYN_LLM_CUSTOM_PROVIDERS": custom}
    )
    assert "acme" in gw.providers and len(gw.config_errors) == 2
    assert any("clashes" in e for e in gw.config_errors)
    out = gw.complete("t", "strong", MSG)
    assert (out.result.provider, out.result.model) == ("acme", "acme-1")
    sent = [h.get("Authorization") for p, _, h in http.calls if p == "acme"]
    assert sent and all(h == "Bearer ak" for h in sent)


def test_custom_models_default_to_paid(sf) -> None:
    custom = [
        {
            "code": "acme",
            "name": "Acme",
            "base_url": "https://api.example.test/v1",
            "key_env": "ACME_API_KEY",
            "models": [{"id": "acme-1"}],
        }
    ]
    http = FakeHttp()
    http.models["acme"] = ["acme-1"]
    gw, _ = make_gateway(
        sf, http, keys={"ACME_API_KEY": "ak"}, settings={"FORSYN_LLM_CUSTOM_PROVIDERS": custom}
    )
    with pytest.raises(LlmUnavailable) as info:
        gw.complete("t", "fast", MSG)
    assert any(a.get("skipped") == "paid model (free-only mode)" for a in info.value.attempts)


def test_policy_endpoint(client, sf) -> None:
    gw, _ = make_gateway(
        sf, FakeHttp(), keys=PAID_KEYS, settings={"FORSYN_LLM_CUSTOM_PROVIDERS": [{"code": "x"}]}
    )
    app.dependency_overrides[get_gateway] = lambda: gw
    p = client.get("/api/llm/policy").json()
    assert p["free_only"] is True and p["paid_providers_enabled"] == []
    assert {"deepseek", "zai", "moonshot"} <= set(p["paid_tokens_24h"])
    assert p["config_errors"] and "custom provider #1" in p["config_errors"][0]
    prov = {x["code"]: x for x in client.get("/api/llm/providers").json()}
    assert prov["deepseek"]["models"][0]["paid"] is True
    assert prov["zai"]["models"][1]["paid"] is False  # GLM flash is free


def test_unlisted_free_models_confirmed_by_test_call_never_paid(sf) -> None:
    http = FakeHttp()
    http.models["zai"] = ["glm-5.3"]  # Z.ai omits its free Flash models from /models
    http.chat["zai"] = [GOOD]
    gw, _ = make_gateway(sf, http, keys={"ZAI_API_KEY": "zk"})
    st = gw.probe("zai")
    assert set(st.verified_models) == {"glm-5.3", "glm-4.7-flash", "glm-4.5-flash"}
    test_calls = [u for p, u, _ in http.calls if p == "zai" and u.endswith("/chat/completions")]
    assert len(test_calls) == 2  # one per unlisted FREE model; glm-5.3 (paid) never called
    out = gw.complete("t", "strong", MSG)  # free-only: strong falls back to free GLM Flash
    assert out.result.model == "glm-4.7-flash"
    with sf() as db:
        assert {r.task for r in db.scalars(select(LlmCall))} == {"probe", "t"}


def test_unlisted_model_not_found_is_not_confirmed(sf) -> None:
    http = FakeHttp()
    http.models["zai"] = []
    http.chat["zai"] = [(404, "model not found")]
    gw, _ = make_gateway(sf, http, keys={"ZAI_API_KEY": "zk"})
    assert gw.probe("zai").verified_models == []
    http.chat["zai"] = [(200, {"choices": [{"message": {"content": ""}}]})]  # empty reasoning reply
    assert "glm-4.7-flash" in gw.probe("zai", force=True).verified_models


def test_model_extra_body_sent_and_timeouts_retried_once(sf) -> None:
    http = FakeHttp()
    http.models["zai"] = ["glm-5.3"]
    gw, _ = make_gateway(sf, http, keys={"ZAI_API_KEY": "zk"})
    sent = []
    orig = http.request

    def spy(method, url, headers=None, timeout=None, json=None, params=None):
        if json:
            sent.append((json, timeout))
        return orig(method, url, headers, timeout, json, params)

    http.request = spy
    gw.complete("t", "fast", MSG)
    body, timeout = sent[-1]
    assert body["thinking"] == {"type": "disabled"} and timeout == 180  # per-model/provider
    import requests

    calls = []

    def slow(method, url, headers=None, timeout=None, json=None, params=None):
        if method == "POST" and json and json.get("max_tokens", 0) > 1:
            calls.append(json["model"])
            raise requests.Timeout("slow")
        return orig(method, url, headers, timeout, json, params)

    http.request = slow
    with pytest.raises(LlmUnavailable):
        gw.complete("t", "fast", MSG)
    assert calls.count("glm-4.7-flash") == 2  # first try + one retry, not three


def test_submit_marks_run_pending_before_returning(sf) -> None:
    gw, _ = make_gateway(sf, FakeHttp())

    class NoPool(WfEngine):
        pass

    eng = NoPool(sf, gw)
    eng.pool.submit = lambda *a, **k: None  # don't execute; just observe the status
    with sf() as db:
        run, _ = create_run(db, "llm_selftest", "k-pending")
        run.status = "incomplete"
        db.commit()
    assert eng.submit(run.id) is True
    with sf() as db:
        assert db.get(WorkflowRun, run.id).status == "pending"
    assert eng.submit(run.id) is False  # already active: duplicate execution refused
