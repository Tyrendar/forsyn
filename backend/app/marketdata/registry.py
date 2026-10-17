"""Known market-data venues and the adapters that serve them."""

from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.marketdata.ccxt_adapter import CcxtAdapter
from app.marketdata.types import MarketDataAdapter
from app.models import Venue


@dataclass(frozen=True)
class VenueDef:
    name: str
    ccxt_id: str
    probe_symbol: str
    note: str
    market_types: frozenset[str]


SPOT, SWAP = frozenset({"spot"}), frozenset({"swap"})

# Reachability verified from the dev machine on 2026-10-17 without VPN: kucoin, kucoinfutures,
# bitget, gate OK; kraken, okx, bybit, binance, coinbase blocked (403 / network error).
VENUES: dict[str, VenueDef] = {
    # CCXT's kucoin class also lists perpetuals; they are imported via kucoin-futures only.
    "kucoin": VenueDef("KuCoin", "kucoin", "BTC/USDT", "spot, public endpoints", SPOT),
    "kucoin-futures": VenueDef(
        "KuCoin Futures", "kucoinfutures", "BTC/USDT:USDT", "perpetuals, public endpoints", SWAP
    ),
    "bitget": VenueDef("Bitget", "bitget", "BTC/USDT", "spot + perpetuals, public", SPOT | SWAP),
    "gate": VenueDef("Gate", "gate", "BTC/USDT", "spot + perpetuals, public", SPOT | SWAP),
}


def enabled_venues() -> list[str]:
    return [c for c in get_settings().crypto_venues if c in VENUES]


@lru_cache
def get_adapter(code: str) -> MarketDataAdapter:
    """Cached per venue so rate-limit state is shared by all callers."""
    if code not in enabled_venues():
        raise KeyError(code)
    d = VENUES[code]
    proxy = get_settings().marketdata_proxy
    return CcxtAdapter(
        code, d.ccxt_id, d.probe_symbol, d.market_types,
        proxy.get_secret_value() if proxy else None,
    )  # fmt: skip


def ensure_venue(session: Session, code: str) -> Venue:
    venue = session.scalar(select(Venue).where(Venue.code == code))
    if venue is None:
        venue = Venue(code=code, name=VENUES[code].name, country=None, timezone="UTC")
        session.add(venue)
        session.flush()
    return venue
