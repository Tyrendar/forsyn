"""Event-study evaluation of signal families on this instrument's own history.

Execution (same timing as the backtester, no look-ahead):
- signal at bar t's close; entry at bar t+1's OPEN, skipped when that open is more than
  `setup_max_dev_atr` x ATR(t) from the signal close or the bar is locked at one price where
  locked sessions cannot be traded;
- exit at the close `setup_horizon` bars later (moved to the next tradable close, at most 10
  bars, when that session is locked); events whose window is not complete are left out;
- trades never overlap: the next event starts after the previous exit;
- costs from the venue's cost preset (fee, half spread, slippage per side, sales tax on the
  selling leg, perpetual funding for longs). They are assumptions, not quotes.

Statistics:
- baseline (benchmark) = entries at every `setup_horizon`-th bar with the same mechanics, i.e.
  holding the instrument without the signal; excess = event return - baseline mean;
- one-sided Welch t-test of event vs baseline gross returns; p-values Holm-adjusted across all
  family/direction tests run on this series (`tests`);
- bootstrap CI of the mean net return, Wilson CI of the net win rate, MFE/MAE in ATR;
- stability: the rules have fixed parameters (nothing is fitted), so walk-forward reduces to
  checking the excess in `validation_folds` consecutive time blocks out of sample;
- results by trend regime at the signal bar.
Labels: demonstrated = enough events, Holm-adjusted p < alpha, mean net return > 0 and positive
excess in at least 3/4 of the time blocks with >= 5 events; weak = unadjusted p < weak_p with a
positive excess; none = otherwise; insufficient = fewer than 10 events (not tested).
These describe the past of one instrument; they are not forecasts.
"""

import numpy as np
import pandas as pd
from scipy import stats

from app.analysis import indicators as ind
from app.analysis.config import TechnicalConfig
from app.analysis.regime import trend_labels
from app.quant import stats as qs
from app.quant.backtest import Constraints, Costs

MIN_TESTED = 10


def _round_trip(costs: Costs, sign: int, bars: int, bar_days: float) -> float:
    funding = costs.funding_bps_per_day / 1e4 * bars * bar_days if sign > 0 else 0.0
    return 2 * costs.per_side + costs.sell_extra_bps / 1e4 + funding


class Market:
    """Arrays shared by every family's study."""

    def __init__(self, df: pd.DataFrame, cfg: TechnicalConfig, cons: Constraints):
        self.o, self.h, self.lo, self.c = (df[k].to_numpy(dtype="float64")
                                           for k in ("open", "high", "low", "close"))  # fmt: skip
        self.atr = ind.atr(df["high"], df["low"], df["close"], 14).to_numpy()
        self.locked = (self.h == self.lo) if cons.skip_locked else np.zeros(len(df), dtype=bool)
        lab = trend_labels(df, cfg)
        self.regime = np.where(lab.isna(), "unknown",
                               np.where(lab.str.endswith("up", na=False), "uptrend",
                                        np.where(lab.str.endswith("down", na=False), "downtrend",
                                                 "range")))  # fmt: skip
        self.index = df.index
        self.n = len(df)

    def exit_at(self, x: int) -> int | None:
        for j in range(x, min(self.n, x + 11)):
            if not self.locked[j]:
                return j
        return None


def _trades(mk: Market, sig: np.ndarray, sign: int, hz: int, dev: float) -> tuple[list, dict]:
    rows, skipped = [], {"gap_beyond_max_deviation": 0, "locked_entry": 0, "exit_delayed": 0}
    free = 0
    for t in np.flatnonzero(sig):
        e = t + 1
        if t < free or e + hz - 1 >= mk.n or not np.isfinite(mk.atr[t]) or mk.atr[t] <= 0:
            continue
        if mk.locked[e]:
            skipped["locked_entry"] += 1
            continue
        if abs(mk.o[e] - mk.c[t]) > dev * mk.atr[t]:
            skipped["gap_beyond_max_deviation"] += 1
            continue
        x = mk.exit_at(e + hz - 1)
        if x is None:
            continue
        skipped["exit_delayed"] += int(x != e + hz - 1)
        hi, lo = mk.h[e : x + 1].max(), mk.lo[e : x + 1].min()
        fav, adv = (hi - mk.o[e], mk.o[e] - lo) if sign > 0 else (mk.o[e] - lo, hi - mk.o[e])
        rows.append(
            (t, sign * (mk.c[x] / mk.o[e] - 1), fav / mk.atr[t], adv / mk.atr[t], x - e + 1)
        )
        free = x + 1
    return rows, skipped


def _baseline(mk: Market, sign: int, hz: int) -> tuple[np.ndarray, np.ndarray]:
    """(signal-bar positions, gross returns) of unconditional entries every `hz` bars."""
    t = np.arange(0, mk.n - hz, hz)
    t = t[np.isfinite(mk.atr[t]) & ~mk.locked[t + 1]]
    return t, sign * (mk.c[t + hz] / mk.o[t + 1] - 1)


