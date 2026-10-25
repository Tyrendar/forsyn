"""Strategies on stored option contracts: entry prices from quotes, each leg's selected model,
and TSE constraints.

- Entry prices: `executable` (default) buys at the ask and sells at the bid of the latest
  snapshot; a missing side makes the strategy `unavailable` (never silently priced at the
  midpoint). `mid` prices at the quote midpoint and is labelled `indicative`. The underlying has
  no stored bid/ask: it enters at its last trade plus the venue's cost preset.
- Volatility per leg: its midpoint IV (converged), so each leg reprices with its own level;
  model, rate and carry come from the leg's valuation (contract-aware selection).
- Fees: option commissions only when the caller gives `option_fee_bps` (no verified schedule);
  otherwise not modelled and disclosed.
- TSE constraints: whole contracts; quantity against the displayed size at the best level; no
  short underlying (not allowed on TSE); the daily price band from TSETMC (fetched on request)
  to check entry prices and to count the sessions a scenario move needs at the band limit.
"""

import math
from collections.abc import Callable
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.derivatives import strategies as E
from app.derivatives import valuation as V
from app.derivatives.results import ORDER, Result
from app.models import Instrument, InstrumentType
from app.quant.presets import constraints_for, cost_preset

BASES = ("executable", "mid")


def build(session: Session, underlying: Instrument, template: str, strikes: list[float],
          expiries: list[date], qty: float = 1, direction: str = "long") -> list[dict]:  # fmt: skip
    """Template -> legs on listed contracts ({instrument_id, kind, qty})."""
    specs = E.template_legs(template, strikes, expiries, qty, direction)
    legs, missing, mult = [], [], set()
    for s in specs:
        if s["kind"] == "underlying":
            legs.append({"instrument_id": underlying.id, "kind": "underlying", "ratio": s["qty"]})
            continue
        inst = session.scalar(
            select(Instrument).where(
                Instrument.underlying_id == underlying.id,
                Instrument.instrument_type == InstrumentType.OPTION,
                Instrument.option_right == s["right"],
                Instrument.strike == s["strike"],
                Instrument.expiry_date == s["expiry"],
                Instrument.is_active.is_(True),
            )
        )
        if inst is None:
            missing.append(f"{s['right']} {s['strike']:g} {s['expiry']}")
            continue
        mult.add(inst.contract_multiplier)
        legs.append({"instrument_id": inst.id, "kind": "option", "qty": s["qty"]})
    if missing:
        raise E.InvalidStrategy(f"no listed contract for: {', '.join(missing)}")
    for leg in legs:  # the underlying covers the option contracts' size
        if leg["kind"] == "underlying":
            if len(mult) != 1 or None in mult:
                raise E.InvalidStrategy("option legs need one known multiplier to size the stock")
            leg["qty"] = leg.pop("ratio") * next(iter(mult))
    return legs


def _band(get: Callable[[str], object], inst: Instrument) -> dict:
    info = (get(f"Instrument/GetInstrumentInfo/{inst.external_id}") or {})["instrumentInfo"]
    st = info["staticThreshold"]
    return {"min": float(st["psGelStaMin"]), "max": float(st["psGelStaMax"])}


