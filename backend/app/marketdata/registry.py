"""Known market-data venues and the adapters that serve them."""

from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.marketdata.ccxt_adapter import CcxtAdapter
from app.marketdata.tsetmc import CALENDAR as XTEH
from app.marketdata.tsetmc import TsetmcAdapter, TsetmcClient
from app.marketdata.types import MarketDataAdapter
from app.models import Venue

SPOT, SWAP = frozenset({"spot"}), frozenset({"swap"})


@dataclass(frozen=True)
class VenueDef:
    name: str
    kind: str  # ccxt | tsetmc
    note: str
    country: str | None = None
    timezone: str = "UTC"
    calendar: str | None = None  # None = trades 24/7
    adjustable: bool = False  # corporate-action adjusted prices available
    disclosures: bool = False  # Codal disclosures available
    ccxt_id: str = ""
    probe_symbol: str = "BTC/USDT"
    market_types: frozenset[str] = SPOT | SWAP


# Crypto reachability verified from the dev machine on 2026-10-17 without VPN: kucoin,
# kucoinfutures, bitget, gate OK; kraken, okx, bybit, binance, coinbase blocked.
VENUES: dict[str, VenueDef] = {
    # CCXT's kucoin class also lists perpetuals; they are imported via kucoin-futures only.
    "kucoin": VenueDef(
        "KuCoin", "ccxt", "spot, public endpoints", ccxt_id="kucoin", market_types=SPOT
    ),
    "kucoin-futures": VenueDef(
        "KuCoin Futures",
        "ccxt",
        "perpetuals, public endpoints",
        ccxt_id="kucoinfutures",
        probe_symbol="BTC/USDT:USDT",
        market_types=SWAP,
    ),
    "bitget": VenueDef("Bitget", "ccxt", "spot + perpetuals, public", ccxt_id="bitget"),
    "gate": VenueDef("Gate", "ccxt", "spot + perpetuals, public", ccxt_id="gate"),
    "TSE": VenueDef(
        "Tehran Stock Exchange",
        "tsetmc",
        "stocks, rights, ETFs via TSETMC (daily, IRR)",
        country="IR",
        timezone="Asia/Tehran",
        calendar=XTEH,
        adjustable=True,
        disclosures=True,
    ),
    "IFB": VenueDef(
        "Iran Fara Bourse",
        "tsetmc",
        "stocks incl. base market, rights, ETFs via TSETMC",
        country="IR",
        timezone="Asia/Tehran",
        calendar=XTEH,
        adjustable=True,
        disclosures=True,
    ),
}


def enabled_venues() -> list[str]:
    s = get_settings()
    crypto = [c for c in s.crypto_venues if c in VENUES and VENUES[c].kind == "ccxt"]
    return crypto + (["TSE", "IFB"] if s.iran_markets else [])


@lru_cache
def tsetmc_client() -> TsetmcClient:
    proxy = get_settings().iran_proxy
    return TsetmcClient(proxy.get_secret_value() if proxy else None)


@lru_cache
def get_adapter(code: str) -> MarketDataAdapter:
    """Cached per venue so rate-limit state is shared by all callers."""
    if code not in enabled_venues():
        raise KeyError(code)
    d = VENUES[code]
    if d.kind == "tsetmc":
        return TsetmcAdapter(code, tsetmc_client())
    proxy = get_settings().marketdata_proxy
    return CcxtAdapter(
        code, d.ccxt_id, d.probe_symbol, d.market_types,
        proxy.get_secret_value() if proxy else None,
    )  # fmt: skip


def ensure_venue(session: Session, code: str) -> Venue:
    venue = session.scalar(select(Venue).where(Venue.code == code))
    if venue is None:
        d = VENUES[code]
        venue = Venue(code=code, name=d.name, country=d.country, timezone=d.timezone)
        session.add(venue)
        session.flush()
    return venue
