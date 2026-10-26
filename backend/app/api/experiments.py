"""Stored analysis runs: create, list (backtests included), read, and re-run on the same data."""

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app import experiments as X
from app.api.quant import code_version
from app.db import SessionDep
from app.models import BacktestRun, Experiment

router = APIRouter(tags=["experiments"])


class ExperimentIn(BaseModel):
    kind: str = Field(description=f"one of {X.KINDS}")
    params: dict[str, Any]


def _run(session, kind: str, params: dict) -> dict:
    try:
        exp = X.run(session, kind, params, code_version())
    except X.ExperimentError as exc:
        raise HTTPException(422, str(exc)) from exc
    return X.row(exp, full=True)


@router.post("/experiments", response_model=dict[str, Any])
def create(body: ExperimentIn, session: SessionDep) -> dict:
    return _run(session, body.kind, body.params)


@router.get("/experiments", response_model=list[dict[str, Any]])
def list_experiments(session: SessionDep, kind: str | None = None, limit: int = 50) -> list[dict]:
    """Newest first. Backtests (their own table) are listed with kind `backtest`."""
    limit = max(1, min(limit, 200))
    out = []
    if kind in (None, *X.KINDS):
        q = select(Experiment).order_by(Experiment.id.desc()).limit(limit)
        if kind:
            q = q.where(Experiment.kind == kind)
        out += [X.row(e) for e in session.scalars(q)]
    if kind in (None, "backtest"):
        for b in session.scalars(select(BacktestRun).order_by(BacktestRun.id.desc()).limit(limit)):
            out.append(_backtest_row(b))
    out.sort(key=lambda r: r["created_at"] or "", reverse=True)
    return out[:limit]


def _backtest_row(b: BacktestRun) -> dict:
    metrics = b.result.get("metrics") or {}
    return {
        "id": b.id,
        "kind": "backtest",
        "params": {
            "instrument_id": b.instrument_id,
            "strategy": b.strategy,
            "params": b.params,
            "timeframe": b.timeframe,
        },  # fmt: skip
        "summary": {k: metrics.get(k) for k in ("sharpe", "annual_return", "max_drawdown")},
        "data_start": b.data_start.isoformat(),
        "data_end": b.data_end.isoformat(),
        "n_obs": b.bars,
        "code_version": b.code_version,
        "rerun_of": None,
        "created_at": b.created_at.isoformat() if b.created_at else None,
    }


def _get(session, exp_id: int) -> Experiment:
    exp = session.get(Experiment, exp_id)
    if exp is None:
        raise HTTPException(404, "Experiment not found")
    return exp


@router.get("/experiments/{exp_id}", response_model=dict[str, Any])
def get_experiment(exp_id: int, session: SessionDep) -> dict:
    return X.row(_get(session, exp_id), full=True)


@router.post("/experiments/{exp_id}/rerun", response_model=dict[str, Any])
def rerun(exp_id: int, session: SessionDep) -> dict:
    """Re-run with the stored parameters on the stored data range and compare the summaries."""
    try:
        new, cmp = X.rerun(session, _get(session, exp_id), code_version())
    except X.ExperimentError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"experiment": X.row(new), "comparison": cmp}
