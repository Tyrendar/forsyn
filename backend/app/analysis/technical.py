"""Technical analysis report for one instrument and timeframe (deterministic, no LLM)."""

import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import asdict
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.analysis import indicators as ind
from app.analysis import structure as st
from app.analysis.candles import candle_findings
from app.analysis.chart_patterns import chart_patterns
from app.analysis.config import TechnicalConfig, current
from app.analysis.confluence import confluence, family_votes
from app.analysis.cycles import cycle_report
from app.analysis.data_quality import assess
from app.analysis.divergence import divergence_findings
from app.analysis.elliott import elliott_report
from app.analysis.fibonacci import fib_report
from app.analysis.findings import Finding, ModuleResult, Point, iso, plain
from app.analysis.gaps import gap_report
from app.analysis.markets import rules_for
from app.analysis.profile import profile_levels, profile_report
from app.analysis.regime import regime
from app.analysis.relative import relative_report
from app.analysis.resample import resample
from app.analysis.setups import current_setups, lookahead_check
from app.analysis.signals import signal_frame
from app.analysis.swings import structure
from app.analysis.tradability import tradability
from app.analysis.validation import validate
from app.analysis.vwap import anchor_levels, vwap_report
from app.analysis.zones import zones
from app.marketdata import registry
from app.marketdata.series import LoadedSeries, adjustment_mode, load_series
from app.marketdata.types import Timeframe
from app.models import AssetClass, Bar, Instrument, Venue
from app.quant.presets import constraints_for, cost_preset

# Benchmarks for relative strength, by venue (and asset classes it applies to).
BENCHMARKS = {
    "kucoin": ("kucoin", "BTC-USDT", None),
    "kucoin-futures": ("kucoin-futures", "XBTUSDTM", None),
    "yahoo": ("yahoo", "SPY", (AssetClass.EQUITY, AssetClass.ETF)),
}
OVERLAYS = ("sma20", "sma50", "sma200", "bb_upper", "bb_mid", "bb_lower", "rsi14")


def _num(x) -> float | None:
    return float(x) if x is not None and np.isfinite(x) else None


def benchmark_frame(
    session: Session, inst: Instrument, tf: Timeframe
) -> tuple[pd.DataFrame | None, str]:
    spec = BENCHMARKS.get(inst.venue.code)
    if spec is None or (spec[2] and inst.asset_class not in spec[2]):
        return None, "no benchmark configured for this market"
    venue, ext, _ = spec
    bench = session.scalar(
        select(Instrument).join(Venue).options(joinedload(Instrument.venue))
        .where(Venue.code == venue, Instrument.external_id == ext)
    )  # fmt: skip
    if bench is None or bench.id == inst.id:
        return None, "benchmark is this instrument" if bench else f"benchmark {ext} not synced"
    ls = load_series(
        session,
        bench,
        tf,
        adjusted=adjustment_mode(bench, registry.VENUES.get(bench.venue.code)) is not None,
    )
    if not ls.rows:
        return None, f"no {tf.value} bars stored for benchmark {bench.symbol}"
    return ls.frame(), bench.symbol


def annualization(ls: LoadedSeries, df: pd.DataFrame) -> float | None:
    """Periods per year from the *market's* schedule, not the instrument's stored bars (a
    suspended stock still lives in a ~240-day market). None when it cannot be determined."""
    tf = ls.timeframe
    if ls.venue and ls.venue.continuous:
        return 365 * 86400 / tf.seconds
    days = ls.calendar_days
    if days and (days[-1] - days[0]).days >= 365:
        last = days[-1]
        per_year = sum(1 for d in days if (last - d).days < 365)
        if tf == Timeframe.D1:
            return float(per_year)
        bars_per_day = df.groupby(df.index.date).size().median()  # session bars, e.g. 7 for US
        return float(per_year * bars_per_day)
    return None


