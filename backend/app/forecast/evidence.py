"""Evidence pack for the forecast analyst (K* ids), built from a local Kronos forecast.

Deterministic and cached per (instrument, latest bar, forecast config). If the optional model
dependencies are missing or disabled, the pack explains why and has no items: the forecast
analyst is then skipped (never guessed), and the rest of the analysis is unaffected.
"""

import hashlib
import time
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.evidence import EvidencePack, _adjust, instrument_info
from app.config import get_settings
from app.forecast.engine import (
    ForecastConfig,
    KronosSampler,
    PathSampler,
    forecast,
    missing_dependencies,
)
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from app.models import ForecastCache, Instrument

SOURCE = "calc:kronos"


def config() -> ForecastConfig:
    return ForecastConfig(model_id=get_settings().forecast_model)


def get_sampler(cfg: ForecastConfig) -> PathSampler:
    """Overridden in tests with a deterministic fake."""
    return KronosSampler(cfg)


def unavailable_reason() -> str | None:
    if not get_settings().forecast_enabled:
        return "Forecasting is disabled (FORSYN_FORECAST_ENABLED=false)."
    if missing := missing_dependencies():
        return (
            f"The optional forecast model is not installed (missing: {', '.join(missing)}). "
            "Install CPU torch: pip install --index-url https://download.pytorch.org/whl/cpu torch"
        )
    return None


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:+.1f}%"


def compute(db: Session, inst: Instrument, cfg: ForecastConfig) -> tuple[dict, bool]:
    """(result dict, cached?) for the latest stored daily bar."""
    ls = load_series(db, inst, Timeframe.D1, adjusted=_adjust(inst, Timeframe.D1))
    df = ls.frame()
    if df.empty:
        raise ValueError("no daily bars stored")
    last_ts = df.index[-1].isoformat()
    h = hashlib.sha256(cfg.key().encode()).hexdigest()
    hit = db.scalar(
        select(ForecastCache).where(
            ForecastCache.instrument_id == inst.id,
            ForecastCache.last_ts == last_ts,
            ForecastCache.config_hash == h,
        )
    )
    if hit:
        return hit.result, True
    t0 = time.monotonic()
    res = forecast(df, get_sampler(cfg), cfg).to_dict()
    res["adjusted"] = ls.adjusted
    res["freshness"] = ls.freshness
    db.add(ForecastCache(instrument_id=inst.id, last_ts=last_ts, config_hash=h, result=res,
                         seconds=time.monotonic() - t0))  # fmt: skip
    db.commit()
    return res, False


def forecast_pack(db: Session, inst: Instrument) -> EvidencePack:
    pack = EvidencePack("forecast", instrument_info(inst), datetime.now(UTC).isoformat())
    if reason := unavailable_reason():
        pack.missing.append(reason)
        return pack
    cfg = config()
    try:
        res, _ = compute(db, inst, cfg)
    except ValueError as exc:
        pack.missing.append(f"No forecast: {exc}.")
        return pack
    at, ccy = res["as_of"], inst.quote_currency
    adj = " (prices adjusted for corporate actions)" if res.get("adjusted") else ""
    pack.add("K", f"Kronos forecast model {res['model']} (open-source K-line foundation model, run "
             f"locally; pretrained by its authors on data from 45+ exchanges, not fine-tuned on "
             f"this instrument). Context: last {res['context_bars']} daily bars up to "
             f"{at[:10]}, last close {res['last_close']:.6g} {ccy}{adj}; {res['paths']} sampled "
             "future paths.", SOURCE, at)  # fmt: skip
    implausible = set()
    for h, q in res["horizons"].items():
        check = (
            f" Plausibility: this instrument's historical {h}-session moves lie between "
            f"{_pct(q['hist_p005'])} and {_pct(q['hist_p995'])} (0.5-99.5 percentile); the median "
            + ("is within that range." if q["plausible"] else
               "is OUTSIDE it, so this forecast is IMPLAUSIBLE (likely a model artifact).")
        )  # fmt: skip
        if not q["plausible"]:
            implausible.add(h)
        pack.add("K", f"Forecast {h}-session return: median {_pct(q['median'])}, 10-90% range "
                 f"{_pct(q['p10'])} to {_pct(q['p90'])}, share of paths up "
                 f"{q['p_up'] * 100:.0f}% (of {res['paths']}).{check}", SOURCE, at)  # fmt: skip
    rel = {}
    for h, s in res["skill"].items():
        # An implausible current forecast is unusable whatever the past record says.
        rel[h] = "none" if h in implausible else s["reliability"]
        if s["hit_rate"] is None:
            pack.add("K", f"Track record {h} sessions: not enough past forecasts to score "
                     f"(n={s['n']}).", SOURCE, at)  # fmt: skip
            continue
        lo, hi = s["hit_ci"]
        pack.add("K", f"Track record on this instrument, {h}-session horizon (walk-forward, "
                 f"{res['origins']} past forecast dates, data up to each date only): direction "
                 f"correct {s['hit_rate'] * 100:.0f}% (95% CI {lo * 100:.0f}-{hi * 100:.0f}%, "
                 f"n={s['n']}; 50% = coin flip); mean abs error {s['mae'] * 100:.2f}% vs "
                 f"{s['naive_mae'] * 100:.2f}% for a no-change forecast (skill "
                 f"{s['skill']:+.2f}); 10-90% band contained {s['coverage'] * 100:.0f}% of "
                 f"outcomes (ideal ~80%). Reliability: {rel[h].upper()}"
                 + (" (current forecast implausible)." if h in implausible else "."),
                 SOURCE, at)  # fmt: skip
    pack.notes += [
        "A forecast model's output is a statistical estimate, not information about the future; "
        "weigh it only as far as its measured track record supports.",
        "Reliability labels are computed by the app: DEMONSTRATED needs a direction CI above 50% "
        "AND lower error than a no-change forecast; WEAK means only one; NONE means neither, or "
        "that the current forecast is outside the instrument's historical range of moves.",
        *res.get("notes", []),
    ]
    if res.get("freshness") != "fresh":
        pack.notes.append(f"Daily data freshness is {res.get('freshness')}.")
    pack.context = {"reliability": rel, "last_close": None}
    return pack
