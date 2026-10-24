"""Volume profile ESTIMATED from OHLCV bars (no source here provides volume-at-price).

Allocation (the approximation, stated in every result): each bar's volume is spread uniformly
over its high-low range across `vp_bins` equal price bins spanning the profile's range, in
proportion to the overlap; a bar with high = low puts all its volume in one bin. Real volume
concentrates unevenly inside bars, so these levels are coarser than exchange volume-at-price,
especially on daily bars.

Levels:
- POC: the bin with the most volume (ties: the one nearest the last close);
- value area: from the POC, add the larger adjacent bin (ties: upper) until `value_area`
  (default 70%) of the volume is covered; VAH/VAL are its edges;
- HVN/LVN: local maxima/minima of the 3-bin smoothed profile, at least `hvn_x` (or at most
  `lvn_x`) times the median of non-empty bins.

Profiles: fixed range (last `level_lookback` bars); for daily charts the prior completed week and
month and the developing (to-date) week and month; for intraday charts the prior and current
session. Acceptance vs the prior period's value area uses closes: two or more consecutive closes
outside = accepted outside; a bar trading outside but closing back inside within the last 5 bars
= rejected.
"""

import numpy as np
import pandas as pd

from app.analysis.config import TechnicalConfig
from app.analysis.findings import iso
from app.analysis.markets import MarketRules

METHOD = ("estimated: each bar's volume spread uniformly over its high-low range; not "
          "exchange volume-at-price")  # fmt: skip


def histogram(df: pd.DataFrame, bins: int) -> tuple[np.ndarray, np.ndarray]:
    """(bin edges, volume per bin) from bars with known volume."""
    d = df[df["volume"].notna()]
    lo, hi = float(d["low"].min()), float(d["high"].max())
    if hi <= lo:
        hi = lo * (1 + 1e-9) + 1e-12
    edges = np.linspace(lo, hi, bins + 1)
    vol = np.zeros(bins)
    width = edges[1] - edges[0]
    for bl, bh, bv in zip(d["low"], d["high"], d["volume"], strict=True):
        if bv <= 0:
            continue
        if bh <= bl:
            vol[min(int((bl - lo) / width), bins - 1)] += bv
            continue
        overlap = np.clip(np.minimum(edges[1:], bh) - np.maximum(edges[:-1], bl), 0, None)
        vol += bv * overlap / (bh - bl)
    return edges, vol


def levels(edges: np.ndarray, vol: np.ndarray, last: float, cfg: TechnicalConfig) -> dict:
    mids = (edges[:-1] + edges[1:]) / 2
    total = vol.sum()
    top = np.flatnonzero(vol == vol.max())
    poc = int(top[np.argmin(np.abs(mids[top] - last))])
    lo_i = hi_i = poc
    covered = vol[poc]
    while covered < cfg.value_area * total and (lo_i > 0 or hi_i < len(vol) - 1):
        up = vol[hi_i + 1] if hi_i < len(vol) - 1 else -1.0
        down = vol[lo_i - 1] if lo_i > 0 else -1.0
        if up >= down:
            hi_i += 1
            covered += up
        else:
            lo_i -= 1
            covered += down
    sm = np.convolve(vol, np.ones(3) / 3, mode="same")
    med = float(np.median(sm[sm > 0])) if (sm > 0).any() else 0.0
    # Strict on the left so a flat plateau yields one node, not one per bin.
    peak = (sm > np.roll(sm, 1)) & (sm >= np.roll(sm, -1))
    trough = (sm < np.roll(sm, 1)) & (sm <= np.roll(sm, -1))
    peak[[0, -1]] = trough[[0, -1]] = False
    hvn = [i for i in np.flatnonzero(peak) if sm[i] >= cfg.hvn_x * med and i != poc]
    lvn = [i for i in np.flatnonzero(trough) if sm[i] <= cfg.lvn_x * med and lo_i < i < hi_i]
    return {
        "poc": float(mids[poc]),
        "vah": float(edges[hi_i + 1]),
        "val": float(edges[lo_i]),
        "value_area_share": float(covered / total) if total else None,
        "hvn": [float(mids[i]) for i in sorted(hvn, key=lambda i: -sm[i])[:3]],
        "lvn": [float(mids[i]) for i in sorted(lvn, key=lambda i: sm[i])[:3]],
        "bin_size": float(edges[1] - edges[0]),
    }