def breakout_findings(
    df: pd.DataFrame, tf: str, cfg: TechnicalConfig, quality: str, events: list | None = None
) -> list[Finding]:
    n, k = cfg.breakout_n, cfg.breakout_confirm
    pos = {t: i for i, t in enumerate(df.index)}
    out = []
    for b in events if events is not None else st.breakouts(df, n, k):
        up = b.direction == "up"
        i = pos[b.ts]
        out.append(Finding(
            module="breakout", name=f"{n}-bar range breakout {b.direction}", kind="rule",
            timeframe=tf,
            status={"confirmed": "confirmed", "failed": "failed"}.get(b.status, "provisional"),
            method=f"close beyond the prior {n}-bar {'high' if up else 'low'}; confirmed when the "
            f"next {k} closes stay beyond it, failed when one closes back inside",
            detected_at=iso(b.ts),
            confirmed_at=iso(df.index[i + k]) if b.status == "confirmed" else None,
            direction="bullish" if up else "bearish",
            points=[Point(iso(b.ts), b.level, "prior range " + ("high" if up else "low"))],
            invalidation=f"a close back {'below' if up else 'above'} {b.level:.6g}",
            invalidation_price=b.level, data_quality=quality,
        ))  # fmt: skip
    return out


# Indicator families: members of one family measure nearly the same thing and must not be
# counted as independent confirmations of each other.
FAMILIES = {
    "moving_average": "price smoothers (SMA/EMA/WMA/HMA/DEMA/TEMA/VWMA/KAMA/ALMA)",
    "trend_strength": "trend strength/direction (ADX/DI, Aroon, efficiency, regression)",
    "trailing_stop": "trailing trend lines (Supertrend, Parabolic SAR)",
    "channel": "channels and clouds (Ichimoku, Donchian, Keltner, regression channel)",
    "bounded_oscillator": "range-position oscillators (RSI, Stochastic, StochRSI, Williams %R, "
    "Ultimate, CCI, Fisher)",
    "momentum": "momentum/rate of change (MACD, PPO, TSI, TRIX, ROC, Awesome, DPO, RVI)",
    "volatility": "volatility estimators (ATR, realized, range-based, downside, gap)",
    "volume_flow": "volume-weighted flow (OBV, A/D, CMF, Chaikin, MFI, Force, EoM, VPT, PVI/NVI, "
    "volume oscillator, up-volume share)",
}


