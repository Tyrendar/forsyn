"""Deterministic evidence packs for the specialist agents.

Every fact an agent may use is computed here by code (M3-M6) and given a stable id (T*, Q*, F*).
Agents interpret evidence; they never compute or invent it. Missing data is listed explicitly.
"""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.technical import annualization, technical_report
from app.marketdata import registry
from app.marketdata.series import adjustment_mode, load_series
from app.marketdata.types import Timeframe
from app.models import AssetClass, Bar, CorporateAction, Disclosure, Instrument, Venue
from app.quant import backtest as bt
from app.quant import stats as qs
from app.quant.presets import constraints_for, cost_preset


@dataclass
class Evidence:
    id: str
    statement: str  # human-readable fact including value, unit and context
    source: str  # e.g. "calc:technical 1d", "tsetmc", "codal", "calc:backtest"
    as_of: str | None = None


@dataclass
class EvidencePack:
    agent: str
    instrument: dict
    as_of: str
    items: list[Evidence] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    context: dict = field(default_factory=dict)  # machine-readable values for output checks

    def add(self, prefix: str, statement: str, source: str, as_of: str | None = None) -> None:
        self.items.append(Evidence(f"{prefix}{len(self.items) + 1}", statement, source, as_of))

    @property
    def ids(self) -> set[str]:
        return {e.id for e in self.items}

    def to_dict(self) -> dict:
        return asdict(self)

    def digest(self) -> str:
        """Hash of the evidence content (ignores build time) for caching/reproducibility."""
        body = {k: v for k, v in self.to_dict().items() if k != "as_of"}
        return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def _f(x, digits: int = 4) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "n/a"
    return f"{x:.{digits}g}"


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def instrument_info(inst: Instrument) -> dict:
    return {
        "id": inst.id,
        "symbol": inst.symbol,
        "name": inst.name,
        "name_fa": inst.name_fa,
        "venue": inst.venue.code,
        "exchange": inst.exchange,
        "asset_class": inst.asset_class,
        "type": inst.instrument_type,
        "quote_currency": inst.quote_currency,
    }


def _adjust(inst: Instrument, tf: Timeframe) -> bool:
    return (
        tf == Timeframe.D1
        and adjustment_mode(inst, registry.VENUES.get(inst.venue.code)) is not None
    )


def _timeframes(session: Session, inst: Instrument) -> list[Timeframe]:
    have = set(
        session.scalars(select(Bar.timeframe).where(Bar.instrument_id == inst.id).distinct())
    )
    return [tf for tf in (Timeframe.D1, Timeframe.H4, Timeframe.H1) if tf.value in have]


# ---------- technical ----------


