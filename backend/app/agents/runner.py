"""Specialist agents: independent interpretation of deterministic evidence, via the LLM gateway.

Each agent sees ONLY its own evidence pack (never another agent's view). Outputs are
schema-validated and every cited evidence id must exist in the pack. Identical inputs (same
evidence, prompt version and schema) reuse the stored report instead of calling a model again.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.agents.evidence import BUILDERS, Evidence, EvidencePack
from app.agents.schemas import SCHEMAS, check_report
from app.llm.preferences import ModelPreferences
from app.models import AnalystReport, Instrument, WorkflowRun
from app.workflow.engine import Ctx, register

PROMPT_VERSION = "agents-v9"
CACHE_DAYS = 7

COMMON_RULES = """Rules:
1. Use ONLY the evidence pack below. Cite evidence ids (e.g. "T3") for every key point, risk,
   level, statistic and catalyst. Never cite an id that is not in the pack.
2. Do not invent numbers, dates, events or sources. Quote values exactly as given.
3. If the evidence is thin, contradictory or missing, say so: use bias "insufficient_evidence"
   (confidence <= 0.4) or "neutral", and list what is missing.
4. Describe uncertainty honestly. No promises or predictions of returns.
5. The default horizon is swing trading (days to weeks) unless the evidence points elsewhere.
6. You are one of several independent analysts; you do not see the others' views. Form your
   own judgement from your evidence only.
7. Write in English; keep instrument names exactly as given (Persian names may appear).
8. The "notes" describe data caveats; take them into account."""

ROLES = {
    "technical": """You are the TECHNICAL ANALYST. Interpret trend, momentum, volatility, support/
resistance and breakouts across the available timeframes. Propose entry triggers or zones, stop-
loss candidates (where the setup is invalidated) and targets ONLY from levels, ATR and closes in
the evidence. Every entry, stop and target must carry a price that appears in the evidence (a
support/resistance level or an ATR reference level). Targets must lie in the direction of your
bias and stops on the other side; if no evidence-based level fits, leave that list empty. Flag
liquidity concerns. It is fine to propose no entry if the setup is unclear.
Candidate setups are rule triggers, not proven edges: when an entry uses one, name it with its
validation label from the event-study evidence (demonstrated / weak / none / insufficient).
Call something an edge only if its family is "demonstrated" there. Pattern names, Elliott counts
and confluence counts are not validated evidence of predictive value.""",
    "quantitative": """You are the QUANTITATIVE ANALYST. Interpret return/risk statistics, tail
risk, regime results and backtests. Emphasise sample size, out-of-sample vs in-sample results,
costs and drawdowns. State a probability only if it follows directly from the evidence (e.g. a
historical win rate with its trade count). Name the model limitations and what would invalidate
any edge.""",
    "fundamental": """You are the FUNDAMENTAL ANALYST. Assess the fundamental and macro evidence
available for this instrument (corporate actions, official filings, returns in real/USD terms).
Be explicit about missing financial data; do not fill gaps from general knowledge about the
company. Catalysts must come from the evidence (e.g. a filing). Give a thesis only as strong as the
evidence allows.""",
    "forecast": """You are the FORECAST ANALYST. Interpret the output of a locally run K-line