def analyze(
    session: Session,
    underlying: Instrument,
    legs_in: list[dict],
    as_of: datetime | None = None,
    basis: str = "executable",
    option_fee_bps: float | None = None,
    get: Callable[[str], object] | None = None,
) -> dict:
    as_of = as_of or datetime.now(UTC)
    if basis not in BASES:
        raise E.InvalidStrategy(f"basis must be one of {BASES}")
    res = Result("valid", "strategy", "multi-leg (each leg's selected model)", "strategy-1.0")
    res.assumptions += [
        "exit, exercise and settlement costs not included",
        "short-option collateral (margin) not modelled",
        "values before expiry hold each leg's midpoint IV constant (plus the scenario shift)",
    ]
    ids = [x["instrument_id"] for x in legs_in]
    snaps = V.latest_snapshots(session, ids, as_of)
    costs, cost_note = cost_preset(underlying)
    legs, info, blocked, spot = [], [], [], None
    for i, x in enumerate(legs_in):
        inst = session.get(Instrument, x["instrument_id"])
        qty = float(x["qty"])
        if inst is None:
            raise E.InvalidStrategy(f"leg {i + 1}: instrument {x['instrument_id']} not found")
        if x["kind"] == "underlying":
            if inst.id != underlying.id:
                raise E.InvalidStrategy(f"leg {i + 1}: a different underlying")
            info.append({"kind": "underlying", "instrument_id": inst.id, "symbol": inst.symbol,
                         "qty": qty})  # fmt: skip
            continue
        if inst.instrument_type != InstrumentType.OPTION or inst.underlying_id != underlying.id:
            raise E.InvalidStrategy(f"leg {i + 1}: not an option on {underlying.symbol}")
        val = V.value(session, inst, as_of, snap=snaps.get(inst.id)).to_dict()
        v = val["value"]
        row = {"kind": "option", "instrument_id": inst.id, "symbol": inst.symbol, "qty": qty,
               "right": inst.option_right, "strike": inst.strike,
               "expiry": inst.expiry_date.isoformat(), "model": val["model"],
               "valuation_status": val["status"], "quotes": v.get("quotes")}  # fmt: skip
        info.append(row)
        if val["status"] == "unavailable":
            blocked.append(f"{inst.symbol}: {val['reason']}")
            continue
        if val["status"] != "valid":
            res.status = max(res.status, val["status"], key=ORDER.__getitem__)
            res.assumptions += [a for a in val["assumptions"] if a not in res.assumptions]
        if not v.get("T_years"):
            blocked.append(f"{inst.symbol}: {val.get('reason') or 'expires at the valuation time'}")
            continue
        q = v.get("quotes") or {}
        side = "ask" if qty > 0 else "bid"
        price = q.get(side) if basis == "executable" else q.get("mid")
        if not price:
            need = f"{side} (to {'buy' if qty > 0 else 'sell'})" if basis == "executable" else "mid"
            blocked.append(f"{inst.symbol}: no {need}")
            continue
        snap = snaps.get(inst.id)
        shown = snap and (snap.ask_size if qty > 0 else snap.bid_size)
        if basis == "executable" and shown and abs(qty) > shown:
            res.warnings.append(f"{inst.symbol}: {abs(qty):g} contracts exceed the {shown:g} "
                                f"shown at the best {side}")  # fmt: skip
        iv = (v.get("iv") or {}).get("mid") or {}
        m = v.get("multiplier") or inst.contract_multiplier
        fee = abs(qty * m * price) * option_fee_bps / 1e4 if option_fee_bps is not None else 0.0
        row |= {"entry": price, "entry_basis": side if basis == "executable" else "mid",
                "sigma": iv.get("iv") if iv.get("status") == "converged" else None,
                "multiplier": m, "fee": fee,
                "american_premium": (v.get("exercise_sensitivity") or {}).get(
                    "american_premium")}  # fmt: skip
        spot = spot if spot is not None else v["spot"]
        if abs(v["spot"] - spot) > 1e-9:
            res.warnings.append("legs carry different underlying prices (separate snapshots)")
        legs.append(E.Leg("option", qty, price, inst.option_right, inst.strike, v["T_years"], m,
                          row["sigma"], v["rate_cc"], v["dividend_yield"], val["model"], fee,
                          inst.symbol))  # fmt: skip
    if blocked or spot is None:
        res.status = "unavailable"
        res.reason = "; ".join(blocked) or "the strategy needs at least one option leg"
        res.value = {"legs": info, "basis": basis}
        return res.to_dict()
    for row in info:
        if row["kind"] != "underlying":
            continue
        if row["qty"] < 0 and not constraints_for(underlying)[0].allow_short:
            raise E.InvalidStrategy(f"short {underlying.symbol} is not allowed on this venue")
        fee = abs(row["qty"]) * spot * costs.per_side + max(0.0, -row["qty"]) * spot * (
            costs.sell_extra_bps / 1e4
        )
        row |= {"entry": spot, "entry_basis": "last trade + cost preset", "fee": fee}
        legs.append(E.Leg("underlying", row["qty"], spot, fee=fee, label=underlying.symbol))
        res.assumptions.append(f"underlying enters at its last trade; costs: {cost_note}")
    if res.status != "valid":
        res.warnings.append(f"option legs valued {res.status}: see the assumptions")
    if basis == "mid":
        res.degrade("indicative", "priced at quote midpoints: not executable prices")
    if option_fee_bps is None:
        res.degrade("indicative", "option commissions not modelled (no verified schedule)")
    if any(leg.kind == "option" and leg.sigma is None for leg in legs):
        res.degrade("indicative", "a leg has no converged midpoint IV")
    short = [r for r in info if r["kind"] == "option" and r["qty"] < 0]
    if any((r.get("american_premium") or 0) > 0 for r in short):
        res.warnings.append(
            "short legs could be assigned early if the contracts are American "
            "(exercise style unverified): see each leg's american_premium"
        )
    out = E.analyze(legs, spot)
    res.warnings += out.pop("warnings")
    out |= {"legs": info, "basis": basis, "as_of": as_of.isoformat()}
    out["limits"] = _limits(get, underlying, info, out, session) if get else {
        "checked": False, "reason": "price bands not fetched (pass check_limits)"}  # fmt: skip
    res.warnings += out["limits"].pop("warnings", [])
    res.value = out
    return res.to_dict()


def _limits(get, underlying: Instrument, info: list[dict], out: dict, session) -> dict:
    try:
        band = _band(get, underlying)
    except Exception as exc:  # network or format: report, never guess a band
        return {"checked": False, "reason": f"TSETMC instrument info unavailable: {exc}"}
    warns = []
    pct = (band["max"] - band["min"]) / (band["max"] + band["min"])
    S = out["spot"]
    if S >= band["max"] or S <= band["min"]:
        warns.append(f"{underlying.symbol} is at its daily price limit: it may not trade today")
    legs = {}
    for r in info:
        if r["kind"] != "option":
            continue
        try:
            b = _band(get, session.get(Instrument, r["instrument_id"]))
        except Exception as exc:
            legs[r["symbol"]] = {"checked": False, "reason": str(exc)}
            continue
        ok = b["min"] <= r["entry"] <= b["max"]
        legs[r["symbol"]] = b | {"entry_within_band": ok}
        if not ok:
            warns.append(f"{r['symbol']}: entry {r['entry']:g} outside today's band")
    sessions = None
    if pct > 0 and out.get("scenarios"):
        step = math.log(1 + pct)
        sessions = [math.ceil(round(abs(math.log(1 + s)) / step, 9)) for s in
                    out["scenarios"]["spot_shocks"]]  # fmt: skip
    return {"checked": True, "underlying_band": band, "band_pct": pct, "options": legs,
            "sessions_needed_per_shock": sessions, "warnings": warns,
            "note": "Daily bands from TSETMC instrument info, today only; a move beyond the "
                    "band takes several sessions (scenario P&L is reached later)."}  # fmt: skip