def technical_pack(session: Session, inst: Instrument) -> EvidencePack:
    pack = EvidencePack("technical", instrument_info(inst), datetime.now(UTC).isoformat())
    tfs = _timeframes(session, inst)
    if not tfs:
        pack.missing.append("No stored price bars: fetch data before analysis.")
        return pack
    for tf in tfs:
        ls = load_series(session, inst, tf, adjusted=_adjust(inst, tf))
        r = technical_report(session, ls, window=50)
        src, at = f"calc:technical {tf.value}", r.get("as_of")
        if not r.get("indicators"):
            pack.missing.append(f"{tf.value}: not enough bars for indicators ({r['bars_used']}).")
            continue
        pack.context.setdefault("last_close", r["last_close"])
        vals = {f"{i['name']}({i['params'].split(' ')[0]})": i["value"] for i in r["indicators"]}
        adj = " (adjusted prices)" if ls.adjusted else ""
        pack.add(
            "T",
            f"[{tf.value}] last close {_f(r['last_close'], 6)} {inst.quote_currency}"
            f"{adj}; data freshness {r['freshness']}; {r['bars_used']} bars",
            src,
            at,
        )
        pack.add(
            "T",
            f"[{tf.value}] trend: {r['trend']['label']} ({r['trend']['strength']}); "
            + "; ".join(r["trend"]["evidence"]),
            src,
            at,
        )
        pack.add(
            "T",
            f"[{tf.value}] momentum: {r['momentum']['label']}; "
            + "; ".join(r["momentum"]["evidence"]),
            src,
            at,
        )
        pack.add(
            "T",
            f"[{tf.value}] SMA20 {_f(vals.get('SMA(20)'), 6)}, SMA50 "
            f"{_f(vals.get('SMA(50)'), 6)}, SMA200 {_f(vals.get('SMA(200)'), 6)}; "
            f"MACD hist {_f(vals.get('MACD histogram(12,26,9)'))}",
            src,
            at,
        )
        v = r["volatility"]
        pack.add(
            "T",
            f"[{tf.value}] ATR(14) {_f(v['atr14'], 5)} ({_f(v['atr_pct'], 3)}% of price); "
            f"realized vol(20) {_pct(v['realized_vol_20'])}"
            + (" annualized" if v["annualized"] else " per bar"),
            src,
            at,
        )
        for lv in r["levels"][:4]:
            pack.add(
                "T",
                f"[{tf.value}] {lv['kind']} level {_f(lv['price'], 6)} "
                f"({lv['distance_pct']:+.1f}% from close, {lv['touches']} touches, last "
                f"{lv['last_touch'][:10]})",
                src,
                at,
            )
        kinds = {lv["kind"] for lv in r["levels"]}
        for side, word in (("resistance", "above"), ("support", "below")):
            if side not in kinds:
                pack.add(
                    "T",
                    f"[{tf.value}] no confirmed {side} level {word} the close among "
                    "recent pivots (the price is outside the recent range)",
                    src,
                    at,
                )
        atr, close = r["volatility"]["atr14"], r["last_close"]
        if atr and close:
            refs = ", ".join(
                f"{k:+d} ATR = {_f(close + k * atr, 6)}" for k in (-3, -2, -1, 1, 2, 3)
            )
            pack.add(
                "T",
                f"[{tf.value}] ATR(14) reference levels from close {_f(close, 6)}: {refs}",
                src,
                at,
            )
        for b in r["breakouts"][-3:]:
            pack.add(
                "T",
                f"[{tf.value}] {b['direction']} breakout through {_f(b['level'], 6)} on "
                f"{b['ts'][:10]}: {b['status']} ({b['bars_since']} bars ago)",
                src,
                at,
            )
        rs = r["relative_strength"]
        if rs and rs.get("benchmark"):
            ex = ", ".join(
                f"{w} bars {v:+.1f}pp" for w, v in rs["excess_return_pct"].items() if v is not None
            )
            pack.add("T", f"[{tf.value}] relative strength vs {rs['benchmark']}: {ex}", src, at)
        vol = r["volume"]
        if vol and vol.get("available"):
            pack.add(
                "T",
                f"[{tf.value}] relative volume(20) {_f(vol['relative_volume_20'], 3)}x",
                src,
                at,
            )
        elif vol:
            pack.missing.append(f"{tf.value}: {vol.get('reason')}")
        if r.get("liquidity"):
            liq = r["liquidity"]
            pack.add(
                "T",
                f"[{tf.value}] avg traded value (20 bars) "
                f"{_f(liq['avg_traded_value_20'], 4)} {liq['currency']}",
                src,
                at,
            )
        pack.notes += [f"[{tf.value}] {w}" for w in r["warnings"]]
    pack.notes += [f"Source: {n}" for n in load_series(session, inst, tfs[0]).notes]
    return pack


# ---------- quantitative ----------

STRATEGY_SET = [("sma_cross", {"fast": 50, "slow": 200}), ("donchian", {}), ("rsi_reversion", {})]


