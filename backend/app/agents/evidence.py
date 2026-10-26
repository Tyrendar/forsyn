"""Deterministic evidence packs for the specialist agents.

Every fact an agent may use is computed here by code (M3-M6) and given a stable id (T*, Q*, F*).
Agents interpret evidence; they never compute or invent it. Missing data is listed explicitly.
"""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.config import current
from app.analysis.markets import has_price_limits
from app.analysis.technical import BENCHMARKS, annualization, technical_report
from app.marketdata import registry
from app.marketdata.series import adjustment_mode, load_series
from app.marketdata.tsetmc import TEDPIX
from app.marketdata.types import Timeframe
from app.models import AssetClass, Bar, CorporateAction, Disclosure, Instrument, Venue
from app.quant import backtest as bt
from app.quant import conditional as qc
from app.quant import liquidity as ql
from app.quant import stats as qs
from app.quant import volatility as qv
from app.quant.presets import constraints_for, cost_preset, reference_only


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

    def body(self) -> dict:
        """What an agent is shown (the user message of its prompt)."""
        return {
            "instrument": self.instrument,
            "evidence": [
                {"id": e.id, "fact": e.statement, "source": e.source, "as_of": e.as_of}
                for e in self.items
            ],  # fmt: skip
            "missing": self.missing,
            "notes": self.notes,
        }

    def size(self) -> int:
        return len(json.dumps(self.body(), ensure_ascii=False))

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


# ---------- locally computed statistics shared by the packs ----------


def _year_bars(ppy: float | None) -> int:
    return int(round(ppy)) if ppy else 252


def _ci(ci, fmt=None) -> str:
    fmt = fmt or _pct
    return f"{fmt(ci[0])} to {fmt(ci[1])}" if ci else "n/a"


def _small(n: int) -> str:
    return f" SMALL SAMPLE (n<{qc.MIN_N}): not statistically reliable." if n < qc.MIN_N else ""


def _hit_rate_items(pack: EvidencePack, prefix: str, inst: Instrument, df, ppy, src, at,
                    tag: str = "") -> None:  # fmt: skip
    if reference_only(inst):
        pack.missing.append(
            f"{tag}Target/stop hit rates not computed: prices are reference quotes, not "
            "executable trades."
        )
        return
    cons, _ = constraints_for(inst)
    for d in ("long", "short") if cons.allow_short else ("long",):
        st = qc.hit_rate_study(
            df, _year_bars(ppy), cons.skip_locked, d, skip_locked=cons.skip_locked
        )
        res = [r for r in st["results"] if r["n"]]
        if not res:
            pack.missing.append(f"{tag}{d} hit rates: no completed past trades in a similar state.")
            continue
        s = 1 if d == "long" else -1
        parts = [
            f"{s * r['k']:+d}/{-s * r['k']:+d} ATR: target first {_pct(r['p_target'])} (95% CI "
            f"{_ci(r['p_target_ci95'])}), stop {_pct(r['stop'] / r['n'])}, neither "
            f"{_pct(r['timeout'] / r['n'])}, n={r['n']}"
            for r in res
        ]
        skipped = sum(r["unexecutable_entries"] for r in res)
        pack.add(
            prefix,
            f"{tag}Empirical {d} target-vs-stop hit rates (Wilson CI) after past bars in "
            f"today's state (matched on {', '.join(st['used'])}; entry next open, ATR(14) at "
            "signal, 20-session window, bar touching both = stop"
            + (", locked sessions not executable" if cons.skip_locked else "")
            + "): "
            + "; ".join(parts)
            + (f"; {skipped} entries skipped on locked sessions" if skipped else "")
            + _small(min(r["n"] for r in res)),
            "calc:hit-rates",
            at,
        )


def _lock_items(pack: EvidencePack, prefix: str, inst: Instrument, df, at, tag="",
                full: bool = True) -> None:  # fmt: skip
    cons, _ = constraints_for(inst)
    if not cons.skip_locked:
        pack.notes.append(f"{tag}Locked-session statistics not applicable: no price-limit locks.")
        return
    ref = reference_only(inst)
    s = ql.lock_stats(df)
    word = "single-quote" if ref else "locked"
    what = (
        "Single-quote sessions (high = low, reference series)"
        if ref
        else "Locked sessions (high = low: price-limit queue, not executable)"
    )
    text = (
        f"{tag}{what}: {_pct(s['locked_share'])} of {s['n']} bars (up {_pct(s['up_share'])}, "
        f"down {_pct(s['down_share'])}); last {s['recent_n']} bars "
        f"{_pct(s['recent_locked_share'])}; current: {s['current']}"
        + (f" for {s['current_streak']} session(s)" if s["current_streak"] else "")
    )
    if full:
        text += (
            f"; longest {word}-down streak {s['longest_down']} sessions"
            + (f" (ended {s['longest_down_end']})" if s["longest_down_end"] else "")
            + f", longest {word}-up streak {s['longest_up']}"
            + (f" (ended {s['longest_up_end']})" if s["longest_up_end"] else "")
        )
    if s["down_after_down_n"] and not ref:
        text += (
            f"; P(locked down next session | locked down today) "
            f"{_pct(s['p_down_after_down'])} (Wilson 95% CI {_ci(s['p_down_after_down_ci95'])}, "
            f"n={s['down_after_down_n']}) vs {_pct(s['down_share'])} on any day: exit risk"
            + _small(s["down_after_down_n"])
        )
    pack.add(prefix, text, "calc:locks", at)


def _conditional_items(pack: EvidencePack, df, ppy, locks: bool, at) -> None:
    st = qc.similar_state(df, _year_bars(ppy), locks)
    state = "; ".join(v for v in st["state"].values() if v is not None)
    extra = ""
    if st["dropped"]:
        extra += f" (dropped {', '.join(st['dropped'])}: fewer than {qc.MIN_N} independent matches)"
    if st["unknown"]:
        extra += f" (not yet computable: {', '.join(st['unknown'])})"
    pack.add(
        "Q",
        f"CURRENT state on {str(st['as_of'])[:10]}: {state}. Similar-state studies match past "
        f"bars on: {', '.join(st['used'])}{extra}. Each past bar's state uses only data up to "
        "that bar.",
        "calc:conditional",
        at,
    )
    for r in qc.forward_returns(df, st["mask"]):
        h = r["horizon"]
        if not r["n"]:
            pack.missing.append(f"Forward {h}-session returns: no past bar matched today's state.")
            continue
        pack.add(
            "Q",
            f"Forward {h}-session return after past bars in today's state: n={r['n']} "
            f"non-overlapping ({r['n_overlapping']} overlapping), median {_pct(r['median'])}, "
            f"mean {_pct(r['mean'])} (bootstrap 95% CI {_ci(r['mean_ci95'])}), positive "
            f"{_pct(r['positive'])}, p10/p90 {_pct(r['p10'])}/{_pct(r['p90'])}; all past bars: "
            f"mean {_pct(r['baseline_mean'])}, positive {_pct(r['baseline_positive'])} "
            f"(n={r['baseline_n']})." + _small(r["n"]),
            "calc:conditional",
            at,
        )