def indicator_library(df: pd.DataFrame) -> list[dict]:
    """Latest value of every library indicator, with its family and warm-up length.
    Volatility estimators are per bar (annualize with sqrt(periods per year))."""
    o, h, lo, c, v = (df[k] for k in ("open", "high", "low", "close", "volume"))
    rows: list[dict] = []

    def add(name: str, params: str, family: str, s: pd.Series, warmup: int, unit: str = ""):
        rows.append({"name": name, "params": params, "family": family, "warmup": warmup,
                     "value": _num(s.iloc[-1]), "unit": unit})  # fmt: skip

    for name, fn in (("WMA", ind.wma), ("HMA", ind.hma), ("DEMA", ind.dema), ("TEMA", ind.tema)):
        add(name, "20", "moving_average", fn(c, 20), 20 if name in ("WMA", "HMA") else 60)
    add("VWMA", "20", "moving_average", ind.vwma(c, v, 20), 20)
    add("KAMA", "10,2,30", "moving_average", ind.kama(c), 11)
    add("ALMA", "9,0.85,6", "moving_average", ind.alma(c), 9)
    s50, s200 = ind.sma(c, 50), ind.sma(c, 200)
    add("SMA50 slope", "10 bars", "moving_average", ind.slope_pct(s50, 10), 60, "%")
    add("SMA50 vs SMA200", "separation", "moving_average", 100 * (s50 / s200 - 1), 200, "%")
    ar = ind.aroon(h, lo, 25)
    add("Aroon up", "25", "trend_strength", ar["up"], 26)
    add("Aroon down", "25", "trend_strength", ar["down"], 26)
    add("Efficiency ratio", "20", "trend_strength", ind.efficiency_ratio(c, 20), 21)
    lr = ind.linreg(c, 50)
    add("Regression slope", "50", "trend_strength", lr["slope_pct"], 50, "%/bar")
    add("Regression R2", "50", "trend_strength", lr["r2"], 50)
    sp = ind.supertrend(h, lo, c, 10, 3)
    add("Supertrend", "10,3", "trailing_stop", sp["line"], 11)
    add("Supertrend direction", "10,3", "trailing_stop", sp["direction"], 11)
    add("Parabolic SAR", "0.02,0.2", "trailing_stop", ind.psar(h, lo), 2)
    ic = ind.ichimoku(h, lo)
    for k in ("tenkan", "kijun", "span_a", "span_b"):
        add(f"Ichimoku {k}", "9,26,52", "channel", ic[k], 78 if k == "span_b" else 52)
    dc = ind.donchian(h, lo, 20)
    add("Donchian upper", "20", "channel", dc["upper"], 20)
    add("Donchian lower", "20", "channel", dc["lower"], 20)
    add("Donchian width", "20", "volatility", dc["width"], 20)
    kc = ind.keltner(h, lo, c)
    add("Keltner upper", "20,2,10", "channel", kc["upper"], 20)
    add("Keltner lower", "20,2,10", "channel", kc["lower"], 20)
    add("Regression channel upper", "50,2sd", "channel", lr["upper"], 50)
    add("Regression channel lower", "50,2sd", "channel", lr["lower"], 50)
    stc = ind.stochastic(h, lo, c, 14, 3)
    add("Stochastic %K", "14", "bounded_oscillator", stc["k"], 14)
    add("Stochastic %D", "14,3", "bounded_oscillator", stc["d"], 16)
    add("StochRSI %K", "14,3,3", "bounded_oscillator", ind.stoch_rsi(c)["k"], 30)
    add("Williams %R", "14", "bounded_oscillator", ind.williams_r(h, lo, c), 14)
    add("Ultimate oscillator", "7,14,28", "bounded_oscillator", ind.ultimate(h, lo, c), 29)
    add("CCI", "20", "bounded_oscillator", ind.cci(h, lo, c), 20)
    add("Fisher transform", "9", "bounded_oscillator", ind.fisher(h, lo)["fisher"], 9)
    add("PPO", "12,26,9", "momentum", ind.ppo(c)["ppo"], 26, "%")
    add("TSI", "25,13", "momentum", ind.tsi(c), 38)
    add("TRIX", "15", "momentum", ind.trix(c), 44, "%")
    add("DPO", "20", "momentum", ind.dpo(c), 20)
    add("RVI", "10", "momentum", ind.rvi(o, h, lo, c)["rvi"], 13)
    add("Awesome oscillator", "5,34", "momentum", ind.awesome(h, lo), 34)
    for name, s in (
        ("Parkinson vol", ind.parkinson(h, lo)),
        ("Garman-Klass vol", ind.garman_klass(o, h, lo, c)),
        ("Rogers-Satchell vol", ind.rogers_satchell(o, h, lo, c)),
        ("Yang-Zhang vol", ind.yang_zhang(o, h, lo, c)),
        ("Downside vol", ind.downside_vol(c)),
        ("Gap vol", ind.gap_vol(o, c)),
    ):
        add(name, "20, per bar", "volatility", s, 21)
    add("Realized vol percentile", "20 vs 250", "volatility",
        ind.percentile_rank(ind.realized_vol(c, 20), 250), 271)  # fmt: skip
    jmp = ind.jumps(c)
    rows.append({"name": "Jumps (last 20 bars)", "params": "4 x bipower sigma, 50",
                 "family": "volatility", "warmup": 52, "unit": "",
                 "value": float(jmp.iloc[-20:].sum()) if len(jmp) > 52 else None})  # fmt: skip

    # Volume flow: NaN (n/a) wherever the source has no volume; cumulative lines report their
    # 20-bar change, since their level depends on where the history starts.
    def change20(x: pd.Series) -> pd.Series:
        return x - x.shift(20)

    add("OBV 20-bar change", "", "volume_flow", change20(ind.obv(c, v)), 21)
    add("A/D 20-bar change", "", "volume_flow", change20(ind.ad_line(h, lo, c, v)), 21)
    add("VPT 20-bar change", "", "volume_flow", change20(ind.vpt(c, v)), 22)
    add("CMF", "20", "volume_flow", ind.cmf(h, lo, c, v), 20)
    add("Chaikin oscillator", "3,10", "volume_flow", ind.chaikin_osc(h, lo, c, v), 10)
    add("MFI", "14", "volume_flow", ind.mfi(h, lo, c, v), 15)
    add("Force index", "13", "volume_flow", ind.force_index(c, v), 14)
    add("Ease of movement", "14", "volume_flow", ind.ease_of_movement(h, lo, v), 15)
    add("NVI 20-bar change", "", "volume_flow",
        ind.slope_pct(ind.volume_index(c, v, True), 20), 21, "%")  # fmt: skip
    add("PVI 20-bar change", "", "volume_flow",
        ind.slope_pct(ind.volume_index(c, v, False), 20), 21, "%")  # fmt: skip
    add("Volume oscillator", "5,10", "volume_flow", ind.volume_osc(v), 10, "%")
    add("Up-volume share", "20", "volume_flow", 100 * ind.up_volume_share(c, v), 21, "%")
    return rows


