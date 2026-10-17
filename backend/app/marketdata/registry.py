"""Known market-data venues and the adapters that serve them."""

from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.marketdata.ccxt_adapter import CcxtAdapter
from app.marketdata.tgju import TgjuAdapter
from app.marketdata.tsetmc import CALENDAR as XTEH
from app.marketdata.tsetmc import TsetmcAdapter, TsetmcClient
from app.marketdata.types import MarketDataAdapter
from app.marketdata.yahoo import YahooAdapter, YahooClient
from app.models import Venue

SPOT, SWAP = frozenset({"spot"}), frozenset({"swap"})
TSETMC_NOTES = (
    "Daily bars keyed by Tehran trading date; close is the last trade price, the exchange's "
    "official closing price is kept separately.",
    "Days without trades are not stored; gaps are trading days without trades.",
)


@dataclass(frozen=True)
class VenueDef:
    name: str
    kind: str  # ccxt | tsetmc | yahoo | tgju
    note: str
    country: str | None = None
    timezone: str = "UTC"
    calendar: str | None = None  # None = trades 24/7
    adjustable: bool = False  # corporate-action adjusted prices available
    adjustment: str | None = None  # inferred (reference-price method) | dividends
    continuous: bool = False  # trades 24/7 (gaps/freshness without a calendar)
    full_universe: bool = True  # sync lists every instrument (missing ones = delisted)
    notes: tuple[str, ...] = ()  # shown with every series from this source
    disclosures: bool = False  # Codal disclosures available
    ccxt_id: str = ""
    probe_symbol: str = "BTC/USDT"
    market_types: frozenset[str] = SPOT | SWAP


# Crypto reachability verified from the dev machine on 2026-10-17 without VPN: kucoin,
# kucoinfutures, bitget, gate OK; kraken, okx, bybit, binance, coinbase blocked.
VENUES: dict[str, VenueDef] = {
    # CCXT's kucoin class also lists perpetuals; they are imported via kucoin-futures only.
    "kucoin": VenueDef(
        "KuCoin",
        "ccxt",
        "spot, public endpoints",
        ccxt_id="kucoin",
        market_types=SPOT,
        continuous=True,
    ),
    "kucoin-futures": VenueDef(
        "KuCoin Futures",
        "ccxt",
        "perpetuals, public endpoints",
        ccxt_id="kucoinfutures",
        probe_symbol="BTC/USDT:USDT",
        market_types=SWAP,
        continuous=True,
    ),
    "bitget": VenueDef(
        "Bitget", "ccxt", "spot + perpetuals, public", ccxt_id="bitget", continuous=True
    ),
    "gate": VenueDef("Gate", "ccxt", "spot + perpetuals, public", ccxt_id="gate", continuous=True),
    "TSE": VenueDef(
        "Tehran Stock Exchange",
        "tsetmc",
        "stocks, rights, ETFs via TSETMC (daily, IRR)",
        country="IR",
        timezone="Asia/Tehran",
        calendar=XTEH,
        adjustable=True,
        adjustment="inferred",
        disclosures=True,
        notes=TSETMC_NOTES,
    ),
    "IFB": VenueDef(
        "Iran Fara Bourse",
        "tsetmc",
        "stocks incl. base market, rights, ETFs via TSETMC",
        country="IR",
        timezone="Asia/Tehran",
        calendar=XTEH,
        adjustable=True,
        adjustment="inferred",
        disclosures=True,
        notes=TSETMC_NOTES,
    ),
    "yahoo": VenueDef(
        "Yahoo Finance",
        "yahoo",
        "stocks, ETFs, FX, metal futures; unofficial keyless API, personal use",
        adjustable=True,
        adjustment="dividends",
        full_universe=False,
        notes=(
            "Unofficial Yahoo Finance API: data may be delayed and the service can change.",
            "Prices are split-adjusted by Yahoo; 'Adjusted' additionally adjusts for dividends.",
            "Daily bars keyed by local trading date; hourly bars by UTC open time.",
        ),
    ),
    "tgju": VenueDef(
        "TGJU (Tehran market reference)",
        "tgju",
        "free-market USD/EUR in IRR, Emami coin, 18k gold, gold ounce reference",
        country="IR",
        timezone="Asia/Tehran",
        full_universe=False,
        notes=(
            "Aggregated reference quotes published by TGJU, not executable prices at a venue.",
            "Some days carry a single quote (high = low); range-based indicators treat them "
            "with care.",
        ),
    ),
}


def enabled_venues() -> list[str]:
    s = get_settings()
    crypto = [c for c in s.crypto_venues if c in VENUES and VENUES[c].kind == "ccxt"]
    iran = ["TSE", "IFB", "tgju"] if s.iran_markets else []
    return crypto + iran + (["yahoo"] if s.yahoo else [])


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
    s = get_settings()
    if d.kind == "tsetmc":
        return TsetmcAdapter(code, tsetmc_client())
    if d.kind == "tgju":
        return TgjuAdapter(s.iran_proxy.get_secret_value() if s.iran_proxy else None)
    proxy = s.marketdata_proxy
    if d.kind == "yahoo":
        return YahooAdapter(
            YahooClient(proxy.get_secret_value() if proxy else None), s.yahoo_symbols
        )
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
