"""User risk settings. There are NO built-in defaults: the risk gate vetoes every plan until the
user has configured the limits it needs (we never assume someone's risk tolerance)."""

from datetime import UTC, datetime

from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.models import RiskSettingsRow


class RiskSettings(BaseModel):
    capital: dict[str, float] = Field(
        default_factory=dict,
        description="paper capital per quote currency, e.g. {'USDT': 10000, 'IRR': 5e9}",
    )
    risk_per_trade_pct: float | None = Field(
        None, gt=0, le=10, description="max loss at stop, % of capital"
    )
    max_position_pct: float | None = Field(
        None, gt=0, le=1000, description="max notional, % of capital"
    )
    max_total_exposure_pct: float | None = Field(None, gt=0, le=2000)
    max_leverage: float | None = Field(None, ge=1, le=50, description="1 = no leverage")
    min_reward_risk: float | None = Field(
        None, gt=0, le=20, description="first target, after costs"
    )
    max_adv_pct: float | None = Field(
        None, gt=0, le=100, description="max notional as % of 20-day average traded value"
    )
    allow_short: bool = False
    entry_valid_bars: int | None = Field(None, ge=1, le=60, description="cancel if not filled")
    max_holding_bars: int | None = Field(None, ge=1, le=500, description="time-based exit")
    # Optional portfolio limits (paper positions in the plan's currency plus the new plan):
    # checked only when set; once set, a portfolio that cannot be measured is vetoed.
    max_portfolio_var_pct: float | None = Field(
        None, gt=0, le=100, description="99% one-period historical VaR, % of capital"
    )
    max_portfolio_es_pct: float | None = Field(
        None, gt=0, le=100, description="99% one-period expected shortfall, % of capital"
    )
    max_concentration_pct: float | None = Field(
        None, gt=0, le=100, description="largest name's share of net exposure across names, %"
    )

    @field_validator("capital")
    @classmethod
    def _positive(cls, v: dict[str, float]) -> dict[str, float]:
        bad = [k for k, x in v.items() if not x > 0]
        if bad:
            raise ValueError(f"capital must be positive for {bad}")
        return {k.upper(): x for k, x in v.items()}


REQUIRED = (
    "risk_per_trade_pct",
    "max_position_pct",
    "max_total_exposure_pct",
    "max_leverage",
    "min_reward_risk",
    "max_adv_pct",
)


def missing_settings(s: RiskSettings, currency: str) -> list[str]:
    out = [f for f in REQUIRED if getattr(s, f) is None]
    if currency.upper() not in s.capital:
        out.insert(0, f"capital[{currency.upper()}]")
    return out


def load(db: Session) -> RiskSettings:
    row = db.get(RiskSettingsRow, 1)
    return RiskSettings.model_validate(row.values if row else {})


def save(db: Session, s: RiskSettings) -> RiskSettings:
    row = db.get(RiskSettingsRow, 1) or RiskSettingsRow(id=1)
    row.values, row.updated_at = s.model_dump(), datetime.now(UTC)
    db.add(row)
    db.commit()
    return s
