"""Provider-independent LLM gateway: routing, failover, budgets, circuit breakers, validation.

If every eligible provider fails, `LlmUnavailable` is raised: callers must mark their work
pending/incomplete. Nothing here ever fabricates a completion.
"""

import json
import os
import random
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from dotenv import dotenv_values
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import REPO_ROOT, Settings
from app.llm.catalog import ModelDef, ProviderDef, build_providers, candidates
from app.llm.client import ChatResult, LlmError, OpenAICompatClient
from app.models import LlmCall, LlmProviderState


def default_env() -> dict[str, str]:
    """Process environment over the repo .env file (keys are looked up by name)."""
    file_vals = {k: v for k, v in dotenv_values(REPO_ROOT / ".env").items() if v}
    return {**file_vals, **os.environ}


class LlmUnavailable(Exception):
    def __init__(self, message: str, attempts: list[dict]):
        super().__init__(message)
        self.attempts = attempts


@dataclass
class Breaker:
    failures: int = 0
    open_until: float = 0.0


@dataclass
class Outcome:
    result: ChatResult
    attempts: list[dict] = field(default_factory=list)


def extract_json(text: str) -> dict:
    """Parse a JSON object from a completion, tolerating code fences or surrounding prose."""
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.S)
    if fence:
        t = fence.group(1)
    elif not t.startswith("{"):
        start, end = t.find("{"), t.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("no JSON object found")
        t = t[start : end + 1]
    obj = json.loads(t)
    if not isinstance(obj, dict):
        raise ValueError("top-level JSON is not an object")
    return obj