def quant_pack(session: Session, inst: Instrument) -> EvidencePack:
    pack = EvidencePack("quantitative", instrument_info(inst), datetime.now(UTC).isoformat())
    tf = Timeframe.D1 if Timeframe.D1 in _timeframes(session, inst) else None
    if tf is None:
        pack.missing.append("No daily bars stored: statistics and backtests need daily history.")
        return pack
    ls = load_series(session, inst, tf, adjusted=_adjust(inst, tf))
    df = ls.frame()
    if len(df) < 100:
        pack.missing.append(f"Only {len(df)} daily bars: too few for statistics or backtests.")
        return pack
    ppy, at, src = annualization(ls, df), df.index[-1].isoformat(), "calc:stats 1d"
    r = qs.simple_returns(df["close"])
    eq = df["close"] / df["close"].iloc[0]
    sh, dd = qs.sharpe(r, ppy), qs.drawdown(eq)
    span = f"{df.index[0].date()} to {df.index[-1].date()}, {len(df)} bars"
    pack.add(
        "Q",
        f"Buy-and-hold {span}: annualized return {_pct(qs.annualized_return(eq))}, "
        f"volatility {_pct(float(r.std(ddof=1) * np.sqrt(ppy)) if ppy else None)}, Sharpe "
        f"{_f(sh.value, 3)} (95% CI {_f(sh.ci95[0], 3) if sh.ci95 else 'n/a'} to "
        f"{_f(sh.ci95[1], 3) if sh.ci95 else 'n/a'}, n={sh.n})",
        src,
        at,
    )
    recovered = f"recovered {str(dd.recovery)[:10]}" if dd.recovery else "not recovered"
    pack.add(
        "Q",
        f"Max drawdown {_pct(dd.max_drawdown)} (peak {str(dd.peak)[:10]}, trough "
        f"{str(dd.trough)[:10]}, {recovered})",
        src,
        at,
    )
    for lv in (0.95, 0.99):
        t = qs.tail_risk(r, lv)
        pack.add(
            "Q",
            f"Daily VaR {int(lv * 100)}% {_pct(t.var_historical)}, expected shortfall "
            f"{_pct(t.es_historical)} (historical, n={t.n}, tail obs={t.tail_obs})",
            src,
            at,
        )
    d = qs.distribution(r)
    if d:
        pack.add(
            "Q",
            f"Daily returns: mean {_pct(d.mean)}, std {_pct(d.std)}, skew {_f(d.skew, 3)}, "
            f"excess kurtosis {_f(d.excess_kurtosis, 3)}, positive days {_pct(d.positive_share)}",
            src,
            at,
        )
    costs, cost_note = cost_preset(inst)
    cons, _ = constraints_for(inst)
    pack.notes.append(f"Backtest costs are assumptions: {cost_note}")
    bh = bt.run_backtest(df, "buy_and_hold", {}, costs, cons, ppy, with_walk_forward=False)
    s200 = df["close"].rolling(200).mean().iloc[-1]
    if np.isfinite(s200):
        now = "bull" if df["close"].iloc[-1] > s200 else "bear"
        pack.add(
            "Q",
            f"CURRENT regime: {now} (last close {_f(df['close'].iloc[-1], 6)} vs SMA200 "
            f"{_f(s200, 6)}). The regime items below are HISTORICAL averages over all past bars "
            "in each regime, not the current state.",
            src,
            at,
        )
    for reg in bh.regimes:
        if reg["bars"]:
            pack.add(
                "Q",
                f"Historical buy-and-hold in regime '{reg['regime']}': {reg['bars']} past bars, "
                f"mean "
                f"{_pct(reg['mean_return_annualized'])}/yr, Sharpe {_f(reg['sharpe'], 3)}",
                "calc:regimes",
                at,
            )
    for name, params in STRATEGY_SET:
        res = bt.run_backtest(df, name, params, costs, cons, ppy, with_walk_forward=True)
        m, wf = res.metrics, res.walk_forward or {}
        oos = (wf.get("out_of_sample") or {}).get("sharpe", {}).get("value")
        pack.add(
            "Q",
            f"Backtest {name} {res.params}: total {_pct(m['total_return'])} vs buy-and-hold "
            f"{_pct(bh.metrics['total_return'])}; Sharpe {_f(m['sharpe']['value'], 3)}; max DD "
            f"{_pct(m['max_drawdown'])}; {m['trades_closed']} trades, win rate "
            f"{_pct(m['win_rate'])}, expectancy/trade {_pct(m['expectancy_per_trade'])}; "
            f"walk-forward OOS Sharpe {_f(oos, 3)} vs in-sample "
            f"{_f(wf.get('mean_in_sample_sharpe'), 3)}",
            "calc:backtest",
            at,
        )
        pack.notes += [f"{name}: {w}" for w in res.warnings[2:]]
    pack.notes.append(
        "Backtests use next-bar execution; results describe the past, not the future."
    )
    return pack


# ---------- fundamental ----------


