"""Aligned portfolio returns across venues, calendars and currencies.

- Each asset's log return is computed on its own consecutive stored daily bars (adjusted where
  the venue supports it); a missing day is never filled with an old price.
- Prices are converted to the base currency at the last FX fixing on or before each bar date.
  USDT is treated as USD (peg assumed, disclosed). FX series: EUR/USD (Yahoo) and USD/IRR (TGJU
  reference rate, not an executable price); other pairs are refused.
- Markets with daily price limits (TSE/IFB): local log returns beyond the widest band (20%)
  are data breaks (unadjusted corporate actions) and are dropped, as in the volatility models.
- Alignment: daily (dates where every asset has a return) when all assets share a calendar;
  otherwise weekly (log returns summed per week ending Friday), so that asynchronous closes of
  different markets are not compared day by day.
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.analysis.markets import rules_for
from app.analysis.technical import annualization
from app.marketdata import registry
from app.marketdata.series import adjustment_mode, load_series
from app.marketdata.types import Timeframe
from app.models import Instrument, Venue
from app.quant.volforecast import LIMIT_JUMP

PEGGED = {"USDT": "USD", "USDC": "USD"}
FX = {("EUR", "USD"): ("yahoo", "EUR/USD"), ("USD", "IRR"): ("tgju", "USD/IRR")}
MIN_ROWS = {"daily": 100, "weekly": 52}
PPY_WEEKLY = 52.0


class PortfolioError(ValueError):
    pass


@dataclass
class Aligned:
    returns: pd.DataFrame  # simple returns in the base currency, one column per instrument id
    frequency: str
    ppy: float
    base: str
    assets: list[dict]
    notes: list[str] = field(default_factory=list)


def _ts(x) -> pd.Timestamp:
    t = pd.Timestamp(x)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _norm(ccy: str) -> str:
    return PEGGED.get(ccy.upper(), ccy.upper())


def _closes(session: Session, inst: Instrument) -> tuple[pd.Series, float | None, bool]:
    vdef = registry.VENUES.get(inst.venue.code)
    adj = adjustment_mode(inst, vdef) is not None
    ls = load_series(session, inst, Timeframe.D1, adjusted=adj)
    df = ls.frame()
    s = df["close"].copy()
    s.index = s.index.tz_convert("UTC").normalize()
    return s[~s.index.duplicated(keep="last")], annualization(ls, df) if len(df) else None, adj


def _fx_pair(session: Session, venue: str, symbol: str) -> pd.Series:
    inst = session.scalar(select(Instrument).join(Venue).options(joinedload(Instrument.venue))
                          .where(Venue.code == venue, Instrument.symbol == symbol))  # fmt: skip
    if inst is None:
        raise PortfolioError(f"FX series {symbol} ({venue}) is not stored")
    s = _closes(session, inst)[0]
    if s.empty:
        raise PortfolioError(f"FX series {symbol} ({venue}) has no daily bars")
    return s


def fx_rate(session: Session, ccy: str, base: str) -> tuple[pd.Series | None, list[str]]:
    """Base-currency units per one unit of `ccy` (None when no conversion is needed)."""
    c, b = _norm(ccy), _norm(base)
    notes = [f"{ccy} treated as {c} (peg assumed)"] if c != ccy.upper() else []
    if c == b:
        return None, notes
    if (c, b) in FX:
        return _fx_pair(session, *FX[(c, b)]), notes + [f"{c}->{b} via {FX[(c, b)][1]}"]
    if (b, c) in FX:
        return 1 / _fx_pair(session, *FX[(b, c)]), notes + [f"{c}->{b} via 1/{FX[(b, c)][1]}"]
    if c != "USD" and b != "USD":  # cross through USD
        a, n1 = fx_rate(session, c, "USD")
        d, n2 = fx_rate(session, "USD", b)
        if a is not None and d is not None:
            return (a * d.reindex(a.index, method="ffill")).dropna(), notes + n1 + n2
    raise PortfolioError(f"no FX series to convert {c} to {b}")


def session_key(inst: Instrument) -> str:
    """Which trading session closes an asset's daily bar: same key = synchronous closes."""
    vdef = registry.VENUES.get(inst.venue.code)
    if inst.calendar or inst.exchange:
        return inst.calendar or inst.exchange
    if vdef and vdef.calendar:
        return vdef.calendar
    return "24/7 UTC" if vdef and vdef.continuous else inst.venue.code


