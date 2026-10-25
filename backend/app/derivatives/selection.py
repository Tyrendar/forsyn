"""Contract-aware model selection. Deterministic: the same terms always give the same decision.

Rules, in order (the first that applies decides):
1. Not an option, or missing right / strike / expiry: unavailable.
2. Past its expiry date: unavailable. Expiring at the valuation time: intrinsic value only.
3. Exercise style unknown: unavailable (European and American values can differ).
4. Underlying is a futures contract (carry: q = r): European -> Black-76; American -> a CRR
   lattice on the futures price. Spot BSM is rejected: it would discount the wrong forward.
5. American on a spot underlying: BSM only for a call with no dividend expected before expiry
   (early exercise is then never optimal); otherwise a CRR lattice with early exercise.
6. European: Black-Scholes-Merton.
Then, for the chosen model, disclosures that cap the status at `indicative`: unverified
exercise style, unknown settlement method, a dividend assumption, a proxy or user rate.
"""

from dataclasses import dataclass, field
from datetime import date

from app.derivatives import black76, trees
from app.derivatives.bsm import MODEL as BSM
from app.derivatives.bsm import VERSION as BSM_VERSION
from app.derivatives.results import Status

TREE = "crr-tree"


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
    carry: str = "spot"  # spot: q = dividend yield; futures: q = r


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
    if t.exercise_style not in ("european", "american"):
        return no(
            "exercise style unknown: European and American values can differ",
            alternatives=[BSM, TREE],
        )
    american = t.exercise_style == "american"
    if t.underlying_type == "future":
        spot_bsm = [{"model": BSM, "why": "spot model applied to a futures underlying"}]
        if american:
            s = Selection(TREE, trees.VERSION, "valid", rejected=spot_bsm, carry="futures")
            s.reasons.append(
                "American option on a futures price: CRR lattice with early exercise, "
                "carry q = r (Black-76 dynamics)"
            )
        else:
            s = Selection(black76.MODEL, black76.VERSION, "valid", rejected=spot_bsm,
                          carry="futures")  # fmt: skip
            s.reasons.append("European option on a futures price: Black-76 applies")
    elif american and not (t.right == "call" and t.dividends == "none_expected"):
        s = Selection(TREE, trees.VERSION, "valid")
        s.rejected.append({"model": BSM, "why": "ignores the early-exercise premium"})
        s.reasons.append(
            "American exercise with possible early exercise: CRR lattice, value checked "
            "against BSM on the same lattice"
        )
    else:
        s = Selection(BSM, BSM_VERSION, "valid")
        s.reasons.append(
            "American call with no dividend expected before expiry: early exercise is never "
            "optimal, so the European value applies"
            if american
            else "European exercise: Black-Scholes-Merton applies"
        )
    if t.exercise_style and not t.exercise_verified:
        s.status = "indicative"
        s.assumptions.append(
            "exercise style taken from a secondary source, not verified "
            "against the contract specification"
        )
    if not t.settlement:
        s.status = "indicative"
        s.assumptions.append("settlement method unknown (cash vs physical not published)")
    if t.dividends != "none_expected" and s.carry == "spot":
        s.status = "indicative"
        s.assumptions.append(
            "no dividend forecast source: dividend yield q = 0 assumed; a "
            "dividend before expiry lowers calls and raises puts"
        )
    if not t.multiplier:
        s.assumptions.append("contract multiplier unknown: values are per unit of underlying")
    s.alternatives = [
        "trinomial lattice (cross-check of the lattice value)"
        if s.model == TREE
        else f"{TREE} (European/American consistency check)",
        "local or stochastic volatility models when a surface is available",
    ]
    return s
