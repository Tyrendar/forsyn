"""TGJU (tgju.org): Tehran free-market FX and Iranian gold prices, plus a global gold reference.

Verified 2026-10-17 from the dev machine (no key, no VPN). TGJU is an unofficial aggregator:
its prices are published reference quotes, NOT executable prices at any venue. Rows are daily
[open, low, high, close, change(html), change%(html), Gregorian date, Jalali date]; IRR series
are in rials. A few rows have inconsistent OHLC (8 of 3,978 for USD) and are rejected.
"""

import threading
import time
from datetime import date, datetime

import requests

from app.marketdata.quality import day_ts
from app.marketdata.types import (
    AdapterError,
    InstrumentSpec,
    MarketDataAdapter,
    RawBar,
    Timeframe,
)
from app.models import AssetClass, InstrumentType

BASE = "https://api.tgju.org/v1/market/indicator/summary-table-data"
CALENDAR = "TGJU"  # days TGJU published the free-market USD rate
FX, METAL = AssetClass.FOREX, AssetClass.METAL
# key -> (symbol, name, Persian name, asset class, base, quote, calendar, price unit)
SERIES = {
    "price_dollar_rl": ("USD/IRR", "US dollar, Tehran free market (TGJU reference)",
                        "دلار آزاد", FX, "USD", "IRR", CALENDAR, "IRR per USD"),
    "price_eur": ("EUR/IRR", "Euro, Tehran free market (TGJU reference)",
                  "یورو آزاد", FX, "EUR", "IRR", CALENDAR, "IRR per EUR"),
    "sekee": ("SEKEH-EMAMI", "Emami gold coin, Tehran market (TGJU reference)",
              "سکه امامی", METAL, None, "IRR", CALENDAR, "IRR per coin"),
    "geram18": ("GOLD18-GRAM", "18k gold per gram, Tehran market (TGJU reference)",
                "طلای ۱۸ عیار (گرم)", METAL, None, "IRR", CALENDAR,
                "IRR per gram (18k)"),
    # Global series: its publication days differ from Tehran's, so no calendar (freshness unknown).
    "ons": ("XAU/USD-REF", "Gold ounce, global spot reference (TGJU aggregate)",
            "انس طلا", METAL, "XAU", "USD", None, "USD per troy ounce"),
}  # fmt: skip


def _num(s: str) -> float:
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return float("nan")


class TgjuAdapter(MarketDataAdapter):
    timeframes = (Timeframe.D1,)
    full_history = True

    def __init__(self, proxy: str | None = None, min_interval: float = 1.0, timeout: float = 30):
        self.source = "tgju"
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": "Mozilla/5.0 (Forsyn research app)"})
        if proxy:
            self.http.proxies = {"http": proxy, "https": proxy}
        self.min_interval, self.timeout = min_interval, timeout
        self._lock, self._last = threading.Lock(), 0.0

    def _rows(self, key: str) -> list[list]:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        try:
            r = self.http.get(f"{BASE}/{key}", timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise AdapterError("unreachable", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if r.status_code == 429:
            raise AdapterError("rate_limited", "HTTP 429 from TGJU")
        if r.status_code >= 400:
            kind = "bad_request" if r.status_code < 500 else "provider_error"
            raise AdapterError(kind, f"HTTP {r.status_code} from TGJU for {key}")
        try:
            return r.json()["data"]
        except (ValueError, KeyError) as exc:
            raise AdapterError("provider_error", f"unexpected TGJU response for {key}") from exc

    def list_instruments(self) -> list[InstrumentSpec]:
        return [
            InstrumentSpec(
                external_id=key, symbol=sym, name=name, asset_class=asset,
                instrument_type=InstrumentType.SPOT, base_currency=base, quote_currency=quote,
                active=True, name_fa=fa, calendar=cal, price_unit=unit,
            )
            for key, (sym, name, fa, asset, base, quote, cal, unit) in SERIES.items()
        ]  # fmt: skip

    def fetch_bars(
        self, external_id: str, symbol: str, timeframe: Timeframe, since: datetime | None,
        limit: int,
    ) -> list[RawBar]:  # fmt: skip
        if timeframe != Timeframe.D1:
            raise AdapterError("bad_request", "TGJU provides daily data only")
        bars = []
        for row in self._rows(external_id):
            y, m, d = (int(x) for x in row[6].split("/"))
            bars.append(
                RawBar(
                    ts=day_ts(date(y, m, d)), open=_num(row[0]), low=_num(row[1]),
                    high=_num(row[2]), close=_num(row[3]), volume=None,
                )
            )  # fmt: skip
        return [b for b in bars if since is None or b.ts >= since]

    def reference_calendars(self) -> dict[str, list[date]]:
        bars = self.fetch_bars("price_dollar_rl", "USD/IRR", Timeframe.D1, None, 0)
        return {CALENDAR: sorted({b.ts.date() for b in bars})}

    def ping(self) -> None:
        self._rows("price_dollar_rl")
