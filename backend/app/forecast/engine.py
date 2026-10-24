"""Local K-line forecasting with Kronos, plus a walk-forward track record on the same instrument.

A forecast is only as useful as its measured skill, so every forecast comes with the model's
own out-of-sample record on this instrument's history (direction hit rate with a Wilson CI,
error vs a no-change baseline, coverage of its 10-90% band). Everything is computed locally and
deterministically (fixed seeds); nothing here calls an LLM or a remote API except the one-time
weight download from Hugging Face.

Market-agnostic: the only per-market input is the instrument's own bar timestamps, used to lay
out future session dates on the weekdays the market actually trades.
"""

import importlib.util
import math
import threading
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Protocol

import numpy as np
import pandas as pd

FEATURES = ["open", "high", "low", "close", "volume", "amount"]


@dataclass(frozen=True)
class ForecastConfig:
    model_id: str = "NeoQuasar/Kronos-small"
    model_revision: str = "901c26c1332695a2a8f243eb2f37243a37bea320"  # pinned (reproducible)
    tokenizer_id: str = "NeoQuasar/Kronos-Tokenizer-base"
    tokenizer_revision: str = "0e0117387f39004a9016484a186a908917e22426"
    max_context: int = 512
    # ~6 months of daily bars. Kronos z-scores each window: with long windows a strong trend
    # leaves the last price far outside the window (seen live: Foolad at +4.1 sd over 400 bars
    # made the model "revert" -40% in 5 sessions). Shorter is also ~3x faster on CPU.
    lookback: int = 128
    horizons: tuple[int, ...] = (5, 10)  # swing horizon; 20 sessions doubled CPU time
    paths: int = 30  # sampled future paths for the current forecast
    temperature: float = 1.0
    top_p: float = 0.9
    seed: int = 7
    backtest_origins: int = 20  # past forecast dates for the track record
    backtest_step: int = 10  # bars between those dates (>= max horizon: independent outcomes)
    backtest_paths: int = 6
    min_history: int = 160  # fewer bars than this -> no forecast
    extreme_z: float = 3.0  # last close this many sd from the context mean -> warn

    def key(self) -> str:
        return ",".join(f"{k}={v}" for k, v in sorted(asdict(self).items()))


class PathSampler(Protocol):
    """Returns sampled future CLOSE paths, shape [len(contexts), n_paths, horizon]."""

    name: str

    def sample(self, contexts: list[pd.DataFrame], x_ts: list[pd.Series], y_ts: list[pd.Series],
               horizon: int, n_paths: int, seed: int) -> np.ndarray: ...  # fmt: skip


def missing_dependencies() -> list[str]:
    """Only torch is required: weights are fetched and read by app.forecast.weights."""
    return [m for m in ("torch",) if importlib.util.find_spec(m) is None]


class KronosSampler:
    """Loads Kronos once (CPU) and samples paths. Weights are downloaded once from Hugging Face
    at the pinned revisions, verified by SHA-256 and cached locally."""

    _lock = threading.Lock()
    _cache: dict[tuple[str, str], tuple] = {}

    def __init__(self, cfg: ForecastConfig):
        self.cfg = cfg
        self.name = cfg.model_id

    def _load(self):
        key = (self.cfg.model_id, self.cfg.tokenizer_id)
        with self._lock:
            if key not in self._cache:
                import torch

                from app.forecast.kronos_model import Kronos, KronosTokenizer
                from app.forecast.weights import load_pretrained

                c = self.cfg
                tok = load_pretrained(KronosTokenizer, c.tokenizer_id, c.tokenizer_revision)
                model = load_pretrained(Kronos, c.model_id, c.model_revision)
                self._cache[key] = (torch, tok, model)
            return self._cache[key]

    def sample(self, contexts, x_ts, y_ts, horizon, n_paths, seed) -> np.ndarray:
        from app.forecast.kronos_model import auto_regressive_inference, calc_time_stamps

        torch, tok, model = self._load()
        xs, means, stds, xst, yst = [], [], [], [], []
        for df, xt, yt in zip(contexts, x_ts, y_ts, strict=True):
            x = df[FEATURES].to_numpy(np.float32)
            m, s = x.mean(axis=0), x.std(axis=0)
            xs.append(np.clip((x - m) / (s + 1e-5), -5, 5))
            means.append(m)
            stds.append(s)
            xst.append(calc_time_stamps(pd.Series(xt)).to_numpy(np.float32))
            yst.append(calc_time_stamps(pd.Series(yt)).to_numpy(np.float32))
        torch.manual_seed(seed)
        with self._lock:  # one inference at a time (CPU-bound, shared model)
            out = auto_regressive_inference(
                tok, model, torch.from_numpy(np.stack(xs)), torch.from_numpy(np.stack(xst)),
                torch.from_numpy(np.stack(yst)), self.cfg.max_context, horizon, 5,
                self.cfg.temperature, 0, self.cfg.top_p, n_paths, False, average=False,
            )  # fmt: skip  # [B, n_paths, ctx+horizon, feat]
        out = out[:, :, -horizon:, :]
        close = FEATURES.index("close")
        return np.stack([out[i, :, :, close] * (stds[i][close] + 1e-5) + means[i][close]
                         for i in range(len(contexts))])  # fmt: skip


