"""TSE / IFB equity options from TSETMC's option market watch.

Contract terms come from the feed's own fields: the underlying's instrument code, strike,
expiry (Gregorian), contract size and the call/put side of each pair. The Persian contract name
also encodes underlying, strike and expiry (Solar Hijri); it is used only as a cross-check, and
a contract whose name disagrees with the fields is skipped rather than guessed.

Not published by the feed, so recorded as such:
- exercise style: European according to the TSE options launch notice (2016, secondary source,
  not verified against the current contract specification);
- settlement method: unknown;
- quote timestamps: none per row, so snapshots carry the retrieval time (`ts_basis`).
Premiums are IRR per underlying share; one contract covers `contract_multiplier` shares.
"""

import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime

import jdatetime
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.derivatives.quotes import check_quote, in_tse_session
from app.models import Instrument, InstrumentType, QuoteSnapshot, Venue
from app.persian import normalize_fa

FEEDS = (0, 1)  # the two market sections TSETMC publishes the option market watch in
SOURCE = "tsetmc-options"
EXERCISE_STYLE = "european"
TERMS_SOURCE = (
    "TSETMC option market watch (underlying, strike, expiry, size); exercise style per TSE "
    "options launch notice 2016 (secondary, unverified); settlement not published"
)
_NAME = re.compile(r"^اختیار(خ|ف)\s*(.+?)-(\d+)-(\d{4}|\d{2})/?(\d{2})/?(\d{2})$")


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _greg(yyyymmdd) -> date | None:
    s = str(yyyymmdd or "")
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return None


def parse_name(name: str) -> dict | None:
    """'اختیارخ اهرم-30000-1405/08/27' (or '-05/08/27') -> right, underlying, strike, expiry
    (Gregorian)."""
    m = _NAME.match(normalize_fa(name or "").strip())
    if not m:
        return None
    side, ua, strike, y, mo, d = m.groups()
    try:
        year = int(y) + (1400 if len(y) == 2 else 0)  # some names use a 2-digit year
        expiry = jdatetime.date(year, int(mo), int(d)).togregorian()
    except ValueError:
        return None
    return {
        "right": "call" if side == "خ" else "put",
        "underlying": ua.strip(),
        "strike": float(strike),
        "expiry": expiry,
    }


def contracts(row: dict) -> list[tuple[dict | None, str | None]]:
    """The call and put of one market-watch row as (contract, skip reason)."""
    out = []
    strike, expiry = _num(row.get("strikePrice")), _greg(row.get("endDate"))
    for side, right in (("C", "call"), ("P", "put")):
        name = row.get(f"lVal30_{side}") or ""
        code = row.get(f"insCode_{side}")
        if not code or not strike or not expiry or not row.get("uaInsCode"):
            out.append((None, "bad_row"))
            continue
        n = parse_name(name)
        if n is None or n["right"] != right or n["strike"] != strike or n["expiry"] != expiry:
            out.append((None, "terms_mismatch"))
            continue
        out.append(
            (
                {
                    "external_id": str(code),
                    "symbol": row.get(f"lVal18AFC_{side}") or name,
                    "name": name,
                    "right": right,
                    "strike": strike,
                    "expiry": expiry,
                    "multiplier": _num(row.get("contractSize")),
                    "underlying_code": str(row["uaInsCode"]),
                    "quote": {
                        "bid": _num(row.get(f"pMeDem_{side}")),
                        "bid_size": _num(row.get(f"qTitMeDem_{side}")),
                        "ask": _num(row.get(f"pMeOf_{side}")),
                        "ask_size": _num(row.get(f"qTitMeOf_{side}")),
                        "last": _num(row.get(f"pDrCotVal_{side}")),
                        "close": _num(row.get(f"pClosing_{side}")),
                        "volume": _num(row.get(f"qTotTran5J_{side}")) or 0.0,
                        "trades": int(row.get(f"zTotTran_{side}") or 0),
                        "open_interest": float(row.get(f"oP_{side}") or 0),
                        "underlying_price": _num(row.get("pDrCotVal_UA")),
                    },
                },
                None,
            )
        )
    return out


