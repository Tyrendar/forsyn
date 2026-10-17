"""Store Codal disclosures for an instrument."""

from dataclasses import asdict
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.marketdata.codal import CodalClient
from app.marketdata.service import upsert
from app.models import Disclosure, Instrument
from app.persian import normalize_fa


def refresh_disclosures(
    session: Session, instrument: Instrument, client: CodalClient, pages: int = 1
) -> tuple[int, int]:
    """Fetch the newest `pages` pages (20 letters each). Returns (stored, total at Codal)."""
    want = normalize_fa(instrument.symbol)
    stored, total = 0, 0
    for page in range(1, pages + 1):
        letters, total = client.search(instrument.symbol, page)
        # Codal's symbol search is a filter; keep only exact symbol matches to be safe.
        letters = [x for x in letters if x.symbol == want]
        if letters:
            now = datetime.now(UTC)
            rows = [
                dict(instrument_id=instrument.id, source="codal", retrieved_at=now, **asdict(x))
                for x in letters
            ]
            upsert(session, Disclosure, rows, ["source", "tracing_no"])
            session.commit()
            stored += len(rows)
        if page * 20 >= total:
            break
    return stored, total