def _vol_items(pack: EvidencePack, df, ppy, at, inst: Instrument | None = None) -> None:
    v = qv.vol_forecast(df["close"], year_bars=_year_bars(ppy))
    if v is None:
        pack.missing.append("Volatility forecast: fewer than 60 returns.")
        return
    c = float(df["close"].iloc[-1])
    sd20 = v["ewma"][20]
    pack.add(
        "Q",
        f"Volatility forecast (one-sigma log return): EWMA(lambda {v['lam']}) 1-session "
        f"{_pct(v['ewma'][1])}, 5-session {_pct(v['ewma'][5])}, 20-session {_pct(sd20)} "
        f"(20-session band {_f(c * np.exp(-sd20), 6)} to {_f(c * np.exp(sd20), 6)}); realized "
        f"per-session sigma last 20 sessions {_pct(v['realized_20'])}, last {v['year_bars']} "
        f"{_pct(v['realized_year'])}; past 95% EWMA bands were exceeded on "
        f"{_pct(v['band_breach'])} of {v['band_n']} sessions (5% if calibrated).",
        "calc:volatility",
        at,
    )
    if _vol_model_items(pack, df, ppy, at, inst):
        return
    g = v["garch"]
    if g["ok"]:
        gh = v["garch_h"]
        half = np.log(0.5) / np.log(g["persistence"])
        pack.add(
            "Q",
            f"GARCH(1,1) fit on the last {g['n']} returns: alpha {_f(g['alpha'], 3)}, beta "
            f"{_f(g['beta'], 3)}, persistence {_f(g['persistence'], 3)} (shock half-life "
            f"{_f(half, 3)} sessions); forecast sigma 1-session {_pct(gh[1])}, 5-session "
            f"{_pct(gh[5])}, 20-session {_pct(gh[20])}; long-run per-session sigma "
            f"{_pct(float(np.sqrt(g['long_run_var'])))}.",
            "calc:volatility",
            at,
        )
    else:
        pack.missing.append(f"GARCH(1,1) not reported: {g['reason']}.")


def _vol_model_items(pack: EvidencePack, df, ppy, at, inst: Instrument | None) -> bool:
    """Out-of-sample model comparison (EWMA, GARCH, GJR, EGARCH, HAR); False when too short."""
    from app.quant import volforecast as vf

    limits = bool(inst) and has_price_limits(inst)
    ev = vf.evaluate(df, price_limits=limits)
    if not ev["available"]:
        return False
    ms = ev["models"]
    parts = []
    for k in ("ewma", "garch", "gjr", "egarch", "har"):
        m = ms.get(k, {})
        if m.get("status") != "ok":
            continue
        dm = m.get("vs_ewma")
        p = f", DM p {_f(dm['p'], 2)}" if dm and dm.get("p") is not None else ""
        parts.append(f"{k.upper()} {_f(m['qlike'], 4)}{p}")
    pref = ev["preferred"]
    ts = vf.term_structure(df, [21], ppy, price_limits=limits)
    fc = ""
    if ts.get("available") and ppy:
        h = ts["horizons"][0]
        sig = (h.get(pref) or h["ewma"])["sigma_annual"]
        real = ts["realized_1y_daily_pct"] / 100 * np.sqrt(ppy)
        fc = (f" 21-session forecast (preferred) {_pct(sig)} annualized vs realized last year "
              f"{_pct(real)}.")  # fmt: skip
    q = ev["data_quality"]
    dq = ""
    if q["excluded"]:
        dq = (f" {len(q['excluded'])} returns beyond any daily price band excluded as data breaks "
              f"(latest {q['excluded'][-1]['date'][:10]}).")  # fmt: skip
    if q.get("locked_share"):
        dq += (f" {_pct(q['locked_share'])} of recent sessions were limit-locked (variance "
               "understated).")  # fmt: skip
    pack.add(
        "Q",
        f"Volatility models out of sample ({ev['oos']} daily returns from {ev['oos_start'][:10]}, "
        f"refit every {ev['refit_every']}; mean QLIKE vs squared returns, lower is better): "
        f"{'; '.join(parts)}. Preferred: {vf.LABELS[pref]} ({ev['preferred_reason']}).{fc}{dq}",
        "calc:volforecast",
        at,
    )
    return True


def _bp(x: float) -> str:
    """Small fractions (funding, basis) in basis points."""
    return f"{x * 1e4:.2f} bp"


def _perp_items(session: Session, pack: EvidencePack, inst: Instrument) -> None:
    """Funding, mark/index and basis of a KuCoin perpetual, from stored data only."""
    from app.derivatives import perpetuals as pp

    r = pp.report(session, inst)
    f = r["funding"]
    if not f["available"]:
        pack.missing.append(
            "Perpetual funding: no history stored (sync it on the instrument page)."
        )
        return
    w = {x["days"]: x for x in f["windows"]}
    ann = ", ".join(f"{d}d {_pct(w[d]['annualized'])}" for d in (7, 30, 90, 365)
                    if w[d]["annualized"] is not None)  # fmt: skip
    text = (f"Perpetual funding ({f['n']} settlements every {_f(f['interval_hours'], 3)}h since "
            f"{f['first'][:10]}; positive = longs pay): last {_bp(f['last']['rate'])}; "
            f"annualized {ann}; positive in {_pct(w[90]['positive_share'])} of the last 90 "
            "days.")  # fmt: skip
    lt = r.get("latest")
    if lt and lt.get("premium_mark_vs_index") is not None:
        text += f" Mark vs index {_bp(lt['premium_mark_vs_index'])} at {lt['ts'][:16]}."
    b = r["basis"]
    if b.get("available"):
        text += (f" Daily basis vs {b['spot']}: last {_bp(b['last']['basis'])}, 90-day mean "
                 f"{_bp(b['mean_90'])}{' (stale)' if b.get('stale') else ''}.")  # fmt: skip
    pack.add("Q", text + " Past funding is not a forecast.", "calc:funding", f["last"]["ts"])


