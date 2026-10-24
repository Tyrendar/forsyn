"""Market regime labels from measurable features, with configurable thresholds.

Every label is a RULE applied to features computed from bars up to each bar (no look-ahead);
none is a calibrated probability. Dimensions:
- trend: direction from the same vote as the trend state (close vs SMA50, SMA50 slope, +DI vs
  -DI, SMA50 vs SMA200); strong up/down (ADX >= adx_strong and efficiency >= er_trend), weak
  (ADX >= adx_weak), else range;
- volatility: compression (Bollinger bandwidth percentile <= compress_pct), expansion
  (realized-volatility percentile >= expand_pct), else normal; percentiles vs the previous
  `pct_window` bars;
- serial dependence: lag-1 return autocorrelation outside +-1.96/sqrt(n) = persistent (momentum)
  or mean-reverting; inside = no significant autocorrelation;
- volatility clustering: same test on absolute returns;
- noise: efficiency < er_noise while realized volatility is above its median (moving a lot,
  going nowhere);
- liquidity: illiquid when zero-volume bars or locked sessions dominate the last 20 bars;
- transition: the trend label changed within the last `transition_bars` bars.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.findings import Finding, iso
from app.analysis.markets import MarketRules


def trend_labels(df: pd.DataFrame, cfg: TechnicalConfig) -> pd.Series:
    """Per-bar trend label. Direction uses the same vote as `structure.trend_state` (close vs
    SMA50, SMA50 slope, +DI vs -DI, SMA50 vs SMA200 when known), so the two never point in
    opposite directions; "strong" additionally needs efficiency >= er_trend."""
    c = df["close"]
    a = ind.adx(df["high"], df["low"], c, 14)
    er = ind.efficiency_ratio(c, cfg.er_window)
    s50, s200 = ind.sma(c, 50), ind.sma(c, 200)
    slope = s50 / s50.shift(10) - 1

    def vote(x: pd.Series) -> pd.Series:
        return np.sign(x).fillna(0)

    score = vote(c - s50) + vote(slope) + vote(a["plus_di"] - a["minus_di"]) + vote(s50 - s200)
    d = np.where(score > 0, "up", "down")
    directional = (a["adx"] >= cfg.adx_weak) & (score.abs() > 1)
    strong = directional & (a["adx"] >= cfg.adx_strong) & (er >= cfg.er_trend)
    lab = np.select(
        [strong, directional], [np.char.add("strong ", d), np.char.add("weak ", d)], "range"
    )
    known = a["adx"].notna() & er.notna() & slope.notna()
    return pd.Series(lab, index=df.index).where(known)


def _serial(r: pd.Series, n: int) -> tuple[float | None, float, str]:
    x = r.dropna().iloc[-n:]
    if len(x) < n:
        return None, float("nan"), "unknown"
    rho = float(x.autocorr(1)) if x.std() > 0 else 0.0
    band = 1.96 / np.sqrt(len(x))
    return rho, band, ("positive" if rho > band else "negative" if rho < -band else "none")


def regime(df: pd.DataFrame, cfg: TechnicalConfig, rules: MarketRules, quality: str,
           timeframe: str) -> dict:  # fmt: skip
    c = df["close"]
    labels = trend_labels(df, cfg)
    r = np.log(c / c.shift(1))
    bw = ind.bollinger(c, 20, 2)["bandwidth"]
    rv = ind.realized_vol(c, 20)
    bw_pct = ind.percentile_rank(bw, cfg.pct_window).iloc[-1]
    rv_pct = ind.percentile_rank(rv, cfg.pct_window).iloc[-1]
    er = ind.efficiency_ratio(c, cfg.er_window).iloc[-1]
    a = ind.adx(df["high"], df["low"], c, 14).iloc[-1]

    trend = labels.iloc[-1] if len(labels) and isinstance(labels.iloc[-1], str) else "unknown"
    if np.isnan(bw_pct) or np.isnan(rv_pct):
        vol = f"unknown (needs {cfg.pct_window + 20} bars)"
    elif bw_pct <= cfg.compress_pct:
        vol = "compression"
    elif rv_pct >= cfg.expand_pct:
        vol = "expansion"
    else:
        vol = "normal"
    rho, band, sign = _serial(r, cfg.autocorr_window)
    serial = {"positive": "persistent (momentum)", "negative": "mean-reverting",
              "none": "no significant autocorrelation", "unknown": "unknown"}[sign]  # fmt: skip
    rho_abs, band_abs, sign_abs = _serial(r.abs(), cfg.autocorr_window)
    noisy = bool(np.isfinite(er) and np.isfinite(rv_pct) and er < cfg.er_noise and rv_pct >= 50)

    tail = df.iloc[-20:]
    if quality in ("invalid", "insufficient"):
        liquidity = f"unreliable data ({quality})"
    elif rules.volume_expected and tail["volume"].isna().all():
        liquidity = "unknown (no volume)"
    else:
        zero = float((tail["volume"] == 0).mean()) if rules.volume_expected else 0.0
        locked = float((tail["high"] == tail["low"]).mean())
        if zero > cfg.illiquid_zero_share:
            liquidity = f"illiquid ({zero:.0%} zero-volume bars in the last 20)"
        elif locked > cfg.illiquid_lock_share and rules.price_limits.startswith("daily price"):
            liquidity = f"price-limit constrained ({locked:.0%} locked sessions in the last 20)"
        elif not rules.volume_expected:
            liquidity = "not assessable (source has no volume)"
        else:
            liquidity = "no illiquidity flags"

    transition = None
    recent = labels.iloc[-(cfg.transition_bars + 1) :].dropna()
    if len(recent) and recent.nunique() > 1:
        change = recent.ne(recent.shift(1))
        change.iloc[0] = False
        t = recent.index[np.flatnonzero(change.to_numpy())[-1]]
        transition = {"from": recent.iloc[0], "to": trend, "last_change": iso(t)}

    def num(x) -> float | None:
        return float(x) if x is not None and np.isfinite(x) else None

    features = {
        "adx": num(a["adx"]), "plus_di": num(a["plus_di"]), "minus_di": num(a["minus_di"]),
        "efficiency_ratio": num(er), "bandwidth_percentile": num(bw_pct),
        "realized_vol_percentile": num(rv_pct), "return_autocorr_lag1": num(rho),
        "abs_return_autocorr_lag1": num(rho_abs), "autocorr_band95": num(band),
    }  # fmt: skip
    out = {
        "trend": trend, "volatility": vol, "serial_dependence": serial,
        "volatility_clustering": {"positive": True, "negative": False, "none": False}.get(
            sign_abs),
        "noise": noisy, "liquidity": liquidity, "transition": transition,
        "features": features,
        "note": "Rule labels from configurable thresholds; not calibrated probabilities.",
    }  # fmt: skip
    out["findings"] = [
        Finding(
            module="regime", name=f"regime: {trend}, volatility {vol}", kind="interpretation",
            timeframe=timeframe, status="n/a",
            method=f"ADX>={cfg.adx_strong:g} & efficiency>={cfg.er_trend:g} strong, "
            f"ADX>={cfg.adx_weak:g} weak, else range; bandwidth pct<={cfg.compress_pct:g} "
            f"compression, realized-vol pct>={cfg.expand_pct:g} expansion",
            detected_at=iso(df.index[-1]), data_quality=quality, details=features,
        )
    ]  # fmt: skip
    return out
