"""Yahoo Finance chart API: international stocks, ETFs, FX, metal futures and indices.

Verified 2026-10-17 from the dev machine (no key, no VPN). This is an UNOFFICIAL endpoint whose
terms allow personal use only; it can change or rate-limit without notice. Findings that shape
this adapter:
- `close` is split-adjusted by Yahoo; dividends (also split-adjusted) come as events.
- Daily rows are stamped at exchange-local midnight or session open; we key them by local date.
- Hourly equity rows follow the session grid (:30) plus a zero-volume closing snapshot, which
  is off-grid and dropped. Hourly history is limited to about 730 days; there is no 4h interval.
- FX volume is always 0 = not provided (stored as NULL). Some rows have null prices (rejected).
"""

import threading
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from app.marketdata.quality import day_ts
from app.marketdata.types import (
    AdapterError,
    CorporateActionSpec,
    InstrumentSpec,
    MarketDataAdapter,
    RawBar,
    Timeframe,
)
from app.models import AssetClass, InstrumentType

BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
DEFAULT_SYMBOLS = [
    "SPY", "QQQ", "IWM", "TLT", "GLD", "IAU", "SLV",
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL",
    "EURUSD=X", "GBPUSD=X", "USDJPY=X", "USDCHF=X", "AUDUSD=X", "USDCAD=X",
    "GC=F", "SI=F", "^GSPC",
]  # fmt: skip
METAL_FUTURES = {"GC=F": "Gold", "SI=F": "Silver", "PL=F": "Platinum", "PA=F": "Palladium"}
# Yahoo exchange code -> calendar derived from a reference series of that market.
CALENDARS = {
    **dict.fromkeys(("NMS", "NYQ", "PCX", "NGM", "NCM", "ASE", "BTS", "SNP"), "XNYS"),
    "CCY": "FX",
    **dict.fromkeys(("CMX", "NYM"), "CMX"),
}
REFERENCE = {"XNYS": "SPY", "FX": "EURUSD=X", "CMX": "GC=F"}
TYPES = {
    "EQUITY": (AssetClass.EQUITY, InstrumentType.STOCK),
    "ETF": (AssetClass.ETF, InstrumentType.FUND),
    "CURRENCY": (AssetClass.FOREX, InstrumentType.SPOT),
    "INDEX": (AssetClass.INDEX, InstrumentType.INDEX),
}