def _usd_return(session: Session, inst: Instrument, days: int = 365) -> str | None:
    """Instrument vs the free-market USD/IRR rate over `days` (both from stored daily bars)."""
    usd = session.scalar(
        select(Instrument)
        .join(Venue)
        .where(Venue.code == "tgju", Instrument.external_id == "price_dollar_rl")
    )
    if usd is None:
        return None
    a = load_series(session, inst, Timeframe.D1, adjusted=_adjust(inst, Timeframe.D1)).frame()
    b = load_series(session, usd, Timeframe.D1).frame()
    if a.empty or b.empty:
        return None
    start = a.index[-1] - timedelta(days=days)
    a, b = a[a.index >= start]["close"], b[b.index >= start]["close"]
    if len(a) < 20 or len(b) < 20:
        return None
    ra, rb = a.iloc[-1] / a.iloc[0] - 1, b.iloc[-1] / b.iloc[0] - 1
    return (
        f"Over ~{days} days: instrument {_pct(ra)} in IRR vs free-market USD/IRR {_pct(rb)} "
        f"=> {_pct((1 + ra) / (1 + rb) - 1)} in USD terms"
    )


def fundamental_pack(session: Session, inst: Instrument) -> EvidencePack:
    pack = EvidencePack("fundamental", instrument_info(inst), datetime.now(UTC).isoformat())
    ac = inst.asset_class
    pack.add(
        "F",
        f"Instrument: {inst.symbol} ({inst.name}), {ac} {inst.instrument_type} on "
        f"{inst.venue.name}{' / ' + inst.exchange if inst.exchange else ''}, quoted in "
        f"{inst.quote_currency}",
        "instrument",
    )
    actions = list(
        session.scalars(
            select(CorporateAction)
            .where(CorporateAction.instrument_id == inst.id)
            .order_by(CorporateAction.ex_date.desc())
        )
    )
    for a in actions[:8]:
        if a.kind == "dividend":
            pack.add(
                "F", f"Dividend {_f(a.amount, 4)} {inst.quote_currency} ex {a.ex_date}", a.source
            )
        elif a.kind == "share_change":
            pack.add(
                "F",
                f"Share count change {a.ex_date}: {_f(a.shares_before, 4)} -> "
                f"{_f(a.shares_after, 4)} ({_pct(a.shares_after / a.shares_before - 1)})",
                a.source,
            )
        elif a.kind == "price_adjustment":
            pack.add(
                "F",
                f"Price adjustment {a.ex_date}: {_f(a.price_before, 6)} -> "
                f"{_f(a.price_after, 6)} (dividend or capital change)",
                a.source,
            )
    letters = list(
        session.scalars(
            select(Disclosure)
            .where(Disclosure.instrument_id == inst.id)
            .order_by(Disclosure.published_at.desc())
            .limit(12)
        )
    )
    for d in letters:
        pack.add(
            "F",
            f"Codal filing {d.published_at_jalali} (Tehran): {d.title}",
            "codal",
            d.published_at.isoformat(),
        )
    if inst.quote_currency == "IRR":
        usd = _usd_return(session, inst)
        if usd:
            pack.add("F", usd, "calc:tgju+prices")
        else:
            pack.missing.append(
                "USD/IRR free-market series not stored (sync TGJU) for real returns."
            )
        pack.notes.append(
            "IRR prices are nominal; Iranian inflation and rial depreciation inflate them."
        )
    if (
        registry.VENUES.get(inst.venue.code)
        and registry.VENUES[inst.venue.code].disclosures
        and not letters
    ):
        pack.missing.append("No Codal disclosures stored: fetch them on the instrument page.")
    gaps = {
        AssetClass.CRYPTO: [
            "tokenomics and supply schedule",
            "unlock calendar",
            "on-chain activity",
            "funding rates and open interest history",
        ],
        AssetClass.EQUITY: [
            "income statement, balance sheet and cash-flow figures",
            "valuation multiples (P/E, P/B, EV/EBITDA)",
            "earnings history and estimates",
        ],
        AssetClass.ETF: ["holdings, expense ratio and NAV premium/discount"],
        AssetClass.FOREX: [
            "interest-rate differentials",
            "inflation and employment releases",
            "central-bank calendar",
        ],
        AssetClass.METAL: ["real yields", "USD index", "central-bank gold purchases"],
    }
    pack.missing += [f"Not available from current sources: {g}" for g in gaps.get(ac, [])]
    pack.missing.append("No news or macro feed is connected yet.")
    return pack


BUILDERS = {
    "technical": technical_pack,
    "quantitative": quant_pack,
    "fundamental": fundamental_pack,
}
