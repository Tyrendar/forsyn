"""Backtester tests on SYNTHETIC data: hand-computed P&L, timing (no look-ahead), costs,
constraints, walk-forward and regime labelling."""

import numpy as np
import pandas as pd
import pytest

from app.quant import backtest as bt

NO_COST = bt.Costs(0, 0, 0, 0)


def bars(opens, closes, highs=None, lows=None) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(opens), freq="D", tz="UTC")
    o, c = np.asarray(opens, float), np.asarray(closes, float)
    h = np.maximum(o, c) if highs is None else np.asarray(highs, float)
    lo = np.minimum(o, c) if lows is None else np.asarray(lows, float)
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c}, index=idx)


def walk(n: int = 1200, seed: int = 0, drift: float = 0.0003) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(drift, 0.012, n)))
    o = np.r_[c[0], c[:-1]] * np.exp(rng.normal(0, 0.003, n))
    hi = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
    return bars(o, c, hi, lo)


def test_hand_computed_pnl_with_next_bar_execution_and_costs() -> None:
    df = bars([100, 101, 103, 102], [100, 102, 104, 101])
    tgt = pd.Series([1.0, 1.0, 0.0, 0.0], index=df.index)
    run = bt.simulate(df, tgt, bt.Costs(fee_bps=10, spread_bps=0, slippage_bps=0), bt.Constraints())
    # Enter at bar 1 OPEN (decided at bar 0 close), exit at bar 3 OPEN (decided at bar 2 close).
    expected = 0.999 * 0.999 * 102 / 101
    assert run.equity.iloc[-1] == pytest.approx(expected)
    assert run.position.tolist() == [0, 1, 1, 0]
    (t,) = run.trades
    assert (t.entry_price, t.exit_price, t.bars) == (101, 102, 2)
    assert t.net_return == pytest.approx(expected - 1)  # includes both costs
    assert run.costs_paid == pytest.approx(0.002)


def test_last_signal_is_never_executed_and_bar0_is_flat() -> None:
    df = bars([100, 100, 100], [100, 100, 110])
    run = bt.simulate(df, pd.Series([0.0, 0.0, 1.0], index=df.index), NO_COST, bt.Constraints())
    assert run.equity.tolist() == [1, 1, 1] and run.trades == []


@pytest.mark.parametrize("strategy", ["sma_cross", "donchian", "rsi_reversion"])
def test_no_lookahead_future_changes_do_not_alter_the_past(strategy: str) -> None:
    df = walk(600)
    altered = df.copy()
    altered.iloc[400:] *= 1.5  # rewrite the future
    a = bt.simulate(df, bt.signals(df, strategy, {}), NO_COST, bt.Constraints())
    b = bt.simulate(altered, bt.signals(altered, strategy, {}), NO_COST, bt.Constraints())
    # Bar 400's OPEN changed, so equity through bar 399 must be identical.
    pd.testing.assert_series_equal(a.equity.iloc[:400], b.equity.iloc[:400])
    pd.testing.assert_series_equal(a.position.iloc[:401], b.position.iloc[:401])


def test_short_constraint_and_short_pnl() -> None:
    df = bars([100, 100, 90], [100, 100, 80])
    tgt = pd.Series([-1.0, -1.0, -1.0], index=df.index)
    assert bt.simulate(df, tgt, NO_COST, bt.Constraints()).equity.iloc[-1] == 1.0  # clipped
    run = bt.simulate(df, tgt, NO_COST, bt.Constraints(allow_short=True))
    # short from bar1 open (100): gap 100->90 then intraday 90->80 => (1 + .1) * (1 + 1/9)
    assert run.equity.iloc[-1] == pytest.approx(1.1 * (1 + 10 / 90))
    assert run.trades[0].side == "short" and run.trades[0].exit_ts is None  # still open


def test_locked_bars_block_execution_until_tradable() -> None:
    # Bar 1 is locked at one price (e.g. TSE limit-up queue); entry happens at bar 2's open.
    df = bars([100, 105, 106, 107], [100, 105, 107, 108], highs=[100, 105, 108, 108],
              lows=[100, 105, 105, 106])  # fmt: skip
    tgt = pd.Series(1.0, index=df.index)
    run = bt.simulate(df, tgt, NO_COST, bt.Constraints(skip_locked=True))
    assert run.blocked == 1 and run.trades[0].entry_price == 106
    free = bt.simulate(df, tgt, NO_COST, bt.Constraints())
    assert free.trades[0].entry_price == 105