_TS_CACHE: dict[tuple, dict] = {}


def _timeseries_items(pack: EvidencePack, df, inst: Instrument, at) -> None:
    """Stationarity, breaks and ARIMA vs random walk (cached per instrument and last bar)."""
    from app.quant import timeseries as ts

    key = (inst.id, str(df.index[-1]), len(df))
    limits = has_price_limits(inst)
    if key not in _TS_CACHE:
        close, _ = ts.clean_close(df, limits)
        _TS_CACHE.clear()  # one instrument at a time is enough
        _TS_CACHE[key] = ts.report(close)
    r = _TS_CACHE[key]
    if not r["available"]:
        pack.missing.append(f"Time-series diagnostics: {r['reason']}.")
        return
    st, br, a = r["stationarity"], r["breaks"], r["arima"]
    lp, lr = st["log_price"], st["log_returns"]
    reg = br["variance_regimes"]
    k = lp["kpss"]
    kp = (
        (("<= " if k["p"] <= 0.01 else ">= ") + _f(k["p"], 2))
        if k["p_at_table_bound"]
        else (_f(k["p"], 3))
    )
    clean = ", data breaks excluded" if limits else ""
    text = (f"Time-series diagnostics ({r['n']} closes{clean}): log price "
            f"{lp['verdict']} (ADF p {_f(lp['adf']['p'], 3)}, KPSS p {kp}); "
            f"returns {lr['verdict']}; mean stable by CUSUM (p {_f(br['cusum_mean']['p'], 2)}); "
            f"{len(reg)} variance regime(s), latest from {reg[-1]['start'][:10]} with daily sd "
            f"{_pct(reg[-1]['sd'])}.")  # fmt: skip
    if a.get("available"):
        d = a["direction"]
        dirn = (f"direction {d['hits']}/{d['n']} (p {_f(d['p'], 3)})" if d["informative"]
                else "constant forecast (direction not informative)")  # fmt: skip
        text += (f" ARIMA({a['order'][0]},0,{a['order'][2]}) vs random walk over the last "
                 f"{a['oos']} returns: out-of-sample R2 {_pct(a['r2_oos'])}, DM p "
                 f"{_f(a['dm_vs_random_walk']['p'], 3)}, {dirn}; gross of trading "
                 "costs.")  # fmt: skip
    pack.add("Q", text, "calc:timeseries", at)


def _paper_book_items(session: Session, pack: EvidencePack, inst: Instrument) -> None:
    """Risk of the open paper book in this instrument's currency, if there is one."""
    from app.models import PaperPosition
    from app.portfolio import holdings
    from app.portfolio.data import PortfolioError

    ccy = (inst.quote_currency or "").upper()
    rows = list(session.scalars(select(PaperPosition).where(
        PaperPosition.status.in_(("pending", "open")), PaperPosition.currency == ccy)))  # fmt: skip
    if not rows:
        return
    sign = {"long": 1, "short": -1}
    book = [{"instrument_id": p.instrument_id, "qty": sign[p.direction] * p.quantity}
            for p in rows]  # fmt: skip
    try:
        r = holdings.analyze(session, book, ccy)
    except PortfolioError as exc:
        pack.missing.append(f"Paper book risk: {exc}.")
        return
    sc, top = r["scenarios"], r["concentration"][0]
    mine = next((c for c in r["concentration"] if c["factor"] == inst.symbol), None)
    text = (f"Paper book ({len(rows)} open/pending positions in {ccy}): value "
            f"{_f(r['total_value'], 6)}; largest name {top['factor']} "
            f"{_pct(top['share_of_gross'])} of exposure")  # fmt: skip
    if mine and mine is not top:
        text += f"; this instrument {_pct(mine['share_of_gross'])}"
    if sc["available"]:
        per = "week" if sc["frequency"] == "weekly" else "day"
        text += (f"; 99% one-{per} VaR {_f(sc['var'], 6)} and ES {_f(sc['es'], 6)} {ccy} "
                 f"(historical full repricing, {sc['periods']} periods).")  # fmt: skip
    else:
        text += f"; VaR unavailable ({sc['reason']})."
    pack.add("Q", text, "calc:paperbook", datetime.now(UTC).isoformat())


def _cross_refs(inst: Instrument) -> list[tuple[str, list[str], tuple[str, ...]]]:
    """Per-market reference series: (label, venue codes, candidate external ids in order of
    preference; the first with stored daily bars is used). Driven by venue/instrument metadata."""
    kind = registry.VENUES[inst.venue.code].kind if inst.venue.code in registry.VENUES else ""
    codes = lambda k: [c for c, v in registry.VENUES.items() if v.kind == k]  # noqa: E731
    refs = []
    if kind == "tsetmc":
        refs.append(("TEDPIX (TSE all-share index)", codes("tsetmc"), (TEDPIX,)))
    elif inst.asset_class == AssetClass.CRYPTO:
        refs.append(("BTC/USDT (KuCoin spot)", ["kucoin"], ("BTC-USDT",)))
    elif (b := BENCHMARKS.get(inst.venue.code)) and (not b[2] or inst.asset_class in b[2]):
        refs.append((b[1], [b[0]], (b[1],)))
    if inst.quote_currency == "IRR":
        refs += [
            ("free-market USD/IRR", ["tgju"], ("price_dollar_rl",)),
            ("Tehran gold", ["tgju"], ("geram18", "sekee")),
        ]
    return refs


def _cross_items(session: Session, pack: EvidencePack, inst: Instrument, df, at) -> None:
    refs = _cross_refs(inst)
    if not refs:
        pack.notes.append("No cross-asset reference series are defined for this market.")
    for label, codes, exts in refs:
        found = [
            session.scalar(
                select(Instrument)
                .join(Venue)
                .where(Venue.code.in_(codes), Instrument.external_id == e)
            )  # fmt: skip
            for e in exts
        ]
        if any(f is not None and f.id == inst.id for f in found):
            continue  # the instrument is its own reference
        series = (load_series(session, f, Timeframe.D1, adjusted=_adjust(f, Timeframe.D1))
                  for f in found if f is not None)  # fmt: skip
        other = next((ls for ls in series if ls.rows), None)
        if other is None:
            pack.missing.append(f"Cross-asset: no daily {label} series stored; no beta to it.")
            continue
        d, w = (qs.aligned_beta(df["close"], other.frame()["close"], s) for s in (1, 5))
        if d["beta"] is None:
            pack.missing.append(f"Cross-asset: only {d['n']} aligned daily returns with {label}.")
            continue
        text = (
            f"Cross-asset vs {other.instrument.symbol} ({other.instrument.venue.code}), "
            f"{d['dates']} common dates from {d['start']}: daily log-return beta "
            f"{_f(d['beta'], 3)}, correlation {_f(d['corr'], 3)} (n={d['n']})"
        )
        if w["beta"] is not None:
            text += (
                f"; 5-session non-overlapping beta {_f(w['beta'], 3)}, correlation "
                f"{_f(w['corr'], 3)} (n={w['n']})"
            )
        pack.add("Q", text, "calc:cross-asset", at)
    if any(e.source == "calc:cross-asset" for e in pack.items):
        pack.notes.append(
            "Cross-asset betas use the last 500 common dates; non-synchronous closes and "
            "untraded days understate daily correlation."
        )