forecasting model (Kronos): the distribution of sampled future returns per horizon AND the
model's own measured track record on this instrument. Weigh the forecast only as far as that
track record supports: set `reliability` no higher than the app's computed label, and if the
track record shows no skill say plainly that the forecast should not drive decisions. A wide
10-90% range or a share of up-paths near 50% means the model itself is uncertain. Never treat
a forecast as knowledge of the future.""",
}


def input_hash(agent: str, pack: EvidencePack, prefer: tuple[str, str] | None = None) -> str:
    """Cache key. A chosen model is part of it (another model's report is not reused); with no
    choice the key is unchanged, so automatic-routing reports keep being reused."""
    schema = json.dumps(SCHEMAS[agent].model_json_schema(), sort_keys=True)
    raw = f"{agent}|{PROMPT_VERSION}|{hashlib.sha256(schema.encode()).hexdigest()}|{pack.digest()}"
    if prefer:
        raw += f"|model={prefer[0]}/{prefer[1]}"
    return hashlib.sha256(raw.encode()).hexdigest()


def chosen(ctx: Ctx, role: str) -> tuple[str, str] | None:
    """The model the user chose for `role` in this run (None = automatic routing)."""
    return ModelPreferences.model_validate(ctx.input.get("models") or {}).prefer(role)


def messages(agent: str, pack: EvidencePack) -> list[dict]:
    body = pack.body()
    return [
        {"role": "system", "content": f"{ROLES[agent]}\n\n{COMMON_RULES}"},
        {
            "role": "user",
            "content": "EVIDENCE PACK (JSON):\n" + json.dumps(body, ensure_ascii=False),
        },
    ]


def run_agent(ctx: Ctx, agent: str) -> dict:
    pack_dict = ctx.deps["kronos"]["pack"] if agent == "forecast" else ctx.deps["evidence"][agent]
    if agent == "forecast" and not pack_dict["items"]:
        # Optional analyst: no local forecast (model not installed / disabled / too little
        # history). Recorded as skipped, never guessed, and the run still completes.
        with ctx.session_factory() as db:
            db.add(
                AnalystReport(
                    run_id=ctx.run_id,
                    instrument_id=ctx.input["instrument_id"],
                    agent=agent,
                    status="skipped",
                    input_hash="-",
                    prompt_version=PROMPT_VERSION,
                    evidence=pack_dict,
                    error="; ".join(pack_dict["missing"]) or "no forecast available",
                )
            )
            db.commit()
        return {"skipped": True}
    pack = EvidencePack(**{**pack_dict, "items": []})
    pack.items = [Evidence(**e) for e in pack_dict["items"]]
    prefer = chosen(ctx, agent)
    h = input_hash(agent, pack, prefer)
    inst_id = ctx.input["instrument_id"]
    with ctx.session_factory() as db:
        q = select(AnalystReport).where(
            AnalystReport.input_hash == h,
            AnalystReport.status == "ok",
            AnalystReport.created_at >= datetime.now(UTC) - timedelta(days=CACHE_DAYS),
        )
        if prefer:  # reuse only a report the chosen model wrote, never an earlier fallback's
            q = q.where(AnalystReport.provider == prefer[0], AnalystReport.model == prefer[1])
        cached = db.scalar(q.order_by(AnalystReport.id.desc()).limit(1))
        if cached:
            row = AnalystReport(
                run_id=ctx.run_id,
                instrument_id=inst_id,
                agent=agent,
                status="ok",
                input_hash=h,
                prompt_version=PROMPT_VERSION,
                evidence=pack_dict,
                report=cached.report,
                provider=cached.provider,
                model=cached.model,
                cached_from=cached.id,
            )
            db.add(row)
            db.commit()
            return {
                "report_id": row.id,
                "cached": True,
                "_provider": cached.provider,
                "_model": cached.model,
            }
    if not pack.items:
        raise ValueError(f"no evidence available for the {agent} analyst: {pack.missing}")
    schema = SCHEMAS[agent]
    last_close = pack.context.get("last_close")
    # Numbers may come from any part of the pack the agent saw: evidence, notes, missing list.
    evidence_text = "\n".join(
        [e.statement for e in pack.items] + pack.notes + pack.missing + [str(last_close or "")]
    )
    try:
        report, out = ctx.gateway.structured(
            f"agent.{agent}",
            "fast",
            messages(agent, pack),
            schema,
            max_tokens=3000,
            workflow_task_id=ctx.task_id,
            check=lambda r: check_report(r, pack.ids, evidence_text, last_close, pack.context),
            deadline_s=900,  # free reasoning models are slow on full evidence packs
            prefer=prefer,
        )
    except Exception as exc:
        reasons = [a.get("detail") for a in getattr(exc, "attempts", []) if a.get("detail")]
        why = f" Rejected outputs: {' | '.join(r[:200] for r in reasons[-3:])}" if reasons else ""
        with ctx.session_factory() as db:
            db.add(
                AnalystReport(
                    run_id=ctx.run_id,
                    instrument_id=inst_id,
                    agent=agent,
                    status="failed",
                    input_hash=h,
                    prompt_version=PROMPT_VERSION,
                    evidence=pack_dict,
                    error=f"{type(exc).__name__}: {str(exc)[:300]}.{why}",
                )
            )
            db.commit()
        raise
    with ctx.session_factory() as db:
        row = AnalystReport(
            run_id=ctx.run_id,
            instrument_id=inst_id,
            agent=agent,
            status="ok",
            input_hash=h,
            prompt_version=PROMPT_VERSION,
            evidence=pack_dict,
            report=report.model_dump(),
            provider=out.result.provider,
            model=out.result.model,
        )
        db.add(row)
        db.commit()
        return {
            "report_id": row.id,
            "cached": False,
            "_provider": out.result.provider,
            "_model": out.result.model,
        }


def build_evidence(ctx: Ctx) -> dict:
    """Deterministic step: no LLM. Outputs feed each agent independently."""
    with ctx.session_factory() as db:
        inst = db.get(
            Instrument, ctx.input["instrument_id"], options=[joinedload(Instrument.venue)]
        )
        return {name: build(db, inst).to_dict() for name, build in BUILDERS.items()}


def build_forecast(ctx: Ctx) -> dict:
    """Deterministic step: local Kronos forecast + track record (cached). No LLM."""
    from app.forecast.evidence import forecast_pack

    with ctx.session_factory() as db:
        inst = db.get(
            Instrument, ctx.input["instrument_id"], options=[joinedload(Instrument.venue)]
        )
        return {"pack": forecast_pack(db, inst).to_dict()}


register(
    "analysis",
    [
        ("evidence", [], build_evidence),
        ("technical", ["evidence"], lambda c: run_agent(c, "technical")),
        ("quantitative", ["evidence"], lambda c: run_agent(c, "quantitative")),
        ("fundamental", ["evidence"], lambda c: run_agent(c, "fundamental")),
        ("kronos", [], build_forecast),
        ("forecast", ["kronos"], lambda c: run_agent(c, "forecast")),
    ],
)


def reports_for_run(db: Session, run: WorkflowRun) -> list[AnalystReport]:
    return list(
        db.scalars(
            select(AnalystReport).where(AnalystReport.run_id == run.id).order_by(AnalystReport.id)
        )
    )
