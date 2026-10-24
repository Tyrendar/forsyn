"""Crypto exchange adapter over CCXT public (keyless) market-data endpoints."""

from datetime import UTC, datetime
from typing import Any

import ccxt

from app.marketdata.types import (
    AdapterError,
    InstrumentSpec,
    MarketDataAdapter,
    RawBar,
    Timeframe,
)
from app.models import AssetClass, InstrumentType


def _classify(exc: Exception) -> AdapterError:
    if isinstance(exc, ccxt.RateLimitExceeded | ccxt.DDoSProtection):
        kind = "rate_limited"  # note: some geo-blocks (HTTP 403 via CDN) also surface here
    elif isinstance(exc, ccxt.NetworkError):
        kind = "unreachable"
    elif isinstance(exc, ccxt.BadRequest):
        kind = "bad_request"
    else:
        kind = "provider_error"
    return AdapterError(kind, f"{type(exc).__name__}: {str(exc)[:300]}")


class CcxtAdapter(MarketDataAdapter):
    """One CCXT exchange class (e.g. 'kucoin' spot or 'kucoinfutures' perpetuals).

    One instance per venue is reused so CCXT's built-in rate limiter is shared.
    """

    def __init__(
        self,
        source: str,
        exchange_id: str,
        probe_symbol: str = "BTC/USDT",
        market_types: frozenset[str] = frozenset({"spot", "swap"}),
        proxy: str | None = None,
        timeout_ms: int = 15000,
        exchange: Any | None = None,  # injectable for tests
    ):
        self.source = source
        self.probe_symbol = probe_symbol
        self.market_types = market_types  # CCXT market types this venue imports
        self.ex = exchange or getattr(ccxt, exchange_id)(
            {"enableRateLimit": True, "timeout": timeout_ms}
        )
        if proxy:
            if proxy.startswith("socks"):
                self.ex.socks_proxy = proxy
            else:
                self.ex.https_proxy = proxy

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ccxt.BaseError as exc:
            raise _classify(exc) from exc

    def list_instruments(self) -> list[InstrumentSpec]:
        markets = self._call(self.ex.load_markets, True)
        specs = []
        for m in markets.values():
            if m.get("spot") and "spot" in self.market_types:
                itype, label = InstrumentType.SPOT, "spot"
            elif m.get("swap") and "swap" in self.market_types:
                itype, label = InstrumentType.PERPETUAL, "perpetual"
            else:
                continue  # other types (dated futures, options) or served by another venue
            tick, lot = self._step(m, "price"), self._step(m, "amount")
            specs.append(
                InstrumentSpec(
                    external_id=str(m["id"]),
                    symbol=m["symbol"],
                    name=f"{m['base']}/{m['quote']} {label}",
                    asset_class=AssetClass.CRYPTO,
                    instrument_type=itype,
                    base_currency=m["base"],
                    quote_currency=m["quote"],
                    active=m.get("active") is not False,
                    price_unit=f"{m['quote']} per {m['base']}",
                    # CCXT documents spot OHLCV volume in base units; derivative venues differ
                    # (contracts or base), so it stays unknown there.
                    volume_unit=m["base"] if itype == InstrumentType.SPOT else None,
                    tick_size=tick,
                    lot_size=lot,
                )
            )
        return specs

    def _step(self, m: dict, key: str) -> float | None:
        """Minimum increment from CCXT precision (tick-size or decimal-places mode)."""
        p = (m.get("precision") or {}).get(key)
        if p is None:
            return None
        mode = getattr(self.ex, "precisionMode", None)
        if mode == ccxt.TICK_SIZE:
            return float(p)
        if mode == ccxt.DECIMAL_PLACES:
            return 10.0 ** -int(p)
        return None

    def fetch_bars(
        self, external_id: str, symbol: str, timeframe: Timeframe, since: datetime | None,
        limit: int,
    ) -> list[RawBar]:  # fmt: skip
        since_ms = int(since.timestamp() * 1000) if since else None
        rows = self._call(self.ex.fetch_ohlcv, symbol, timeframe.value, since_ms, limit)
        return [
            RawBar(
                ts=datetime.fromtimestamp(r[0] / 1000, UTC),
                open=float(r[1]),
                high=float(r[2]),
                low=float(r[3]),
                close=float(r[4]),
                volume=None if len(r) < 6 or r[5] is None else float(r[5]),
            )
            for r in rows
        ]

    def ping(self) -> None:
        """Cheapest real request; raises AdapterError when unreachable."""
        self._call(self.ex.fetch_ohlcv, self.probe_symbol, "1d", None, 1)
