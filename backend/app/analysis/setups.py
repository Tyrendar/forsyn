"""Candidate setups: a signal family that fired within the last `setup_expiry` bars, with the
levels and context a trader would check. Rule findings, not recommendations.

No fill is assumed and no size is computed: the risk engine decides both. Each setup carries
the event-study result of its own family and direction, so an unvalidated rule is visible as
such. Levels:
- entry reference = signal close; the setup is not taken when the next open is more than
  `setup_max_dev_atr` x ATR away (the same rule as in the event study);
- structural invalidation = the latest confirmed swing beyond the entry (for breakouts and
  retests the broken level, for reclaims the reclaimed level), else 2 ATR;
- targets = the nearest zones ahead at least 0.5 ATR away, else 2 and 3 ATR;
- reward-to-risk before and after the venue's round-trip cost assumption.
"""

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.confluence import for_direction
from app.analysis.findings import Finding, Point, iso
from app.analysis.signals import SIGNALS, rule_text, signal_frame
from app.analysis.validation import _round_trip
from app.quant.backtest import Costs


def lookahead_check(df: pd.DataFrame, cfg: TechnicalConfig, sigs: pd.DataFrame,
                    bench_close: pd.Series | None, at: float = 0.8) -> dict:  # fmt: skip
    """Recompute every signal on the series truncated at `at` of its length and compare with the
    full-history signals up to that bar: any difference means future data leaked in."""
    cut = int(len(df) * at)
    if cut < 60:
        return {"checked": False, "reason": "too few bars"}
    part = signal_frame(
        df.iloc[: cut + 1],
        cfg,
        bench_close.loc[: df.index[cut]] if bench_close is not None else None,
    )
    bad = [c for c in sigs.columns if not part[c].equals(sigs[c].iloc[: cut + 1])]
    return {"checked": True, "cut": df.index[cut].isoformat(), "identical": not bad,
            "mismatched": bad}  # fmt: skip


def _invalidation(family: str, sign: int, t: int, df: pd.DataFrame, swings: list, atr: float,
                  cfg: TechnicalConfig) -> tuple[float, str]:  # fmt: skip
    c, h, lo = df["close"], df["high"], df["low"]
    ref = float(c.iloc[t])
    if family in ("breakout", "retest"):
        n = cfg.breakout_n
        roll = (h if sign > 0 else lo).shift(1).rolling(n, min_periods=n)
        lvl_s = roll.max() if sign > 0 else roll.min()
        brk = (sign * (c - lvl_s) > 0).to_numpy()
        first = brk & ~np.r_[False, brk[:-1]]
        js = np.flatnonzero(first[max(0, t - cfg.retest_bars) : t + 1]) + max(
            0, t - cfg.retest_bars
        )
        if len(js):
            lvl = float(lvl_s.iloc[js[-1]])
            return lvl, f"a close back {'below' if sign > 0 else 'above'} the broken level"
    if family == "level_reclaim":
        seg = (lo if sign > 0 else h).iloc[max(0, t - cfg.reclaim_window - 20) : t]
        lvl = float(seg.min() if sign > 0 else seg.max())
        return lvl, f"a new close {'below' if sign > 0 else 'above'} the failed-break extreme"
    ts = df.index[t]
    kind = "low" if sign > 0 else "high"
    cands = [w for w in swings if w.kind == kind and w.confirmed_at is not None
             and w.confirmed_at <= ts and sign * (ref - w.price) > 0]  # fmt: skip
    if cands:
        w = max(cands, key=lambda s: s.ts)
        return float(
            w.price
        ), f"a close beyond the latest confirmed swing {kind} ({iso(w.ts)[:10]})"
    return ref - sign * 2 * atr, "2 ATR from the signal close (no confirmed swing beyond it)"


def _targets(zones: list[dict], ref: float, sign: int, atr: float) -> list[dict]:
    side = "resistance" if sign > 0 else "support"
    ahead = sorted((z for z in zones if z["side"] == side
                    and sign * ((z["low"] if sign > 0 else z["high"]) - ref) >= 0.5 * atr),
                   key=lambda z: abs(z["mid"] - ref))[:2]  # fmt: skip
    if ahead:
        return [{"price": z["low"] if sign > 0 else z["high"],
                 "method": f"near edge of the next {side} zone ({', '.join(z['families'])})"}
                for z in ahead]  # fmt: skip
    return [{"price": ref + sign * k * atr, "method": f"{k} ATR (no {side} zone ahead)"}
            for k in (2, 3)]  # fmt: skip