def test_funding_and_costs_reduce_equity_monotonically() -> None:
    df = bars([100] * 11, [100] * 11)
    tgt = pd.Series(1.0, index=df.index)
    funded = bt.simulate(df, tgt, bt.Costs(0, 0, 0, funding_bps_per_day=10), bt.Constraints())
    assert funded.equity.iloc[-1] == pytest.approx(0.999**10)  # 10 days held, 10 bps/day
    w = walk(800)
    finals = [
        bt.simulate(
            w, bt.signals(w, "sma_cross", {}), bt.Costs(f, 0, 0), bt.Constraints()
        ).equity.iloc[-1]
        for f in (0, 10, 50)
    ]
    assert finals[0] > finals[1] > finals[2]


def test_trade_returns_compound_to_total_when_flat_between_trades() -> None:
    w = walk(900, seed=4)
    run = bt.simulate(w, bt.signals(w, "donchian", {}), bt.Costs(), bt.Constraints())
    closed = [t for t in run.trades if t.exit_ts is not None]
    assert closed and all(t.net_return is not None for t in closed)
    prod = np.prod([1 + t.net_return for t in run.trades])
    assert prod == pytest.approx(run.equity.iloc[-1], rel=1e-9)


def test_regimes_exclude_warmup_bars() -> None:
    w = walk(300)
    run = bt.simulate(w, bt.buy_and_hold(w), NO_COST, bt.Constraints())
    reg = {r["regime"]: r for r in bt.regime_breakdown(w, run, 365)}
    trend_bars = reg["bull (close > SMA200)"]["bars"] + reg["bear (close <= SMA200)"]["bars"]
    assert trend_bars == 300 - 200  # SMA200 exists from bar 199; labels lag by one bar
    vol_bars = reg["high volatility"]["bars"] + reg["low volatility"]["bars"]
    assert vol_bars < 300 - 60


def test_walk_forward_and_run_backtest_report() -> None:
    w = walk(1500, seed=2)
    res = bt.run_backtest(w, "sma_cross", {}, bt.Costs(), bt.Constraints(), ppy=365)
    wf = res.walk_forward
    assert len(wf["folds"]) == 4
    grid = [str(p) for p in bt.STRATEGIES["sma_cross"][2]]
    assert all(str(f["params"]) in grid for f in wf["folds"])
    assert wf["out_of_sample"]["bars"] == sum(
        len(c) for c in np.array_split(np.arange(1500), 5)[1:]
    )
    assert res.benchmark["trades_open"] == 1 and res.metrics["bars"] == 1500
    assert any("assumptions" in x for x in res.warnings)
    assert res.equity[0] == {"t": res.equity[0]["t"], "strategy": 1.0, "benchmark": 1.0}
    short = bt.walk_forward(walk(200), "sma_cross", bt.Costs(), bt.Constraints(), 365)
    assert short["folds"] == [] and "not enough bars" in short["reason"]


def test_random_walk_has_no_significant_edge() -> None:
    # Zero drift: a reported edge here would be a bug (or luck); the CI must include zero.
    w = walk(2000, seed=11, drift=0.0)
    res = bt.run_backtest(w, "sma_cross", {}, bt.Costs(), bt.Constraints(), ppy=365,
                          with_walk_forward=False)  # fmt: skip
    lo, hi = res.metrics["sharpe"]["ci95"]
    assert lo < 0 < hi or res.metrics["sharpe"]["value"] < 0


def test_sell_side_tax_and_flip_cost_attribution() -> None:
    df = bars([100, 100, 100, 100], [100, 100, 100, 100])
    tgt = pd.Series([1.0, 0.0, 0.0, 0.0], index=df.index)
    c = bt.Costs(fee_bps=10, spread_bps=0, slippage_bps=0, sell_extra_bps=50)
    run = bt.simulate(df, tgt, c, bt.Constraints())
    assert run.equity.iloc[-1] == pytest.approx(0.999 * (1 - 0.006))  # buy 10bp, sell 60bp
    # Long -> short flip: the closing trade pays only its exit leg; the new short its entry.
    flip = bt.simulate(df, pd.Series([1.0, -1.0, -1.0, -1.0], index=df.index),
                       bt.Costs(10, 0, 0), bt.Constraints(allow_short=True))  # fmt: skip
    long_trade, short_trade = flip.trades
    assert long_trade.net_return == pytest.approx(0.999 * 0.999 - 1)
    assert short_trade.net_return == pytest.approx(0.999 - 1) and short_trade.exit_ts is None


def test_walk_forward_keeps_user_mode_and_buy_and_hold_has_none() -> None:
    w = walk(1500, seed=5)
    res = bt.run_backtest(
        w,
        "sma_cross",
        {"mode": "long_short"},
        bt.Costs(),
        bt.Constraints(allow_short=True),
        ppy=365,
    )
    assert {f["params"]["mode"] for f in res.walk_forward["folds"]} == {"long_short"}
    bh = bt.run_backtest(w, "buy_and_hold", {}, bt.Costs(), bt.Constraints(), ppy=365)
    assert bh.walk_forward is None and not any("closed trades" in x for x in bh.warnings)
