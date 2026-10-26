"""Market rules for technical analysis, derived from venue and instrument metadata.

One place for market-specific behaviour (sessions, week boundaries, volume availability, price
limits, pip size), so indicator and pattern code stays market-agnostic.
"""

from dataclasses import asdict, dataclass

from app.marketdata import registry
from app.models import AssetClass, Instrument
from app.quant.presets import constraints_for, reference_only


@dataclass(frozen=True)
class MarketRules:
    venue_kind: str
    continuous: bool  # trades 24/7
    timezone: str
    week_anchor: str  # pandas weekly period: "W-SUN" = Mon-Sun, "W-FRI" = Sat-Fri
    executable: bool  # False for published reference quotes
    volume_expected: bool  # the source provides volume for this instrument
    shortable: bool
    price_limits: str  # how daily price limits are known, if they exist
    pip_size: float | None  # FX only
    price_unit: str | None
    volume_unit: str | None
    tick_size: float | None

    def to_dict(self) -> dict:
        return asdict(self)


def _pip(inst: Instrument) -> float | None:
    """Conventional pip: 0.01 for JPY-quoted pairs, else 0.0001 (depends on the quote only)."""
    if inst.asset_class != AssetClass.FOREX:
        return None
    return 0.01 if inst.quote_currency.upper() == "JPY" else 0.0001


def has_price_limits(inst: Instrument) -> bool:
    return rules_for(inst).price_limits.startswith("daily price limits")


def rules_for(inst: Instrument) -> MarketRules:
    v = registry.VENUES.get(inst.venue.code)
    kind = v.kind if v else ""
    ref = reference_only(inst)
    no_volume = kind == "tgju" or (kind == "yahoo" and inst.asset_class == AssetClass.FOREX)
    limits = {
        "tsetmc": "daily price limits apply; the band is not fetched, so limit sessions are "
        "inferred from single-price (locked) bars",
        "tgju": "not applicable (reference quotes)",
        "ccxt": "none (24/7 crypto venue)",
    }.get(kind, "not modelled (exchange circuit breakers / limit rules are not in the data)")
    return MarketRules(
        venue_kind=kind or "unknown",
        continuous=bool(v and v.continuous),
        timezone=v.timezone if v else "UTC",
        week_anchor="W-FRI" if v and v.country == "IR" else "W-SUN",
        executable=not ref,
        volume_expected=not no_volume,
        shortable=constraints_for(inst)[0].allow_short,
        price_limits=limits,
        pip_size=_pip(inst) if kind == "yahoo" else None,
        price_unit=inst.price_unit,
        volume_unit=inst.volume_unit,
        tick_size=inst.tick_size,
    )