# Report cache: the same inputs (bars, benchmark bars, instrument metadata, config, day) give the
# same report, and the page, mtf view, evidence packs, planner and risk gate all ask for it.
CACHE_SIZE, CACHE_TTL_S = 32, 600.0
_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _bench_stamp(session: Session, inst: Instrument, tf: Timeframe) -> tuple:
    spec = BENCHMARKS.get(inst.venue.code)
    if spec is None or (spec[2] and inst.asset_class not in spec[2]):
        return ()
    bid = session.scalar(
        select(Instrument.id).join(Venue)
        .where(Venue.code == spec[0], Instrument.external_id == spec[1])
    )  # fmt: skip
    if bid is None:
        return ("not synced",)
    row = session.execute(
        select(func.count(), func.max(Bar.ts), func.sum(Bar.close))
        .where(Bar.instrument_id == bid, Bar.timeframe == tf.value)
    ).one()  # fmt: skip
    return (bid, *map(str, row))


def _cache_key(session: Session, ls: LoadedSeries, df: pd.DataFrame, window: int, now: datetime,
               cfg: TechnicalConfig, notional: float | None) -> str:  # fmt: skip
    inst = ls.instrument
    parts = (
        inst.id, inst.venue.code, inst.symbol, inst.external_id, str(inst.instrument_type),
        str(inst.asset_class), inst.quote_currency,
        *(getattr(inst, k, None) for k in ("price_unit", "volume_unit", "tick_size", "lot_size")),
        ls.timeframe.value, ls.adjusted, ls.freshness, ls.bars_behind, repr(ls.gaps),
        len(ls.calendar_days), str(ls.calendar_days[-1]) if ls.calendar_days else None,
        int(pd.util.hash_pandas_object(df).sum()) if len(df) else 0,
        hash(tuple(b.close for b in ls.rows)),
        _bench_stamp(session, inst, ls.timeframe),
        window, now.date().isoformat(), cfg.digest(), notional,
    )  # fmt: skip
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def technical_report(
    session: Session, ls: LoadedSeries, window: int = 500, now: datetime | None = None,
    cfg: TechnicalConfig | None = None, notional: float | None = None,
) -> dict:  # fmt: skip
    """`notional`: optional position value (quote currency) to check against traded value.

    Cached for CACHE_TTL_S per identical inputs; every call returns its own copy."""
    now = now or datetime.now(UTC)
    cfg = cfg or current()
    key = _cache_key(session, ls, ls.frame(), window, now, cfg, notional)
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
            _cache.move_to_end(key)
            return json.loads(hit[1])
    text = json.dumps(_report(session, ls, window, now, cfg, notional))
    with _lock:
        _cache[key] = (time.monotonic(), text)
        _cache.move_to_end(key)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return json.loads(text)


