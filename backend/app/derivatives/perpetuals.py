"""Perpetual futures (KuCoin Futures): funding history, mark/index/open-interest snapshots, basis.

Source: KuCoin Futures public REST (api-futures.kucoin.com, keyless), called directly: CCXT's
market loading pulls the full contract list and times out on this network.
- Funding: settled rates per interval (8h on most contracts), positive = longs pay shorts.
  Pages of at most 100, newest first; synced backwards to `days` or to the latest stored row.
- Snapshot: last trade, mark and index price, open interest (contracts), 24h volume. KuCoin
  publishes no open-interest history: it accumulates from the snapshots stored from now on.
- Daily bars of the perpetual and of the matching KuCoin spot pair (spot REST candles, same
  reason), for the basis.
Past funding describes what holders paid; it is not a forecast.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.marketdata import service
from app.models import Bar, FundingRate, Instrument, InstrumentType, QuoteSnapshot, Venue

BASE = "https://api-futures.kucoin.com/api/v1/"
SPOT_BASE = "https://api.kucoin.com/api/v1/"
SOURCE = "kucoin-futures"
PAGE = 100
HEADERS = {"User-Agent": "Mozilla/5.0 (Forsyn research app)"}
MAX_PAGES = 120
WINDOWS = (7, 30, 90, 365)
BASE_ALIASES = {"XBT": "BTC"}


class PerpError(ValueError):
    pass


def kucoin_get(proxy: str | None = None, timeout: float = 30) -> Callable[[str], object]:
    """Getter for futures paths; a path starting with "spot:" goes to the spot API."""
    proxies = {"http": proxy, "https": proxy} if proxy else None

    def get(path: str) -> object:
        url = SPOT_BASE + path[5:] if path.startswith("spot:") else BASE + path
        for attempt in (1, 2):  # one retry: this network drops some reads
            try:
                r = requests.get(url, timeout=timeout, proxies=proxies, headers=HEADERS)
                break
            except (requests.Timeout, requests.ConnectionError):
                if attempt == 2:
                    raise
        r.raise_for_status()
        body = r.json()
        if body.get("code") != "200000":
            raise PerpError(f"KuCoin error {body.get('code')}: {body.get('msg')}")
        return body["data"]

    return get


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def _dt(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def check(inst: Instrument) -> None:
    if inst.instrument_type != InstrumentType.PERPETUAL or inst.venue.code != SOURCE:
        raise PerpError("funding data is available for KuCoin Futures perpetuals only")


def sync_funding(session: Session, inst: Instrument, get, now: datetime, days: int = 365) -> dict:
    last = session.scalar(select(FundingRate.ts).where(FundingRate.instrument_id == inst.id)
                          .order_by(FundingRate.ts.desc()).limit(1))  # fmt: skip
    start = now - timedelta(days=days)
    if last is not None:
        start = max(start, _aware(last) + timedelta(seconds=1))
    rows, to, pages = {}, _ms(now), 0
    while pages < MAX_PAGES and to > _ms(start):
        page = get(f"contract/funding-rates?symbol={inst.external_id}&from={_ms(start)}&to={to}")
        pages += 1
        for x in page or []:
            rows[int(x["timepoint"])] = float(x["fundingRate"])
        if not page or len(page) < PAGE:
            break
        to = min(int(x["timepoint"]) for x in page) - 1
    pts = sorted(rows)
    prev = None
    if pts and last is not None:
        prev = _ms(_aware(last))
    out = []
    for t in pts:
        gap = (t - prev) / 3.6e6 if prev is not None else None
        out.append({"instrument_id": inst.id, "ts": _dt(t), "rate": rows[t],
                    "interval_hours": gap, "source": SOURCE, "retrieved_at": now})  # fmt: skip
        prev = t
    if out:
        service.upsert(session, FundingRate, out, ["instrument_id", "ts"])
    return {"stored": len(out), "pages": pages, "from": out[0]["ts"].isoformat() if out else None,
            "truncated": pages >= MAX_PAGES}  # fmt: skip


def snapshot(session: Session, inst: Instrument, get, now: datetime) -> dict:
    d = get(f"contracts/{inst.external_id}")
    snap = {
        "instrument_id": inst.id, "ts": now, "ts_basis": "retrieval", "source": SOURCE,
        "retrieved_at": now, "last": d.get("lastTradePrice"), "mark_price": d.get("markPrice"),
        "underlying_price": d.get("indexPrice"),
        "open_interest": float(d["openInterest"]) if d.get("openInterest") else None,
        "volume": d.get("volumeOf24h"), "flags": [],
    }  # fmt: skip
    service.upsert(session, QuoteSnapshot, [snap], ["instrument_id", "ts", "source"])
    if d.get("multiplier"):  # authoritative contract size from the exchange
        inst.contract_multiplier = float(d["multiplier"])
        inst.terms_source = "KuCoin Futures contract detail"
    return {
        "multiplier": d.get("multiplier"),
        "funding_current_period": d.get("fundingFeeRate"),
        "funding_interval_hours": (d.get("currentFundingRateGranularity") or 0) / 3.6e6 or None,
        "funding_cap": d.get("fundingRateCap"),
        "funding_floor": d.get("fundingRateFloor"),
        "next_funding_in_hours": (d.get("nextFundingRateTime") or 0) / 3.6e6 or None,
    }


def sync_bars(session: Session, inst: Instrument, get, now: datetime, days: int = 400) -> int:
    """Closed daily bars of the perpetual (KuCoin kline, 1-day granularity)."""
    start, rows = now - timedelta(days=days), {}
    frm = _ms(start)
    while frm < _ms(now):
        to = min(_ms(now), frm + 199 * 86_400_000)
        for k in get(f"kline/query?symbol={inst.external_id}&granularity=1440&from={frm}&to={to}"):
            t = _dt(k[0])
            if t + timedelta(days=1) <= now:  # closed bars only
                rows[t] = {"instrument_id": inst.id, "timeframe": "1d", "ts": t,
                           "open": float(k[1]), "high": float(k[2]), "low": float(k[3]),
                           "close": float(k[4]), "volume": float(k[5]), "source": SOURCE,
                           "retrieved_at": now}  # fmt: skip
        frm = to + 1
    if rows:
        service.upsert(session, Bar, list(rows.values()), ["instrument_id", "timeframe", "ts"])
    return len(rows)


def sync_spot_bars(session: Session, spot: Instrument, get, now: datetime, days: int = 400) -> int:
    """Closed daily candles of a KuCoin spot pair: [time s, open, close, high, low, volume]."""
    end, start = int(now.timestamp()), int((now - timedelta(days=days)).timestamp())
    data = get(
        f"spot:market/candles?type=1day&symbol={spot.external_id}&startAt={start}&endAt={end}"
    )
    rows = {}
    for k in data or []:
        t = datetime.fromtimestamp(int(k[0]), UTC)
        if t + timedelta(days=1) <= now:
            rows[t] = {"instrument_id": spot.id, "timeframe": "1d", "ts": t,
                       "open": float(k[1]), "close": float(k[2]), "high": float(k[3]),
                       "low": float(k[4]), "volume": float(k[5]), "source": "kucoin",
                       "retrieved_at": now}  # fmt: skip
    if rows:
        service.upsert(session, Bar, list(rows.values()), ["instrument_id", "timeframe", "ts"])
    return len(rows)


def spot_pair(session: Session, inst: Instrument) -> Instrument | None:
    """The KuCoin spot instrument with the same base and quote (XBT = BTC)."""
    base_quote = inst.symbol.split(":")[0]
    b, q = base_quote.split("/")
    sym = f"{BASE_ALIASES.get(b, b)}/{q}"
    q = select(Instrument).join(Venue).where(Venue.code == "kucoin", Instrument.symbol == sym)
    return session.scalar(q)


def refresh(session: Session, inst: Instrument, get, now: datetime | None = None,
            days: int = 365) -> dict:  # fmt: skip
    """Each step stands alone: a network failure is reported and the other steps still store."""
    check(inst)
    now = now or datetime.now(UTC)
    spot = spot_pair(session, inst)
    steps = {
        "funding": lambda: sync_funding(session, inst, get, now, days),
        "contract": lambda: snapshot(session, inst, get, now),
        "daily_bars": lambda: sync_bars(session, inst, get, now),
        "spot_daily_bars": lambda: sync_spot_bars(session, spot, get, now) if spot else None,
    }
    out = {}
    for name, step in steps.items():
        try:
            out[name] = step()
            session.commit()
        except (requests.RequestException, PerpError, KeyError, ValueError) as exc:
            session.rollback()
            out[name] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    return out


def funding_frame(session: Session, inst: Instrument, until: datetime | None = None) -> pd.Series:
    q = select(FundingRate.ts, FundingRate.rate).where(FundingRate.instrument_id == inst.id)
    if until is not None:
        q = q.where(FundingRate.ts <= until)
    rows = session.execute(q.order_by(FundingRate.ts)).all()
    idx = pd.DatetimeIndex([_aware(t) for t, _ in rows])
    return pd.Series([r for _, r in rows], index=idx, dtype=float)


def per_bar_funding(f: pd.Series, bar_index: pd.DatetimeIndex) -> np.ndarray:
    """Sum of settled rates during each bar (open_j, open_{j+1}]; NaN outside the history."""
    out = np.full(len(bar_index), np.nan)
    if f.empty:
        return out
    ends = list(bar_index[1:]) + [bar_index[-1] + (bar_index[-1] - bar_index[-2])]
    for j, (a, b) in enumerate(zip(bar_index, ends, strict=True)):
        if a >= f.index[0] - pd.Timedelta(hours=8) and b <= f.index[-1] + pd.Timedelta(hours=8):
            out[j] = float(f[(f.index > a) & (f.index <= b)].sum())
    return out


def _windows(f: pd.Series, now: datetime, interval_h: float) -> list[dict]:
    out = []
    for d in WINDOWS:
        w = f[f.index > now - timedelta(days=d)]
        # complete when the history starts within one interval of the window's start
        covered = bool(len(f)) and f.index[0] <= now - timedelta(days=d, hours=-interval_h)
        out.append({
            "days": d, "n": len(w), "complete": covered,
            "sum": float(w.sum()) if len(w) else None,  # paid by a long, fraction of notional
            "annualized": float(w.sum() * 365 / d) if covered and len(w) else None,
            "mean_per_interval": float(w.mean()) if len(w) else None,
            "positive_share": float((w > 0).mean()) if len(w) else None,
            "min": float(w.min()) if len(w) else None, "max": float(w.max()) if len(w) else None,
        })  # fmt: skip
    return out


def report(session: Session, inst: Instrument, now: datetime | None = None) -> dict:
    check(inst)
    now = now or datetime.now(UTC)
    f = funding_frame(session, inst, now)
    out = {"symbol": inst.symbol, "as_of": now.isoformat(), "source": SOURCE,
           "convention": "rate per funding interval; positive = longs pay shorts"}  # fmt: skip
    if f.empty:
        out["funding"] = {"available": False, "reason": "no funding history stored: sync first"}
    else:
        gaps = np.diff(f.index).astype("timedelta64[s]").astype(float) / 3600
        interval = float(pd.Series(gaps[-30:]).mode().iloc[0]) if len(gaps) else None
        missing = int((gaps > 1.5 * interval).sum()) if interval else 0
        out["funding"] = {
            "available": True, "n": len(f), "first": f.index[0].isoformat(),
            "last": {"ts": f.index[-1].isoformat(), "rate": float(f.iloc[-1])},
            "interval_hours": interval, "gaps": missing,
            "windows": _windows(f, now, interval or 8.0),
            "series": [{"ts": t.isoformat(), "rate": float(r)} for t, r in f.iloc[-270:].items()],
        }  # fmt: skip
    snaps = list(session.scalars(select(QuoteSnapshot).where(
        QuoteSnapshot.instrument_id == inst.id, QuoteSnapshot.ts <= now,
        QuoteSnapshot.mark_price.is_not(None)).order_by(QuoteSnapshot.ts)))  # fmt: skip
    if snaps:
        s = snaps[-1]
        m = inst.contract_multiplier
        out["latest"] = {
            "ts": _aware(s.ts).isoformat(), "last": s.last, "mark": s.mark_price,
            "index": s.underlying_price,
            "premium_mark_vs_index": s.mark_price / s.underlying_price - 1
            if s.mark_price and s.underlying_price else None,
            "open_interest_contracts": s.open_interest, "multiplier": m,
            "open_interest_value": s.open_interest * m * s.mark_price
            if s.open_interest and m and s.mark_price else None,
            "volume_24h": s.volume,
        }  # fmt: skip
        out["open_interest_history"] = {
            "n": len(snaps),
            "series": [{"ts": _aware(x.ts).isoformat(), "contracts": x.open_interest}
                       for x in snaps[-200:]],
            "note": "forward-only: KuCoin publishes no open-interest history",
        }  # fmt: skip
    else:
        out["latest"] = None
    out["basis"] = _basis(session, inst, now)
    out["notes"] = [
        "Funding is what holders paid in the past; future rates can differ and change sign.",
        "Annualized = sum of settled rates over the window x 365 / window days (no compounding).",
    ]
    return out


def _closes(session: Session, iid: int, since: datetime, until: datetime) -> pd.Series:
    rows = session.execute(select(Bar.ts, Bar.close).where(
        Bar.instrument_id == iid, Bar.timeframe == "1d", Bar.ts >= since, Bar.ts <= until)
        .order_by(Bar.ts)).all()  # fmt: skip
    return pd.Series({_aware(t): c for t, c in rows}, dtype=float)


def _basis(session: Session, inst: Instrument, now: datetime) -> dict:
    spot = spot_pair(session, inst)
    if spot is None:
        return {"available": False, "reason": "no matching KuCoin spot instrument"}
    since = now - timedelta(days=365)
    p, s = _closes(session, inst.id, since, now), _closes(session, spot.id, since, now)
    j = pd.concat([p, s], axis=1, join="inner").dropna()
    if len(j) < 5:
        return {"available": False, "spot": spot.symbol, "spot_id": spot.id,
                "reason": f"only {len(j)} common daily closes (perpetual {len(p)}, spot "
                          f"{len(s)}): refresh both"}  # fmt: skip
    b = j.iloc[:, 0] / j.iloc[:, 1] - 1
    tail = b.iloc[-90:]
    age = (now - b.index[-1]).days
    return {"available": True, "stale": age > 3, "last_common_day_age_days": age,
            "spot": spot.symbol, "spot_id": spot.id, "n": len(b),
            "last": {"date": b.index[-1].isoformat(), "basis": float(b.iloc[-1])},
            "mean_90": float(tail.mean()), "min_90": float(tail.min()), "max_90": float(tail.max()),
            "series": [{"date": t.isoformat(), "basis": float(v)} for t, v in tail.items()],
            "definition": "perpetual close / spot close - 1 (same UTC day)"}  # fmt: skip
