"""Shared result schema for derivative valuations and model-based analyses.

Status distinguishes what may be relied on:
- valid: adequate, current inputs and a model whose assumptions fit the contract;
- indicative: computable, but resting on disclosed approximations (a proxy rate, unverified
  contract terms, a stale or one-sided quote);
- unavailable: no supported model fits, or required inputs are missing or invalid; no number is
  returned as if it were a valuation;
- analysis_incomplete: a step that should have produced a result failed (e.g. a solver did
  not converge); the reason says which.
"""

from dataclasses import asdict, dataclass, field
from typing import Literal

from app.analysis.findings import plain

Status = Literal["valid", "indicative", "unavailable", "analysis_incomplete"]
ORDER = {"valid": 0, "indicative": 1, "analysis_incomplete": 2, "unavailable": 3}


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    severity: Literal["block", "degrade", "info"] = "degrade"


@dataclass
class Input:
    """One model input with its provenance."""

    name: str
    value: float | str | None
    source: str  # e.g. "TSETMC option market watch", "IRR-TBILL curve", "user assumption"
    as_of: str | None = None
    kind: Literal["observed", "derived", "proxy", "user", "convention"] = "observed"


@dataclass
class Result:
    status: Status
    task: str  # pricing | implied_vol | greeks | parity | quote_check | curve ...
    model: str | None = None
    model_version: str | None = None
    value: dict = field(default_factory=dict)
    inputs: list[Input] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    reason: str | None = None  # why it is not valid
    alternatives: list[str] = field(default_factory=list)  # models that could change the result

    def degrade(self, to: Status, why: str) -> None:
        """Lower the status (never raise it) and record why."""
        if ORDER[to] > ORDER[self.status]:
            self.status = to
        self.warnings.append(why)

    def to_dict(self) -> dict:
        return plain(asdict(self))