class YahooClient:
    def __init__(self, proxy: str | None = None, min_interval: float = 1.0, timeout: float = 30):
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": "Mozilla/5.0 (Forsyn research app)"})
        if proxy:
            self.http.proxies = {"http": proxy, "https": proxy}
        self.min_interval, self.timeout = min_interval, timeout
        self._lock, self._last = threading.Lock(), 0.0

    def chart(self, symbol: str, **params) -> dict:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        try:
            r = self.http.get(f"{BASE}/{symbol}", params=params, timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise AdapterError("unreachable", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if r.status_code == 429:
            raise AdapterError("rate_limited", "HTTP 429 from Yahoo")
        if r.status_code == 404:
            raise AdapterError("bad_request", f"Yahoo has no symbol '{symbol}'")
        if r.status_code >= 400:
            kind = "bad_request" if r.status_code < 500 else "provider_error"
            raise AdapterError(kind, f"HTTP {r.status_code} from Yahoo for {symbol}")
        try:
            result = r.json()["chart"]["result"]
        except (ValueError, KeyError, TypeError) as exc:
            raise AdapterError("provider_error", f"unexpected Yahoo response for {symbol}") from exc
        if not result:
            raise AdapterError("bad_request", f"Yahoo returned no data for '{symbol}'")
        return result[0]


def _f(x) -> float:
    return float("nan") if x is None else float(x)


class YahooAdapter(MarketDataAdapter):
    timeframes = (Timeframe.H1, Timeframe.D1)
    full_history = True
    aligned = False

    def __init__(self, client: YahooClient, symbols: list[str] | None = None):
        self.source = "yahoo"
        self.client = client
        self.symbols = symbols or DEFAULT_SYMBOLS

    def lookup(self, symbol: str) -> InstrumentSpec:
        meta = self.client.chart(symbol.strip().upper(), range="5d", interval="1d")["meta"]
        sym, itype = meta["symbol"], meta.get("instrumentType")
        name = meta.get("longName") or meta.get("shortName") or sym
        base = None
        if itype == "FUTURE" and sym in METAL_FUTURES:
            asset, kind = AssetClass.METAL, InstrumentType.FUTURE
            name = f"{METAL_FUTURES[sym]} futures, continuous front-month (not roll-adjusted)"
        elif itype in TYPES:
            asset, kind = TYPES[itype]
        else:
            raise AdapterError("bad_request", f"{sym}: Yahoo type {itype} is not supported")
        display, ccy = sym, meta.get("currency") or "?"
        if itype == "CURRENCY" and len(sym) == 8 and sym.endswith("=X"):
            base, display = sym[:3], f"{sym[:3]}/{sym[3:6]}"
        price_unit, volume_unit = {
            "EQUITY": (f"{ccy} per share", "shares"),
            "ETF": (f"{ccy} per share", "shares"),
            "CURRENCY": (f"{ccy} per {base}" if base else None, None),
            "INDEX": ("index points", None),
        }.get(itype, (None, None))
        if kind == InstrumentType.FUTURE:  # COMEX/NYMEX metals are quoted per troy ounce
            price_unit, volume_unit = f"{ccy} per troy ounce", "contracts"
        return InstrumentSpec(
            external_id=sym, symbol=display, name=name, asset_class=asset, instrument_type=kind,
            base_currency=base, quote_currency=ccy, active=True,
            exchange=meta.get("fullExchangeName"), calendar=CALENDARS.get(meta.get("exchangeName")),
            price_unit=price_unit, volume_unit=volume_unit,
        )  # fmt: skip

    def list_instruments(self) -> list[InstrumentSpec]:
        return [self.lookup(s) for s in self.symbols]

    def fetch_bars(
        self, external_id: str, symbol: str, timeframe: Timeframe, since: datetime | None,
        limit: int,
    ) -> list[RawBar]:  # fmt: skip
        now = datetime.now(UTC)
        if timeframe == Timeframe.D1:
            start = since or datetime(1970, 1, 2, tzinfo=UTC)
            res = self.client.chart(
                external_id, period1=int(start.timestamp()), period2=int(now.timestamp()),
                interval="1d", includePrePost="false",
            )  # fmt: skip
        elif timeframe == Timeframe.H1:
            start = max(since or now - timedelta(days=729), now - timedelta(days=729))
            res = self.client.chart(
                external_id, period1=int(start.timestamp()), period2=int(now.timestamp()),
                interval="60m", includePrePost="false",
            )  # fmt: skip
        else:
            raise AdapterError("bad_request", "Yahoo provides 1h and 1d bars here (no 4h)")
        meta = res["meta"]
        tz = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
        stamps = res.get("timestamp") or []
        q = res["indicators"]["quote"][0]
        no_volume = meta.get("instrumentType") == "CURRENCY"
        if timeframe == Timeframe.H1 and stamps:
            # Keep the session grid (most common minute offset); drops closing snapshots.
            grid = Counter(t % 3600 for t in stamps).most_common(1)[0][0]
        bars = []
        for i, t in enumerate(stamps):
            if timeframe == Timeframe.D1:
                ts = day_ts(datetime.fromtimestamp(t, tz).date())
            elif t % 3600 != grid:
                continue
            else:
                ts = datetime.fromtimestamp(t, UTC)
            vol = q["volume"][i] if q.get("volume") else None
            bars.append(
                RawBar(
                    ts=ts, open=_f(q["open"][i]), high=_f(q["high"][i]), low=_f(q["low"][i]),
                    close=_f(q["close"][i]),
                    volume=None if no_volume or vol is None else float(vol),
                )
            )  # fmt: skip
        return [b for b in bars if since is None or b.ts >= since]

    def fetch_corporate_actions(self, external_id: str) -> list[CorporateActionSpec]:
        res = self.client.chart(
            external_id, period1=0, period2=int(time.time()), interval="1mo", events="div,split"
        )
        tz = ZoneInfo(res["meta"].get("exchangeTimezoneName") or "UTC")
        ev = res.get("events") or {}

        def local(t: int) -> date:
            return datetime.fromtimestamp(t, tz).date()

        divs = [
            CorporateActionSpec("dividend", local(d["date"]), amount=float(d["amount"]))
            for d in (ev.get("dividends") or {}).values()
        ]
        splits = [
            CorporateActionSpec(
                "split", local(s["date"]), ratio=float(s["numerator"]) / float(s["denominator"])
            )
            for s in (ev.get("splits") or {}).values()
        ]
        return divs + splits

    def reference_calendars(self) -> dict[str, list[date]]:
        out = {}
        for cal, ref in REFERENCE.items():
            bars = self.fetch_bars(ref, ref, Timeframe.D1, None, 0)
            out[cal] = sorted({b.ts.date() for b in bars if b.close == b.close})  # skip NaN rows
        return out

    def ping(self) -> None:
        self.client.chart("SPY", range="1d", interval="1d")