def _report(session: Session, ls: LoadedSeries, window: int, now: datetime,
            cfg: TechnicalConfig, notional: float | None) -> dict:  # fmt: skip
    df = ls.frame()
    inst, tf = ls.instrument, ls.timeframe
    rules = rules_for(inst)
    dq = assess(ls, rules, cfg, df)
    warnings: list[str] = []
    base = {
        "instrument_id": inst.id, "timeframe": tf.value, "adjusted": ls.adjusted,
        "as_of": None, "bars_used": len(df), "freshness": ls.freshness,
        "source_notes": ls.notes, "warnings": warnings, "data_quality": dq.to_dict(),
        "market": rules.to_dict(), "methodology": cfg.methodology(),
    }  # fmt: skip
    if len(df) < cfg.min_bars:
        warnings.append(
            f"Only {len(df)} bars stored; at least {cfg.min_bars} are needed for any indicator."
        )
        return {**base, "indicators": [], "trend": None, "momentum": None, "volatility": None,
                "volume": None, "levels": [], "breakouts": [], "relative_strength": None,
                "liquidity": None, "overlays": {}, "modules": [], "indicator_library": [],
                "structure": None, "zones": [], "regime": None, "vwap": None,
                "volume_profile": None, "tradability": None, "fibonacci": None,
                "gaps": None, "candle_counts": {}, "elliott": None,
                "cycles": None, "relative": None, "validation": None,
                "confluence": None}  # fmt: skip

    h, lo, c, v = df["high"], df["low"], df["close"], df["volume"]
    s20, s50, s200 = ind.sma(c, 20), ind.sma(c, 50), ind.sma(c, 200)
    e12, e26 = ind.ema(c, 12), ind.ema(c, 26)
    r14, m, a = ind.rsi(c, 14), ind.macd(c), ind.adx(h, lo, c, 14)
    at, bb, rc = ind.atr(h, lo, c, 14), ind.bollinger(c, 20, 2), ind.roc(c, 10)
    ppy = annualization(ls, df)
    rv = ind.realized_vol(c, 20, ppy)
    last_c, atr_last = float(c.iloc[-1]), float(at.iloc[-1])

    def latest(name: str, params: str, s: pd.Series, unit: str = "") -> dict:
        return {"name": name, "params": params, "value": _num(s.iloc[-1]), "unit": unit}

    indicators = [
        latest("SMA", "20", s20), latest("SMA", "50", s50), latest("SMA", "200", s200),
        latest("EMA", "12", e12), latest("EMA", "26", e26),
        latest("RSI", "14 (Wilder)", r14),
        latest("MACD", "12,26,9", m["macd"]), latest("MACD signal", "12,26,9", m["signal"]),
        latest("MACD histogram", "12,26,9", m["hist"]),
        latest("ADX", "14", a["adx"]), latest("+DI", "14", a["plus_di"]),
        latest("-DI", "14", a["minus_di"]),
        latest("ROC", "10", rc, "%"), latest("ATR", "14 (Wilder)", at),
        latest("Bollinger %B", "20,2", bb["pct_b"]),
        latest("Bollinger bandwidth", "20,2", bb["bandwidth"]),
        latest("Realized volatility", "20" + (", annualized" if ppy else ", per bar"), rv),
    ]  # fmt: skip

    # Volume: only where the source provides it for the whole recent window.
    vol_block: dict | None
    recent_v = v.iloc[-21:]
    if recent_v.isna().any():
        vol_block = {"available": False, "reason": "volume not provided by this source"}
    else:
        rvol, o = ind.relative_volume(v, 20), ind.obv(c, v)
        obv_slope = float(o.iloc[-1] - o.iloc[-21]) if np.isfinite(o.iloc[-21]) else None
        vol_block = {"available": True, "relative_volume_20": _num(rvol.iloc[-1]),
                     "obv_change_20": obv_slope}  # fmt: skip
        indicators.append(latest("Relative volume", "20", rvol))

    # Data-quality warnings that affect interpretation.
    tail = df.iloc[-100:]
    flat = int((tail["high"] == tail["low"]).sum())
    if flat > 0.05 * len(tail):
        warnings.append(
            f"{flat} of the last {len(tail)} bars have high = low (single quote); ATR, ADX and "
            "Bollinger values understate true ranges."
        )
    if ls.freshness in ("stale", "unknown", "missing"):
        warnings.append(
            f"Data freshness is {ls.freshness}; latest values may not reflect the market."
        )
    window_start = df.index[max(0, len(df) - window)]
    gaps = [g for g in ls.gaps if g[0] >= window_start]
    if gaps:
        n = sum(g[1] for g in gaps)
        warnings.append(f"{n} expected bar(s) missing in the analysed window; indicators run over "
                        "stored bars without interpolation.")  # fmt: skip
    if len(df) < 200:
        warnings.append(f"Only {len(df)} bars: SMA200 and long-horizon context are unavailable.")
    if not ppy:
        warnings.append("Less than one year of history: realized volatility is per bar, "
                        "not annualized.")  # fmt: skip
    adjust_mode = adjustment_mode(inst, ls.venue) if tf == Timeframe.D1 else None
    if adjust_mode and not ls.adjusted:
        warnings.append("Unadjusted prices: corporate actions create artificial jumps.")

    # Liquidity (traded value in quote currency where derivable). Traded value uses the prices
    # that actually traded, never back-adjusted ones.
    raw_close = pd.Series([b.close for b in ls.rows], index=df.index, dtype="float64")
    turnover = df["turnover"].where(df["turnover"].notna(), raw_close * v)
    t20 = turnover.iloc[-20:]
    liquidity = None
    if t20.notna().all():
        liquidity = {
            "avg_traded_value_20": _num(t20.mean()), "currency": inst.quote_currency,
            "zero_volume_bars_20": int((v.iloc[-20:] == 0).sum()),
            "note": "Spread/order-book data not available from these sources.",
        }  # fmt: skip

    bench_df, bench_info = benchmark_frame(session, inst, tf)
    rs = None
    if bench_df is not None:
        rs = {"benchmark": bench_info, "excess_return_pct": st.relative_strength(df, bench_df)}
    else:
        rs = {"benchmark": None, "reason": bench_info, "excess_return_pct": {}}

    w = df.index[-window:]
    series = {"sma20": s20, "sma50": s50, "sma200": s200, "bb_upper": bb["upper"],
              "bb_mid": bb["mid"], "bb_lower": bb["lower"], "rsi14": r14}  # fmt: skip
    overlays = {
        k: [{"t": int(t.timestamp()), "v": float(x)} for t, x in s.loc[w].items() if np.isfinite(x)]
        for k, s in series.items()
    }

    struct = structure(df, cfg.pivot_k, cfg.equal_tol_atr * atr_last, tf.value, dq.state)
    raw_swings, raw_breaks = struct.pop("raw"), struct.pop("raw_breaks")
    seq = struct.pop("raw_seq")
    reg = regime(df, cfg, rules, dq.state, tf.value)
    vw = vwap_report(df, raw_close, tf.value, rules, cfg, raw_swings, raw_breaks, atr_last,
                     dq.state)  # fmt: skip
    vp = profile_report(df, tf.value, rules, cfg)
    window_250 = df.index[max(0, len(df) - 250)]
    costs, cost_note = cost_preset(inst)
    trad = tradability(
        df, raw_close, rules, cfg, inst.quote_currency, dq.state,
        sum(g[1] for g in ls.gaps if g[0] >= window_250),
        {"fee_bps": costs.fee_bps, "spread_bps": costs.spread_bps,
         "slippage_bps": costs.slippage_bps, "note": f"ASSUMPTIONS, not quotes: {cost_note}"},
        notional,
    )  # fmt: skip

    zs = zones(df, atr_last, cfg, tf.value, rules, now, anchor_levels(vw) + profile_levels(vp))
    candles, candle_counts = candle_findings(df, cfg, tf.value, dq.state)
    gaps = gap_report(df, cfg, dict(ls.gaps), rules.timezone, tf != Timeframe.D1, tf.value,
                      dq.state)  # fmt: skip
    bench_close = bench_df["close"] if bench_df is not None else None
    divs = divergence_findings(df, raw_swings, cfg, atr_last, tf.value, dq.state, bench_close)
    ew, ew_findings = elliott_report(df, cfg, tf.value, dq.state)
    brk_events = st.breakouts(df, cfg.breakout_n, cfg.breakout_confirm)
    cyc = cycle_report(df, cfg, rules, tf.value, seq)
    rel = relative_report(df, bench_df, bench_info)
    patterns = chart_patterns(df, seq, cfg, atr_last, tf.value, dq.state)
    conf = confluence(family_votes(df, cfg, struct["bias_from_breaks"], rel,
                                   [p.to_dict() for p in patterns]))  # fmt: skip
    cons, _ = constraints_for(inst)
    bar_days = tf.seconds / 86400
    sigs = signal_frame(df, cfg, bench_close)
    look = lookahead_check(df, cfg, sigs, bench_close)
    if look.get("identical", True):
        val = validate(df, sigs, cfg, costs, cons, bar_days, rules.executable)
    else:
        bad = ", ".join(look["mismatched"])
        val = {"availability": "unavailable", "reason": f"look-ahead check failed for {bad}"}
    val["lookahead"] = look
    setups = current_setups(df, sigs, cfg, tf.value, dq.state, raw_swings, zs, conf, val, trad,
                            costs, bar_days, cons.allow_short)  # fmt: skip

    def module(name: str, block: dict) -> ModuleResult:
        ok = block.get("availability") == "available"
        return ModuleResult(name, "available" if ok else "unavailable", block.get("reason"),
                            block.pop("findings", []))  # fmt: skip

    modules = [
        ModuleResult("breakout", "available", None,
                     breakout_findings(df, tf.value, cfg, dq.state, brk_events)),
        ModuleResult("structure", "available", None, struct.pop("findings")),
        ModuleResult("regime", "available", None, reg.pop("findings")),
        module("vwap", vw),
        module("volume_profile", vp),
        ModuleResult("candles", "available", None, candles),
        ModuleResult("chart_patterns", "available", None, patterns),
        ModuleResult("gaps", "available", None, gaps.pop("findings")),
        ModuleResult("divergence", "available", None, divs),
        ModuleResult("elliott", ew["availability"], ew.get("reason"), ew_findings),
        ModuleResult("cycles", "available", None),
        ModuleResult("relative_strength", rel["availability"], rel.get("reason")),
        ModuleResult("setups", "available", None, setups),
        ModuleResult("validation", val["availability"], val.get("reason")),
        ModuleResult("confluence", "available", None),
        ModuleResult("breadth", "unavailable", "market coverage is incomplete: the full universe "
                     "is not synced (approved default), so breadth and breadth divergence are "
                     "not computed"),
        ModuleResult("order_flow", "unavailable", "no trade or order-book data from current "
                     "sources (OHLCV only): spread, depth, imbalance, microprice, trade "
                     "classification, cumulative delta and price impact are not computed"),
    ]  # fmt: skip

    def dump(obj) -> dict:
        d = asdict(obj)
        for key in ("ts", "first_touch", "last_touch"):
            if key in d:
                d[key] = d[key].isoformat()
        return d

    return {
        **base,
        "as_of": df.index[-1].isoformat(),
        "last_close": last_c,
        "indicators": indicators,
        "trend": asdict(st.trend_state(df, cfg)),
        "momentum": asdict(st.momentum_state(df, cfg)),
        "volatility": {
            "atr14": _num(atr_last),
            "atr_pct": _num(atr_last / last_c * 100) if last_c else None,
            "realized_vol_20": _num(rv.iloc[-1]),
            "annualized": bool(ppy),
            "periods_per_year": ppy,
        },  # fmt: skip
        "volume": vol_block,
        "levels": [
            dump(lv)
            for lv in st.support_resistance(
                df, atr_last, cfg.pivot_k, cfg.level_lookback, cfg.level_tol_atr, cfg.max_levels
            )
        ],
        "breakouts": [dump(b) for b in brk_events],
        "modules": [m.to_dict() for m in modules],
        "indicator_library": indicator_library(df),
        "structure": struct,
        "zones": zs,
        "fibonacci": fib_report(seq, raw_swings, df, zs, atr_last, cfg),
        "gaps": plain(gaps),
        "candle_counts": candle_counts,
        "elliott": ew,
        "cycles": plain(cyc),
        "relative": rel,
        "validation": plain(val),
        "confluence": conf,
        "regime": reg,
        "vwap": vw,
        "volume_profile": vp,
        "tradability": trad,
        "relative_strength": rs,
        "liquidity": liquidity,
        "overlays": overlays,
    }


