"""Investment board outputs and their deterministic guards.

Every argument must cite at least one SOURCE evidence id (T*/Q*/F*) - citing only another model's
report is not enough, so agreement between models can never stand in for evidence.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.schemas import Bias, Cited, Horizon, _grounded, numbers

Role = Literal["technical", "quantitative", "fundamental", "forecast"]
CORE_ROLES: tuple[str, ...] = ("technical", "quantitative", "fundamental")
# The forecast analyst (local Kronos model) is optional: used when it ran, never required.
ROLES: tuple[str, ...] = (*CORE_ROLES, "forecast")
LONG, SHORT = "BUY / LONG CANDIDATE", "SELL / SHORT CANDIDATE"
Decision = Literal[
    "BUY / LONG CANDIDATE", "SELL / SHORT CANDIDATE", "WAIT", "NO TRADE", "ANALYSIS INCOMPLETE"
]
_SOURCE = re.compile(r"^[TQFK]\d+$")


class Case(BaseModel):
    """The strongest evidence-based case for one side."""

    thesis: str = Field(min_length=10, max_length=800)
    arguments: list[Cited] = Field(min_length=1, max_length=6)
    counterpoints: list[Cited] = Field(
        default_factory=list, max_length=4, description="strongest points against this side"
    )
    would_be_wrong_if: list[str] = Field(default_factory=list, max_length=5)
    confidence: float = Field(ge=0, le=1)


class Finding(BaseModel):
    description: str = Field(min_length=5, max_length=500)
    involves: list[str] = Field(
        default_factory=list, description="analysts or cases involved, e.g. ['technical', 'bear']"
    )
    evidence: list[str] = Field(default_factory=list)


class Question(BaseModel):
    to: Role
    question: str = Field(min_length=10, max_length=400)


class Review(BaseModel):
    contradictions: list[Finding] = Field(default_factory=list, max_length=6)
    weak_assumptions: list[Finding] = Field(default_factory=list, max_length=6)
    missing_evidence: list[str] = Field(default_factory=list, max_length=8)
    questions: list[Question] = Field(
        default_factory=list, max_length=3, description="targeted clarifications; at most 3"
    )


class Clarification(BaseModel):
    answerable: bool = Field(description="false if your evidence cannot answer the question")
    answer: str = Field(min_length=3, max_length=700)
    evidence: list[str] = Field(default_factory=list)
    revised_bias: Bias | None = None
    revised_confidence: float | None = Field(None, ge=0, le=1)


class Rebuttal(BaseModel):
    rebuttals: list[Cited] = Field(default_factory=list, max_length=4)
    concessions: list[str] = Field(default_factory=list, max_length=4)
    revised_confidence: float = Field(ge=0, le=1)


class Disagreement(BaseModel):
    topic: str = Field(min_length=3, max_length=200)
    positions: list[str] = Field(min_length=2, max_length=4)
    evidence: list[str] = Field(default_factory=list)
    would_resolve: str = Field("", max_length=300, description="data that would settle it")


class Synthesis(BaseModel):
    decision: Decision
    confidence: float = Field(ge=0, le=1)
    horizon: Horizon
    summary: str = Field(min_length=10, max_length=900)
    reasoning: list[Cited] = Field(min_length=1, max_length=6)
    bull_case: str = Field(min_length=3, max_length=400)
    bear_case: str = Field(min_length=3, max_length=400)
    unresolved_disagreements: list[Disagreement] = Field(default_factory=list, max_length=5)
    key_uncertainties: list[str] = Field(default_factory=list, max_length=6)
    invalidation_conditions: list[str] = Field(default_factory=list, max_length=5)
    what_would_change_decision: list[str] = Field(default_factory=list, max_length=4)


def _cited_groups(obj: BaseModel) -> list[list[str]]:
    groups = []
    for name in ("arguments", "counterpoints", "rebuttals", "reasoning"):
        groups += [c.evidence for c in getattr(obj, name, [])]
    for name in ("contradictions", "weak_assumptions", "unresolved_disagreements"):
        groups += [f.evidence for f in getattr(obj, name, [])]
    if isinstance(obj, Clarification):
        groups.append(obj.evidence)
    return groups


def _texts(obj: BaseModel) -> list[str]:
    out = []
    for name in ("thesis", "summary", "answer", "bull_case", "bear_case"):
        if getattr(obj, name, None):
            out.append(getattr(obj, name))
    for name in ("arguments", "counterpoints", "rebuttals", "reasoning"):
        out += [c.text for c in getattr(obj, name, [])]
    for name in ("contradictions", "weak_assumptions"):
        out += [f.description for f in getattr(obj, name, [])]
    for d in getattr(obj, "unresolved_disagreements", []):
        out += [d.topic, *d.positions]
    return out


def check_common(obj: BaseModel, ids: set[str], grounding: str) -> None:
    """Citations exist (analyst names and notes/missing are also citable); numbers are grounded;
    every argument cites at least one source evidence id."""
    allowed = ids | set(ROLES) | {"notes", "missing", "bull", "bear"}
    unknown = sorted({e for g in _cited_groups(obj) for e in g} - allowed)
    if unknown:
        raise ValueError(f"cites ids that do not exist: {unknown}; use evidence ids like T1/Q2/F3")
    for name in ("arguments", "counterpoints", "rebuttals", "reasoning"):
        for c in getattr(obj, name, []):
            if not any(_SOURCE.match(e) for e in c.evidence):
                raise ValueError(
                    f"each item in {name} must cite at least one source evidence id (T*/Q*/F*), "
                    f"not only analyst reports: {c.text[:80]!r}"
                )
    pool = numbers(grounding)
    invented = sorted({n for t in _texts(obj) for n in numbers(t) if not _grounded(n, pool)})
    if invented:
        raise ValueError(
            f"these numbers do not appear in the evidence or reports: {invented[:10]}; "
            "quote values exactly or omit them"
        )


def check_clarification(c: Clarification, ids: set[str], grounding: str) -> None:
    check_common(c, ids, grounding)
    if c.answerable and not any(_SOURCE.match(e) for e in c.evidence):
        raise ValueError("an answerable clarification must cite your evidence ids")
    if c.revised_bias == "insufficient_evidence" and (c.revised_confidence or 0) > 0.4:
        raise ValueError("bias 'insufficient_evidence' requires confidence <= 0.4")


def check_synthesis(s: Synthesis, ids: set[str], grounding: str, facts: dict) -> None:
    """`facts` comes from the deterministic inputs step: biases, shortable, max confidence."""
    check_common(s, ids, grounding)
    biases: dict[str, str] = facts["biases"]
    if s.decision == SHORT and not facts["shortable"]:
        raise ValueError(
            "short selling is not available for this instrument; choose another decision"
        )
    if s.decision == LONG and "bullish" not in biases.values():
        raise ValueError(f"no analyst is bullish ({biases}); a long candidate is not supported")
    if s.decision == SHORT and "bearish" not in biases.values():
        raise ValueError(f"no analyst is bearish ({biases}); a short candidate is not supported")
    if len(set(biases.values())) > 1 and not s.unresolved_disagreements:
        raise ValueError(
            f"the analysts disagree ({biases}); record the unresolved disagreements, do not "
            "force a consensus"
        )
    cap = facts["max_confidence"]
    if s.confidence > cap + 1e-9:
        raise ValueError(
            f"confidence {s.confidence} exceeds the most confident analyst ({cap}); agreement "
            "between models is not additional evidence"
        )
