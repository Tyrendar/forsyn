from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import joinedload

from app.db import SessionDep
from app.models import AssetClass, Instrument, Venue
from app.persian import normalize_fa, search_variants
from app.schemas import InstrumentOut, InstrumentPage, VenueOut

router = APIRouter(tags=["instruments"])


@router.get("/venues", response_model=list[VenueOut])
def list_venues(session: SessionDep) -> list[Venue]:
    return list(session.scalars(select(Venue).order_by(Venue.code)))


@router.get("/instruments", response_model=InstrumentPage)
def list_instruments(
    session: SessionDep,
    q: str | None = Query(None, min_length=1, max_length=64, description="Symbol or name"),
    asset_class: AssetClass | None = None,
    venue: str | None = Query(None, max_length=32, description="Venue code"),
    active_only: bool = True,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> InstrumentPage:
    stmt = select(Instrument).join(Instrument.venue)
    exact = None
    if q:
        # Matches regardless of Arabic/Persian letter forms, digits, case and half-spaces.
        stmt = stmt.where(
            or_(*(Instrument.search_text.contains(v, autoescape=True) for v in search_variants(q)))
        )
        exact = func.lower(Instrument.symbol) == normalize_fa(q).lower()
    if asset_class:
        stmt = stmt.where(Instrument.asset_class == asset_class)
    if venue:
        stmt = stmt.where(Venue.code == venue)
    if active_only:
        stmt = stmt.where(Instrument.is_active.is_(True))

    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = session.scalars(
        stmt.options(joinedload(Instrument.venue))
        .order_by(
            *([case((exact, 0), else_=1)] if exact is not None else []),
            Instrument.symbol,
            Instrument.id,
        )
        .limit(limit)
        .offset(offset)
    )
    return InstrumentPage(
        items=[InstrumentOut.model_validate(r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/instruments/{instrument_id}", response_model=InstrumentOut)
def get_instrument(instrument_id: int, session: SessionDep) -> Instrument:
    inst = session.get(Instrument, instrument_id, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise HTTPException(404, "Instrument not found")
    return inst