def event_study(mk: Market, sig: pd.Series, sign: int, cfg: TechnicalConfig, costs: Costs,
                bar_days: float, seed: int = 0) -> dict:  # fmt: skip
    hz = cfg.setup_horizon
    rows, skipped = _trades(mk, sig.to_numpy(), sign, hz, cfg.setup_max_dev_atr)
    bt, base = _baseline(mk, sign, hz)
    out = {
        "n": len(rows),
        "signals": int(sig.sum()),
        "skipped": skipped,
        "baseline_n": len(base),
        "baseline_mean": float(base.mean()) if len(base) else None,
    }
    if len(rows) < MIN_TESTED or len(base) < MIN_TESTED:
        return out | {"tested": False, "p": None}
    t_idx = np.array([r[0] for r in rows])
    gross = np.array([r[1] for r in rows])
    net = gross - np.array([_round_trip(costs, sign, r[4], bar_days) for r in rows])
    mfe, mae = np.array([r[2] for r in rows]), np.array([r[3] for r in rows])
    p = float(stats.ttest_ind(gross, base, equal_var=False, alternative="greater").pvalue)
    rng = np.random.default_rng(seed)
    boot = rng.choice(net, size=(cfg.validation_boot, len(net))).mean(axis=1)
    wins = int((net > 0).sum())
    edges = np.linspace(0, mk.n, cfg.validation_folds + 1).astype(int)
    folds = []
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        ev, bs = gross[(t_idx >= a) & (t_idx < b)], base[(bt >= a) & (bt < b)]
        ok = len(ev) >= 5 and len(bs) >= 2
        folds.append({"from": mk.index[a].isoformat(), "n": len(ev),
                      "excess_mean": float(ev.mean() - bs.mean()) if ok else None})  # fmt: skip
    by_regime = []
    for name in ("uptrend", "range", "downtrend", "unknown"):
        sel = mk.regime[t_idx] == name
        if sel.any():
            by_regime.append({"regime": name, "n": int(sel.sum()),
                              "net_mean": float(net[sel].mean()),
                              "win_rate": float((net[sel] > 0).mean())})  # fmt: skip
    return out | {
        "tested": True, "p": p,
        "gross_mean": float(gross.mean()), "net_mean": float(net.mean()),
        "net_median": float(np.median(net)),
        "net_mean_ci95": (float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975))),
        "excess_mean": float(gross.mean() - base.mean()),
        "win_rate": wins / len(net), "win_rate_ci95": qs.wilson(wins, len(net)),
        "mfe_atr_median": float(np.median(mfe)), "mae_atr_median": float(np.median(mae)),
        "folds": folds, "by_regime": by_regime,
        "first_event": mk.index[t_idx[0]].isoformat(),
        "last_event": mk.index[t_idx[-1]].isoformat(),
    }  # fmt: skip


def holm(p: list[float]) -> list[float]:
    order = np.argsort(p)
    m, adj, run = len(p), [0.0] * len(p), 0.0
    for rank, i in enumerate(order):
        run = max(run, min(1.0, (m - rank) * p[i]))
        adj[i] = run
    return adj


def _label(r: dict, cfg: TechnicalConfig) -> str:
    if not r["tested"]:
        return "insufficient"
    valid = [f["excess_mean"] for f in r["folds"] if f["excess_mean"] is not None]
    stable = len(valid) >= 3 and sum(x > 0 for x in valid) >= 0.75 * len(valid)
    if (r["n"] >= cfg.validation_min_n and r["p_holm"] < cfg.validation_alpha
            and r["net_mean"] > 0 and stable):  # fmt: skip
        return "demonstrated"
    if r["p"] < cfg.validation_weak_p and r["excess_mean"] > 0:
        return "weak"
    return "none"


def validate(df: pd.DataFrame, sigs: pd.DataFrame, cfg: TechnicalConfig, costs: Costs,
             cons: Constraints, bar_days: float, executable: bool = True) -> dict:  # fmt: skip
    """Event study per family/direction; Holm correction across every test run here."""
    if not executable:
        return {"availability": "unavailable",
                "reason": "reference quotes are not executable prices"}  # fmt: skip
    if len(df) < 2 * cfg.setup_horizon + 60:
        return {"availability": "insufficient", "reason": f"only {len(df)} bars"}
    mk = Market(df, cfg, cons)
    results = []
    for col in sigs.columns:
        family, side = col.split(":")
        r = {"family": family, "direction": side}
        if side == "short" and not cons.allow_short:
            results.append(
                r
                | {
                    "tested": False,
                    "label": "not_applicable",
                    "reason": "short selling not allowed for this instrument",
                }
            )
            continue
        results.append(r | event_study(mk, sigs[col], 1 if side == "long" else -1, cfg, costs,
                                       bar_days))  # fmt: skip
    tested = [r for r in results if r["tested"]]
    for r, a in zip(tested, holm([r["p"] for r in tested]), strict=True):
        r["p_holm"] = a
    for r in results:
        r.setdefault("label", _label(r, cfg))
    return {
        "availability": "available",
        "horizon_bars": cfg.setup_horizon,
        "tests": len(tested),
        "alpha": cfg.validation_alpha,
        "costs": {
            "fee_bps": costs.fee_bps,
            "spread_bps": costs.spread_bps,
            "slippage_bps": costs.slippage_bps,
            "sell_extra_bps": costs.sell_extra_bps,
            "funding_bps_per_day": costs.funding_bps_per_day,
        },  # fmt: skip
        "constraints": {"allow_short": cons.allow_short, "skip_locked": cons.skip_locked},
        "results": results,
        "method": "next-open entry, close exit after the horizon, non-overlapping trades, costs "
        "from the venue preset; Welch t-test vs unconditional entries, Holm across tests; "
        "stability across consecutive time blocks (no parameters are fitted)",
        "survivorship": "single-instrument time-series test on an instrument chosen today; "
        "delisted instruments are not in the database, so results say nothing about the wider "
        "market and may flatter strategies that favour survivors",
    }