# ---------- technical ----------


def _zone_text(z: dict) -> str:
    react = (f"mean reaction {z['reaction_atr_mean']:+.2f} ATR (n={z['reactions_measured']})"
             if z["reaction_atr_mean"] is not None else "no measurable reaction")  # fmt: skip
    return (
        f"{z['side']} zone {_f(z['low'], 6)}-{_f(z['high'], 6)} ({z['distance_atr']:+.1f} ATR, "
        f"{z['distance_pct']:+.1f}% from close): {', '.join(z['sources'][:4])}; "
        f"{z['independent_families']} independent source famil"
        f"{'y' if z['independent_families'] == 1 else 'ies'}; {z['touches']} touches in the "
        f"lookback, {react}, breaks {z['breaks_up']} up / {z['breaks_down']} down, retests "
        f"{z['retests_held']} held / {z['retests_failed']} failed; "
        f"invalidation: {z['invalidation']}"
    )


def _structure_items(pack: EvidencePack, r: dict, tf: str, src: str, at, brief: bool) -> None:
    """Regime, swing structure, nearest zones and oscillator readings (all computed). Brief
    (secondary timeframes): the nearest zone per side and no oscillator line, to bound size."""
    g = r["regime"]
    f = g["features"]
    trans = g["transition"]
    pack.add(
        "T",
        f"[{tf}] regime (rule labels, not probabilities): trend {g['trend']} (ADX "
        f"{_f(f['adx'], 3)}, efficiency {_f(f['efficiency_ratio'], 2)}); volatility "
        f"{g['volatility']} (bandwidth percentile {_f(f['bandwidth_percentile'], 3)}, realized-vol "
        f"percentile {_f(f['realized_vol_percentile'], 3)}); returns: {g['serial_dependence']} "
        f"(lag-1 autocorrelation {_f(f['return_autocorr_lag1'], 2)}); liquidity: {g['liquidity']}"
        + (f"; changed from {trans['from']} on {trans['last_change'][:10]}" if trans else ""),
        src,
        at,
    )
    s = r["structure"]
    sw = "; ".join(
        f"{w['kind']} {_f(w['price'], 6)} {w['ts'][:10]}" + (f" {w['label']}" if w["label"] else "")
        for w in s["swings"][-4:]
    )
    brk = s["breaks"][-1] if s["breaks"] else None
    prov = "; ".join(f"provisional {w['kind']} {_f(w['price'], 6)} ({w['ts'][:10]}, not yet "
                     "confirmed)" for w in s["provisional"])  # fmt: skip
    pack.add(
        "T",
        f"[{tf}] structure (confirmed swings, pivot k={s['pivot_k']}): {s['state']}; last swings "
        f"{sw or 'none'}"
        + (
            f"; last break {brk['event']} {brk['direction']} through {_f(brk['level'], 6)} on "
            f"{brk['ts'][:10]}"
            if brk
            else "; no structure break yet"
        )  # fmt: skip
        + (f"; {prov}" if prov else ""),
        src,
        at,
    )
    zs = r["zones"]
    pick = [z for z in zs if z["side"] == "inside"]
    for side in ("support", "resistance"):
        near = sorted((z for z in zs if z["side"] == side), key=lambda z: abs(z["distance_atr"]))
        pick += near[: 1 if brief else 2]
    for z in pick:
        pack.add("T", f"[{tf}] {_zone_text(z)}", src, at)
    for side, word in (("resistance", "above"), ("support", "below")):
        if not any(z["side"] == side and "swing structure" in z["families"] for z in zs):
            pack.add(
                "T",
                f"[{tf}] no confirmed swing {side} {word} the close among recent pivots "
                "(the price is outside the recent swing range)",
                src,
                at,
            )
    if brief:
        return
    lib = {x["name"]: x["value"] for x in r["indicator_library"]}
    osc = ", ".join(
        f"{n} {_f(lib.get(n), 3)}"
        for n in ("Stochastic %K", "Williams %R", "CCI", "Ultimate oscillator", "StochRSI %K")
    )
    mom = ", ".join(f"{n} {_f(lib.get(n), 3)}" for n in ("PPO", "TSI", "TRIX"))
    pack.add(
        "T",
        f"[{tf}] range-position oscillators (one correlated family, not independent "
        f"confirmations; extremes are not reversal signals by themselves): {osc}; momentum "
        f"family: {mom}",
        src,
        at,
    )


