import hashlib
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.agents import board
from app.agents.runner import PROMPT_VERSION, reports_for_run
from app.api.llm import EngineDep, GatewayDep, _run_out
from app.api.marketdata import _instrument
from app.db import SessionDep
from app.llm import preferences
from app.llm.preferences import ModelPreferences
from app.models import AnalystReport, Bar, BoardReview, WorkflowRun
from app.workflow.engine import create_run

router = APIRouter(tags=["agents"])


class RunOptions(BaseModel):
    """Optional per-run model choice; omitted = the saved defaults (AI providers page)."""

    models: ModelPreferences | None = None


def _models(session, gw, body: RunOptions | None) -> ModelPreferences:
    prefs = body.models if body and body.models is not None else preferences.load(session)
    try:
        preferences.validate(gw, prefs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return prefs


def _key_suffix(prefs: ModelPreferences, roles: tuple[str, ...]) -> str:
    """Runs with different model choices are different runs (no cross-reuse). A short hash keeps
    the idempotency key within its column size however long the model ids are; the full choice
    is stored in the run input."""
    label = ModelPreferences(**{r: getattr(prefs, r) for r in roles}).label()
    return f":models={hashlib.sha256(label.encode()).hexdigest()[:16]}" if label else ""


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
    gw: GatewayDep,
    body: RunOptions | None = None,
    force: bool = Query(False, description="Re-run even if the same data was already analysed"),
) -> dict:
    """Start (or return / resume) the specialist-agent analysis for the latest stored data.
    Each analyst tries its chosen model first, then falls back to the usual chain."""
    inst = _instrument(session, instrument_id)
    latest = session.scalar(select(func.max(Bar.ts)).where(Bar.instrument_id == inst.id))
    if latest is None:
        raise HTTPException(422, "No stored bars: fetch market data before running the analysts.")
    prefs = _models(session, gw, body)
    key = f"analysis:{inst.id}:{latest.isoformat()}:{PROMPT_VERSION}"
    key += _key_suffix(prefs, ("technical", "quantitative", "fundamental"))
    if force:
        key += f":{uuid.uuid4()}"
    run, created = create_run(
        session,
        "analysis",
        key,
        inst.symbol,
        {"instrument_id": inst.id, "models": prefs.model_dump()},
    )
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
    out["models"] = (run.input or {}).get("models")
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


# ---------- investment board ----------


@router.post("/agent-runs/{run_id}/board", response_model=dict[str, Any])
def start_board(
    run_id: int,
    session: SessionDep,
    engine: EngineDep,
    gw: GatewayDep,
    body: RunOptions | None = None,
    force: bool = Query(False, description="Convene again even if these reports were reviewed"),
) -> dict:
    """Convene the board on a completed analysis. Identical analyst reports reuse the existing
    board run: the board re-runs only when material information changed (or with force)."""
    run = session.get(WorkflowRun, run_id)
    if run is None or run.kind != "analysis":
        raise HTTPException(404, "Analysis run not found")
    latest = {r.agent: r for r in reports_for_run(session, run)}
    if (
        run.status != "completed"
        or len(latest) < 3
        or any(r.status != "ok" for r in latest.values())
    ):
        raise HTTPException(
            409, "The board needs all three analyst reports; resume the analysis first."
        )
    h = board.reports_hash(latest)
    inst_id = run.input["instrument_id"]
    # Board stages use the board choice; clarifications go to each analyst's own choice.
    analysts = ModelPreferences.model_validate(run.input.get("models") or {})
    chosen = _models(session, gw, body)
    prefs = analysts.model_copy(update={"board": chosen.board})
    key = f"board:{inst_id}:{h}" + _key_suffix(prefs, ("board",))
    if force:
        key += f":{uuid.uuid4()}"
    brun, created = create_run(
        session,
        "board",
        key,
        run.subject,
        {
            "instrument_id": inst_id,
            "analysis_run_id": run.id,
            "input_hash": h,
            "models": prefs.model_dump(),
        },
    )
    if created or brun.status in ("incomplete", "pending"):
        engine.submit(brun.id)
        session.refresh(brun)
    return _run_out(brun)


@router.get("/agent-runs/{run_id}/board", response_model=dict[str, Any] | None)
def board_for_analysis(run_id: int, session: SessionDep) -> dict | None:
    """The latest board run that reviewed exactly these analyst reports, or null."""
    run = session.get(WorkflowRun, run_id)
    if run is None or run.kind != "analysis":
        raise HTTPException(404, "Analysis run not found")
    latest = {r.agent: r for r in reports_for_run(session, run)}
    if len(latest) < 3 or any(r.status != "ok" for r in latest.values()):
        return None
    prefix = f"board:{run.input['instrument_id']}:{board.reports_hash(latest)}"
    brun = session.scalar(
        select(WorkflowRun)
        .options(selectinload(WorkflowRun.tasks))
        .where(WorkflowRun.kind == "board", WorkflowRun.idempotency_key.startswith(prefix))
        .order_by(WorkflowRun.id.desc())
        .limit(1)
    )
    return _board_out(session, brun) if brun else None


@router.get("/board-runs/{run_id}", response_model=dict[str, Any])
def get_board(run_id: int, session: SessionDep) -> dict:
    run = session.get(WorkflowRun, run_id, options=[selectinload(WorkflowRun.tasks)])
    if run is None or run.kind != "board":
        raise HTTPException(404, "Board run not found")
    return _board_out(session, run)


def _board_out(session, run: WorkflowRun) -> dict:
    out = _run_out(run)
    stages = {t["name"]: t["output"] for t in out["tasks"] if t["output"]}
    out["facts"] = (stages.get("inputs") or {}).get("facts")
    out["stages"] = {
        name: o.get(name) for name, o in stages.items() if name not in ("inputs", "synthesis")
    }
    review = session.scalar(
        select(BoardReview).where(BoardReview.run_id == run.id).order_by(BoardReview.id.desc())
    )
    out["decision"] = (
        {
            "id": review.id,
            "decision": review.decision,
            "confidence": review.confidence,
            "synthesis": review.synthesis,
            "provider": review.provider,
            "model": review.model,
            "created_at": review.created_at.isoformat() if review.created_at else None,
        }
        if review
        else None
    )
    out["analysis_run_id"] = run.input.get("analysis_run_id")
    out["models"] = run.input.get("models")
    out["prompt_version"] = board.BOARD_VERSION
    return out


@router.get("/instruments/{instrument_id}/board-reviews", response_model=list[dict[str, Any]])
def list_board_reviews(
    instrument_id: int, session: SessionDep, limit: int = Query(10, ge=1, le=50)
) -> list[dict]:
    inst = _instrument(session, instrument_id)
    rows = session.scalars(
        select(BoardReview)
        .where(BoardReview.instrument_id == inst.id)
        .order_by(BoardReview.id.desc())
        .limit(limit)
    )
    return [
        {
            "id": r.id,
            "run_id": r.run_id,
            "analysis_run_id": r.analysis_run_id,
            "decision": r.decision,
            "confidence": r.confidence,
            "model": r.model,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
