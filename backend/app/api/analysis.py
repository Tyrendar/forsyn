from typing import Any

from fastapi import APIRouter, Query

from app.analysis.technical import multi_timeframe, technical_report
from app.api.marketdata import AdapterFor, _adapter, _instrument
from app.db import SessionDep
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe

router = APIRouter(tags=["analysis"])


@router.get("/instruments/{instrument_id}/analysis/technical", response_model=dict[str, Any])
def technical(
    instrument_id: int,
    timeframe: Timeframe,
    session: SessionDep,
    adjusted: bool = Query(True, description="Use corporate-action adjusted prices if available"),
    window: int = Query(500, ge=50, le=5000, description="Bars returned for chart overlays"),
    notional: float | None = Query(
        None, gt=0, description="Position value (quote currency) to check against traded value"
    ),
) -> dict:
    """Deterministic indicators, structure and data-quality warnings, computed over the full
    stored history (so warm-up never affects the latest values)."""
    inst = _instrument(session, instrument_id)
    ls = load_series(session, inst, timeframe, adjusted)
    return technical_report(session, ls, window, notional=notional)


@router.get("/instruments/{instrument_id}/analysis/mtf", response_model=dict[str, Any])
def mtf(instrument_id: int, session: SessionDep, adapter_for: AdapterFor) -> dict:
    inst = _instrument(session, instrument_id)
    adapter = _adapter(adapter_for, inst.venue.code)
    return multi_timeframe(session, inst, list(adapter.timeframes))
