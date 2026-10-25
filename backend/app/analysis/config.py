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

CALC_VERSION = "ta-6.0"  # bump when a calculation or rule changes meaning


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
    equal_tol_atr: float = Field(0.1, ge=0, le=2, description="equal highs/lows tolerance")
    zone_pad_atr: float = Field(0.1, ge=0, le=2, description="half-width added to zones")
    reaction_bars: int = Field(10, ge=2, le=200, description="bars to measure a reaction")
    retest_bars: int = Field(20, ge=2, le=500, description="bars after a break for a retest")
    breakout_n: int = Field(20, ge=2, le=500, description="prior range length")
    breakout_confirm: int = Field(3, ge=1, le=50, description="closes needed to confirm")
    # Trend / momentum labels
    trend_min_bars: int = Field(60, ge=20, le=1000)
    adx_weak: float = Field(20.0, ge=0, le=100)
    adx_strong: float = Field(25.0, ge=0, le=100)
    rsi_overbought: float = Field(70.0, gt=50, lt=100)
    rsi_oversold: float = Field(30.0, gt=0, lt=50)
    # Regime labels (rule thresholds, not probabilities)
    er_window: int = Field(20, ge=5, le=500, description="efficiency-ratio window")
    er_trend: float = Field(0.3, gt=0, lt=1, description="efficiency at/above = trending")
    er_noise: float = Field(0.15, gt=0, lt=1, description="efficiency below = noisy")
    pct_window: int = Field(250, ge=50, le=5000, description="history for percentiles")
    compress_pct: float = Field(20.0, ge=0, le=100, description="bandwidth pct <= compression")
    expand_pct: float = Field(80.0, ge=0, le=100, description="volatility pct >= expansion")
    autocorr_window: int = Field(100, ge=30, le=5000)
    transition_bars: int = Field(20, ge=2, le=500, description="look-back for regime changes")
    illiquid_zero_share: float = Field(0.2, ge=0, le=1, description="zero-volume bar share")
    illiquid_lock_share: float = Field(0.3, ge=0, le=1, description="locked-session share")
    # Volume, VWAP, profile, tradability
    vwap_slope_bars: int = Field(5, ge=1, le=200)
    reclaim_bars: int = Field(3, ge=1, le=50, description="recent bars scanned for VWAP events")
    vp_bins: int = Field(50, ge=10, le=500, description="volume-profile price bins")
    value_area: float = Field(0.7, gt=0.3, lt=1, description="value-area volume share")
    hvn_x: float = Field(1.5, gt=1, le=10, description="high-volume node vs median bin")
    lvn_x: float = Field(0.5, gt=0, lt=1, description="low-volume node vs median bin")
    participation: float = Field(0.1, gt=0, le=1, description="share of traded value per bar")
    gap_atr: float = Field(0.5, gt=0, le=10, description="gap size counted, in ATR")
    # Candlesticks (fractions of the bar's high-low range unless stated)
    candle_doji: float = Field(0.1, gt=0, lt=0.5, description="body <= this = doji")
    candle_small: float = Field(0.3, gt=0, lt=1, description="body <= this = small body")
    candle_long: float = Field(0.6, gt=0, lt=1, description="body >= this = long body")
    candle_shadow: float = Field(2.0, ge=1, le=10, description="long shadow vs body")
    candle_trend_bars: int = Field(5, ge=2, le=50, description="bars defining prior trend")
    recent_bars_patterns: int = Field(10, ge=1, le=200, description="bars reported as recent")
    # Chart patterns, Fibonacci, divergence, gaps
    pattern_lookback: int = Field(150, ge=30, le=2000, description="bars searched")
    pattern_tol_atr: float = Field(0.6, gt=0, le=5, description="equal-level tolerance")
    pattern_depth_atr: float = Field(1.0, gt=0, le=20, description="minimum swing depth")
    pattern_min_bars: int = Field(5, ge=2, le=200, description="min bars between peaks")
    flat_slope_atr: float = Field(0.02, gt=0, le=1, description="|slope| per bar = flat")
    fit_tol_atr: float = Field(0.8, gt=0, le=5, description="max trendline residual")
    pole_atr: float = Field(4.0, gt=0, le=50, description="flag pole minimum move")
    pole_bars: int = Field(10, ge=2, le=100)
    flag_max_bars: int = Field(15, ge=3, le=100)
    harmonic_tol: float = Field(0.05, gt=0, le=0.3, description="ratio tolerance")
    fib_confluence_atr: float = Field(0.25, gt=0, le=5)
    divergence_min_bars: int = Field(5, ge=2, le=200)
    divergence_max_bars: int = Field(60, ge=5, le=1000)
    gap_hold_bars: int = Field(5, ge=1, le=100, description="bars without fill = held")
    # Elliott Wave (optional; candidates only, never a definitive count)
    elliott_enabled: bool = True
    elliott_degrees: tuple[int, ...] = Field((1, 2, 4), description="pivot_k multipliers")
    elliott_max_counts: int = Field(4, ge=1, le=20, description="alternatives kept per kind")
    # Cycles and seasonality
    cycle_min_period: int = Field(5, ge=2, le=200)
    seasonality_alpha: float = Field(0.05, gt=0, lt=0.5, description="before Bonferroni")
    # Setups and their event-study validation (fixed a priori, never fitted to the data)
    setup_horizon: int = Field(20, ge=2, le=500, description="bars held in the event study")
    setup_expiry: int = Field(3, ge=1, le=50, description="bars a fresh signal stays valid")
    setup_max_dev_atr: float = Field(0.5, gt=0, le=5, description="entry open vs signal close")
    retest_tol_atr: float = Field(0.25, ge=0, le=5, description="retest distance to the level")
    expansion_tr_atr: float = Field(1.5, gt=0, le=10, description="true range vs prior ATR")
    new_extreme_bars: int = Field(252, ge=20, le=5000, description="new closing high/low window")
    rs_bars: int = Field(60, ge=10, le=1000, description="ratio-line new-high window")
    reclaim_window: int = Field(3, ge=1, le=50, description="bars to reclaim a broken level")
    validation_min_n: int = Field(30, ge=5, le=10000, description="events for 'demonstrated'")
    validation_alpha: float = Field(0.05, gt=0, lt=0.5, description="family-wise, Holm")
    validation_weak_p: float = Field(0.10, gt=0, lt=0.5, description="unadjusted p for 'weak'")
    validation_folds: int = Field(4, ge=2, le=20, description="consecutive time blocks")
    validation_boot: int = Field(2000, ge=200, le=100000, description="bootstrap resamples")

    @model_validator(mode="after")
    def _ordered(self) -> "TechnicalConfig":
        if self.adx_weak > self.adx_strong:
            raise ValueError("adx_weak must not exceed adx_strong")
        if self.er_noise >= self.er_trend:
            raise ValueError("er_noise must be below er_trend")
        if self.compress_pct >= self.expand_pct:
            raise ValueError("compress_pct must be below expand_pct")
        if not self.elliott_degrees or any(d < 1 for d in self.elliott_degrees):
            raise ValueError("elliott_degrees must be positive multipliers")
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
