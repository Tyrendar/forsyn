"""Data-quality assessment of a loaded series: one explicit state plus the issues behind it.

States:
- invalid: the stored data breaks basic rules (ordering, OHLC consistency, non-finite prices);
- insufficient: too few bars for any indicator (`min_bars`);
- degraded: usable, but with issues that affect interpretation (stale data, missing bars,
  recent spikes or stale repeats, many single-price bars, unadjusted corporate actions...);
- valid: none of the above.

Checks report problems; they never repair data. Spike and stale-repeat checks use only bars up
to each flagged bar (trailing windows), except the "bad tick" label, which needs the next bar
and is therefore retrospective.
"""

from dataclasses import asdict, dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from app.analysis.config import TechnicalConfig
from app.analysis.markets import MarketRules
from app.marketdata.series import LoadedSeries, adjustment_mode

State = Literal["valid", "degraded", "insufficient", "invalid"]
Severity = Literal["info", "degrade", "insufficient", "invalid"]
_RANK = {"info": 0, "degrade": 1, "insufficient": 2, "invalid": 3}
_STATE = {0: "valid", 1: "degraded", 2: "insufficient", 3: "invalid"}


@dataclass
class Issue:
    code: str
    severity: Severity
    message: str
    count: int = 0
    examples: list[str] = field(default_factory=list)  # bar timestamps (ISO), most recent last


@dataclass
class DataQuality:
    state: State
    bars: int
    issues: list[Issue] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        bad = [i.message for i in self.issues if i.severity != "info"]
        return self.state + (f": {'; '.join(bad)}" if bad else "")


def _ex(idx: pd.Index, n: int = 3) -> list[str]:
    return [t.isoformat() for t in idx[-n:]]


def price_spikes(df: pd.DataFrame, window: int, z: float) -> tuple[pd.Index, pd.Index]:
    """Bars whose log return is more than `z` robust deviations (median/MAD of the previous
    `window` returns) from the trailing median. Returns (spikes, suspected bad ticks): a bad
    tick is a spike fully reversed on the next bar (retrospective label)."""
    with np.errstate(divide="ignore", invalid="ignore"):  # invalid bars are reported elsewhere
        r = np.log(df["close"] / df["close"].shift(1))
    past = r.shift(1).rolling(window, min_periods=window)
    med = past.median()
    mad = (r.shift(1) - med).abs().rolling(window, min_periods=window).median()
    scale = 1.4826 * mad
    rz = (r - med) / scale.where(scale > 0)
    spike = rz.abs() > z
    nxt = r.shift(-1)
    reverted = spike & (np.sign(nxt) == -np.sign(r)) & (nxt.abs() >= 0.7 * r.abs())
    return df.index[spike.fillna(False).to_numpy()], df.index[reverted.fillna(False).to_numpy()]


def volume_spikes(volume: pd.Series, window: int, x: float) -> pd.Index:
    """Bars with volume above `x` times the median of the previous `window` bars."""
    med = volume.shift(1).rolling(window, min_periods=window).median()
    hit = (volume > x * med) & (med > 0)
    return volume.index[hit.fillna(False).to_numpy()]


def stale_runs(df: pd.DataFrame, run: int) -> pd.Index:
    """Last bar of each run of >= `run` consecutive bars with identical open/high/low/close."""
    same = np.array(df[["open", "high", "low", "close"]].diff().abs().sum(axis=1) == 0)
    same[0] = False
    out, length = [], 1
    for i in range(1, len(same) + 1):
        if i < len(same) and same[i]:
            length += 1
            continue
        if length >= run:
            out.append(i - 1)
        length = 1
    return df.index[out]


