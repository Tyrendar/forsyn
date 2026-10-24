"""Liquidity and tradability from OHLCV, kept apart from the signals themselves.

Measured from the data:
- traded value per bar (exchange-reported where available, else raw close x volume; never
  back-adjusted prices): 20-bar mean, 60-bar median, and the 20-bar mean vs the 60 bars before;
- zero-volume share; Amihud illiquidity = mean(|return %| / traded value in millions) over 60
  bars (higher = prices move more per unit traded);
- capacity: `participation` x the 60-bar median traded value, per bar;
- gaps: share of bars opening at least `gap_atr` x ATR away from the previous close, with mean and
  largest gap in ATR;
- price-limit locks and missing sessions (suspensions) where the market has them.
NOT measurable here (no quotes, order book or trades): spread, depth, market impact, slippage
beyond the stated cost ASSUMPTIONS, and turnover vs market capitalization.
`tradable` is a rule summary of blocking conditions (None = not assessable), not an execution
guarantee.
"""

import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.markets import MarketRules
from app.quant.liquidity import lock_stats

UNAVAILABLE = {
    "spread": "no bid/ask quotes from current sources",
    "depth": "no order-book data from current sources",
    "market_impact": "needs order-book or trade data",
    "turnover_vs_market_cap": "shares outstanding / market cap are not stored",
}


def traded_value(df: pd.DataFrame, raw_close: pd.Series) -> pd.Series:
    return df["turnover"].where(df["turnover"].notna(), raw_close * df["volume"])


def feasibility(notional: float, median_value: float | None, participation: float) -> dict:
    """How a position of `notional` (quote currency) compares with typical traded value."""
    if not median_value or median_value <= 0 or notional <= 0:
        return {"notional": notional, "pct_of_median_bar_value": None, "bars_to_trade": None,
                "reason": "traded value unknown"}  # fmt: skip
    return {
        "notional": notional,
        "pct_of_median_bar_value": 100 * notional / median_value,
        "bars_to_trade": notional / (participation * median_value),
        "participation": participation,
    }


def tradability(df: pd.DataFrame, raw_close: pd.Series, rules: MarketRules, cfg: TechnicalConfig,
                ccy: str, quality: str, missing_sessions: int, costs: dict,
                notional: float | None = None) -> dict:  # fmt: skip
    tv = traded_value(df, raw_close)
    v = df["volume"]
    has_value = tv.iloc[-20:].notna().all()
    r_pct = 100 * df["close"].pct_change().abs()
    out: dict = {"currency": ccy, "cost_assumptions": costs, "unavailable": UNAVAILABLE}
    if has_value:
        prev = tv.iloc[-80:-20]
        med60 = float(tv.iloc[-60:].median())
        amihud = (r_pct / (tv / 1e6).where(tv > 0)).iloc[-60:]
        out |= {
            "avg_traded_value_20": float(tv.iloc[-20:].mean()),
            "median_traded_value_60": med60,
            "traded_value_trend": float(tv.iloc[-20:].mean() / prev.mean())
            if len(prev) and prev.mean() > 0 else None,
            "zero_volume_share_60": float((v.iloc[-60:] == 0).mean()),
            "amihud_pct_per_million": float(amihud.mean()) if amihud.notna().any() else None,
            "capacity_per_bar": cfg.participation * med60,
            "participation": cfg.participation,
        }  # fmt: skip
        if notional:
            out["feasibility"] = feasibility(notional, med60, cfg.participation)
    else:
        out["traded_value"] = "unavailable: this source provides no volume"
    at = ind.atr(df["high"], df["low"], df["close"], 14).shift(1)
    gap = (df["open"] - df["close"].shift(1)).abs() / at
    g = gap.iloc[-250:].dropna()
    out["gaps"] = {
        "bars": len(g),
        "share_ge_threshold": float((g >= cfg.gap_atr).mean()) if len(g) else None,
        "threshold_atr": cfg.gap_atr,
        "mean_atr": float(g.mean()) if len(g) else None,
        "max_atr": float(g.max()) if len(g) else None,
        "note": "24/7 market: bars open at the previous close, so gaps are rare by construction"
        if rules.continuous else "opening gaps vs the previous close",
    }  # fmt: skip
    limits = rules.price_limits.startswith("daily price")
    if limits:
        s = lock_stats(df)
        out["price_limits"] = {
            "recent_locked_share": s["recent_locked_share"], "current": s["current"],
            "current_streak": s["current_streak"], "p_down_after_down": s["p_down_after_down"],
            "p_down_after_down_n": s["down_after_down_n"],
        }  # fmt: skip
    out["missing_sessions_recent"] = missing_sessions
    reasons = []
    if not rules.executable:
        reasons.append("reference quotes, not executable prices")
    if quality in ("invalid", "insufficient"):
        reasons.append(f"data quality {quality}")
    if rules.volume_expected and not has_value:
        reasons.append("traded value unknown")
    if has_value and out["zero_volume_share_60"] > cfg.illiquid_zero_share:
        reasons.append(f"{out['zero_volume_share_60']:.0%} zero-volume bars in the last 60")
    if limits and out["price_limits"]["current"] != "not locked":
        reasons.append(f"currently {out['price_limits']['current']} at the price limit")
    # None = cannot be assessed (no volume from the source), never a silent pass.
    out["tradable"] = False if reasons else (True if has_value else None)
    out["blocking_reasons"] = reasons
    out["note"] = ("Signals are theoretical until this check passes; position size and final "
                   "approval belong to the risk engine.")  # fmt: skip
    return out
