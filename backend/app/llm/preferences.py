"""Per-role model choices: which model the user wants for each analyst and for the board.

A choice is a preference, not a guarantee: the gateway tries it first and falls back to the usual
chain if it fails; reports record the model that actually answered. "Auto" (no choice) keeps the
best-available routing.
"""

from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.llm.gateway import Gateway
from app.models import LlmProviderState, ModelPreferencesRow

ROLES = ("technical", "quantitative", "fundamental", "forecast", "board")


class ModelChoice(BaseModel):
    provider: str
    model: str


class ModelPreferences(BaseModel):
    technical: ModelChoice | None = None
    quantitative: ModelChoice | None = None
    fundamental: ModelChoice | None = None
    forecast: ModelChoice | None = None
    board: ModelChoice | None = None

    def prefer(self, role: str) -> tuple[str, str] | None:
        c = getattr(self, role, None)
        return (c.provider, c.model) if c else None

    def label(self) -> str:
        """Stable text for idempotency keys and cache hashes."""
        return ",".join(f"{r}={c.provider}/{c.model}" for r in ROLES if (c := getattr(self, r)))


def validate(gw: Gateway, prefs: ModelPreferences) -> None:
    """Reject unknown models and paid models the cost policy does not allow (never silently
    switch to paid). Availability is NOT required: an unavailable choice simply falls back."""
    for role in ROLES:
        c = getattr(prefs, role)
        if c is None:
            continue
        p = gw.providers.get(c.provider)
        m = next((x for x in p.models if x.id == c.model), None) if p else None
        if m is None:
            raise ValueError(f"{role}: unknown model {c.provider}/{c.model}")
        if (why := gw.paid_block(p, m)) is not None:
            raise ValueError(f"{role}: {c.provider}/{c.model} is paid and not allowed ({why})")


def load(db: Session) -> ModelPreferences:
    row = db.get(ModelPreferencesRow, 1)
    return ModelPreferences.model_validate(row.values if row else {})


def save(db: Session, prefs: ModelPreferences) -> ModelPreferences:
    row = db.get(ModelPreferencesRow, 1) or ModelPreferencesRow(id=1)
    row.values, row.updated_at = prefs.model_dump(), datetime.now(UTC)
    db.add(row)
    db.commit()
    return prefs


def options(db: Session, gw: Gateway) -> list[dict]:
    """Every catalogued model with what the last provider check knew (no network calls here)."""
    out = []
    for code, p in gw.providers.items():
        st = db.get(LlmProviderState, code)
        verified = set(st.verified_models or []) if st else set()
        for m in p.models:
            block = gw.paid_block(p, m)
            out.append({
                "provider": code,
                "provider_name": p.name,
                "model": m.id,
                "tier": m.tier,
                "quality": m.quality,
                "paid": m.paid,
                "configured": gw.configured(code),
                "provider_status": st.status if st else "unchecked",
                "confirmed": m.id in verified,
                "selectable": block is None,
                "blocked_reason": block,
            })  # fmt: skip
    out.sort(key=lambda o: (not o["configured"], not o["confirmed"], o["paid"], -o["quality"]))
    return out
