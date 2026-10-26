"""Single-instrument backtester with next-bar execution.

Timing (no look-ahead): a target position computed from data up to bar t's CLOSE is executed
at bar t+1's OPEN. Equity is marked at closes: the overnight move (close t -> open t+1) accrues
to the old position, the intraday move (open -> close) to the new one. Costs are charged on
traded notional at execution. Results describe the past under stated assumptions; they are not
forecasts.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from app.analysis import indicators as ind
from app.quant import stats as qs


@dataclass(frozen=True)
class Costs:
    """Per-side costs in basis points of traded notional. All are user assumptions."""

    fee_bps: float = 10.0
    spread_bps: float = 5.0  # full quoted spread; half is paid per side
    slippage_bps: float = 5.0
    funding_bps_per_day: float = 0.0  # perpetuals: longs pay, shorts receive (constant)

    sell_extra_bps: float = 0.0  # charged only when selling (e.g. a sales tax)

    @property
    def per_side(self) -> float:
        return (self.fee_bps + self.spread_bps / 2 + self.slippage_bps) / 1e4

    def leg(self, delta: float) -> float:
        """Cost (fraction of equity) of changing the position by `delta` (negative = selling)."""
        return abs(delta) * self.per_side + max(0.0, -delta) * self.sell_extra_bps / 1e4


@dataclass(frozen=True)
class Constraints:
    allow_short: bool = False
    # No fill on a bar where open = high = low: e.g. a TSE session locked at its price limit
    # (queue), or a single-quote day of a reference series.
    skip_locked: bool = False


# ---------- strategies: target position in [-1, 1] from data up to each bar's close ----------


def buy_and_hold(df: pd.DataFrame) -> pd.Series:
    return pd.Series(1.0, index=df.index)


def sma_cross(
    df: pd.DataFrame, fast: int = 20, slow: int = 50, mode: str = "long_only"
) -> pd.Series:
    f, s = ind.sma(df["close"], fast), ind.sma(df["close"], slow)
    short = -1.0 if mode == "long_short" else 0.0
    return pd.Series(np.where(f > s, 1.0, short), index=df.index).where(s.notna(), 0.0)


def donchian(df: pd.DataFrame, entry: int = 20, exit: int = 10) -> pd.Series:
    """Long when the close breaks the prior `entry`-bar high; flat below the prior `exit` low."""
    hi = df["high"].shift(1).rolling(entry, min_periods=entry).max().to_numpy()
    lo = df["low"].shift(1).rolling(exit, min_periods=exit).min().to_numpy()
    c = df["close"].to_numpy()
    out, pos = np.zeros(len(c)), 0.0
    for i in range(len(c)):
        if pos == 0 and np.isfinite(hi[i]) and c[i] > hi[i]:
            pos = 1.0
        elif pos == 1 and np.isfinite(lo[i]) and c[i] < lo[i]:
            pos = 0.0
        out[i] = pos
    return pd.Series(out, index=df.index)


def rsi_reversion(
    df: pd.DataFrame, period: int = 14, lower: float = 30, upper: float = 55
) -> pd.Series:
    """Long when RSI drops below `lower`; flat once it recovers above `upper`."""
    r = ind.rsi(df["close"], period).to_numpy()
    out, pos = np.zeros(len(r)), 0.0
    for i in range(len(r)):
        if np.isfinite(r[i]):
            if pos == 0 and r[i] < lower:
                pos = 1.0
            elif pos == 1 and r[i] > upper:
                pos = 0.0
        out[i] = pos
    return pd.Series(out, index=df.index)


STRATEGIES: dict[str, tuple[Callable[..., pd.Series], dict, list[dict]]] = {
    # name: (function, default params, walk-forward grid)
    "buy_and_hold": (buy_and_hold, {}, [{}]),
    "sma_cross": (
        sma_cross,
        {"fast": 20, "slow": 50, "mode": "long_only"},
        [
            {"fast": f, "slow": s, "mode": "long_only"}
            for f in (10, 20, 50)
            for s in (50, 100, 200)
            if f < s
        ],
    ),
    "donchian": (
        donchian,
        {"entry": 20, "exit": 10},
        [{"entry": e, "exit": x} for e in (20, 55) for x in (10, 20) if x <= e],
    ),
    "rsi_reversion": (
        rsi_reversion,
        {"period": 14, "lower": 30, "upper": 55},
        [{"period": 14, "lower": lo, "upper": up} for lo in (25, 30, 35) for up in (50, 60)],
    ),
}


def signals(df: pd.DataFrame, strategy: str, params: dict) -> pd.Series:
    fn, defaults, _ = STRATEGIES[strategy]
    return fn(df, **{**defaults, **params}).clip(-1, 1)


# ---------- engine ----------


@dataclass
class Trade:
    side: str
    entry_ts: pd.Timestamp
    entry_price: float
    exit_ts: pd.Timestamp | None = None
    exit_price: float | None = None
    net_return: float | None = None  # equity ratio over the holding period, net of all costs
    bars: int = 0


@dataclass
class Run:
    equity: pd.Series
    position: pd.Series
    trades: list[Trade]
    costs_paid: float  # sum of cost fractions charged (approximate share of equity)
    blocked: int  # executions skipped on locked bars


def simulate(df: pd.DataFrame, target: pd.Series, costs: Costs, cons: Constraints) -> Run:
    o, h, lo, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    tgt = target.reindex(df.index).fillna(0).to_numpy(dtype=float)
    if not cons.allow_short:
        tgt = np.clip(tgt, 0, 1)
    # Unit-safe: pandas may store datetimes in ns or us resolution.
    days = np.r_[0.0, df.index.to_series().diff().dt.total_seconds().to_numpy()[1:] / 86400]
    # optional per-bar funding history (fraction of notional); NaN bars use the constant
    fund = df["funding"].to_numpy(dtype=float) if "funding" in df.columns else None
    n = len(df)
    eq, pos = np.ones(n), np.zeros(n)
    trades: list[Trade] = []
    open_trade: Trade | None = None
    entry_eq, cost_sum, blocked, e, p = 1.0, 0.0, 0, 1.0, 0.0
    for j in range(1, n):
        e *= 1 + p * (o[j] / c[j - 1] - 1)  # overnight / gap with the old position
        want = tgt[j - 1]  # decided at the previous close
        if want != p:
            locked = cons.skip_locked and o[j] == h[j] == lo[j]
            if locked:
                blocked += 1
            else:
                base = p
                if open_trade and (want == 0 or np.sign(want) != np.sign(p)):
                    leg = costs.leg(-p)  # exit leg: close the whole position
                    e *= 1 - leg
                    cost_sum += leg
                    open_trade.exit_ts, open_trade.exit_price = df.index[j], o[j]
                    open_trade.net_return = e / entry_eq - 1
                    trades.append(open_trade)
                    open_trade, base = None, 0.0
                if want != base:
                    if open_trade is None:
                        open_trade = Trade("long" if want > 0 else "short", df.index[j], o[j])
                        entry_eq = e  # the trade's return includes its entry cost
                    leg = costs.leg(want - base)
                    e *= 1 - leg
                    cost_sum += leg
                p = want
        e *= 1 + p * (c[j] / o[j] - 1)  # intraday with the current position
        if p and fund is not None and not np.isnan(fund[j]):
            e *= 1 - p * fund[j]  # settled funding during the bar (longs pay when positive)
        elif p and costs.funding_bps_per_day:
            e *= 1 - p * costs.funding_bps_per_day / 1e4 * days[j]
        if open_trade:
            open_trade.bars += 1
        eq[j], pos[j] = e, p
    if open_trade:  # still open: marked to the last close, reported as open
        open_trade.net_return = e / entry_eq - 1
        trades.append(open_trade)
    return Run(
        pd.Series(eq, index=df.index), pd.Series(pos, index=df.index), trades, cost_sum, blocked
    )


def metrics(run: Run, ppy: float | None) -> dict:
    r = run.equity.pct_change().dropna()
    closed = [t for t in run.trades if t.exit_ts is not None]
    rets = np.array([t.net_return for t in closed], dtype=float)
    wins, losses = rets[rets > 0], rets[rets <= 0]
    dd = qs.drawdown(run.equity)
    sh = qs.sharpe(r, ppy)
    boot = qs.bootstrap_ci(r, lambda x: x.mean() * ppy, n_boot=500, seed=0) if ppy else None
    return {
        "total_return": float(run.equity.iloc[-1] - 1),
        "cagr": qs.annualized_return(run.equity),
        "volatility": float(r.std(ddof=1) * np.sqrt(ppy)) if ppy and len(r) > 1 else None,
        "sharpe": asdict(sh),
        "mean_return_annualized_ci95": boot,
        "max_drawdown": dd.max_drawdown,
        "longest_drawdown_days": dd.longest_days,
        "trades_closed": len(closed),
        "trades_open": len(run.trades) - len(closed),
        "win_rate": float(len(wins) / len(rets)) if len(rets) else None,
        "avg_win": float(wins.mean()) if len(wins) else None,
        "avg_loss": float(losses.mean()) if len(losses) else None,
        "payoff_ratio": float(wins.mean() / -losses.mean())
        if len(wins) and len(losses) and losses.mean() < 0
        else None,
        "expectancy_per_trade": float(rets.mean()) if len(rets) else None,
        "profit_factor": float(wins.sum() / -losses.sum())
        if len(wins) and losses.sum() < 0
        else None,
        "exposure": float((run.position != 0).mean()),
        "turnover": float(run.position.diff().abs().sum()),
        "costs_paid": run.costs_paid,
        "blocked_executions": run.blocked,
        "bars": len(run.equity),
    }


def regime_breakdown(df: pd.DataFrame, run: Run, ppy: float | None) -> list[dict]:
    """Strategy returns by market regime, labelled with information up to the previous bar."""
    c = df["close"]
    s200 = ind.sma(c, 200)
    vol = ind.realized_vol(c, 20)
    vmed = vol.expanding(min_periods=60).median()
    # Labels use data up to the previous bar; bars before a label exists belong to no regime.
    known_t = s200.notna().shift(1, fill_value=False)
    known_v = vmed.notna().shift(1, fill_value=False)
    bull = (c > s200).shift(1, fill_value=False)
    high = (vol > vmed).shift(1, fill_value=False)
    r = run.equity.pct_change()
    out = []
    for name, mask in (
        ("bull (close > SMA200)", known_t & bull),
        ("bear (close <= SMA200)", known_t & ~bull),
        ("high volatility", known_v & high),
        ("low volatility", known_v & ~high),
    ):
        rr = r[mask].dropna()
        out.append(
            {
                "regime": name,
                "bars": len(rr),
                "share": float(len(rr) / max(1, len(r.dropna()))),
                "mean_return_annualized": float(rr.mean() * ppy) if ppy and len(rr) else None,
                "sharpe": qs.sharpe(rr, ppy).value,
            }
        )
    return out


def walk_forward(
    df: pd.DataFrame,
    strategy: str,
    costs: Costs,
    cons: Constraints,
    ppy: float | None,
    folds: int = 4,
    base_params: dict | None = None,
) -> dict:
    """Rolling walk-forward: pick the best grid params (in-sample Sharpe) on one chunk, then
    trade them on the next chunk. Signals are causal, so out-of-sample bars only use the past."""
    # Optimise only numeric parameters; keep the user's categorical choices (e.g. mode).
    fixed = {k: v for k, v in (base_params or {}).items() if not isinstance(v, int | float)}
    grid = [{**g, **fixed} for g in STRATEGIES[strategy][2]]
    chunks = np.array_split(np.arange(len(df)), folds + 1)
    if min(len(ch) for ch in chunks) < 60:
        return {"folds": [], "reason": "not enough bars for walk-forward (need >= 60 per chunk)"}
    rows, oos = [], []
    for k in range(1, folds + 1):
        train, test = chunks[k - 1], chunks[k]
        best, best_sr = None, -np.inf
        for params in grid:
            sub = df.iloc[: train[-1] + 1]
            run = simulate(sub, signals(sub, strategy, params), costs, cons)
            sr = qs.sharpe(run.equity.iloc[train[0] :].pct_change().dropna(), ppy).value
            if sr is not None and sr > best_sr:
                best, best_sr = params, sr
        if best is None:
            best, best_sr = grid[0], None
        sub = df.iloc[: test[-1] + 1]
        run = simulate(sub, signals(sub, strategy, best), costs, cons)
        seg = run.equity.iloc[test[0] - 1 :]  # include the prior close as the base
        r = seg.pct_change().dropna()
        oos.append(r)
        rows.append(
            {
                "fold": k,
                "train": [str(df.index[train[0]].date()), str(df.index[train[-1]].date())],
                "test": [str(df.index[test[0]].date()), str(df.index[test[-1]].date())],
                "params": best,
                "in_sample_sharpe": best_sr,
                "out_of_sample_sharpe": qs.sharpe(r, ppy).value,
                "out_of_sample_return": float(seg.iloc[-1] / seg.iloc[0] - 1),
            }
        )
    stitched = pd.concat(oos)
    eq = (1 + stitched).cumprod()
    is_sr = [f["in_sample_sharpe"] for f in rows if f["in_sample_sharpe"] is not None]
    return {
        "folds": rows,
        "out_of_sample": {
            "bars": len(stitched),
            "total_return": float(eq.iloc[-1] - 1),
            "sharpe": asdict(qs.sharpe(stitched, ppy)),
            "max_drawdown": qs.drawdown(eq).max_drawdown,
        },
        "mean_in_sample_sharpe": float(np.mean(is_sr)) if is_sr else None,
        "param_stability": len({str(f["params"]) for f in rows}) == 1,
    }


@dataclass
class BacktestResult:
    strategy: str
    params: dict
    metrics: dict
    benchmark: dict
    regimes: list[dict]
    walk_forward: dict | None
    trades: list[dict]
    equity: list[dict]  # {"t", "strategy", "benchmark"}
    warnings: list[str] = field(default_factory=list)


def run_backtest(
    df: pd.DataFrame,
    strategy: str,
    params: dict,
    costs: Costs,
    cons: Constraints,
    ppy: float | None,
    with_walk_forward: bool = True,
    max_points: int = 2000,
) -> BacktestResult:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}")
    params = {**STRATEGIES[strategy][1], **params}
    run = simulate(df, signals(df, strategy, params), costs, cons)
    bench = simulate(df, buy_and_hold(df), costs, cons)
    m, bm = metrics(run, ppy), metrics(bench, ppy)
    warnings = [
        "Costs are assumptions (fees, spread, slippage, funding); verify them for your "
        "account and venue.",
        "Past performance under these assumptions does not predict future results.",
    ]
    if strategy != "buy_and_hold" and m["trades_closed"] < 30:
        warnings.append(
            f"Only {m['trades_closed']} closed trades: trade statistics are not "
            "statistically reliable."
        )
    if len(df) < 500:
        warnings.append(f"Only {len(df)} bars of history.")
    if not ppy:
        warnings.append("No annualization basis: Sharpe and volatility are not reported.")
    if run.blocked:
        warnings.append(f"{run.blocked} execution(s) were blocked on locked bars and retried.")
    sh = m["sharpe"]
    if sh["ci95"] and sh["ci95"][0] < 0 < sh["ci95"][1]:
        warnings.append("The Sharpe ratio's 95% interval includes zero: no evidence of an edge.")
    step = max(1, len(df) // max_points)
    curve = [
        {"t": int(t.timestamp()), "strategy": float(a), "benchmark": float(b)}
        for t, a, b in zip(
            df.index[::step], run.equity.iloc[::step], bench.equity.iloc[::step], strict=True
        )
    ]
    trades = [
        {
            **asdict(t),
            "entry_ts": t.entry_ts.isoformat(),
            "exit_ts": t.exit_ts.isoformat() if t.exit_ts is not None else None,
        }
        for t in run.trades[-200:]
    ]
    has_grid = len(STRATEGIES[strategy][2]) > 1
    wf = (
        walk_forward(df, strategy, costs, cons, ppy, base_params=params)
        if with_walk_forward and has_grid
        else None
    )
    if wf and wf.get("out_of_sample") and wf.get("mean_in_sample_sharpe") is not None:
        oos = wf["out_of_sample"]["sharpe"]["value"]
        if oos is not None and oos < 0.5 * wf["mean_in_sample_sharpe"]:
            warnings.append(
                "Out-of-sample Sharpe is less than half the in-sample Sharpe: likely overfitting."
            )
    return BacktestResult(
        strategy, params, m, bm, regime_breakdown(df, run, ppy), wf, trades, curve, warnings
    )
