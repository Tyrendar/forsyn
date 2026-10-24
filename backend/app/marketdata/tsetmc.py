"""TSETMC adapter: Tehran Stock Exchange (TSE) and Iran Fara Bourse (IFB) via cdn.tsetmc.com.

Verified 2026-10-17 from the dev machine (no VPN): JSON endpoints reachable, no key needed.
Units: prices and turnover are in IRR (rial), checked by turnover / volume == VWAP-level price.
"""

import threading
import time
from datetime import date, datetime
from typing import Any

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
from app.persian import normalize_fa, parse_deven

BASE = "https://cdn.tsetmc.com/api"
TEDPIX = "32097828799138957"  # TSE all-share index; its history defines trading days
CALENDAR = "XTEH"

# ISIN prefix -> venue, verified against TSETMC's own `flow` field per prefix (2026-10-17):
# flow 1 = Bourse (TSE); flow 2 = Fara Bourse, flow 4 = Fara Bourse base market (IFB).
VENUE_PREFIXES = {
    "TSE": ("IRO1", "IRR1", "IRT1"),
    "IFB": ("IRO3", "IRO5", "IRO7", "IRR3", "IRT3"),
}
# GetMarketWatch paperTypes in scope: 1 stocks, 2 base-market stocks, 4 rights, 8 ETFs.
PAPER_TYPES = {
    1: (AssetClass.EQUITY, InstrumentType.STOCK),
    2: (AssetClass.EQUITY, InstrumentType.STOCK),
    4: (AssetClass.EQUITY, InstrumentType.RIGHTS),
    8: (AssetClass.ETF, InstrumentType.FUND),
}

# Prices are in rials (IRR), never tomans; volume counts the traded securities.
UNITS = {InstrumentType.STOCK: "share", InstrumentType.RIGHTS: "right", InstrumentType.FUND: "unit"}


class TsetmcClient:
    """Shared HTTP client: one session, minimum spacing between requests, small TTL cache."""

    def __init__(self, proxy: str | None = None, min_interval: float = 0.4, timeout: float = 30):
        self.http = requests.Session()
        self.http.headers.update(
            {"User-Agent": "Mozilla/5.0 (Forsyn research app)", "Accept": "application/json"}
        )
        if proxy:
            self.http.proxies = {"http": proxy, "https": proxy}
        self.min_interval, self.timeout = min_interval, timeout
        self._lock, self._last = threading.Lock(), 0.0
        self._cache: dict[str, tuple[float, Any]] = {}

    def get(self, path: str, ttl: float = 0) -> Any:
        if ttl and (hit := self._cache.get(path)) and time.monotonic() - hit[0] < ttl:
            return hit[1]
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        try:
            r = self.http.get(f"{BASE}/{path}", timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise AdapterError("unreachable", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if r.status_code == 429:
            raise AdapterError("rate_limited", "HTTP 429 from TSETMC")
        if r.status_code >= 400:
            kind = "bad_request" if r.status_code < 500 else "provider_error"
            raise AdapterError(kind, f"HTTP {r.status_code} from TSETMC for {path}")
        try:
            data = r.json()
        except ValueError as exc:
            raise AdapterError("provider_error", f"non-JSON response for {path}") from exc
        if ttl:
            self._cache[path] = (time.monotonic(), data)
        return data


class TsetmcAdapter(MarketDataAdapter):
    timeframes = (Timeframe.D1,)
    full_history = True

    def __init__(self, venue: str, client: TsetmcClient):
        self.source = "tsetmc"
        self.venue = venue
        self.client = client

    def _market_watch(self, paper_type: int) -> list[dict]:
        path = (
            "ClosingPrice/GetMarketWatch?market=0&industrialGroup="
            f"&paperTypes%5B0%5D={paper_type}&showTraded=false&withBestLimits=false&hEven=0&RefID=0"
        )
        return self.client.get(path, ttl=300)["marketwatch"]

    def list_instruments(self) -> list[InstrumentSpec]:
        prefixes = VENUE_PREFIXES[self.venue]
        specs = []
        for paper_type, (asset_class, itype) in PAPER_TYPES.items():
            for row in self._market_watch(paper_type):
                isin = row.get("insID") or ""
                if not isin.startswith(prefixes):
                    continue
                symbol, name = normalize_fa(row["lva"]), normalize_fa(row["lvc"])
                specs.append(
                    InstrumentSpec(
                        external_id=str(row["insCode"]), symbol=symbol, name=name,
                        asset_class=asset_class, instrument_type=itype, base_currency=None,
                        quote_currency="IRR", active=True, isin=isin, name_fa=name,
                        price_unit=f"IRR per {UNITS[itype]}", volume_unit=f"{UNITS[itype]}s",
                    )
                )  # fmt: skip
        return specs

    def fetch_bars(
        self, external_id: str, symbol: str, timeframe: Timeframe, since: datetime | None,
        limit: int,
    ) -> list[RawBar]:  # fmt: skip
        if timeframe != Timeframe.D1:
            raise AdapterError("bad_request", "TSETMC provides daily bars only")
        rows = self.client.get(f"ClosingPrice/GetClosingPriceDailyList/{external_id}/0")
        bars = [
            RawBar(
                ts=day_ts(parse_deven(r["dEven"])), open=r["priceFirst"], high=r["priceMax"],
                low=r["priceMin"], close=r["pDrCotVal"], volume=r["qTotTran5J"],
                official_close=r["pClosing"], turnover=r["qTotCap"], trades=int(r["zTotTran"]),
                ref_price=r["priceYesterday"],
            )
            for r in rows["closingPriceDaily"]
        ]  # fmt: skip
        return [b for b in bars if since is None or b.ts >= since]

    def fetch_corporate_actions(self, external_id: str) -> list[CorporateActionSpec]:
        adj = self.client.get(f"ClosingPrice/GetPriceAdjustList/{external_id}")["priceAdjust"]
        shares = self.client.get(f"Instrument/GetInstrumentShareChange/{external_id}")[
            "instrumentShareChange"
        ]
        return [
            CorporateActionSpec(
                "price_adjustment", parse_deven(a["dEven"]),
                price_before=a["pClosingNotAdjusted"], price_after=a["pClosing"],
            )
            for a in adj
        ] + [
            CorporateActionSpec(
                "share_change", parse_deven(s["dEven"]),
                shares_before=s["numberOfShareOld"], shares_after=s["numberOfShareNew"],
            )
            for s in shares
        ]  # fmt: skip

    def reference_calendars(self) -> dict[str, list[date]]:
        """Days with a TEDPIX value = days the Tehran market traded."""
        rows = self.client.get(f"Index/GetIndexB2History/{TEDPIX}", ttl=3600)["indexB2"]
        return {CALENDAR: sorted({parse_deven(r["dEven"]) for r in rows})}

    def ping(self) -> None:
        self.client.get(f"Instrument/GetInstrumentInfo/{TEDPIX}")