def future_sessions(ts: pd.DatetimeIndex, n: int) -> pd.DatetimeIndex:
    """The next `n` session dates on the weekdays this market traded in its recent history
    (e.g. Sat-Wed for Tehran, Mon-Fri for equities/FX, every day for crypto)."""
    recent = ts[-60:]
    days = set(recent.dayofweek) or set(range(5))
    out, d = [], ts[-1]
    while len(out) < n:
        d = d + timedelta(days=1)
        if d.dayofweek in days:
            out.append(d)
    return pd.DatetimeIndex(out)


def _frame(df: pd.DataFrame) -> pd.DataFrame:
    """OHLCV + amount, no gaps: missing volume becomes 0 (Kronos's own convention)."""
    x = df[["open", "high", "low", "close"]].astype(float).copy()
    vol = df["volume"] if "volume" in df else pd.Series(0.0, index=df.index)
    x["volume"] = vol.fillna(0.0).astype(float)
    amount = df["turnover"] if "turnover" in df else None
    x["amount"] = (amount.fillna(x["volume"] * x["close"]) if amount is not None
                   else x["volume"] * x["close"]).astype(float)  # fmt: skip
    return x


def _quantiles(r: np.ndarray) -> dict:
    return {
        "median": float(np.median(r)),
        "mean": float(np.mean(r)),
        "p10": float(np.quantile(r, 0.1)),
        "p90": float(np.quantile(r, 0.9)),
        "p_up": float(np.mean(r > 0)),
    }


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


@dataclass
class HorizonSkill:
    horizon: int
    n: int
    hits: int
    hit_rate: float | None
    hit_ci: tuple[float, float]
    mae: float | None
    naive_mae: float | None
    skill: float | None  # 1 - MAE/naive MAE (> 0 = better than "no change")
    coverage: float | None  # share of outcomes inside the 10-90% band (ideal ~0.8)
    reliability: str  # demonstrated | weak | none


def classify(s: HorizonSkill) -> str:
    """Deterministic reliability label. 'demonstrated' needs BOTH a direction CI above 50% and
    lower error than a no-change forecast; one of the two is 'weak'; neither is 'none'."""
    if s.n < 10 or s.hit_rate is None:
        return "none"
    direction = s.hit_ci[0] > 0.5
    error = s.skill is not None and s.skill > 0
    return "demonstrated" if direction and error else "weak" if direction or error else "none"


@dataclass
class ForecastResult:
    model: str
    as_of: str
    last_close: float
    context_bars: int
    paths: int
    horizons: dict[int, dict] = field(default_factory=dict)  # quantiles of returns
    skill: dict[int, dict] = field(default_factory=dict)
    origins: int = 0
    context_z: float = 0.0  # last close vs context mean, in standard deviations
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["horizons"] = {str(k): v for k, v in self.horizons.items()}
        d["skill"] = {str(k): v for k, v in self.skill.items()}
        return d