ORDER = ("1h", "4h", "1d", "1w", "1mo")


def _direction(trend: dict | None) -> str | None:
    label = (trend or {}).get("label", "")
    return {"uptrend": "up", "downtrend": "down"}.get(label) or (
        "neutral" if label.startswith("range") else None
    )


def _tf_row(
    df: pd.DataFrame, label: str, cfg: TechnicalConfig, rules, freshness: str, now: datetime,
    derived_from: str | None = None,
) -> dict:  # fmt: skip
    row: dict = {"timeframe": label, "bars": len(df), "freshness": freshness}
    if derived_from:
        row["derived_from"] = derived_from
    if not len(df):
        return row | {"trend": None, "momentum": None, "direction": None}
    trend = asdict(st.trend_state(df, cfg))
    row |= {"trend": trend, "momentum": asdict(st.momentum_state(df, cfg)),
            "direction": _direction(trend)}  # fmt: skip
    if len(df) < cfg.min_bars:
        return row
    at = ind.atr(df["high"], df["low"], df["close"], 14).iloc[-1]
    struct = structure(df, cfg.pivot_k, cfg.equal_tol_atr * at if np.isfinite(at) else 0.0,
                       label, "n/a")  # fmt: skip
    reg = regime(df, cfg, rules, "valid", label)
    zs = zones(df, float(at), cfg, label, rules, now) if np.isfinite(at) else []
    near = {side: min((z for z in zs if z["side"] == side), key=lambda z: abs(z["distance_atr"]),
                      default=None) for side in ("support", "resistance")}  # fmt: skip
    row |= {
        "structure": {"state": struct["state"], "bias_from_breaks": struct["bias_from_breaks"],
                      "last_break": struct["breaks"][-1] if struct["breaks"] else None},
        "regime": {"trend": reg["trend"], "volatility": reg["volatility"]},
        "nearest_support": near["support"] and {k: near["support"][k] for k in
                                                ("low", "high", "distance_atr")},
        "nearest_resistance": near["resistance"] and {k: near["resistance"][k] for k in
                                                      ("low", "high", "distance_atr")},
    }  # fmt: skip
    return row