def _volume_items(pack: EvidencePack, r: dict, tf: str, src: str, at) -> None:
    """Volume flow, VWAP, estimated volume profile and tradability (primary timeframe)."""
    lib = {x["name"]: x["value"] for x in r["indicator_library"]}
    if lib.get("CMF") is not None:
        flow = ", ".join(
            f"{n} {_f(lib.get(n), 3)}"
            for n in ("CMF", "MFI", "Up-volume share", "Volume oscillator", "OBV 20-bar change")
        )
        pack.add("T", f"[{tf}] volume flow (one correlated family): {flow}", src, at)
    vw = r["vwap"]
    if vw["availability"] == "available":
        parts = []
        lines = [ln for ln in vw["lines"] if ln["available"]][:3]  # bounded for the LLM
        for n, ln in enumerate(lines):
            ev = "; ".join(f"{e['event']} {e['ts'][:10]}" for e in ln["events"][-1:])
            known = f", known from {ln['known_from'][:10]}" if ln["known_from"] else ""
            band = (f"; +-1sd {_f(ln['bands']['-1sd'], 6)}-{_f(ln['bands']['+1sd'], 6)}"
                    if n == 0 else "")  # fmt: skip
            parts.append(
                f"{ln['anchor']} VWAP {_f(ln['vwap'], 6)} ({ln['position']}, "
                f"{_f(ln['close_vs_vwap_atr'], 2)} ATR{band}{known})"
                + (f" last event: {ev}" if ev else "")
            )
        pack.add("T", f"[{tf}] VWAP ({vw['price_basis']}): " + "; ".join(parts), src, at)
    else:
        pack.missing.append(f"{tf}: VWAP unavailable ({vw.get('reason')})")
    vp = r["volume_profile"]
    if vp["availability"] == "available":
        prof = "; ".join(
            f"{p['profile']}: POC {_f(p['poc'], 6)}, value area {_f(p['val'], 6)}-{_f(p['vah'], 6)}"
            for p in vp["profiles"]
            if not p["developing"]
        )
        pack.add(
            "T",
            f"[{tf}] volume profile, ESTIMATED from bars (not exchange volume-at-price"
            + (", coarse on daily bars" if vp["coarse"] else "")
            + f"): {prof}; vs prior period: {vp['acceptance_vs_prior'] or 'n/a'}",
            src,
            at,
        )
    t = r["tradability"]
    ccy = t["currency"]
    parts = []
    if t.get("avg_traded_value_20") is not None:
        parts.append(
            f"avg traded value (20) {_f(t['avg_traded_value_20'], 4)} {ccy}, median (60) "
            f"{_f(t['median_traded_value_60'], 4)}, trend x{_f(t['traded_value_trend'], 3)}; "
            f"capacity at {t['participation']:.0%} participation "
            f"{_f(t['capacity_per_bar'], 4)} {ccy} per bar"
        )
    g = t["gaps"]
    if g["share_ge_threshold"] is not None:
        parts.append(
            f"gaps >= {g['threshold_atr']} ATR on {_pct(g['share_ge_threshold'])} of the last "
            f"{g['bars']} bars (largest {_f(g['max_atr'], 3)} ATR)"
        )
    if t.get("price_limits"):
        parts.append(f"price limit: {t['price_limits']['current']}")
    if t["missing_sessions_recent"]:
        parts.append(f"{t['missing_sessions_recent']} missing sessions in the last 250")
    verdict = {True: "no blocking condition", False: "NOT tradable now", None: "not assessable"}
    reasons = f" ({'; '.join(t['blocking_reasons'])})" if t["blocking_reasons"] else ""
    pack.add(
        "T",
        f"[{tf}] tradability: {verdict[t['tradable']]}{reasons}; "
        + "; ".join(parts)
        + "; spread, depth and market impact unavailable (no quotes or order book); costs are "
        "assumptions",
        src,
        at,
    )
    pack.missing.append(
        "Order flow (spread, depth, imbalance, trade classification, cumulative delta): "
        "UNAVAILABLE, no trade or order-book data."
    )


def _finding_text(f: dict) -> str:
    when = f"confirmed {f['confirmed_at'][:10]}" if f["confirmed_at"] else (
        f"detected {(f['detected_at'] or '')[:10]}")  # fmt: skip
    pts = ", ".join(f"{p['label']} {_f(p['price'], 6)}" for p in f["points"][:5])
    return (f"{f['name']} [{f['status']}, {when}]: {pts}"
            + (f"; invalidation: {f['invalidation']}" if f["invalidation"] else ""))  # fmt: skip


def _pattern_items(pack: EvidencePack, r: dict, tf: str, src: str, at) -> None:
    """Chart/candle patterns, divergence, gaps and Fibonacci confluence (primary timeframe).
    Pattern names are rule detections, not proof of predictive value (validated in TA-6)."""
    mods = {m["module"]: m["findings"] for m in r["modules"]}
    charts = [f for f in mods.get("chart_patterns", []) if f["status"] != "failed"][:2]
    if charts:
        pack.add("T", f"[{tf}] chart patterns (rule detections from confirmed swings, "
                 "alternatives kept, predictive value not validated): "
                 + " | ".join(_finding_text(f) for f in charts), src, at)  # fmt: skip
    candles = [f for f in mods.get("candles", []) if f["direction"] != "neutral"
               and f["status"] in ("confirmed", "provisional")][-3:]  # fmt: skip
    if candles:
        pack.add("T", f"[{tf}] candlestick patterns (last {len(candles)}, geometry rules, not "
                 "predictive by themselves): " + " | ".join(_finding_text(f) for f in candles),
                 src, at)  # fmt: skip
    recent_div = current().divergence_max_bars
    for f in mods.get("divergence", []):
        d = f["details"]
        if d["bars_ago"] > recent_div:
            continue
        inds = ", ".join(d["indicators"])
        pack.add("T", f"[{tf}] {_finding_text(f)}; indicators: {inds} "
                 f"({d['independent_families']} independent famil"
                 f"{'y' if d['independent_families'] == 1 else 'ies'})", src, at)  # fmt: skip
    g = r["gaps"]
    if g and g["summary"]["gaps_last_250"]:
        sm = g["summary"]
        last = g["recent"][-1]
        pack.add("T", f"[{tf}] gaps: {sm['gaps_last_250']} in the last 250 bars, "
                 f"{_pct(sm['filled_within_hold_share'])} filled quickly; stop gap exposure "
                 f"{_pct(sm['stop_gap_exposure'])} of bars; latest {last['direction']} "
                 f"{_f(last['size_atr'], 2)} ATR on {last['ts'][:10]} ({last['context']}, "
                 f"{last['state']}, type hypothesis: {last['hypothesis']})", src, at)  # fmt: skip
    fib = r["fibonacci"]
    for leg in (fib or {}).get("legs", []):  # the first leg with zone confluence only
        conf = [lv for lv in leg["levels"] if lv["confluence"]][:3]
        if leg["leg"] == "previous leg" or not conf:
            continue
        lv_txt = "; ".join(f"{lv['kind']} {lv['ratio']:g} = {_f(lv['price'], 6)} (with "
                           f"{', '.join(lv['confluence'][:2])})" for lv in conf)  # fmt: skip
        pack.add("T", f"[{tf}] Fibonacci {leg['leg']} {_f(leg['from']['price'], 6)} -> "
                 f"{_f(leg['to']['price'], 6)} (confirmed swings), levels with zone confluence "
                 f"only: {lv_txt}", src, at)  # fmt: skip
        break
    pack.missing.append("Breadth divergence: unavailable (no market breadth data).")