def fetch_rows(get: Callable[[str], object]) -> list[dict]:
    rows = []
    for feed in FEEDS:
        data = get(f"Instrument/GetInstrumentOptionMarketWatch/{feed}")
        rows += (data or {}).get("instrumentOptMarketWatch", []) if isinstance(data, dict) else []
    return rows


def sync(session: Session, get: Callable[[str], object], now: datetime | None = None) -> dict:
    """Upsert option contracts (linked to stored underlyings) and store one quote snapshot each."""
    now = now or datetime.now(UTC)
    rows = fetch_rows(get)
    parsed, skipped = [], Counter()
    for r in rows:
        for c, why in contracts(r):
            if c is None:
                skipped[why] += 1
            else:
                parsed.append(c)
    codes = {c["underlying_code"] for c in parsed}
    under = {
        i.external_id: i
        for i in session.scalars(
            select(Instrument)
            .join(Venue)
            .options(joinedload(Instrument.venue))
            .where(
                Venue.code.in_(("TSE", "IFB")),
                Instrument.external_id.in_(codes),
                Instrument.instrument_type != InstrumentType.OPTION,
            )
        )
    }
    existing = {
        (i.venue_id, i.external_id): i
        for i in session.scalars(
            select(Instrument)
            .join(Venue)
            .where(
                Venue.code.in_(("TSE", "IFB")), Instrument.instrument_type == InstrumentType.OPTION
            )
        )
    }
    created = updated = 0
    seen, flags = set(), Counter()
    session_flag = [] if in_tse_session(now) else ["outside_session"]
    for c in parsed:
        ua = under.get(c["underlying_code"])
        if ua is None:
            skipped["underlying_not_synced"] += 1
            continue
        fields = dict(
            symbol=c["symbol"],
            name=c["name"],
            name_fa=c["name"],
            asset_class=ua.asset_class,
            instrument_type=InstrumentType.OPTION,
            base_currency=None,
            quote_currency="IRR",
            is_active=c["expiry"] >= now.date(),
            price_unit="IRR per underlying share",
            volume_unit="contracts",
            underlying_id=ua.id,
            contract_multiplier=c["multiplier"],
            strike=c["strike"],
            expiry_date=c["expiry"],
            option_right=c["right"],
            exercise_style=EXERCISE_STYLE,
            settlement=None,
            terms_source=TERMS_SOURCE,
            calendar=ua.calendar,
        )
        key = (ua.venue_id, c["external_id"])
        if key in seen:
            skipped["listed_in_both_feeds"] += 1
            continue
        seen.add(key)
        inst = existing.get(key)
        if inst is None:
            inst = Instrument(venue_id=ua.venue_id, external_id=c["external_id"], **fields)
            session.add(inst)
            created += 1
        elif any(getattr(inst, k) != v for k, v in fields.items()):
            for k, v in fields.items():
                setattr(inst, k, v)
            updated += 1
        session.flush()
        q = c["quote"] | {"ts": now}
        f = check_quote(q, right=c["right"], strike=c["strike"], expiry=c["expiry"]) + session_flag
        flags.update(f)
        session.add(
            QuoteSnapshot(
                instrument_id=inst.id,
                ts=now,
                ts_basis="retrieval",
                source=SOURCE,
                retrieved_at=now,
                flags=f,
                **c["quote"],
            )
        )
    deactivated = 0
    for key, inst in existing.items():
        if key not in seen and inst.is_active:
            inst.is_active = False  # no longer listed (expired or delisted); history kept
            deactivated += 1
    session.commit()
    return {
        "rows": len(rows),
        "contracts": len(seen),
        "created": created,
        "updated": updated,
        "deactivated": deactivated,
        "skipped": dict(skipped),
        "snapshots": len(seen),
        "snapshot_ts": now.isoformat(),
        "flag_counts": dict(flags),
    }
