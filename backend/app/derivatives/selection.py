"""Contract-aware model selection. Deterministic: the same terms always give the same decision.

Rules, in order (the first that applies decides):
1. Not an option, or missing right / strike / expiry: unavailable.
2. Past its expiry date: unavailable. Expiring at the valuation time: intrinsic value only.
3. Underlying is a futures contract: Black-76 is required (implemented in Q-4); spot BSM is
   rejected because it would discount the wrong forward.
4. Exercise style unknown: unavailable (European and American values can differ).
5. American: BSM is accepted only for a call when no dividend is expected before expiry
   (early exercise is then never optimal); otherwise a tree is required (Q-4).
6. European: Black-Scholes-Merton.
Then, for the chosen model, disclosures that cap the status at `indicative`: unverified
exercise style, unknown settlement method, a dividend assumption, a proxy or user rate.
"""

from dataclasses import dataclass, field
from datetime import date

from app.derivatives.bsm import MODEL as BSM
from app.derivatives.bsm import VERSION as BSM_VERSION
from app.derivatives.results import Status


@dataclass(frozen=True)
class Terms:
    instrument_type: str
    right: str | None
    strike: float | None
    expiry: date | None
    multiplier: float | None
    exercise_style: str | None
    exercise_verified: bool
    settlement: str | None
    underlying_type: str | None
    dividends: str  # none_expected | known | unknown


@dataclass
class Selection:
    model: str | None
    version: str | None
    status: Status
    reasons: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)


def select(t: Terms, valuation_date: date) -> Selection:
    def no(why: str, **kw) -> Selection:
        return Selection(None, None, "unavailable", [why], **kw)

    if t.instrument_type != "option":
        return no("not an option contract")
    missing = [
        k for k, v in (("right", t.right), ("strike", t.strike), ("expiry", t.expiry)) if not v
    ]
    if missing:
        return no(f"contract terms missing: {', '.join(missing)}")
    if t.expiry < valuation_date:
        return no(f"expired on {t.expiry.isoformat()}")
    if t.underlying_type == "future":
        return no(
            "the underlying is a futures contract: Black-76 is required (planned in Q-4)",
            rejected=[{"model": BSM, "why": "spot model applied to a futures underlying"}],
            alternatives=["black-76"],
        )
    if t.exercise_style not in ("european", "american"):
        return no(
            "exercise style unknown: European and American values can differ",
            alternatives=[BSM, "binomial-american"],
        )
    s = Selection(BSM, BSM_VERSION, "valid")
    if t.exercise_style == "american":
        if t.right == "call" and t.dividends == "none_expected":
            s.reasons.append(
                "American call with no dividend expected before expiry: early "
                "exercise is never optimal, so the European value applies"
            )
        else:
            return no(
                "American exercise with possible early exercise: a tree or PDE model is "
                "required (planned in Q-4)",
                rejected=[{"model": BSM, "why": "ignores the early-exercise premium"}],
                alternatives=["binomial-american", "trinomial-american"],
            )
    else:
        s.reasons.append("European exercise: Black-Scholes-Merton applies")
    if t.exercise_style and not t.exercise_verified:
        s.status = "indicative"
        s.assumptions.append(
            "exercise style taken from a secondary source, not verified "
            "against the contract specification"
        )
    if not t.settlement:
        s.status = "indicative"
        s.assumptions.append("settlement method unknown (cash vs physical not published)")
    if t.dividends != "none_expected":
        s.status = "indicative"
        s.assumptions.append(
            "no dividend forecast source: dividend yield q = 0 assumed; a "
            "dividend before expiry lowers calls and raises puts"
        )
    if not t.multiplier:
        s.assumptions.append("contract multiplier unknown: values are per unit of underlying")
    s.alternatives = [
        "binomial (check European/American consistency)",
        "local or stochastic volatility models when a surface is available",
    ]
    return s
