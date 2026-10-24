"""Adversarial investment board, run after the three independent analysts.

inputs (deterministic) -> bull, bear (independent) -> review -> clarify (<= 3 questions, answered
by the analysts from their own evidence) -> one rebuttal per side -> synthesis.
Bounded: one round, fixed output sizes. Nothing is fabricated when a model is unavailable: the
run stays incomplete and resumable.
"""

import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.agents import runner
from app.agents.board_schemas import (
    CORE_ROLES,
    ROLES,
    Case,
    Clarification,
    Rebuttal,
    Review,
    Synthesis,
    check_clarification,
    check_common,
    check_synthesis,
)
from app.agents.evidence import Evidence, EvidencePack
from app.models import AnalystReport, BoardReview, Instrument
from app.quant.presets import constraints_for
from app.workflow.engine import Ctx, register

BOARD_VERSION = "board-v2"
DEADLINE_S = 900

BOARD_RULES = """Rules:
1. Use ONLY the analyst reports and the source evidence below. Cite source evidence ids (e.g.
   "T3", "Q5", "F2") for every argument; you may add analyst names ("technical") as well, but
   an analyst's opinion alone is not evidence.
2. Do not invent numbers, events or sources. Quote values exactly as given.
3. The analysts all used the same stored data. Agreement between them (or between AI models)
   is NOT independent confirmation and must not raise confidence.
4. State uncertainty honestly. No promises of returns. This is decision support, not advice."""

PROMPTS = {
    "bull": "You are the BULL ADVOCATE on an investment board. Build the strongest honest, "
    "evidence-based case FOR a long position. Do not overstate weak evidence; list the strongest "
    "counterpoints and what would prove the case wrong.",
    "bear": "You are the BEAR ADVOCATE on an investment board. Build the strongest honest, "
    "evidence-based case AGAINST a long position (for staying out, or for a short where "
    "shorting is allowed). Do not overstate weak evidence; list the strongest counterpoints and "
    "what would prove the case wrong.",
    "review": "You are the BOARD REVIEWER. Examine the analyst reports and both cases. Identify "
    "contradictions (between analysts, between cases, or with the evidence), weak assumptions "
    "and missing evidence. Ask at most 3 targeted questions, each to ONE analyst, only where an "
    "answer from that analyst's evidence could change the decision.",
    "rebuttal": "You are the {SIDE} ADVOCATE in the single REBUTTAL round. Answer the opposing "
    "case and the clarifications: rebut points the evidence contradicts, concede points the "
    "evidence supports, and revise your confidence honestly.",
    "synthesis": "You are the BOARD CHAIR. Produce the final synthesis. Decide one of: "
    "BUY / LONG CANDIDATE, SELL / SHORT CANDIDATE (only if short selling is allowed), WAIT, "
    "NO TRADE, ANALYSIS INCOMPLETE. Weigh evidence, not votes. Prefer WAIT or NO TRADE when "
    "the evidence is mixed or thin. Preserve unresolved disagreements explicitly; never force "
    "a consensus. Your confidence may not exceed the most confident analyst's.",
}


# ---------- deterministic inputs ----------


def _reports(db: Session, ids: dict[str, int]) -> dict[str, AnalystReport]:
    return {role: db.get(AnalystReport, rid) for role, rid in ids.items()}


def _pack(r: AnalystReport) -> EvidencePack:
    d = r.evidence
    pack = EvidencePack(**{**d, "items": []})
    pack.items = [Evidence(**e) for e in d["items"]]
    return pack


def board_reports(rows) -> dict[str, AnalystReport] | None:
    """Reports the board reviews: the three core analysts (all required, status ok) plus the
    optional forecast analyst when it produced a report. None if a core report is missing."""
    latest = {r.agent: r for r in rows}  # last report per agent
    if any(role not in latest or latest[role].status != "ok" for role in CORE_ROLES):
        return None
    return {r: latest[r] for r in ROLES if r in latest and latest[r].status == "ok"}


