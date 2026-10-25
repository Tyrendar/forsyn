"""Structured analyst reports. Every claim cites evidence ids from the agent's own pack."""

import re
from typing import Literal

from pydantic import BaseModel, Field

from app.persian import normalize_fa

Bias = Literal["bullish", "bearish", "neutral", "insufficient_evidence"]
Horizon = Literal["days", "weeks", "months", "not_applicable"]


class Cited(BaseModel):
    text: str = Field(min_length=3, max_length=500)
    evidence: list[str] = Field(min_length=1, description="evidence ids, e.g. ['T3', 'T7']")


class Level(BaseModel):
    price: float | None = Field(None, gt=0, description="price level from the evidence, if any")
    description: str = Field(min_length=3, max_length=300)
    evidence: list[str] = Field(min_length=1)


class BaseReport(BaseModel):
    bias: Bias
    confidence: float = Field(ge=0, le=1, description="0-1; low when evidence is thin or mixed")
    horizon: Horizon
    summary: str = Field(min_length=10, max_length=900)
    key_points: list[Cited] = Field(min_length=1, max_length=8)
    risks: list[Cited] = Field(default_factory=list, max_length=6)
    invalidation_conditions: list[str] = Field(default_factory=list, max_length=5)
    missing_information: list[str] = Field(default_factory=list, max_length=10)
    assumptions: list[str] = Field(default_factory=list, max_length=6)


class TechnicalReport(BaseReport):
    trend_by_timeframe: dict[str, str] = Field(default_factory=dict)
    entry_candidates: list[Level] = Field(default_factory=list, max_length=4)
    stop_candidates: list[Level] = Field(default_factory=list, max_length=4)
    targets: list[Level] = Field(default_factory=list, max_length=4)
    liquidity_concerns: list[str] = Field(default_factory=list, max_length=4)


class QuantReport(BaseReport):
    statistical_evidence: list[Cited] = Field(default_factory=list, max_length=8)
    probability_statements: list[Cited] = Field(
        default_factory=list,
        max_length=4,
        description="only probabilities that follow directly from the evidence, with sample size",
    )
    robustness: str = Field(min_length=3, max_length=600)
    model_limitations: list[str] = Field(default_factory=list, max_length=6)


class FundamentalReport(BaseReport):
    thesis: str = Field(min_length=3, max_length=800)
    catalysts: list[Cited] = Field(default_factory=list, max_length=6)


Reliability = Literal["demonstrated", "weak", "none"]
RELIABILITY_ORDER = {"none": 0, "weak": 1, "demonstrated": 2}


class ForecastReport(BaseReport):
    forecast_summary: list[Cited] = Field(min_length=1, max_length=6)
    reliability: Reliability = Field(
        description="how far the measured track record supports using this forecast"
    )
    reliability_reason: str = Field(min_length=3, max_length=500)


SCHEMAS: dict[str, type[BaseReport]] = {
    "technical": TechnicalReport,
    "quantitative": QuantReport,
    "fundamental": FundamentalReport,
    "forecast": ForecastReport,
}


def cited(report: BaseReport) -> list[list[str]]:
    groups = [c.evidence for c in report.key_points + report.risks]
    for name in ("entry_candidates", "stop_candidates", "targets"):
        groups += [lv.evidence for lv in getattr(report, name, [])]
    for name in ("statistical_evidence", "probability_statements", "catalysts", "forecast_summary"):
        groups += [c.evidence for c in getattr(report, name, [])]
    return groups


_ID = re.compile(r"\b[TQFK]\d+\b")
_NUM = re.compile(r"(?<![A-Za-z_\d.])-?\d[\d,]*(?:\.\d+)?")


def numbers(text: str) -> list[float]:
    """Numbers in free text, ignoring evidence ids (T3) and names like SMA200 or RSI(14)."""
    out = []
    for m in _NUM.finditer(_ID.sub(" ", normalize_fa(text))):
        raw = m.group(0).replace(",", "")
        try:
            out.append(float(raw))
        except ValueError:
            continue
    return out


def _grounded(n: float, pool: list[float]) -> bool:
    if abs(n) <= 10 and n == int(n):  # small counts / list numbering
        return True
    return any(abs(n - e) <= max(0.005 * abs(e), 0.051) for e in pool)


def claim_texts(report: BaseReport) -> list[str]:
    texts = [report.summary] + [c.text for c in report.key_points + report.risks]
    for name in ("statistical_evidence", "probability_statements", "catalysts", "forecast_summary"):
        texts += [c.text for c in getattr(report, name, [])]
    for name in ("entry_candidates", "stop_candidates", "targets"):
        texts += [lv.description for lv in getattr(report, name, [])]
    for name in ("thesis", "robustness", "reliability_reason"):
        if getattr(report, name, None):
            texts.append(getattr(report, name))
    return texts