class Gateway:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        client_factory: Callable[[ProviderDef, str | None, str | None], OpenAICompatClient]
        | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_attempts: int = 8,
        deadline_s: float = 180.0,
        max_wait_s: float = 20.0,
        env: dict[str, str] | None = None,
    ):
        self.s = settings
        self.sf = session_factory
        self.client_factory = client_factory or (lambda p, k, a: OpenAICompatClient(p, k, a))
        self.sleep, self.clock = sleep, clock
        self.max_attempts, self.deadline_s, self.max_wait_s = max_attempts, deadline_s, max_wait_s
        self.breakers: dict[tuple[str, str], Breaker] = {}
        self.env = default_env() if env is None else env
        self.providers, self.config_errors = build_providers(settings.llm_custom_providers)
        self.sems = {code: threading.BoundedSemaphore(2) for code in self.providers}
        self._lock = threading.Lock()

    # ---------- configuration ----------

    def key(self, code: str) -> str | None:
        if code == "ollama":
            return "local" if self.s.ollama_enabled else None
        return self.env.get(self.providers[code].key_env) or None

    def configured(self, code: str) -> bool:
        if self.key(code) is None:
            return False
        return code != "cloudflare" or bool(self.env.get("CLOUDFLARE_ACCOUNT_ID"))

    def paid_block(self, p: ProviderDef, m: ModelDef) -> str | None:
        """Why a paid model may not be used (None if allowed). Two explicit opt-ins needed."""
        if not m.paid:
            return None
        if self.s.llm_free_only:
            return "paid model (free-only mode)"
        if p.code not in self.s.llm_paid_providers:
            return "paid provider not enabled"
        return None

    def paid_tokens_24h(self, code: str) -> int:
        since = datetime.now(UTC) - timedelta(days=1)
        with self.sf() as db:
            q = select(
                func.coalesce(func.sum(LlmCall.prompt_tokens), 0)
                + func.coalesce(func.sum(LlmCall.completion_tokens), 0)
            ).where(LlmCall.provider == code, LlmCall.created_at >= since)
            return int(db.scalar(q) or 0)

    def client(self, p: ProviderDef) -> OpenAICompatClient:
        return self.client_factory(p, self.key(p.code), self.env.get("CLOUDFLARE_ACCOUNT_ID"))

    # ---------- reachability & model verification ----------

    def probe(self, code: str, force: bool = False) -> LlmProviderState:
        """Live check: list the provider's models with our key. Cached for llm_probe_ttl_s, so a
        newly connected VPN is picked up on the next check (or immediately with force=True)."""
        p = self.providers[code]
        now = datetime.now(UTC)
        with self.sf() as db:
            st = db.get(LlmProviderState, code)
            fresh = st and now - _utc(st.checked_at) < timedelta(seconds=self.s.llm_probe_ttl_s)
            if st and fresh and not force and st.status != "not_configured":
                return st
            if not self.configured(code):
                status, verified, detail = "not_configured", [], "no API key configured"
            else:
                try:
                    client = self.client(p)
                    live = client.list_models()
                    ids = [m.id for m in p.models] or sorted(live)
                    verified = [i for i in ids if i in live]
                    for m in p.models:  # free models the provider leaves out of /models
                        if not m.listed and not m.paid and self._test_call(client, p, m):
                            verified.append(m.id)
                    if code == "openrouter" and self.s.llm_free_only:
                        verified = [i for i in verified if i.endswith(":free")]
                    status = "ok"
                    detail = f"{len(verified)} of {len(ids)} candidate models confirmed"
                except LlmError as exc:
                    status, verified, detail = exc.kind, [], str(exc)[:300]
            st = st or LlmProviderState(provider=code)
            st.status, st.verified_models, st.checked_at, st.detail = status, verified, now, detail
            db.add(st)
            db.commit()
            db.refresh(st)
            return st

    def _test_call(self, client: OpenAICompatClient, p: ProviderDef, m: ModelDef) -> bool:
        """1-token request confirming an unlisted FREE model is served. Never used for paid."""
        assert not m.paid
        try:
            res = client.chat(
                m.id, [{"role": "user", "content": "ping"}], max_tokens=1, extra=dict(m.extra_body)
            )
        except LlmError as err:
            self._record(p.code, m.id, "probe", None, None, err)
            # Busy, or an empty 1-token reply from a reasoning model: it exists and is served.
            return err.kind in ("rate_limited", "server", "malformed_output", "timeout")
        self._record(p.code, m.id, "probe", None, res, None)
        return True

    # ---------- budgets ----------

    def _count(self, db: Session, provider: str, model: str | None, since: datetime) -> int:
        q = (
            select(func.count())
            .select_from(LlmCall)
            .where(
                LlmCall.provider == provider,
                LlmCall.created_at >= since,
                LlmCall.http_status.is_not(None) | (LlmCall.status == "ok"),
            )
        )
        if model:
            q = q.where(LlmCall.model == model)
        return db.scalar(q) or 0

    def budget_ok(self, p: ProviderDef, m: ModelDef) -> str | None:
        """None if a call is allowed now, else the reason. Counts requests that reached the
        provider; daily limits use a rolling 24h window (conservative vs any calendar reset)."""
        now = datetime.now(UTC)
        with self.sf() as db:
            if m.rpm and self._count(db, p.code, m.id, now - timedelta(minutes=1)) >= m.rpm:
                return "rpm"
            if m.rpd and self._count(db, p.code, m.id, now - timedelta(days=1)) >= m.rpd:
                return "rpd"
            if (
                p.account_rpm
                and self._count(db, p.code, None, now - timedelta(minutes=1)) >= p.account_rpm
            ):
                return "account_rpm"
        return None

    def _record(
        self,
        p: str,
        m: str,
        task: str,
        wt: int | None,
        res: ChatResult | None,
        err: LlmError | None,
    ) -> None:
        with self.sf() as db:
            db.add(
                LlmCall(
                    created_at=datetime.now(UTC),
                    provider=p,
                    model=m,
                    task=task,
                    workflow_task_id=wt,
                    status="ok" if res else "error",
                    error_kind=err.kind if err else None,
                    http_status=(200 if res else err.status),
                    latency_ms=res.latency_ms if res else None,
                    prompt_tokens=res.prompt_tokens if res else None,
                    completion_tokens=res.completion_tokens if res else None,
                )
            )
            db.commit()

    # ---------- circuit breakers ----------

    def _breaker(self, p: str, m: str) -> Breaker:
        return self.breakers.setdefault((p, m), Breaker())

    def _trip(self, p: str, m: str, err: LlmError) -> None:
        b = self._breaker(p, m)
        b.failures += 1
        if err.kind in ("auth", "forbidden", "not_found"):
            b.open_until = self.clock() + 3600  # needs a config/network change; re-probe clears
        elif b.failures >= 3:
            b.open_until = self.clock() + min(900, 60 * 2 ** (b.failures - 3))

    # ---------- completion with failover ----------

    def eligible(
        self,
        tier: str,
        need_tokens: int,
        json_needed: bool,
        exclude: set[tuple[str, str]],
        prefer: tuple[str, str] | None = None,
    ) -> tuple[list[tuple[ProviderDef, ModelDef]], list[dict]]:
        """Eligible (provider, model) pairs, best first. A `prefer`red model (the user's choice
        for a role) goes first, from any tier, but must pass the same checks; the usual chain
        follows as fallback."""
        ok, skipped = [], []
        states = {code: self.probe(code) for code in self.providers if self.configured(code)}
        chain = candidates(tier, self.providers, self.s.llm_prefer_free)
        if prefer:
            p = self.providers.get(prefer[0])
            m = next((x for x in p.models if x.id == prefer[1]), None) if p else None
            if m is None:
                skipped.append({"provider": prefer[0], "model": prefer[1], "skipped": "unknown"})
            else:
                chain = [(p, m)] + [(a, b) for a, b in chain if (a.code, b.id) != prefer]
        for p, m in chain:
            reason = None
            if (p.code, m.id) in exclude:
                reason = "excluded"
            elif p.code not in states:
                reason = "not configured"
            elif states[p.code].status != "ok":
                reason = f"provider {states[p.code].status}"
            elif (pb := self.paid_block(p, m)) is not None:
                reason = pb
            elif m.paid and self.paid_tokens_24h(p.code) >= self.s.llm_paid_daily_tokens:
                reason = "paid daily token cap reached"
            elif m.id not in states[p.code].verified_models:
                reason = "model not confirmed by provider"
            elif self._breaker(p.code, m.id).open_until > self.clock():
                reason = "circuit open"
            elif need_tokens > m.context:
                reason = "context too small"
            elif (b := self.budget_ok(p, m)) is not None:
                reason = f"budget exhausted ({b})"
            if reason:
                skipped.append({"provider": p.code, "model": m.id, "skipped": reason})
            else:
                ok.append((p, m))
        return ok, skipped

    def complete(
        self,
        task: str,
        tier: str,
        messages: list[dict],
        json_mode: bool = False,
        max_tokens: int = 2048,
        workflow_task_id: int | None = None,
        exclude: set[tuple[str, str]] | None = None,
        deadline_s: float | None = None,
        prefer: tuple[str, str] | None = None,
    ) -> Outcome:
        need = sum(len(m.get("content", "")) for m in messages) // 3 + max_tokens
        cands, attempts = self.eligible(tier, need, json_mode, exclude or set(), prefer)
        start, total = self.clock(), 0
        for p, m in cands:
            for i in range(3):  # bounded retries per model
                if total >= self.max_attempts or self.clock() - start > (
                    deadline_s or self.deadline_s
                ):
                    raise LlmUnavailable("attempt or time budget exhausted", attempts)
                total += 1
                try:
                    with self.sems[p.code]:
                        res = self.client(p).chat(
                            m.id,
                            messages,
                            max_tokens,
                            0.2,
                            json_mode and m.json_mode,
                            dict(m.extra_body),
                        )
                except LlmError as err:
                    self._record(p.code, m.id, task, workflow_task_id, None, err)
                    attempts.append(
                        {"provider": p.code, "model": m.id, "error": err.kind, "status": err.status}
                    )
                    wait = None
                    if err.kind == "rate_limited" and (err.retry_after or 0) <= self.max_wait_s:
                        wait = (err.retry_after or 2**i) + random.random()
                    elif err.retryable and err.kind != "rate_limited":
                        wait = min(self.max_wait_s, 2**i) + random.random()
                    # A timed-out request already cost minutes: retry it at most once.
                    if wait is None or i == 2 or (err.kind == "timeout" and i >= 1):
                        self._trip(p.code, m.id, err)
                        break
                    self.sleep(wait)
                    continue
                self._record(p.code, m.id, task, workflow_task_id, res, None)
                self.breakers[(p.code, m.id)] = Breaker()
                attempts.append(
                    {"provider": p.code, "model": m.id, "ok": True, "latency_ms": res.latency_ms}
                )
                return Outcome(res, attempts)
        raise LlmUnavailable("no eligible provider succeeded", attempts)

    def structured[T: BaseModel](
        self,
        task: str,
        tier: str,
        messages: list[dict],
        schema: type[T],
        max_tokens: int = 2048,
        workflow_task_id: int | None = None,
        check: Callable[[T], None] | None = None,
        deadline_s: float | None = None,
        prefer: tuple[str, str] | None = None,
    ) -> tuple[T, Outcome]:
        """Completion validated against `schema`. One repair round per model; a model that still
        returns invalid output is excluded and the next candidate is tried."""
        system = {
            "role": "system",
            "content": (
                "Respond with ONE JSON object only (no prose, no code fences) validating against "
                f"this JSON Schema:\n{json.dumps(schema.model_json_schema())}"
            ),
        }
        msgs = [system, *messages]
        exclude: set[tuple[str, str]] = set()
        log: list[dict] = []
        while True:
            try:
                out = self.complete(
                    task, tier, msgs, True, max_tokens, workflow_task_id, exclude, deadline_s,
                    prefer,
                )  # fmt: skip
            except LlmUnavailable as exc:
                raise LlmUnavailable(str(exc), log + exc.attempts) from exc
            log += out.attempts
            r = out.result
            for repair in (False, True):
                try:
                    parsed = schema.model_validate(extract_json(r.content))
                    if check:
                        check(parsed)  # semantic checks (e.g. citations) -> repair on failure
                    return parsed, Outcome(r, log)
                except (ValueError, ValidationError) as exc:
                    log.append(
                        {
                            "provider": r.provider,
                            "model": r.model,
                            "error": "malformed_output",
                            "detail": str(exc)[:200],
                        }
                    )
                    if repair:
                        break
                    fix = [
                        *msgs,
                        {"role": "assistant", "content": r.content},
                        {
                            "role": "user",
                            "content": f"That output was invalid: {str(exc)[:500]}. "
                            "Return only the corrected JSON object.",
                        },
                    ]
                    p = self.providers[r.provider]
                    m = next(x for x in p.models if x.id == r.model)
                    repaired = None
                    # A rate limit on the repair is temporary (e.g. Z.ai's one-request-at-a-time
                    # free tier): wait once and retry rather than dropping a model that answered.
                    for i in range(2):
                        try:
                            with self.sems[p.code]:
                                repaired = self.client(p).chat(
                                    m.id, fix, max_tokens, 0.0, m.json_mode, dict(m.extra_body)
                                )
                            self._record(p.code, m.id, task, workflow_task_id, repaired, None)
                            break
                        except LlmError as err:
                            self._record(p.code, m.id, task, workflow_task_id, None, err)
                            log.append({"provider": p.code, "model": m.id, "error": err.kind})
                            if i or err.kind != "rate_limited":
                                break
                            self.sleep(min(self.max_wait_s, err.retry_after or 5) + random.random())
                    if repaired is None:
                        break
                    r = repaired
            exclude.add((r.provider, r.model))


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