def forecast(df: pd.DataFrame, sampler: PathSampler, cfg: ForecastConfig) -> ForecastResult:
    """Current forecast + walk-forward track record. `df` is the daily bar frame (index = UTC
    timestamps), already adjusted the same way the other analysts see it."""
    x = _frame(df)
    if len(x) < cfg.min_history:
        raise ValueError(f"only {len(x)} daily bars; at least {cfg.min_history} are needed")
    H = max(cfg.horizons)
    lb = min(cfg.lookback, cfg.max_context, len(x))
    idx = x.index

    # Current forecast from the latest bar.
    ctx = x.iloc[-lb:]
    paths = sampler.sample([ctx], [pd.Series(ctx.index)], [pd.Series(future_sessions(idx, H))],
                           H, cfg.paths, cfg.seed)[0]  # fmt: skip
    last = float(x["close"].iloc[-1])
    res = ForecastResult(cfg.model_id, idx[-1].isoformat(), last, lb, cfg.paths)
    window = ctx["close"]
    res.context_z = float((last - window.mean()) / window.std()) if window.std() > 0 else 0.0
    if abs(res.context_z) > cfg.extreme_z:
        res.notes.append(
            f"The last close is {res.context_z:+.1f} standard deviations from the average of the "
            f"{lb}-bar context: the model is extrapolating outside its normal input range and "
            "tends to pull forecasts back toward that average."
        )
    for h in cfg.horizons:
        q = _quantiles(paths[:, h - 1] / last - 1)
        # Plausibility vs this instrument's own history of h-session moves (market-agnostic:
        # it also captures price limits, e.g. TSE's daily band, without hardcoding them).
        hist = x["close"].pct_change(h).dropna()
        lo, hi = float(np.quantile(hist, 0.005)), float(np.quantile(hist, 0.995))
        q |= {"hist_p005": lo, "hist_p995": hi, "plausible": bool(lo <= q["median"] <= hi)}
        res.horizons[h] = q

    # Track record: forecasts made at past dates with data up to that date only (no look-ahead),
    # scored against what happened next.
    last_origin = len(x) - 1 - H
    steps = range(last_origin, -1, -cfg.backtest_step)
    origins = sorted([o for o in steps if o + 1 >= lb][: cfg.backtest_origins])
    res.origins = len(origins)
    preds: list[np.ndarray] = []
    for chunk in range(0, len(origins), 6):
        part = origins[chunk : chunk + 6]
        ctxs = [x.iloc[o + 1 - lb : o + 1] for o in part]
        p = sampler.sample(ctxs, [pd.Series(c.index) for c in ctxs],
                           [pd.Series(future_sessions(c.index, H)) for c in ctxs],
                           H, cfg.backtest_paths, cfg.seed + chunk)  # fmt: skip
        preds.extend(p)
    close = x["close"].to_numpy(float)
    for h in cfg.horizons:
        real, med, lo, hi = [], [], [], []
        for o, p in zip(origins, preds, strict=True):
            base = close[o]
            r = p[:, h - 1] / base - 1
            real.append(close[o + h] / base - 1)
            med.append(float(np.median(r)))
            lo.append(float(np.quantile(r, 0.1)))
            hi.append(float(np.quantile(r, 0.9)))
        real_a, med_a = np.array(real), np.array(med)
        moved = real_a != 0
        n = int(moved.sum())
        hits = int((np.sign(med_a[moved]) == np.sign(real_a[moved])).sum())
        mae = float(np.mean(np.abs(med_a - real_a))) if len(real) else None
        naive = float(np.mean(np.abs(real_a))) if len(real) else None
        s = HorizonSkill(
            h, n, hits, hits / n if n else None, wilson(hits, n), mae, naive,
            (1 - mae / naive) if mae is not None and naive else None,
            float(np.mean((real_a >= lo) & (real_a <= hi))) if len(real) else None, "none",
        )  # fmt: skip
        s.reliability = classify(s)
        res.skill[h] = asdict(s)
    if cfg.backtest_step < H:
        res.notes.append(
            f"Track-record windows overlap for horizons above {cfg.backtest_step} sessions, so "
            "those outcomes are not independent; treat their confidence intervals as optimistic."
        )
    return res