def _advanced_items(pack: EvidencePack, r: dict, tf: str, src: str, at) -> None:
    """Elliott candidates, cycles/seasonality and relative strength (primary timeframe)."""
    mods = {m["module"]: m for m in r["modules"]}
    ew = r.get("elliott") or {}
    if ew.get("availability") == "available":
        live = [f for f in mods["elliott"]["findings"] if f["status"] != "failed"][:1]
        txt = " | ".join(
            f"{_finding_text(f)}; guidelines met {f['details']['guidelines_met']} (degree "
            f"{f['details']['degree']})" for f in live
        )  # fmt: skip
        pack.add(
            "T",
            f"[{tf}] Elliott Wave (candidate counts from confirmed swings, NOT "
            f"validated): {ew['summary']}" + (f"; latest: {txt}" if txt else ""),
            src,
            at,
        )
    else:
        pack.missing.append(f"{tf}: Elliott Wave {ew.get('availability')}: {ew.get('reason')}")
    c = r.get("cycles") or {}
    if c:
        ac = c["autocorrelation"]
        cy = c["cycle"]
        eff = [f"{name} {e['group']}" for name, sg in c["seasonality"].items()
               for e in sg["effects"]]  # fmt: skip
        dom = cy["dominant"]
        parts = [
            (f"return autocorrelation: significant lags {ac['significant_lags'] or 'none'} "
             f"(Ljung-Box p {_f(ac['ljung_box_p'], 2)})") if ac.get("available")
            else "autocorrelation: too few returns",
            (f"dominant period {_f(dom['period'], 3)} bars "
             f"({'stable in both halves' if cy['stable'] else 'NOT stable out of sample'})")
            if dom else "no dominant period",
            "seasonal effects surviving Bonferroni and the second half: "
            + (", ".join(eff) if eff else "none"),
        ]  # fmt: skip
        legs = c["durations"]["swing_legs"]
        if legs.get("up") and legs.get("down"):
            parts.append(f"median swing leg {_f(legs['up']['median'], 3)} bars up / "
                         f"{_f(legs['down']['median'], 3)} down")  # fmt: skip
        pack.add("T", f"[{tf}] cycles and seasonality (describe the past): " + "; ".join(parts),
                 src, at)  # fmt: skip
    rel = r.get("relative") or {}
    if rel.get("availability") == "available":
        m = rel["relative_momentum_pct"]
        pack.add("T", f"[{tf}] relative strength vs {rel['benchmark']}: {rel['leadership']} "
                 f"(ratio {rel['ratio_vs_sma50']} its 50-bar average; 20/60/120-bar "
                 f"{_f(m['20'], 3)}% / {_f(m['60'], 3)}% / {_f(m['120'], 3)}%); beta "
                 f"{_f(rel['beta'], 3)}, downside beta {_f(rel['downside_beta'], 3)}, "
                 f"volatility ratio {_f(rel['vol_ratio_60'], 3)}; correlation 60 bars "
                 f"{_f(rel['correlation_last_60'], 2)} vs {_f(rel['correlation_prior'], 2)} before "
                 f"(p {_f(rel['correlation_change_p'], 2)}); benchmark trend "
                 f"{rel['benchmark_trend']} ({rel['cross_asset']})", src, at)  # fmt: skip
    pack.missing.append("Market breadth and sector/peer comparison: unavailable (no full-universe "
                        "or sector data).")  # fmt: skip


def _setup_items(pack: EvidencePack, r: dict, tf: str, src: str, at) -> None:
    """Validation labels per signal family, confluence and current setups (primary timeframe)."""
    v, c = r.get("validation") or {}, r.get("confluence")
    conf = ""
    if c:
        g = ", ".join(f"{x['group']} {x['vote']}" for x in c["groups"])
        conf = f". Family-group agreement (not a probability): {g}"
    if v.get("availability") == "available":
        by: dict[str, list[str]] = {}
        for x in v["results"]:
            name = f"{x['family'].replace('_', ' ')} {x['direction']}"
            if x["label"] in ("demonstrated", "weak"):
                small = ", small sample" if x["n"] < current().validation_min_n else ""
                name += (f" (n {x['n']}{small}, net {_pct(x['net_mean'])}/trade, p "
                         f"{_f(x['p'], 2)}, Holm {_f(x['p_holm'], 2)})")  # fmt: skip
            by.setdefault(x["label"], []).append(name)
        parts = [f"{k} " + ("; ".join(by.get(k, [])) or "none") for k in ("demonstrated", "weak")]
        parts += [f"{k} {len(by[k])}" for k in ("none", "insufficient") if by.get(k)]
        pack.context["validation"] = {
            f"{x['family'].replace('_', ' ')} {x['direction']}": x["label"] for x in v["results"]
        }
        look = "passed" if v["lookahead"].get("identical") else "not run"
        hz = v["horizon_bars"]
        pack.add("T", f"[{tf}] event study per signal family (next open to close {hz} bars "
                 f"later, net of preset costs; Holm over {v['tests']}; look-ahead {look}): "
                 + "; ".join(parts) + conf, src, at)  # fmt: skip
    else:
        pack.missing.append(f"{tf}: setup validation {v.get('availability')}: {v.get('reason')}")
    mods = {m["module"]: m["findings"] for m in r["modules"]}
    live = [f for f in mods.get("setups", []) if f["status"] != "failed"][:2]
    pack.context["setups"] = {f["name"]: f["details"]["validation"]["label"] for f in live}
    if live:
        txt = " | ".join(
            f"{f['name']} (signal {f['detected_at'][:10]}; invalidation "
            f"{_f(f['invalidation_price'], 6)}; RR after costs "
            f"{_f(f['details']['reward_to_risk_after_costs'], 2)}; validation "
            f"{f['details']['validation']['label']}; families for/against "
            f"{len(f['details']['supporting'])}/{len(f['details']['contradicting'])})"
            for f in live
        )  # fmt: skip
        pack.add("T", f"[{tf}] candidate setups (rules; no fill or size assumed): {txt}",
                 src, at)  # fmt: skip


# Priority of technical items (higher = kept longer), by what the statement is about. Items of
# secondary timeframes rank TF_PENALTY lower; ESSENTIAL items are never dropped.
TECH_BUDGET = 11_500  # serialized pack body, chars: keeps the whole prompt under ~14k
TF_PENALTY = 2
ESSENTIAL = 10
_RANKS = [  # matched at the start of the statement, after its "[tf] " tag
    (r"data quality|last close|trend: |event study|candidate setups", 10),
    (r"momentum: |tradability", 9),
    (r"structure \(|regime \(|ATR\(14\) [\d.e+-]+ \(|inside zone", 8),
    (r"Empirical|Locked sessions|Single-quote sessions", 7),
    (r"(support|resistance) zone|ATR\(14\) reference|relative strength|SMA20", 6),
    (
        r"VWAP|volume profile|volume flow|chart patterns|range-position|\w+ \w+ divergence"
        r"|\w+ breakout through",
        5,
    ),
    (r"Fibonacci|gaps: |candlestick|cycles|relative volume|avg traded value", 4),
    (r"Elliott", 3),
]