def check_report(
    report: BaseReport,
    ids: set[str],
    evidence_text: str,
    last_close: float | None,
    context: dict | None = None,
) -> None:
    """Deterministic guards; any failure raises ValueError, which triggers a repair round.

    - every cited evidence id exists in the agent's pack;
    - every number used in a claim appears in the evidence (no invented statistics/levels);
    - 'insufficient_evidence' cannot come with high confidence;
    - technical levels are plausible and consistent with the stated bias.
    """
    # The pack's data caveats and missing-data list may be cited as "notes" / "missing".
    unknown = sorted({e for g in cited(report) for e in g} - ids - {"notes", "missing"})
    if unknown:
        raise ValueError(
            f"cites evidence ids that are not in the pack: {unknown}; use only {sorted(ids)[:40]}"
        )
    pool = numbers(evidence_text)
    invented = sorted(
        {n for t in claim_texts(report) for n in numbers(t) if not _grounded(n, pool)}
    )
    if invented:
        raise ValueError(
            f"these numbers do not appear in the evidence: {invented[:10]}; quote "
            "values exactly as given in the evidence or omit them"
        )
    if report.bias == "insufficient_evidence" and report.confidence > 0.4:
        raise ValueError("bias 'insufficient_evidence' requires confidence <= 0.4")
    if isinstance(report, TechnicalReport):
        known = set(re.findall(r"\[(\w+)\]", evidence_text))  # e.g. "[1d]" tags
        extra = sorted(set(report.trend_by_timeframe) - known)
        if extra:
            raise ValueError(
                f"trend_by_timeframe uses timeframes with no evidence: {extra}; "
                f"only {sorted(known)} exist"
            )
        if last_close:
            _check_levels(report, last_close)
        _check_setups(report, context or {})
    if isinstance(report, ForecastReport):
        _check_forecast(report, (context or {}).get("reliability") or {})


def _check_forecast(report: ForecastReport, measured: dict[str, str]) -> None:
    """The analyst may not rate the forecast more reliable than its measured track record, and
    a forecast without demonstrated skill cannot carry a confident directional view."""
    best = max((RELIABILITY_ORDER[v] for v in measured.values()), default=0)
    if RELIABILITY_ORDER[report.reliability] > best:
        allowed = [k for k, v in RELIABILITY_ORDER.items() if v <= best]
        raise ValueError(
            f"reliability '{report.reliability}' exceeds the measured track record "
            f"({measured}); use one of {allowed}"
        )
    if report.reliability == "none" and report.confidence > 0.4:
        raise ValueError("with reliability 'none' the confidence must be <= 0.4")
    if report.reliability == "weak" and report.confidence > 0.6:
        raise ValueError("with reliability 'weak' the confidence must be <= 0.6")


# "an edge", "validated signal", "statistically significant setup"... The wording a reader takes
# as a claim of tested predictive value. Negated phrases ("no demonstrated edge") are allowed.
_EDGE = re.compile(
    r"\b(?:(?:proven|validated|demonstrated|statistically significant|reliable)\s+"
    r"(?:edge|signal|setup|pattern)s?|(?:has|have|with|shows?|gives?|offers?)\s+an?\s+"
    r"(?:\w+\s+)?edge)\b",
    re.I,
)
_NEG = re.compile(r"\b(?:no|not|without|lacks?|never|none|nor|isn't|aren't)\b[^.;]{0,30}$", re.I)


def _check_setups(report: TechnicalReport, context: dict) -> None:
    """Setups are rule triggers: an edge may be claimed only for a family the event study labels
    'demonstrated', and an entry built on a live setup must state that setup's label."""
    labels = context.get("validation") or {}
    if not any(v == "demonstrated" for v in labels.values()):
        for t in claim_texts(report):
            for m in _EDGE.finditer(t):
                if not _NEG.search(t[: m.start()]):
                    raise ValueError(
                        f"'{m.group(0)}' claims a tested edge, but no signal family is "
                        "'demonstrated' in the evidence; describe setups with their validation "
                        "label (weak / none / insufficient) instead"
                    )
    for name, label in (context.get("setups") or {}).items():
        family = name.rsplit(" ", 1)[0].lower()
        word = label.replace("_", " ").lower()
        for lv in report.entry_candidates:
            d = lv.description.lower()
            if family in d and word not in d:
                raise ValueError(
                    f"the entry '{lv.description[:80]}' uses the '{name}' setup: state its "
                    f"validation label '{word}' from the evidence"
                )


def _check_levels(report: TechnicalReport, last_close: float) -> None:
    for name in ("entry_candidates", "stop_candidates", "targets"):
        for lv in getattr(report, name):
            if lv.price is not None and not 0.3 * last_close <= lv.price <= 3 * last_close:
                raise ValueError(
                    f"{name} price {lv.price} is implausible vs last close "
                    f"{last_close}; use levels from the evidence"
                )
    for name in ("stop_candidates", "targets"):
        if any(lv.price is None for lv in getattr(report, name)):
            raise ValueError(f"every item in {name} needs a numeric price taken from the evidence")
    entries = [lv.price for lv in report.entry_candidates if lv.price is not None] or [last_close]
    sign = {"bullish": 1, "bearish": -1}.get(report.bias)
    if sign is None:
        return
    # A stop only has to sit beyond the entry it protects: below the highest long entry
    # (bullish) or above the lowest short entry (bearish).
    ref = max(entries) if sign > 0 else min(entries)
    bad_t = [lv.price for lv in report.targets if (lv.price - last_close) * sign <= 0]
    bad_s = [lv.price for lv in report.stop_candidates if (lv.price - ref) * sign >= 0]
    if bad_t:
        raise ValueError(
            f"with a {report.bias} bias, targets must be "
            f"{'above' if sign > 0 else 'below'} the last close {last_close}; got {bad_t}"
        )
    if bad_s:
        raise ValueError(
            f"with a {report.bias} bias, stops must be "
            f"{'below' if sign > 0 else 'above'} the entry/close; got {bad_s}"
        )
