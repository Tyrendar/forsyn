"""Shared result schema for technical findings and module availability.

A finding states what kind of claim it is, so observed data, rule detections, interpretations
and statistically validated results are never mixed up:
- observation: a measured value (an indicator reading, a gap size);
- rule: a deterministic detection (a breakout, a pattern) under a documented rule;
- interpretation: a label derived from rules (a regime, a trend state), not a prediction;
- validated: a result backed by an out-of-sample evaluation (with its statistics attached).

Status follows the confirmation rule of the detector: `provisional` needs bars that have not
happened yet; `confirmed` met its rule using only bars up to `confirmed_at`; `failed` was
invalidated; `retrospective` is a label that could only be assigned after the fact (never a
real-time signal).
"""

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Literal

import numpy as np
import pandas as pd

Kind = Literal["observation", "rule", "interpretation", "validated"]
Status = Literal["provisional", "confirmed", "failed", "retrospective", "n/a"]
Direction = Literal["bullish", "bearish", "neutral"] | None
Availability = Literal["available", "insufficient", "unavailable", "not_applicable"]


def plain(v):
    """JSON-safe copy: numpy scalars become Python numbers, timestamps ISO strings."""
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [plain(x) for x in v]
    if isinstance(v, np.generic):
        return v.item()
    if isinstance(v, datetime | pd.Timestamp):
        return v.isoformat()
    return v


def iso(t) -> str | None:
    if t is None:
        return None
    return t.isoformat() if isinstance(t, datetime | pd.Timestamp) else str(t)


@dataclass
class Point:
    ts: str
    price: float
    label: str = ""


@dataclass
class Finding:
    module: str  # e.g. "breakout", "candles", "elliott"
    name: str  # e.g. "range breakout up"
    kind: Kind
    timeframe: str
    status: Status
    method: str  # the rule, in words, with its parameters
    detected_at: str | None  # bar at which the rule first fired
    confirmed_at: str | None = None  # bar at which confirmation completed, if it has
    direction: Direction = None
    points: list[Point] = field(default_factory=list)
    invalidation: str | None = None
    invalidation_price: float | None = None
    data_quality: str | None = None  # state of the series it was computed on
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return plain(asdict(self))


@dataclass
class ModuleResult:
    """A module's outcome. Unavailable modules are explicit, never silently omitted."""

    module: str
    availability: Availability
    reason: str | None = None
    findings: list[Finding] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"module": self.module, "availability": self.availability, "reason": self.reason,
                "findings": [f.to_dict() for f in self.findings]}  # fmt: skip