def reports_hash(reports: dict[str, AnalystReport]) -> str:
    body = {role: [r.input_hash, r.report] for role, r in sorted(reports.items())}
    raw = BOARD_VERSION + json.dumps(body, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def board_facts(reports: dict[str, AnalystReport], shortable: bool) -> dict:
    """Code-computed checks the board must address (no LLM)."""
    biases = {role: r.report["bias"] for role, r in reports.items()}
    conf = {role: r.report["confidence"] for role, r in reports.items()}
    checks = []
    if "bullish" in biases.values() and "bearish" in biases.values():
        checks.append(f"Direct contradiction: opposite directional views ({biases}).")
    elif len(set(biases.values())) > 1:
        checks.append(f"Analysts disagree on bias: {biases}.")
    for role, b in biases.items():
        if b == "insufficient_evidence" or conf[role] <= 0.4:
            checks.append(
                f"The {role} analyst has weak evidence (bias {b}, confidence {conf[role]})."
            )
    checks.append(
        "All analysts derive from the same stored data; their agreement is not independent "
        "confirmation."
    )
    if not shortable:
        checks.append("Short selling is not available for this instrument.")
    missing = sorted({m for r in reports.values() for m in r.report.get("missing_information", [])})
    return {
        "biases": biases,
        "confidences": conf,
        "max_confidence": max(conf.values()),
        "shortable": shortable,
        "checks": checks,
        "missing_information": missing[:15],
    }


def build_inputs(ctx: Ctx) -> dict:
    with ctx.session_factory() as db:
        rows = db.scalars(
            select(AnalystReport).where(AnalystReport.run_id == ctx.input["analysis_run_id"])
        ).all()
        latest = board_reports(rows)
        if latest is None:
            raise ValueError("the board needs all three core analyst reports to be complete")
        inst = db.get(
            Instrument, ctx.input["instrument_id"], options=[joinedload(Instrument.venue)]
        )
        shortable = constraints_for(inst)[0].allow_short
        return {
            "report_ids": {role: r.id for role, r in latest.items()},
            "facts": board_facts(latest, shortable),
        }


# ---------- shared context for LLM steps ----------


class Board:
    def __init__(self, ctx: Ctx):
        inputs = ctx.deps["inputs"]
        self.ctx, self.facts = ctx, inputs["facts"]
        with ctx.session_factory() as db:
            self.reports = _reports(db, inputs["report_ids"])
            self.instrument = db.get(Instrument, ctx.input["instrument_id"]).symbol
        self.packs = {role: _pack(r) for role, r in self.reports.items()}
        self.ids = set().union(*(p.ids for p in self.packs.values()))
        parts = []
        for p in self.packs.values():
            parts += [e.statement for e in p.items] + p.notes + p.missing
            parts.append(str(p.context.get("last_close") or ""))
        parts.append(json.dumps([r.report for r in self.reports.values()], ensure_ascii=False))
        parts.append(json.dumps(self.facts["confidences"]))
        self.grounding = "\n".join(parts)

    def dossier(self, extra: dict | None = None) -> str:
        pack0 = next(iter(self.packs.values()))
        body = {
            "instrument": pack0.instrument,
            "short_selling_allowed": self.facts["shortable"],
            "analyst_reports": {role: r.report for role, r in self.reports.items()},
            "source_evidence": [
                {"id": e.id, "fact": e.statement, "as_of": e.as_of}
                for p in self.packs.values()
                for e in p.items
            ],
            "data_notes": sorted({n for p in self.packs.values() for n in p.notes}),
            "deterministic_checks": self.facts["checks"],
            **(extra or {}),
        }
        return "BOARD DOSSIER (JSON):\n" + json.dumps(body, ensure_ascii=False)

    def ask(self, stage: str, system: str, schema, extra: dict | None, check, tier="strong"):
        msgs = [
            {"role": "system", "content": f"{system}\n\n{BOARD_RULES}"},
            {"role": "user", "content": self.dossier(extra)},
        ]
        obj, out = self.ctx.gateway.structured(
            f"board.{stage}",
            tier,
            msgs,
            schema,
            max_tokens=2500,
            workflow_task_id=self.ctx.task_id,
            check=check,
            deadline_s=DEADLINE_S,
            prefer=runner.chosen(self.ctx, "board"),
        )
        return {
            stage: obj.model_dump(),
            "_provider": out.result.provider,
            "_model": out.result.model,
        }


def _case(ctx: Ctx, side: str) -> dict:
    b = Board(ctx)
    return b.ask(side, PROMPTS[side], Case, None, lambda c: check_common(c, b.ids, b.grounding))


def run_review(ctx: Ctx) -> dict:
    b = Board(ctx)
    cases = {"bull_case": ctx.deps["bull"]["bull"], "bear_case": ctx.deps["bear"]["bear"]}
    return b.ask(
        "review", PROMPTS["review"], Review, cases, lambda r: check_common(r, b.ids, b.grounding)
    )


def run_clarify(ctx: Ctx) -> dict:
    """Each question goes to the named analyst, who answers from its OWN evidence pack only."""
    b = Board(ctx)
    answers, provider, model = [], None, None
    for q in ctx.deps["review"]["review"]["questions"][:3]:
        role = q["to"]
        pack, report = b.packs[role], b.reports[role]
        grounding = "\n".join([e.statement for e in pack.items] + pack.notes + pack.missing)
        grounding += "\n" + json.dumps(report.report, ensure_ascii=False)
        msgs = [
            *runner.messages(role, pack),
            {"role": "assistant", "content": json.dumps(report.report, ensure_ascii=False)},
            {
                "role": "user",
                "content": "A board reviewer asks you a clarification question. Answer from "
                "your evidence pack only and cite its ids; if it cannot answer, set "
                f"answerable=false and say what is missing.\nQUESTION: {q['question']}",
            },
        ]
        obj, out = ctx.gateway.structured(
            f"board.clarify.{role}",
            "fast",
            msgs,
            Clarification,
            max_tokens=1200,
            workflow_task_id=ctx.task_id,
            check=lambda c, ids=pack.ids, g=grounding: check_clarification(c, ids, g),
            deadline_s=DEADLINE_S,
            prefer=runner.chosen(ctx, role),  # the analyst answers on its own chosen model
        )
        answers.append({"to": role, "question": q["question"], **obj.model_dump()})
        provider, model = out.result.provider, out.result.model
    return {"clarify": answers, "_provider": provider, "_model": model}


def _rebuttal(ctx: Ctx, side: str) -> dict:
    b = Board(ctx)
    other = "bear" if side == "bull" else "bull"
    extra = {
        "your_case": ctx.deps[side][side],
        "opposing_case": ctx.deps[other][other],
        "clarifications": ctx.deps["clarify"]["clarify"],
    }
    system = PROMPTS["rebuttal"].replace("{SIDE}", side.upper())
    out = b.ask(
        f"{side}_rebuttal", system, Rebuttal, extra, lambda r: check_common(r, b.ids, b.grounding)
    )
    return out


def run_synthesis(ctx: Ctx) -> dict:
    b = Board(ctx)
    d = ctx.deps
    extra = {
        "bull_case": d["bull"]["bull"],
        "bear_case": d["bear"]["bear"],
        "review": d["review"]["review"],
        "clarifications": d["clarify"]["clarify"],
        "bull_rebuttal": d["bull_rebuttal"]["bull_rebuttal"],
        "bear_rebuttal": d["bear_rebuttal"]["bear_rebuttal"],
    }
    out = b.ask(
        "synthesis",
        PROMPTS["synthesis"],
        Synthesis,
        extra,
        lambda s: check_synthesis(s, b.ids, b.grounding, b.facts),
    )
    s = out["synthesis"]
    with ctx.session_factory() as db:
        row = BoardReview(
            run_id=ctx.run_id,
            instrument_id=ctx.input["instrument_id"],
            analysis_run_id=ctx.input["analysis_run_id"],
            input_hash=ctx.input["input_hash"],
            prompt_version=BOARD_VERSION,
            decision=s["decision"],
            confidence=s["confidence"],
            synthesis=s,
            facts=b.facts,
            provider=out["_provider"],
            model=out["_model"],
        )
        db.add(row)
        db.commit()
        out["review_id"] = row.id
    return out


register(
    "board",
    [
        ("inputs", [], build_inputs),
        ("bull", ["inputs"], lambda c: _case(c, "bull")),
        ("bear", ["inputs"], lambda c: _case(c, "bear")),
        ("review", ["inputs", "bull", "bear"], run_review),
        ("clarify", ["inputs", "review"], run_clarify),
        ("bull_rebuttal", ["inputs", "bull", "bear", "clarify"], lambda c: _rebuttal(c, "bull")),
        ("bear_rebuttal", ["inputs", "bull", "bear", "clarify"], lambda c: _rebuttal(c, "bear")),
        (
            "synthesis",
            ["inputs", "bull", "bear", "review", "clarify", "bull_rebuttal", "bear_rebuttal"],
            run_synthesis,
        ),
    ],
)