def _rank(statement: str, primary: str) -> int:
    text = re.sub(r"^\[\w+\] ", "", statement)
    base = next((r for pat, r in _RANKS if re.match(pat, text)), 5)
    if base >= ESSENTIAL or statement.startswith(f"[{primary}]"):
        return base
    return base - TF_PENALTY


def bound(pack: EvidencePack, primary: str, budget: int = TECH_BUDGET) -> None:
    """Drop the lowest-ranked items (latest first within a rank) until the pack fits the budget,
    record what was left out, and renumber the ids. Essential items always stay."""
    if pack.size() <= budget:
        return
    order = sorted(
        (i for i, e in enumerate(pack.items) if _rank(e.statement, primary) < ESSENTIAL),
        key=lambda i: (_rank(pack.items[i].statement, primary), -i),
    )
    size, dropped = pack.size(), set()
    for i in order:
        if size <= budget:
            break
        e = pack.items[i]
        size -= len(json.dumps({"id": e.id, "fact": e.statement, "source": e.source,
                                "as_of": e.as_of}, ensure_ascii=False)) + 2  # fmt: skip
        dropped.add(i)
    by_tf: dict[str, int] = {}
    for i in dropped:
        tag = re.match(r"\[(\w+)\]", pack.items[i].statement)
        by_tf[tag.group(1) if tag else "other"] = by_tf.get(tag.group(1) if tag else "other", 0) + 1
    prefix = pack.items[0].id.rstrip("0123456789")
    pack.items = [e for i, e in enumerate(pack.items) if i not in dropped]
    for n, e in enumerate(pack.items, 1):
        e.id = f"{prefix}{n}"
    detail = ", ".join(f"[{k}] {v}" for k, v in sorted(by_tf.items()))
    pack.missing.append(f"Omitted for length: {len(dropped)} lower-priority technical items "
                        f"({detail}); they are shown in the app's technical report.")  # fmt: skip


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
        dq = r["data_quality"]
        detail = "; ".join(i["message"] for i in dq["issues"] if i["severity"] != "info")
        pack.add("T", f"[{tf.value}] data quality: {dq['state'].upper()}"
                 + (f" ({detail})" if detail else ""), src, at)  # fmt: skip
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
        _structure_items(pack, r, tf.value, src, at, brief=tf != tfs[0])
        if tf == tfs[0]:
            _volume_items(pack, r, tf.value, src, at)
            _pattern_items(pack, r, tf.value, src, at)
            _advanced_items(pack, r, tf.value, src, at)
            _setup_items(pack, r, tf.value, src, at)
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
        richer = tf == tfs[0] and (r.get("relative") or {}).get("availability") == "available"
        if rs and rs.get("benchmark") and not richer:  # the relative item covers it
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
        if tf == Timeframe.D1:
            df = ls.frame()
            _hit_rate_items(pack, "T", inst, df, annualization(ls, df), src, at, "[1d] ")
            _lock_items(pack, "T", inst, df, at, "[1d] ", full=False)
        pack.notes += [f"[{tf.value}] {w}" for w in r["warnings"]]
    pack.notes += [f"Source: {n}" for n in load_series(session, inst, tfs[0]).notes]
    bound(pack, tfs[0].value)
    return pack


# ---------- quantitative ----------

STRATEGY_SET = [("sma_cross", {"fast": 50, "slow": 200}), ("donchian", {}), ("rsi_reversion", {})]


def quant_pack(session: Session, inst: Instrument) -> EvidencePack:
    pack = EvidencePack("quantitative", instrument_info(inst), datetime.now(UTC).isoformat())
    tf = Timeframe.D1 if Timeframe.D1 in _timeframes(session, inst) else None
    if tf is None:
        pack.missing.append("No daily bars stored: statistics and backtests need daily history.")
        _option_items(session, pack, inst)
        return pack
    ls = load_series(session, inst, tf, adjusted=_adjust(inst, tf))
    df = ls.frame()
    if len(df) < 100:
        pack.missing.append(
            f"Only {len(df)} daily bars: too few for return statistics, similar-state studies, "
            "hit rates, volatility forecasts, locked-session and cross-asset statistics, or "
            "backtests (need >= 100)."
        )
        _option_items(session, pack, inst)
        return pack
    ppy, at, src = annualization(ls, df), df.index[-1].isoformat(), "calc:stats 1d"
    bad = df["close"].iloc[:0]
    if has_price_limits(inst):  # one rule for every statistic, regime and backtest below
        df, bad = qs.neutralize_breaks(df)
    if len(bad):
        shown = ", ".join(f"{t:%Y-%m-%d} ({v:+.0%})" for t, v in bad.iloc[-12:].items())
        more = f" and {len(bad) - 12} earlier" if len(bad) > 12 else ""
        pack.add(
            "Q",
            f"Data breaks excluded: {len(bad)} close-to-close log moves beyond "
            f"±{qs.LIMIT_JUMP:.0%}: {shown}{more}. Statistics, drawdowns and backtests below "
            "exclude them.",
            "calc:data-breaks",
            at,
        )
        pack.notes.append(qs.BREAK_RULE)
    r = qs.simple_returns(df["close"]).drop(bad.index)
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
    _vol_items(pack, df, ppy, at, inst)
    _timeseries_items(pack, df, inst, at)
    _paper_book_items(session, pack, inst)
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
    _conditional_items(pack, df, ppy, cons.skip_locked, at)
    _hit_rate_items(pack, "Q", inst, df, ppy, src, at)
    _lock_items(pack, "Q", inst, df, at)
    _cross_items(session, pack, inst, df, at)
    trials = []  # (name, per-period returns) for the multiple-testing check
    for name, params in STRATEGY_SET:
        res = bt.run_backtest(df, name, params, costs, cons, ppy, with_walk_forward=True)
        m, wf = res.metrics, res.walk_forward or {}
        oos = (wf.get("out_of_sample") or {}).get("sharpe", {}).get("value")
        run = bt.simulate(df, bt.signals(df, name, res.params), costs, cons)
        trials.append((name, run.equity.pct_change().dropna()))
        tr = [t.net_return for t in run.trades if t.exit_ts is not None]
        boot = qs.trade_bootstrap_total(tr)
        pack.add(
            "Q",
            f"Backtest {name} {res.params}: total {_pct(m['total_return'])} vs buy-and-hold "
            f"{_pct(bh.metrics['total_return'])}; Sharpe {_f(m['sharpe']['value'], 3)}; max DD "
            f"{_pct(m['max_drawdown'])}; {m['trades_closed']} trades, win rate "
            f"{_pct(m['win_rate'])}, expectancy/trade {_pct(m['expectancy_per_trade'])}; "
            f"walk-forward OOS Sharpe {_f(oos, 3)} vs in-sample "
            f"{_f(wf.get('mean_in_sample_sharpe'), 3)}; trade-bootstrap 95% CI of the "
            f"compounded closed-trade return {_ci(boot)} (n={len(tr)} trades)"
            + (" (unreliable: few trades)" if len(tr) < qc.MIN_N else ""),
            "calc:backtest",
            at,
        )
        pack.notes += [f"{name}: {w}" for w in res.warnings[2:]]
    _multiple_testing(pack, trials, ppy, at)
    _option_items(session, pack, inst)
    pack.notes.append(
        "Backtests use next-bar execution; results describe the past, not the future."
    )
    return pack


