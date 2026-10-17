import time
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from app.api.marketdata import _instrument
from app.config import get_settings
from app.db import SessionDep
from app.marketdata import registry
from app.marketdata.codal import CodalClient
from app.marketdata.disclosures import refresh_disclosures
from app.marketdata.types import AdapterError
from app.models import Disclosure
from app.schemas import DisclosureListOut, DisclosureOut, DisclosureRefreshOut, VenueCheckOut

router = APIRouter(tags=["disclosures"])


@lru_cache
def codal_client() -> CodalClient:
    proxy = get_settings().iran_proxy
    return CodalClient(proxy.get_secret_value() if proxy else None)


Codal = Annotated[CodalClient, Depends(codal_client)]


def _check_supported(code: str) -> None:
    d = registry.VENUES.get(code)
    if not (d and d.disclosures):
        raise HTTPException(404, f"Disclosures are not available for venue '{code}'")


@router.post("/disclosures/check", response_model=VenueCheckOut)
def check_codal(codal: Codal) -> VenueCheckOut:
    t0 = time.perf_counter()
    try:
        codal.search("فولاد")
        err = None
    except AdapterError as exc:
        err = exc
    return VenueCheckOut(
        code="codal",
        ok=err is None,
        latency_ms=int((time.perf_counter() - t0) * 1000),
        error_kind=err.kind if err else None,
        error=str(err) if err else None,
    )


@router.post(
    "/instruments/{instrument_id}/disclosures/refresh", response_model=DisclosureRefreshOut
)
def refresh(
    instrument_id: int, session: SessionDep, codal: Codal, pages: int = Query(1, ge=1, le=10)
) -> DisclosureRefreshOut:
    inst = _instrument(session, instrument_id)
    _check_supported(inst.venue.code)
    try:
        stored, total = refresh_disclosures(session, inst, codal, pages)
    except AdapterError as exc:
        session.rollback()
        raise HTTPException(502, f"codal: {exc.kind}: {exc}") from exc
    return DisclosureRefreshOut(stored=stored, total_at_source=total)


@router.get("/instruments/{instrument_id}/disclosures", response_model=DisclosureListOut)
def list_disclosures(
    instrument_id: int, session: SessionDep, limit: int = Query(50, ge=1, le=200)
) -> DisclosureListOut:
    inst = _instrument(session, instrument_id)
    _check_supported(inst.venue.code)
    rows = session.scalars(
        select(Disclosure)
        .where(Disclosure.instrument_id == inst.id)
        .order_by(Disclosure.published_at.desc())
        .limit(limit)
    )
    return DisclosureListOut(
        items=[DisclosureOut.model_validate(r) for r in rows],
        source="codal.ir",
        note="Official filings as published on Codal; titles are the issuer's own wording.",
    )
