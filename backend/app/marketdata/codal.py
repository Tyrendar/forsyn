"""Codal (codal.ir) disclosure search: official filings of Iranian listed companies.

Verified 2026-10-17 from the dev machine (no VPN): search.codal.ir JSON API reachable, no key.
Timestamps are Solar Hijri, Tehran local time, in Persian digits.
"""

import threading
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime

import requests

from app.marketdata.types import AdapterError
from app.persian import normalize_fa, parse_jalali_datetime

SEARCH = "https://search.codal.ir/api/search/v2/q"
SITE = "https://www.codal.ir"


@dataclass(frozen=True, slots=True)
class DisclosureSpec:
    tracing_no: int
    symbol: str
    company_name: str
    title: str
    letter_code: str | None
    sent_at: datetime | None
    published_at: datetime
    published_at_jalali: str
    url: str | None  # disclosure page (includes the PDF); direct PDF links failed (HTTP 400)
    excel_url: str | None


def _abs(url: str | None) -> str | None:
    """Absolute https URL on codal.ir, or None (never javascript:/data:/foreign hosts)."""
    if not url:
        return None
    full = urllib.parse.urljoin(SITE + "/", url)
    parts = urllib.parse.urlsplit(full)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == "codal.ir" or host.endswith(".codal.ir")):
        return None
    return full


class CodalClient:
    def __init__(self, proxy: str | None = None, min_interval: float = 1.0, timeout: float = 30):
        self.http = requests.Session()
        self.http.headers.update(
            {"User-Agent": "Mozilla/5.0 (Forsyn research app)", "Accept": "application/json"}
        )
        if proxy:
            self.http.proxies = {"http": proxy, "https": proxy}
        self.min_interval, self.timeout = min_interval, timeout
        self._lock, self._last = threading.Lock(), 0.0

    def _get(self, params: dict) -> dict:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        try:
            r = self.http.get(SEARCH, params=params, timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise AdapterError("unreachable", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if r.status_code == 429:
            raise AdapterError("rate_limited", "HTTP 429 from Codal")
        if r.status_code >= 400:
            kind = "bad_request" if r.status_code < 500 else "provider_error"
            raise AdapterError(kind, f"HTTP {r.status_code} from Codal")
        try:
            return r.json()
        except ValueError as exc:
            raise AdapterError("provider_error", "non-JSON response from Codal") from exc

    def search(self, symbol: str, page: int = 1) -> tuple[list[DisclosureSpec], int]:
        """Newest-first letters for a symbol; returns (letters, total letter count)."""
        data = self._get({"Symbol": normalize_fa(symbol), "PageNumber": page, "search": "true"})
        out = []
        for x in data.get("Letters") or []:
            out.append(
                DisclosureSpec(
                    tracing_no=int(x["TracingNo"]),
                    symbol=normalize_fa(x["Symbol"]),
                    company_name=normalize_fa(x.get("CompanyName") or ""),
                    title=normalize_fa(x.get("Title") or ""),
                    letter_code=normalize_fa(x["LetterCode"]) if x.get("LetterCode") else None,
                    sent_at=parse_jalali_datetime(x["SentDateTime"])
                    if x.get("SentDateTime")
                    else None,
                    published_at=parse_jalali_datetime(x["PublishDateTime"]),
                    published_at_jalali=normalize_fa(x["PublishDateTime"]),
                    url=_abs(x.get("Url")),
                    excel_url=_abs(x.get("ExcelUrl")) if x.get("HasExcel") else None,
                )
            )
        return out, int(data.get("Total") or 0)