def _option_items(session: Session, pack: EvidencePack, inst: Instrument) -> None:
    """Options on this underlying: a compact chain summary (never the chain itself). For a
    perpetual: its funding and basis instead."""
    from app.derivatives.valuation import chain
    from app.models import InstrumentType

    if inst.instrument_type == InstrumentType.OPTION:
        return
    if inst.instrument_type == InstrumentType.PERPETUAL and inst.venue.code == "kucoin-futures":
        _perp_items(session, pack, inst)
        return
    c = chain(session, inst)
    rows = [x for x in c["contracts"] if x["quotes"]]
    if not rows:
        if c["contracts"]:
            pack.missing.append("Options: contracts listed but no quote snapshot stored.")
        return
    two = sum(1 for x in rows if x["quotes"].get("bid") and x["quotes"].get("ask"))
    par = c["parity"]
    ok = sum(1 for x in par if x["consistent"])
    curve = c["rate_curve"]
    status = ", ".join(f"{k} {v}" for k, v in sorted(c["status_counts"].items()))
    models = ", ".join(sorted({x["model"] for x in c["contracts"] if x.get("model")}))
    # value if American, relative to the quote midpoint (exercise style unverified)
    prem = sorted(
        x["american_premium"] / x["quotes"]["mid"]
        for x in rows
        if x["right"] == "put" and x.get("american_premium") is not None and x["quotes"].get("mid")
    )
    am = (
        f" If American, puts would be worth a median {_pct(prem[len(prem) // 2])} (max "
        f"{_pct(prem[-1])}) of their midpoint more ({len(prem)} puts; calls unaffected at q = 0)."
        if prem
        else ""
    )
    # ATM IV is reported once, by the volatility item, from quality-filtered strikes only
    pack.add("Q", f"Options on this underlying: {len(c['contracts'])} live contracts, {two} with "
             f"two-sided quotes (latest snapshot); valuation status {status} ({models or 'none'}"
             f", exercise style unverified, q = 0 assumed, rate {curve.get('curve')} "
             f"{curve.get('kind')}). Put-call parity within bid/ask and underlying costs: {ok} "
             f"of {len(par)} strikes with two-sided pairs.{am} IVs are model readings of quotes, "
             "not forecasts or executable levels.",
             "calc:options", c["as_of"])  # fmt: skip
    _option_vol_items(session, pack, inst)


def _option_vol_items(session: Session, pack: EvidencePack, inst: Instrument) -> None:
    """Smile, term structure, realized vs implied and IV history, in one line."""
    from app.derivatives.volatility import report

    r = report(session, inst)
    exp = [e for e in r["expiries"] if e["smile"].get("atm_iv")]
    parts = []
    if exp:
        e = exp[0]
        rv = e["realized"]
        parts.append(f"nearest expiry with a usable smile {e['expiry']} ({e['days']}d): ATM IV "
                     f"{_pct(e['smile']['atm_iv'])} ({e['smile']['atm_basis']}, "
                     f"{e['smile']['n']} strikes)")  # fmt: skip
        if rv.get("available"):
            parts.append(f"realized vol over the matching {rv['window_days']} days "
                         f"{_pct(rv['close_to_close'])} close-to-close")  # fmt: skip
        if e["smile"].get("skew_slope") is not None:
            parts.append(f"skew slope dIV/dk {_f(e['smile']['skew_slope'], 3)}")
    svi = {}
    for e in r["expiries"]:
        svi[e["svi"]["status"]] = svi.get(e["svi"]["status"], 0) + 1
    parts.append("SVI fits " + ", ".join(f"{k} {v}" for k, v in sorted(svi.items())))
    ts = r["term_structure"]
    if ts.get("shape"):
        parts.append(f"term structure {ts['shape']} across {ts['n']} expiries")
    st = r["iv_stats"]
    if st.get("available"):
        parts.append(f"close-based IV history ({st['n']} days, varying tenor): rank "
                     f"{_f(st['rank'], 2)}, percentile {_f(st['percentile'], 2)}")  # fmt: skip
    else:
        pack.missing.append(f"Option IV history: {st.get('reason')}")
    pack.add("Q", "Option volatility (strikes need converged bid and ask IVs within 25 vol "
             "points; descriptive, not forecasts): " + "; ".join(parts), "calc:options",
             r["as_of"])  # fmt: skip


def _multiple_testing(pack: EvidencePack, trials, ppy, at) -> None:
    srs = [float(r.mean() / r.std(ddof=1)) if r.std(ddof=1) > 0 else 0.0 for _, r in trials]
    i = int(np.argmax(srs))
    name, r = trials[i]
    d = qs.deflated_sharpe(srs[i], srs, len(r), float(r.skew()), float(r.kurt()) + 3)
    if d is None:
        pack.missing.append("Deflated Sharpe ratio: not computable (too few returns or trials).")
        return
    shown = f"Sharpe {_f(srs[i] * np.sqrt(ppy), 3)}" if ppy else f"per-bar Sharpe {_f(srs[i], 3)}"
    pack.add(
        "Q",
        f"Multiple testing: {d['trials']} strategies were tested on the same history; the best, "
        f"{name}, has {shown}. Probability its true Sharpe is above "
        f"zero: {_pct(d['psr'])} ignoring selection, {_pct(d['dsr'])} after deflating for "
        f"selecting the best of {d['trials']} (deflated Sharpe ratio, T={d['t']} bars). With "
        "only 3 trials the variance across trials is a crude estimate; walk-forward results "
        "already account for the parameter grids.",
        "calc:robustness",
        at,
    )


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
