"""Technical analysis report for one instrument and timeframe (deterministic, no LLM)."""

from dataclasses import asdict
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.analysis import indicators as ind
from app.analysis import structure as st
from app.analysis.config import TechnicalConfig, current
from app.analysis.data_quality import assess
from app.analysis.findings import Finding, ModuleResult, Point, iso
from app.analysis.markets import rules_for
from app.analysis.resample import resample
from app.marketdata import registry
from app.marketdata.series import LoadedSeries, adjustment_mode, load_series
from app.marketdata.types import Timeframe
from app.models import AssetClass, Instrument, Venue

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
    df: pd.DataFrame, tf: str, cfg: TechnicalConfig, quality: str
) -> list[Finding]:
    n, k = cfg.breakout_n, cfg.breakout_confirm
    pos = {t: i for i, t in enumerate(df.index)}
    out = []
    for b in st.breakouts(df, n, k):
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


def technical_report(
    session: Session, ls: LoadedSeries, window: int = 500, now: datetime | None = None,
    cfg: TechnicalConfig | None = None,
) -> dict:  # fmt: skip
    now = now or datetime.now(UTC)
    cfg = cfg or current()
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
                "liquidity": None, "overlays": {}, "modules": []}  # fmt: skip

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
        "breakouts": [dump(b) for b in st.breakouts(df, cfg.breakout_n, cfg.breakout_confirm)],
        "modules": [
            ModuleResult(
                "breakout",
                "available",
                None,
                breakout_findings(df, tf.value, cfg, dq.state),
            ).to_dict()
        ],  # fmt: skip
        "relative_strength": rs,
        "liquidity": liquidity,
        "overlays": overlays,
    }


def _derived_rows(
    df: pd.DataFrame, freshness: str, week_anchor: str, now: datetime, cfg: TechnicalConfig
) -> list[dict]:
    rows = []
    for period in ("1w", "1mo"):
        agg = resample(df, period, now, week_anchor)
        has = len(agg) > 0
        rows.append({"timeframe": period, "derived_from": "1d", "bars": len(agg),
                     "freshness": freshness,
                     "trend": asdict(st.trend_state(agg, cfg)) if has else None,
                     "momentum": asdict(st.momentum_state(agg, cfg)) if has else None})  # fmt: skip
    return rows


def multi_timeframe(
    session: Session, inst: Instrument, timeframes: list[Timeframe], now: datetime | None = None,
    cfg: TechnicalConfig | None = None,
) -> dict:  # fmt: skip
    """Trend state per timeframe that has stored bars; agreement is reported, not forced.
    Weekly and monthly rows are built from daily bars (completed periods only)."""
    now, cfg = now or datetime.now(UTC), cfg or current()
    rows = []
    for tf in timeframes:
        adjusted = (
            tf == Timeframe.D1
            and adjustment_mode(inst, registry.VENUES.get(inst.venue.code)) is not None
        )
        ls = load_series(session, inst, tf, adjusted=adjusted)
        if not ls.rows:
            rows.append({"timeframe": tf.value, "trend": None, "momentum": None,
                         "bars": 0, "freshness": ls.freshness})  # fmt: skip
            continue
        df = ls.frame()
        rows.append({"timeframe": tf.value, "trend": asdict(st.trend_state(df, cfg)),
                     "momentum": asdict(st.momentum_state(df, cfg)), "bars": len(df),
                     "freshness": ls.freshness})  # fmt: skip
        if tf == Timeframe.D1:
            anchor = rules_for(inst).week_anchor
            rows += _derived_rows(df, ls.freshness, anchor, now, cfg)
    known = [r for r in rows if r["trend"] and r["trend"]["label"] != "insufficient data"]
    labels = {r["trend"]["label"] for r in known}
    if not labels:
        agreement = "no data"
    elif len(labels) == 1:
        agreement = f"aligned: {labels.pop()}"
    else:
        agreement = "mixed: " + ", ".join(f"{r['timeframe']} {r['trend']['label']}"
                                          for r in known)  # fmt: skip
    return {"instrument_id": inst.id, "timeframes": rows, "agreement": agreement}
