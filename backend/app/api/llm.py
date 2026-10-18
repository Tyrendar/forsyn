import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.db import SessionDep
from app.llm import preferences
from app.llm.gateway import Gateway
from app.llm.runtime import get_engine_runtime, get_gateway
from app.models import LlmCall, LlmProviderState, WorkflowRun
from app.workflow.engine import Engine, create_run

router = APIRouter(tags=["llm"])
GatewayDep = Annotated[Gateway, Depends(get_gateway)]
EngineDep = Annotated[Engine, Depends(get_engine_runtime)]


def _usage(session, since: datetime) -> dict[tuple[str, str], dict]:
    rows = session.execute(
        select(
            LlmCall.provider,
            LlmCall.model,
            LlmCall.status,
            func.count(),
            func.avg(LlmCall.latency_ms),
            func.coalesce(func.sum(LlmCall.prompt_tokens), 0),
            func.coalesce(func.sum(LlmCall.completion_tokens), 0),
        )
        .where(LlmCall.created_at >= since)
        .group_by(LlmCall.provider, LlmCall.model, LlmCall.status)
    ).all()
    out: dict[tuple[str, str], dict] = {}
    for p, m, st, n, lat, pt, ct in rows:
        u = out.setdefault(
            (p, m),
            {
                "calls": 0,
                "errors": 0,
                "avg_latency_ms": None,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
        )
        u["calls"] += n
        u["prompt_tokens"] += int(pt)
        u["completion_tokens"] += int(ct)
        if st == "ok":
            u["avg_latency_ms"] = round(float(lat)) if lat is not None else None
        else:
            u["errors"] += n
    return out


@router.get("/llm/providers", response_model=list[dict[str, Any]])
def providers(session: SessionDep, gw: GatewayDep) -> list[dict]:
    """Status of every provider. Key VALUES are never returned, only whether one is set."""
    usage = _usage(session, datetime.now(UTC) - timedelta(days=1))
    out = []
    for code, p in gw.providers.items():
        st = session.get(LlmProviderState, code)
        models = []
        for m in p.models:
            b = gw.breakers.get((code, m.id))
            models.append(
                {
                    "id": m.id,
                    "tier": m.tier,
                    "quality": m.quality,
                    "context": m.context,
                    "rpm": m.rpm,
                    "paid": m.paid,
                    "rpd": m.rpd,
                    "verified": bool(st and m.id in st.verified_models),
                    "circuit_open": bool(b and b.open_until > gw.clock()),
                    "usage_24h": usage.get((code, m.id), {"calls": 0, "errors": 0}),
                }
            )
        out.append(
            {
                "code": code,
                "name": p.name,
                "configured": gw.configured(code),
                "key_env": p.key_env,
                "extra_env": list(p.extra_env),
                "status": st.status
                if st
                else ("not_configured" if not gw.configured(code) else "unknown"),
                "checked_at": st.checked_at.isoformat() if st else None,
                "detail": st.detail if st else None,
                "models": models,
                "data_use": p.data_use,
                "free_note": p.free_note,
                "custom": "custom" in p.tags,
                "keys_url": p.keys_url,
            }
        )
    return out


@router.get("/llm/policy", response_model=dict[str, Any])
def policy(gw: GatewayDep) -> dict:
    """Paid-usage policy. Paid models need free-only off AND the provider enabled by name."""
    s = gw.s
    paid_codes = [c for c, p in gw.providers.items() if any(m.paid for m in p.models)]
    return {
        "free_only": s.llm_free_only,
        "prefer_free": s.llm_prefer_free,
        "paid_providers_enabled": [c for c in s.llm_paid_providers if c in gw.providers],
        "paid_daily_token_cap": s.llm_paid_daily_tokens,
        "paid_tokens_24h": {c: gw.paid_tokens_24h(c) for c in paid_codes},
        "config_errors": gw.config_errors,
    }


@router.post("/llm/providers/check", response_model=list[dict[str, Any]])
def check(session: SessionDep, gw: GatewayDep) -> list[dict]:
    """Re-probe every configured provider now (e.g. right after connecting a VPN)."""
    for code in gw.providers:
        gw.probe(code, force=True)
    for b in gw.breakers.values():  # a fresh probe is new evidence; let models be retried
        b.open_until, b.failures = 0.0, 0
    return providers(session, gw)


@router.get("/llm/calls", response_model=list[dict[str, Any]])
def calls(session: SessionDep, limit: int = Query(100, ge=1, le=500)) -> list[dict]:
    """Recent provider attempts: the failover log."""
    rows = session.scalars(select(LlmCall).order_by(LlmCall.id.desc()).limit(limit))
    return [
        {
            "at": r.created_at.isoformat(),
            "provider": r.provider,
            "model": r.model,
            "task": r.task,
            "status": r.status,
            "error_kind": r.error_kind,
            "http_status": r.http_status,
            "latency_ms": r.latency_ms,
            "tokens": (r.prompt_tokens or 0) + (r.completion_tokens or 0),
            "workflow_task_id": r.workflow_task_id,
        }
        for r in rows
    ]


def _run_out(run: WorkflowRun) -> dict:
    return {
        "id": run.id,
        "kind": run.kind,
        "subject": run.subject,
        "status": run.status,
        "error": run.error,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "tasks": [
            {
                "name": t.name,
                "depends_on": t.depends_on,
                "status": t.status,
                "attempts": t.attempts,
                "provider": t.provider,
                "model": t.model,
                "error": t.error,
                "output": t.output,
            }
            for t in run.tasks
        ],
    }


@router.post("/workflows/selftest", response_model=dict[str, Any])
def selftest(session: SessionDep, engine: EngineDep) -> dict:
    run, _ = create_run(session, "llm_selftest", f"selftest:{uuid.uuid4()}", "LLM self-test")
    engine.submit(run.id)
    return _run_out(run)


@router.get("/workflows", response_model=list[dict[str, Any]])
def list_runs(session: SessionDep, limit: int = Query(20, ge=1, le=100)) -> list[dict]:
    runs = session.scalars(
        select(WorkflowRun)
        .options(selectinload(WorkflowRun.tasks))
        .order_by(WorkflowRun.id.desc())
        .limit(limit)
    )
    return [_run_out(r) for r in runs]


@router.get("/workflows/{run_id}", response_model=dict[str, Any])
def get_run(run_id: int, session: SessionDep) -> dict:
    run = session.get(WorkflowRun, run_id, options=[selectinload(WorkflowRun.tasks)])
    if run is None:
        raise HTTPException(404, "Workflow run not found")
    return _run_out(run)


@router.post("/workflows/{run_id}/resume", response_model=dict[str, Any])
def resume(run_id: int, session: SessionDep, engine: EngineDep) -> dict:
    run = session.get(WorkflowRun, run_id, options=[selectinload(WorkflowRun.tasks)])
    if run is None:
        raise HTTPException(404, "Workflow run not found")
    if run.status == "completed":
        return _run_out(run)
    if not engine.submit(run.id):
        raise HTTPException(409, "This run is already executing")
    session.refresh(run)
    return _run_out(run)


# ---------- model choice per role ----------


@router.get("/llm/preferences", response_model=dict[str, Any])
def get_preferences(session: SessionDep, gw: GatewayDep) -> dict:
    """Saved default model per role (null = automatic best-available routing) and the models
    that can be chosen, with what the last provider check knew about them."""
    return {
        "roles": list(preferences.ROLES),
        "preferences": preferences.load(session).model_dump(),
        "options": preferences.options(session, gw),
    }


@router.put("/llm/preferences", response_model=dict[str, Any])
def put_preferences(
    body: preferences.ModelPreferences, session: SessionDep, gw: GatewayDep
) -> dict:
    try:
        preferences.validate(gw, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    preferences.save(session, body)
    return get_preferences(session, gw)
