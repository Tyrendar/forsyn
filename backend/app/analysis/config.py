"""Technical-analysis parameters: one validated place for thresholds that were hardcoded.

Defaults reproduce the earlier behaviour exactly. Override any subset with the JSON env var
FORSYN_TECHNICAL_CONFIG, e.g. {"pivot_k": 3, "adx_strong": 30}; invalid values fail loudly.
These are rule thresholds, not calibrated probabilities.
"""

import hashlib
import json
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.config import get_settings

CALC_VERSION = "ta-1.0"  # bump when a calculation or rule changes meaning


class TechnicalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Data quality
    min_bars: int = Field(30, ge=10, le=1000, description="below this: insufficient")
    spike_window: int = Field(50, ge=20, le=500, description="trailing bars for robust z")
    spike_z: float = Field(8.0, ge=3, le=50, description="robust z of a log return = spike")
    volume_spike_x: float = Field(20.0, ge=3, le=1000, description="volume / trailing median")
    stale_run: int = Field(3, ge=2, le=50, description="identical consecutive bars = stale")
    recent_bars: int = Field(60, ge=5, le=1000, description="window where issues degrade")
    gap_window: int = Field(250, ge=20, le=5000, description="bars judged for gaps/adjustments")
    max_gap_share: float = Field(0.02, ge=0, le=1, description="missing share in gap_window")
    max_flat_share: float = Field(0.05, ge=0, le=1, description="high = low share = degraded")
    # Structure
    pivot_k: int = Field(5, ge=1, le=50, description="bars each side to confirm a pivot")
    level_lookback: int = Field(250, ge=20, le=5000)
    level_tol_atr: float = Field(0.5, gt=0, le=5, description="pivot clustering tolerance")
    max_levels: int = Field(6, ge=1, le=50)
    breakout_n: int = Field(20, ge=2, le=500, description="prior range length")
    breakout_confirm: int = Field(3, ge=1, le=50, description="closes needed to confirm")
    # Trend / momentum labels
    trend_min_bars: int = Field(60, ge=20, le=1000)
    adx_weak: float = Field(20.0, ge=0, le=100)
    adx_strong: float = Field(25.0, ge=0, le=100)
    rsi_overbought: float = Field(70.0, gt=50, lt=100)
    rsi_oversold: float = Field(30.0, gt=0, lt=50)

    @model_validator(mode="after")
    def _ordered(self) -> "TechnicalConfig":
        if self.adx_weak > self.adx_strong:
            raise ValueError("adx_weak must not exceed adx_strong")
        return self

    def digest(self) -> str:
        body = json.dumps(self.model_dump(), sort_keys=True)
        return hashlib.sha256(f"{CALC_VERSION}:{body}".encode()).hexdigest()[:16]

    def methodology(self) -> dict:
        return {"calc_version": CALC_VERSION, "config_hash": self.digest(),
                "config": self.model_dump()}  # fmt: skip


@lru_cache
def current() -> TechnicalConfig:
    return TechnicalConfig(**get_settings().technical_config)
