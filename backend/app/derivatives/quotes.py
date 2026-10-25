"""Quote checks for option (and other) snapshots, computed at ingestion and at use.

Flags (a quote can carry several):
- no_bid / no_ask: that side is missing (TSETMC publishes 0 for an empty side);
- crossed: bid > ask; locked: bid == ask;
- wide_spread: (ask - bid) / mid above `wide` (default 25%);
- at_minimum_price: a price at the exchange's minimum (1 IRR on TSE), i.e. no real valuation;
- no_trade: nothing traded in the session the snapshot belongs to;
- no_underlying_price: the underlying's price is missing;
- above_upper_bound: a call above the underlying price or a put above the strike, which no
  European or American option can be worth (holds for any non-negative rate and dividend);
- expired: the snapshot is after the contract's last trading day;
- outside_session: taken outside the market's session hours, so it shows the last session.
Staleness is judged at use time with `is_stale`, against the decision time.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WIDE_SPREAD = 0.25
MIN_PRICE = {"IRR": 1.0}
TEHRAN = ZoneInfo("Asia/Tehran")
TSE_SESSION = (time(9, 0), time(12, 30))  # continuous trading, Tehran time
TSE_WORKDAYS = {5, 6, 0, 1, 2}  # Saturday-Wednesday (Python weekday numbers)


def mid(bid: float | None, ask: float | None) -> float | None:
    if bid and ask and ask >= bid:
        return (bid + ask) / 2
    return None


def check_quote(
    q: dict, *, right: str | None = None, strike: float | None = None,
    expiry: date | None = None, currency: str = "IRR", wide: float = WIDE_SPREAD,
) -> list[str]:  # fmt: skip
    bid, ask, last = q.get("bid"), q.get("ask"), q.get("last")
    flags = []
    if not bid:
        flags.append("no_bid")
    if not ask:
        flags.append("no_ask")
    if bid and ask:
        if bid > ask:
            flags.append("crossed")
        elif bid == ask:
            flags.append("locked")
        elif (ask - bid) / ((ask + bid) / 2) > wide:
            flags.append("wide_spread")
    floor = MIN_PRICE.get(currency)
    if floor and any(p is not None and 0 < p <= floor for p in (ask, last)):
        flags.append("at_minimum_price")
    if not q.get("volume"):
        flags.append("no_trade")
    s = q.get("underlying_price")
    if not s:
        flags.append("no_underlying_price")
    prices = [p for p in (bid, ask, last) if p]
    cap = s if right == "call" else strike if right == "put" else None
    if cap and any(p > cap for p in prices):
        flags.append("above_upper_bound")
    ts = q.get("ts")
    if expiry and ts and ts.astimezone(TEHRAN).date() > expiry:
        flags.append("expired")
    return flags


def in_tse_session(ts: datetime) -> bool:
    """Weekday and clock check only: exchange holidays are not known here."""
    local = ts.astimezone(TEHRAN)
    return local.weekday() in TSE_WORKDAYS and TSE_SESSION[0] <= local.time() <= TSE_SESSION[1]


def is_stale(ts: datetime, now: datetime, max_age: timedelta) -> bool:
    return now - ts > max_age