def alignment(rows: list[dict]) -> dict:
    """Directional agreement across timeframes. The dominant direction is that of the highest
    timeframe with a trend; lower timeframes moving against it are countertrend. Structure
    breaks pointing against a timeframe's own trend label are listed as conflicts."""
    rank = {tf: i for i, tf in enumerate(ORDER)}
    dirs = {r["timeframe"]: r.get("direction") for r in rows if r.get("direction")}
    trending = sorted((tf for tf, d in dirs.items() if d in ("up", "down")), key=rank.get)
    dominant = (trending[-1], dirs[trending[-1]]) if trending else None
    counter = []
    if dominant:
        counter = [
            tf for tf in trending if rank[tf] < rank[dominant[0]] and dirs[tf] != dominant[1]
        ]
    conflicts = []
    for r in rows:
        bias = (r.get("structure") or {}).get("bias_from_breaks")
        d = r.get("direction")
        if bias and d in ("up", "down") and (bias == "bullish") != (d == "up"):
            conflicts.append(f"{r['timeframe']}: trend {d} but last structure break {bias}")
    return {"directions": dirs, "dominant": dominant and {"timeframe": dominant[0],
            "direction": dominant[1]}, "countertrend": counter, "conflicts": conflicts}  # fmt: skip


def multi_timeframe(
    session: Session, inst: Instrument, timeframes: list[Timeframe], now: datetime | None = None,
    cfg: TechnicalConfig | None = None,
) -> dict:  # fmt: skip
    """Per-timeframe trend, momentum, structure, regime and nearest zones, plus alignment.
    Weekly and monthly rows are built from daily bars (completed periods only)."""
    now, cfg = now or datetime.now(UTC), cfg or current()
    rules = rules_for(inst)
    rows = []
    for tf in timeframes:
        adjusted = (
            tf == Timeframe.D1
            and adjustment_mode(inst, registry.VENUES.get(inst.venue.code)) is not None
        )
        ls = load_series(session, inst, tf, adjusted=adjusted)
        df = ls.frame()
        rows.append(_tf_row(df, tf.value, cfg, rules, ls.freshness, now))
        if tf == Timeframe.D1 and len(df):
            for period in ("1w", "1mo"):
                agg = resample(df, period, now, rules.week_anchor)
                rows.append(_tf_row(agg, period, cfg, rules, ls.freshness, now, "1d"))
    rows.sort(key=lambda r: ORDER.index(r["timeframe"]))
    known = [r for r in rows if r["trend"] and r["trend"]["label"] != "insufficient data"]
    labels = {r["trend"]["label"] for r in known}
    if not labels:
        agreement = "no data"
    elif len(labels) == 1:
        agreement = f"aligned: {labels.pop()}"
    else:
        agreement = "mixed: " + ", ".join(f"{r['timeframe']} {r['trend']['label']}"
                                          for r in known)  # fmt: skip
    return {"instrument_id": inst.id, "timeframes": rows, "agreement": agreement,
            "alignment": alignment(rows)}  # fmt: skip
