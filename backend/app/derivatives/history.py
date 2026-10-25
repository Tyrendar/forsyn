"""Refresh the history the volatility analytics need: the underlying's daily bars, the daily
bars of its live option contracts, and past IRR-TBILL curves from treasury-bill closes."""

import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.derivatives import rates
from app.marketdata import service
from app.marketdata.types import AdapterError, MarketDataAdapter, Timeframe
from app.models import Instrument, InstrumentType, RatePoint


def refresh(
    session: Session,
    underlying: Instrument,
    adapter_for: Callable[[str], MarketDataAdapter],
    get: Callable[[str], object],
    now: datetime | None = None,
) -> dict:
    now = now or datetime.now(UTC)
    t0 = time.perf_counter()
    out: dict = {"errors": []}
    ad = adapter_for(underlying.venue.code)
    out["underlying_bars"] = service.refresh_bars(session, underlying, Timeframe.D1, ad).stored
    opts = list(
        session.scalars(
            select(Instrument)
            .options(joinedload(Instrument.venue))
            .where(
                Instrument.underlying_id == underlying.id,
                Instrument.instrument_type == InstrumentType.OPTION,
                Instrument.is_active,
            )
        )
    )
    stored = 0
    for o in opts:
        try:
            stored += service.refresh_bars(
                session, o, Timeframe.D1, adapter_for(o.venue.code)
            ).stored
        except AdapterError as exc:
            out["errors"].append(f"{o.symbol}: {exc}")
    out |= {"contracts": len(opts), "option_bars": stored}
    have = set(session.scalars(select(RatePoint.as_of).where(RatePoint.curve == "IRR-TBILL")))
    pts, skipped = rates.bill_history(get, now, have)
    out |= {
        "curve_points": rates.store(session, pts),
        "curve_days": len({p["as_of"] for p in pts}),
        "curve_skipped": skipped,
        "seconds": round(time.perf_counter() - t0, 1),
    }
    return out
