import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.agents.runner import PROMPT_VERSION, reports_for_run
from app.api.llm import EngineDep, _run_out
from app.api.marketdata import _instrument
from app.db import SessionDep
from app.models import AnalystReport, Bar, WorkflowRun
from app.workflow.engine import create_run

router = APIRouter(tags=["agents"])


def _report_out(r: AnalystReport, with_evidence: bool = True) -> dict:
    out = {
        "id": r.id,
        "agent": r.agent,
        "status": r.status,
        "report": r.report,
        "provider": r.provider,
        "model": r.model,
        "cached_from": r.cached_from,
        "error": r.error,
        "prompt_version": r.prompt_version,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }
    if with_evidence:
        out["evidence"] = r.evidence
    return out


@router.post("/instruments/{instrument_id}/agents/run", response_model=dict[str, Any])
def start(
    instrument_id: int,
    session: SessionDep,
    engine: EngineDep,
    force: bool = Query(False, description="Re-run even if the same data was already analysed"),
) -> dict:
    """Start (or return / resume) the specialist-agent analysis for the latest stored data."""
    inst = _instrument(session, instrument_id)
    latest = session.scalar(select(func.max(Bar.ts)).where(Bar.instrument_id == inst.id))
    if latest is None:
        raise HTTPException(422, "No stored bars: fetch market data before running the analysts.")
    key = f"analysis:{inst.id}:{latest.isoformat()}:{PROMPT_VERSION}"
    if force:
        key += f":{uuid.uuid4()}"
    run, created = create_run(session, "analysis", key, inst.symbol, {"instrument_id": inst.id})
    if created or run.status in ("incomplete", "pending"):
        engine.submit(run.id)  # no-op if this run is already executing
        session.refresh(run)
    return _run_out(run)


@router.get("/agent-runs/{run_id}", response_model=dict[str, Any])
def get_run(run_id: int, session: SessionDep) -> dict:
    run = session.get(WorkflowRun, run_id, options=[selectinload(WorkflowRun.tasks)])
    if run is None or run.kind != "analysis":
        raise HTTPException(404, "Analysis run not found")
    out = _run_out(run)
    for t in out["tasks"]:
        if t["name"] == "evidence":
            t["output"] = None  # packs are returned per report below
    out["reports"] = [_report_out(r) for r in reports_for_run(session, run)]
    out["prompt_version"] = PROMPT_VERSION
    return out


@router.get("/instruments/{instrument_id}/agent-runs", response_model=list[dict[str, Any]])
def list_runs(
    instrument_id: int, session: SessionDep, limit: int = Query(10, ge=1, le=50)
) -> list[dict]:
    inst = _instrument(session, instrument_id)
    runs = session.scalars(
        select(WorkflowRun)
        .options(selectinload(WorkflowRun.tasks))
        .where(
            WorkflowRun.kind == "analysis",
            WorkflowRun.subject == inst.symbol,
            WorkflowRun.input["instrument_id"].as_integer() == inst.id,
        )
        .order_by(WorkflowRun.id.desc())
        .limit(limit)
    )
    return [
        {
            **_run_out(r),
            "tasks": [
                {k: t[k] for k in ("name", "status", "provider", "model")}
                for t in _run_out(r)["tasks"]
            ],
        }
        for r in runs
    ]
