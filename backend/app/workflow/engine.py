"""Durable workflows: tasks with dependencies, persisted status/outputs, resumable after failure.

A task that cannot get an LLM answer is marked failed and the run `incomplete`; resuming re-runs
only tasks that are not completed. Nothing is fabricated to fill a gap.
"""

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.llm.gateway import Gateway, LlmUnavailable
from app.models import WorkflowRun, WorkflowTask

log = logging.getLogger(__name__)
MAX_TASK_ATTEMPTS = 5


@dataclass
class Ctx:
    run_id: int
    input: dict
    task_id: int
    task_name: str
    deps: dict[str, Any]  # outputs of completed dependencies
    gateway: Gateway
    session_factory: sessionmaker[Session]


Handler = Callable[[Ctx], dict]
# kind -> ordered list of (task name, depends on, handler)
REGISTRY: dict[str, list[tuple[str, list[str], Handler]]] = {}


def summarize(attempts: list[dict]) -> str:
    """Readable failover summary, e.g. 'tried 3 (server x2, rate_limited); skipped 11
    (not configured x9, provider forbidden x2)'."""
    from collections import Counter

    tried = Counter(a["error"] for a in attempts if a.get("error"))
    skipped = Counter(a["skipped"] for a in attempts if a.get("skipped"))

    def fmt(c: Counter) -> str:
        return ", ".join(f"{k} x{n}" if n > 1 else k for k, n in c.most_common())

    parts = []
    if tried:
        parts.append(f"tried {sum(tried.values())} ({fmt(tried)})")
    if skipped:
        parts.append(f"skipped {sum(skipped.values())} ({fmt(skipped)})")
    return "; ".join(parts) or "no candidates"


def register(kind: str, tasks: list[tuple[str, list[str], Handler]]) -> None:
    REGISTRY[kind] = tasks


def create_run(
    db: Session, kind: str, key: str, subject: str | None = None, input: dict | None = None
) -> tuple[WorkflowRun, bool]:
    """(run, created). The same idempotency key returns the existing run (no duplicate work)."""
    existing = db.scalar(select(WorkflowRun).where(WorkflowRun.idempotency_key == key))
    if existing:
        return existing, False
    run = WorkflowRun(
        kind=kind, subject=subject, idempotency_key=key, status="pending", input=input or {}
    )
    run.tasks = [
        WorkflowTask(name=n, depends_on=d, status="pending", attempts=0)
        for n, d, _ in REGISTRY[kind]
    ]
    db.add(run)
    db.commit()
    return run, True


class Engine:
    def __init__(self, session_factory: sessionmaker[Session], gateway: Gateway, workers: int = 2):
        self.sf = session_factory
        self.gateway = gateway
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="workflow")
        self._active: set[int] = set()
        self._lock = threading.Lock()

    def submit(self, run_id: int) -> bool:
        """Queue a run unless it is already executing (duplicate-execution guard). The run is
        marked pending before this returns, so pollers never see a stale terminal status."""
        with self._lock:
            if run_id in self._active:
                return False
            self._active.add(run_id)
        with self.sf() as db:
            run = db.get(WorkflowRun, run_id)
            if run.status != "running":
                run.status = "pending"
                db.commit()
        self.pool.submit(self._guarded, run_id)
        return True

    def _guarded(self, run_id: int) -> None:
        try:
            self.execute(run_id)
        except Exception:  # never let a worker die silently
            log.exception("workflow %s crashed", run_id)
        finally:
            with self._lock:
                self._active.discard(run_id)

    def execute(self, run_id: int) -> str:
        handlers = None
        with self.sf() as db:
            run = db.get(WorkflowRun, run_id, options=[selectinload(WorkflowRun.tasks)])
            handlers = {n: h for n, _, h in REGISTRY[run.kind]}
            run.status, run.error = "running", None
            db.commit()
        progressed, attempted = True, set()
        while progressed:
            progressed = False
            with self.sf() as db:
                run = db.get(WorkflowRun, run_id, options=[selectinload(WorkflowRun.tasks)])
                done = {t.name: t.output for t in run.tasks if t.status == "completed"}
                ready = [
                    t
                    for t in run.tasks
                    if t.status in ("pending", "failed")
                    and t.attempts < MAX_TASK_ATTEMPTS
                    and all(d in done for d in t.depends_on)
                ]
                # Each task runs at most once per execution; retrying is what resume is for.
                ready_ids = [t.id for t in ready if t.id not in attempted]
            for tid in ready_ids:
                attempted.add(tid)
                self._run_task(run_id, tid, handlers, done)
                progressed = True
        with self.sf() as db:
            run = db.get(WorkflowRun, run_id, options=[selectinload(WorkflowRun.tasks)])
            failed = [t for t in run.tasks if t.status != "completed"]
            run.status = "completed" if not failed else "incomplete"
            run.error = "; ".join(f"{t.name}: {t.error or t.status}" for t in failed) or None
            db.commit()
            return run.status

    def _run_task(self, run_id: int, task_id: int, handlers: dict, done: dict) -> None:
        with self.sf() as db:
            t = db.get(WorkflowTask, task_id)
            run = db.get(WorkflowRun, run_id)
            t.status, t.attempts, t.started_at, t.error = (
                "running",
                t.attempts + 1,
                datetime.now(UTC),
                None,
            )
            db.commit()
            ctx = Ctx(
                run.id,
                dict(run.input or {}),
                t.id,
                t.name,
                {d: done[d] for d in t.depends_on},
                self.gateway,
                self.sf,
            )
            name = t.name
        try:
            output = handlers[name](ctx)
            status, error = "completed", None
        except LlmUnavailable as exc:
            output, status = None, "failed"
            error = f"no LLM provider available: {summarize(exc.attempts)}"
        except Exception as exc:  # recorded on the task; the run stays resumable
            output, status, error = None, "failed", f"{type(exc).__name__}: {str(exc)[:500]}"
        with self.sf() as db:
            t = db.get(WorkflowTask, task_id)
            t.status, t.error, t.finished_at = status, error, datetime.now(UTC)
            if output is not None:
                t.output = output
                t.provider, t.model = output.get("_provider"), output.get("_model")
            db.commit()

    def recover(self) -> int:
        """After a restart: runs/tasks left 'running' were interrupted; make them resumable."""
        with self.sf() as db:
            n = 0
            for run in db.scalars(select(WorkflowRun).where(WorkflowRun.status == "running")):
                run.status = "incomplete"
                run.error = "interrupted by a restart; resume to continue"
                for t in run.tasks:
                    if t.status == "running":
                        t.status = "pending"
                n += 1
            db.commit()
            return n