def current_setups(
    df: pd.DataFrame, sigs: pd.DataFrame, cfg: TechnicalConfig, timeframe: str, quality: str,
    swings: list, zones: list[dict], conf: dict, validation: dict, trad: dict, costs: Costs,
    bar_days: float, allow_short: bool,
) -> list[Finding]:  # fmt: skip
    atr = ind.atr(df["high"], df["low"], df["close"], 14).to_numpy()
    n = len(df)
    res = {(r["family"], r["direction"]): r for r in validation.get("results", [])}
    exposure = {
        "tradable": trad.get("tradable"), "blocking_reasons": trad.get("blocking_reasons", []),
        "gap_share": (trad.get("gaps") or {}).get("share_ge_threshold"),
        "price_limits": trad.get("price_limits"),
        "missing_sessions_recent": trad.get("missing_sessions_recent"),
    }  # fmt: skip
    out = []
    for col in sigs.columns:
        family, side = col.split(":")
        fired = np.flatnonzero(sigs[col].to_numpy()[max(0, n - cfg.setup_expiry) :])
        if not len(fired):
            continue
        t = n - min(n, cfg.setup_expiry) + int(fired[-1])
        sign = 1 if side == "long" else -1
        ref, a = float(df["close"].iloc[t]), float(atr[t])
        inv, inv_rule = _invalidation(family, sign, t, df, swings, a, cfg)
        after = df["close"].iloc[t + 1 :]
        failed = bool((sign * (after - inv) <= 0).any())
        tg = _targets(zones, ref, sign, a)
        risk, reward = sign * (ref - inv), sign * (tg[0]["price"] - ref)
        rt = _round_trip(costs, sign, cfg.setup_horizon, bar_days) * ref
        sup, con = for_direction(conf, side, SIGNALS[family][1])
        v = res.get((family, side)) or {"label": validation.get("availability", "unavailable")}
        notes = ["No fill is assumed and no size is computed: the risk engine decides."]
        if side == "short" and not allow_short:
            notes.append("Short selling is not allowed for this instrument: information only.")
        if risk > 4 * a:
            notes.append(f"Wide invalidation ({risk / a:.1f} ATR).")
        out.append(Finding(
            module="setups", name=f"{family.replace('_', ' ')} {side}", kind="rule",
            timeframe=timeframe, status="failed" if failed else "provisional",
            method=rule_text(family, cfg), detected_at=iso(df.index[t]),
            direction="bullish" if sign > 0 else "bearish",
            points=[Point(iso(df.index[t]), ref, "signal close")],
            invalidation=inv_rule, invalidation_price=inv, data_quality=quality,
            details={
                "family": family, "side": side,
                "trigger": "entry at the next open after the signal bar (as evaluated)",
                "entry_reference": ref,
                "entry_zone": sorted([ref - cfg.setup_max_dev_atr * a,
                                      ref + cfg.setup_max_dev_atr * a]),
                "max_deviation_atr": cfg.setup_max_dev_atr,
                "atr": a,
                "atr_levels": {f"{k:+d}": ref + k * a for k in (-3, -2, -1, 1, 2, 3)},
                "targets": tg,
                "reward_to_risk": reward / risk if risk > 0 else None,
                "reward_to_risk_after_costs": (reward - rt) / (risk + rt) if risk > 0 else None,
                "horizon_bars": cfg.setup_horizon,
                "bars_since_signal": n - 1 - t,
                "expires_in_bars": max(0, cfg.setup_expiry - (n - 1 - t)),
                "supporting": sup, "contradicting": con,
                "exposure": exposure,
                "validation": {k: v.get(k) for k in ("label", "n", "net_mean", "net_mean_ci95",
                                                     "win_rate", "win_rate_ci95", "p_holm")},
                "notes": notes,
            },
        ))  # fmt: skip
    return out
