"""Default cost assumptions and trading constraints per venue/instrument kind.

These are ASSUMPTIONS for research, not quotes: verify fees, spreads and funding for your own
account, broker and instrument before relying on any backtest.
"""

from app.marketdata import registry
from app.models import AssetClass, Instrument, InstrumentType
from app.quant.backtest import Constraints, Costs


def cost_preset(inst: Instrument) -> tuple[Costs, str]:
    kind = registry.VENUES[inst.venue.code].kind if inst.venue.code in registry.VENUES else ""
    if kind == "ccxt":
        if inst.instrument_type == InstrumentType.PERPETUAL:
            return Costs(fee_bps=6, spread_bps=2, slippage_bps=3, funding_bps_per_day=3), (
                "Perpetual: taker fee ~0.06%, funding assumed constant 0.01%/8h (longs pay). "
                "Real funding varies and can reverse."
            )
        return Costs(fee_bps=10, spread_bps=2, slippage_bps=3), "Spot: taker fee ~0.10%."
    if kind == "tsetmc":
        return Costs(fee_bps=37, spread_bps=30, slippage_bps=20, sell_extra_bps=51), (
            "TSE/IFB: buy ~0.37%, sell ~0.88% incl. sales tax (verify the current schedule); "
            "spread/slippage are rough assumptions for liquid names."
        )
    if kind == "yahoo":
        if inst.asset_class == AssetClass.FOREX:
            return Costs(fee_bps=0, spread_bps=1, slippage_bps=1), "FX: ~1 pip spread on majors."
        if inst.instrument_type == InstrumentType.FUTURE:
            return Costs(fee_bps=1, spread_bps=1, slippage_bps=2), (
                "Continuous futures: rolls are not modelled (no roll costs or contract gaps)."
            )
        note = "US stocks/ETFs: commission-free broker assumed."
        return Costs(fee_bps=0, spread_bps=2, slippage_bps=3), note
    if kind == "tgju":
        return Costs(fee_bps=0, spread_bps=100, slippage_bps=0), (
            "TGJU prices are reference quotes, not executable; spread is a rough assumption."
        )
    return Costs(), "Generic assumption."


def constraints_for(inst: Instrument) -> tuple[Constraints, list[str]]:
    kind = registry.VENUES[inst.venue.code].kind if inst.venue.code in registry.VENUES else ""
    shortable = (
        inst.instrument_type == InstrumentType.PERPETUAL
        or (kind == "yahoo" and inst.asset_class == AssetClass.FOREX)
        or (kind == "yahoo" and inst.instrument_type == InstrumentType.FUTURE)
    )
    locked = kind in ("tsetmc", "tgju")
    notes = []
    if not shortable:
        notes.append("Short selling not allowed for this instrument (long/flat only).")
    if kind == "tsetmc":
        notes.append("Orders are not filled on sessions locked at one price (limit queues).")
    if kind == "tgju":
        notes.append("Backtests on reference quotes overstate what could actually be executed.")
    return Constraints(allow_short=shortable, skip_locked=locked), notes


def reference_only(inst: Instrument) -> bool:
    """Prices are reference quotes, not executable trades (no fill/hit-rate statistics)."""
    kind = registry.VENUES[inst.venue.code].kind if inst.venue.code in registry.VENUES else ""
    return kind == "tgju"