def assess(
    ls: LoadedSeries, rules: MarketRules, cfg: TechnicalConfig, df: pd.DataFrame | None = None
) -> DataQuality:
    df = ls.frame() if df is None else df
    issues: list[Issue] = []

    def add(code, sev, msg, idx: pd.Index | None = None, count: int | None = None) -> None:
        n = count if count is not None else (len(idx) if idx is not None else 0)
        issues.append(Issue(code, sev, msg, n, _ex(idx) if idx is not None else []))

    n = len(df)
    if n == 0:
        add("no_bars", "insufficient", "no stored bars")
        return DataQuality("insufficient", 0, issues)

    # Invalid: rules that stored data must satisfy.
    idx = df.index
    if not idx.is_monotonic_increasing or idx.has_duplicates:
        add("ordering", "invalid", "timestamps not strictly increasing")
    px = df[["open", "high", "low", "close"]]
    bad = ~np.isfinite(px).all(axis=1) | (px <= 0).any(axis=1)
    bad |= (df["high"] < px.max(axis=1)) | (df["low"] > px.min(axis=1))
    if bad.any():
        add("ohlc", "invalid", "bars with non-finite, non-positive or inconsistent OHLC",
            idx[bad.to_numpy()])  # fmt: skip
    vol = df["volume"]
    if (vol < 0).any():
        add("volume_negative", "invalid", "negative volume", idx[(vol < 0).to_numpy()])

    if n < cfg.min_bars:
        add("short_history", "insufficient", f"only {n} bars (minimum {cfg.min_bars})")
    for need, what in ((200, "SMA200 / long-horizon context"), (cfg.trend_min_bars, "trend")):
        if cfg.min_bars <= n < need:
            add(f"warmup_{need}", "info", f"{what} needs {need} bars; {n} stored")

    # Freshness and continuity.
    if ls.freshness == "stale":
        add("stale", "degrade", f"data is {ls.bars_behind} expected bar(s) behind")
    elif ls.freshness == "unknown":
        add("freshness_unknown", "info", "freshness unknown: no trading calendar for this market")
    if ls.last_fetch is not None and ls.last_fetch.status == "error":
        add("fetch_error", "degrade", f"last refresh failed: {(ls.last_fetch.error or '')[:120]}")
    # Gaps and uncertain adjustments degrade the series only inside the last `gap_window` bars,
    # the span that current indicators and levels are built from; older ones are reported.
    gap_start = idx[max(0, n - cfg.gap_window)]
    missing = sum(g[1] for g in ls.gaps)
    if missing:
        recent = sum(g[1] for g in ls.gaps if g[0] >= gap_start)
        window = min(n, cfg.gap_window)
        sev = "degrade" if recent / (window + recent) > cfg.max_gap_share else "info"
        basis = "trading calendar" if ls.gap_basis == "calendar" else "24/7 schedule"
        add("missing_bars", sev, f"{missing} expected bar(s) missing ({basis}), {recent} of them "
            f"in the last {window} bars; not interpolated",
            pd.DatetimeIndex([g[0] for g in ls.gaps]), missing)  # fmt: skip
    elif ls.gap_basis == "none":
        add("gaps_unchecked", "info", "missing bars cannot be told from market closures "
            "(no calendar for this timeframe)")  # fmt: skip

    recent_start = idx[max(0, n - cfg.recent_bars)]

    def sev_recent(ix: pd.Index) -> Severity:
        return "degrade" if len(ix) and ix[-1] >= recent_start else "info"

    spikes, ticks = price_spikes(df, cfg.spike_window, cfg.spike_z)
    if not ls.adjusted and ls.applied:  # unadjusted series: corporate actions are expected jumps
        known = {a.ts for a in ls.applied}
        spikes = spikes[[t not in known for t in spikes]]
    if len(spikes):
        add("price_spike", sev_recent(spikes),
            f"returns beyond {cfg.spike_z:g} robust deviations (verify; may be real news)",
            spikes)  # fmt: skip
    if len(ticks):
        add("bad_tick", sev_recent(ticks), "spikes fully reversed on the next bar (suspected "
            "bad ticks; label is retrospective)", ticks)  # fmt: skip
    if vol.notna().any():
        vs = volume_spikes(vol, cfg.spike_window, cfg.volume_spike_x)
        if len(vs):
            add("volume_spike", "info", f"volume above {cfg.volume_spike_x:g}x the trailing "
                "median", vs)  # fmt: skip
        zero = idx[(vol == 0).to_numpy()]
        if len(zero):
            add("zero_volume", sev_recent(zero), "bars with zero volume (no trading or halt)",
                zero)  # fmt: skip
    if rules.volume_expected and vol.iloc[-cfg.recent_bars :].isna().any():
        add("volume_missing", "degrade", "volume missing on recent bars")
    elif not rules.volume_expected:
        add("no_volume_source", "info", "this source provides no volume; volume analysis is "
            "unavailable")  # fmt: skip

    stale = stale_runs(df, cfg.stale_run)
    if len(stale):
        add(
            "stale_repeats",
            sev_recent(stale),
            f"runs of {cfg.stale_run}+ identical bars (possible stale feed)",
            stale,
        )
    tail = df.iloc[-100:]
    flat = tail.index[(tail["high"] == tail["low"]).to_numpy()]
    if len(flat):
        if rules.price_limits.startswith("daily price limits"):
            add("locked_sessions", "info", f"{len(flat)} of the last {len(tail)} bars traded at "
                "one price (likely price-limit queues)", flat)  # fmt: skip
        else:
            sev = "degrade" if len(flat) > cfg.max_flat_share * len(tail) else "info"
            add("single_price_bars", sev, f"{len(flat)} of the last {len(tail)} bars have "
                "high = low; ranges are understated", flat)  # fmt: skip

    # Adjustments and executability.
    mode = adjustment_mode(ls.instrument, ls.venue) if ls.timeframe.value == "1d" else None
    if mode and not ls.adjusted and ls.applied:
        add("unadjusted", "degrade", "unadjusted prices: corporate actions create jumps")
    gaps_adj = [a for a, _, st in ls.classified if st == "data_gap"]
    if gaps_adj:
        recent_adj = any(a.ts >= gap_start for a in gaps_adj)
        add("adjustment_uncertain", "degrade" if recent_adj else "info",
            "possible corporate actions across missing sessions were not applied",
            pd.DatetimeIndex([a.ts for a in gaps_adj]))  # fmt: skip
    unexplained = [a for a, _, st in ls.classified if st == "unexplained"]
    if ls.adjusted and unexplained:
        add("adjustment_unexplained", "info", "adjustments inferred from the exchange reference "
            "price without a matching corporate-action record",
            pd.DatetimeIndex([a.ts for a in unexplained]))  # fmt: skip
    if ls.adjusted and ls.applied:
        add("adjusted_not_executable", "info", "back-adjusted history: past prices are not the "
            "prices that traded")  # fmt: skip
    if not rules.executable:
        add("reference_quotes", "info", "reference quotes, not executable prices")
    if not rules.price_unit:
        add("unit_unknown", "info", "price unit not recorded for this instrument")

    worst = max((_RANK[i.severity] for i in issues), default=0)
    return DataQuality(_STATE[worst], n, issues)