def _profile(df: pd.DataFrame, label: str, last: float, cfg: TechnicalConfig,
             developing: bool = False) -> dict | None:  # fmt: skip
    d = df[df["volume"].notna()]
    if d.empty or d["volume"].sum() <= 0:
        return None
    edges, vol = histogram(d, cfg.vp_bins)
    return {"profile": label, "from": iso(d.index[0]), "to": iso(d.index[-1]), "bars": len(d),
            "developing": developing, **levels(edges, vol, last, cfg)}  # fmt: skip


def acceptance(df: pd.DataFrame, val: float, vah: float, n: int = 5) -> str:
    """Where recent closes sit relative to a value area (closes only, last `n` bars)."""
    c, h, lo = df["close"].iloc[-n:], df["high"].iloc[-n:], df["low"].iloc[-n:]
    above, below = (c > vah).to_numpy(), (c < val).to_numpy()

    def run(flags: np.ndarray) -> int:
        k = 0
        for f in flags[::-1]:
            if not f:
                break
            k += 1
        return k

    if run(above) >= 2:
        return "accepted above value (2+ closes above VAH)"
    if run(below) >= 2:
        return "accepted below value (2+ closes below VAL)"
    inside = (c >= val) & (c <= vah)
    if (inside & (h > vah)).any():
        return "rejected above value (traded above VAH, closed back inside)"
    if (inside & (lo < val)).any():
        return "rejected below value (traded below VAL, closed back inside)"
    if inside.iloc[-1]:
        return "inside value"
    return "outside value (fewer than 2 closes)"


def profile_report(df: pd.DataFrame, timeframe: str, rules: MarketRules,
                   cfg: TechnicalConfig) -> dict:  # fmt: skip
    if not rules.volume_expected or df["volume"].iloc[-cfg.level_lookback :].isna().all():
        return {"availability": "unavailable", "reason": "no volume from this source"}
    last = float(df["close"].iloc[-1])
    out = [_profile(df.iloc[-cfg.level_lookback :], f"last {cfg.level_lookback} bars", last, cfg)]
    idx = df.index
    if timeframe == "1d":
        loc = idx.tz_convert(None)
        for name, per in (
            ("week", loc.to_period(rules.week_anchor)),
            ("month", loc.to_period("M")),
        ):
            keys = pd.unique(per)
            if len(keys) >= 2:
                out.append(_profile(df[per == keys[-2]], f"prior {name}", last, cfg))
            out.append(_profile(df[per == keys[-1]], f"{name} to date", last, cfg, True))
    elif timeframe in ("1h", "4h"):
        day = pd.Index(idx.tz_convert(rules.timezone).date)
        keys = pd.unique(day)
        if len(keys) >= 2:
            out.append(_profile(df[day == keys[-2]], "prior session", last, cfg))
        out.append(_profile(df[day == keys[-1]], "session to date", last, cfg, True))
    profiles = [p for p in out if p]
    prior = next((p for p in profiles if p["profile"].startswith("prior")), None)
    return {
        "availability": "available",
        "method": METHOD,
        "coarse": timeframe == "1d",
        "profiles": profiles,
        "acceptance_vs_prior": acceptance(df, prior["val"], prior["vah"]) if prior else None,
    }


def profile_levels(vp: dict) -> list[tuple[float, str, str]]:
    """POC/VAH/VAL of the fixed-range and prior-period profiles as zone candidates."""
    if vp.get("availability") != "available":
        return []
    out = []
    for p in vp["profiles"]:
        if p["developing"]:
            continue
        for key in ("poc", "vah", "val"):
            out.append((p[key], "volume", f"{p['profile']} {key.upper()} (estimated)"))
    return out