def asset_returns(session: Session, inst: Instrument, base: str) -> tuple[pd.Series, dict]:
    closes, ppy, adj = _closes(session, inst)
    if len(closes) < 2:
        raise PortfolioError(f"{inst.symbol}: fewer than two daily bars stored")
    local = np.log(closes / closes.shift(1)).dropna()
    limits = rules_for(inst).price_limits.startswith("daily price limits")
    breaks = local.index[local.abs() > LIMIT_JUMP / 100] if limits else local.index[:0]
    fx, notes = fx_rate(session, inst.quote_currency or base, base)
    if fx is not None:
        conv = fx.reindex(closes.index, method="ffill")  # last fixing on or before each date
        if conv.isna().all():
            raise PortfolioError(f"{inst.symbol}: no FX fixing before its prices")
        priced = (closes * conv).dropna()
        r = np.log(priced / priced.shift(1)).dropna()
    else:
        r = local
    r = r.drop(breaks, errors="ignore")
    info = {"id": inst.id, "symbol": inst.symbol, "venue": inst.venue.code,
            "currency": inst.quote_currency, "adjusted": adj, "bars": len(closes),
            "first": closes.index[0].date().isoformat(),
            "last": closes.index[-1].date().isoformat(),
            "excluded_breaks": [d.date().isoformat() for d in breaks], "fx": notes,
            "calendar": session_key(inst), "ppy": ppy}  # fmt: skip
    return r, info


def align(series: dict, keys: list[str], ppys: list[float | None], frequency: str = "auto",
          start=None, end=None) -> tuple[pd.DataFrame, str, float, list[str]]:  # fmt: skip
    """Align log-return series (own dates) by the rule in the module docstring."""
    same = len(set(keys)) == 1
    if frequency == "auto":
        frequency = "daily" if same else "weekly"
    if frequency not in MIN_ROWS:
        raise PortfolioError("frequency must be auto, daily or weekly")
    df = pd.DataFrame(series)
    if start is not None:
        df = df[df.index >= _ts(start)]
    if end is not None:  # reproduce a past run: only data up to its last date
        df = df[df.index <= _ts(end)]
    notes = []
    if frequency == "daily":
        out = df.dropna()
        known = [p for p in ppys if p]
        ppy = float(min(known)) if known else 252.0
        if not same:
            notes.append("Daily alignment across different calendars compares asynchronous "
                         "closes; weekly is safer.")  # fmt: skip
    else:
        counts = df.notna().resample("W-FRI").sum()
        out = df.resample("W-FRI").sum(min_count=1)[(counts > 0).all(axis=1)]
        ppy = PPY_WEEKLY
        notes.append("Weekly returns (log returns summed per week ending Friday) because the "
                     "series trade on different calendars.")  # fmt: skip
    if len(out) < MIN_ROWS[frequency]:
        need = MIN_ROWS[frequency]
        raise PortfolioError(f"only {len(out)} common {frequency} returns (need {need}): the "
                             "shortest history limits the sample")  # fmt: skip
    return out, frequency, ppy, notes


def aligned(session: Session, instruments: list[Instrument], base: str,
            frequency: str = "auto", start=None, end=None) -> Aligned:  # fmt: skip
    if not 2 <= len(instruments) <= 30:
        raise PortfolioError("a portfolio needs 2 to 30 instruments")
    if len({i.id for i in instruments}) != len(instruments):
        raise PortfolioError("duplicate instruments")
    series, assets = {}, []
    for inst in instruments:
        r, info = asset_returns(session, inst, base)
        series[inst.id] = r
        assets.append(info)
    syms = [a["symbol"] for a in assets]
    for a in assets:  # unique labels: the same symbol on two venues gets the venue appended
        a["label"] = (
            a["symbol"] if syms.count(a["symbol"]) == 1 else f"{a['symbol']} ({a['venue']})"
        )
    keys, ppys = [a["calendar"] for a in assets], [a["ppy"] for a in assets]
    out, frequency, ppy, notes = align(series, keys, ppys, frequency, start, end)
    for a in assets:
        if a["excluded_breaks"]:
            notes.append(f"{a['symbol']}: {len(a['excluded_breaks'])} returns beyond any daily "
                         "price band excluded as data breaks.")  # fmt: skip
    return Aligned(np.expm1(out), frequency, ppy, _norm(base), assets, notes)


def fx_log_returns(session: Session, ccy: str, base: str) -> tuple[pd.Series | None, list[str]]:
    """Log returns of the base-per-ccy rate on its own fixing dates (None: same currency)."""
    rate, notes = fx_rate(session, ccy, base)
    if rate is None:
        return None, notes
    return np.log(rate / rate.shift(1)).dropna(), notes
