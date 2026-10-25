"""Deterministic conditional trade plans (no LLM).

A plan exists only when the investment board decided LONG or SHORT. Levels come from computed
support/resistance and ATR; costs from the venue's cost preset; size from the user's risk
settings. Every number is calculated here and labelled with how it was derived.
"""

import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.board_schemas import LONG, SHORT
from app.agents.evidence import _adjust
from app.analysis.technical import technical_report
from app.marketdata import registry
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from app.models import (
    AnalystReport,
    AssetClass,
    BoardReview,
    Disclosure,
    Instrument,
    InstrumentType,
)
from app.quant.presets import cost_preset
from app.trading.settings import RiskSettings

TF = Timeframe.D1


def venue_kind(inst: Instrument) -> str:
    v = registry.VENUES.get(inst.venue.code)
    return v.kind if v else ""


def leveraged(inst: Instrument) -> bool:
    """Instruments where notional above capital is possible (margin / derivatives)."""
    return inst.instrument_type in (InstrumentType.PERPETUAL, InstrumentType.FUTURE) or (
        inst.asset_class == AssetClass.FOREX
    )


def market_view(db: Session, inst: Instrument) -> dict:
    """Latest daily market facts, loaded fresh by both the planner and the risk gate."""
    ls = load_series(db, inst, TF, adjusted=_adjust(inst, TF))
    rep = technical_report(db, ls)
    df = ls.frame()
    last = df.iloc[-1] if len(df) else None
    return {
        "last_close": rep.get("last_close"),
        "last_ts": rep.get("as_of"),
        "atr": (rep.get("volatility") or {}).get("atr14"),
        "levels": rep.get("levels") or [],
        "freshness": rep["freshness"],
        "adv": (rep.get("liquidity") or {}).get("avg_traded_value_20"),
        "locked_last": bool(last is not None and last["high"] == last["low"]),
        "bars": len(df),
        "warnings": rep["warnings"],
        "data_quality": rep["data_quality"],
        "setups": next(
            (m["findings"] for m in rep.get("modules", []) if m["module"] == "setups"), []
        ),  # fmt: skip
        "validation": rep.get("validation") or {},
    }


def setup_evidence(mv: dict, direction: str) -> dict:
    """Read-only context from the technical event study for the board's direction. It does not
    change the entry, stop, size or any risk check."""
    v = mv.get("validation") or {}
    side = [r for r in v.get("results", []) if r["direction"] == direction]
    return {
        "live_setups": [
            {
                "name": f["name"],
                "status": f["status"],
                "signal": f["detected_at"],
                "invalidation_price": f["invalidation_price"],
                "rr_after_costs": f["details"]["reward_to_risk_after_costs"],
                "validation": f["details"]["validation"]["label"],
            }
            for f in mv.get("setups", [])
            if f["details"]["side"] == direction
        ],  # fmt: skip
        "family_labels": {r["family"]: r["label"] for r in side},
        "availability": v.get("availability", "unavailable"),
        "note": "Read-only, from the daily event study (next-open entry, fixed horizon, preset "
        "costs). It does not change the entry, stop, size or the risk gate.",
    }


def decision_as_of(db: Session, review: BoardReview) -> str | None:
    """Timestamp of the latest bar the analysts saw (from the technical evidence)."""
    tech = db.scalar(
        select(AnalystReport).where(
            AnalystReport.run_id == review.analysis_run_id, AnalystReport.agent == "technical"
        )
    )
    stamps = [e.get("as_of") for e in (tech.evidence["items"] if tech else []) if e.get("as_of")]
    return max(stamps) if stamps else None


def unit_economics(inst: Instrument, direction: str, entry: float, stop: float, target: float,
                   holding_bars: int | None) -> dict:  # fmt: skip
    """Per-unit risk, reward and costs. Also used by the risk gate to recompute independently."""
    costs, note = cost_preset(inst)
    sign = 1 if direction == "long" else -1
    c_in = costs.per_side + (costs.sell_extra_bps / 1e4 if sign < 0 else 0)
    c_out = costs.per_side + (costs.sell_extra_bps / 1e4 if sign > 0 else 0)
    # Funding: longs pay on perpetuals. Funding a short might receive is not counted.
    funding = costs.funding_bps_per_day / 1e4 * (holding_bars or 0) if sign > 0 else 0.0
    risk = sign * (entry - stop)
    reward = sign * (target - entry)
    cost_target = entry * (c_in + funding) + target * c_out
    cost_stop = entry * (c_in + funding) + stop * c_out
    return {
        "risk": risk,
        "reward": reward,
        "cost_at_target": cost_target,
        "cost_at_stop": cost_stop,
        "loss_at_stop": risk + cost_stop,
        "rr_before_costs": reward / risk if risk > 0 else None,
        "rr_after_costs": (reward - cost_target) / (risk + cost_stop) if risk > 0 else None,
        "cost_note": note,
        "funding_counted_bars": holding_bars if costs.funding_bps_per_day and sign > 0 else 0,
        "round_trip_cost_pct": (c_in + c_out + funding) * 100,
    }


def _levels(mv: dict, direction: str) -> tuple[dict, dict, list[dict]]:
    c, atr, sign = mv["last_close"], mv["atr"], 1 if direction == "long" else -1
    behind = "support" if sign > 0 else "resistance"
    ahead = "resistance" if sign > 0 else "support"
    zone = sorted([c, c - sign * 0.5 * atr])
    entry = {
        "reference": c,
        "zone": zone,
        "method": "limit within 0.5 ATR of the last close, next session",
    }
    near = [lv for lv in mv["levels"] if lv["kind"] == behind and abs(lv["price"] - c) <= 3 * atr]
    if near:
        lv = min(near, key=lambda x: abs(x["price"] - c))
        stop = {
            "price": lv["price"] - sign * 0.5 * atr,
            "method": f"0.5 ATR beyond the nearest {behind} {lv['price']:.6g} "
            f"({lv['touches']} touches)",
        }
    else:
        stop = {
            "price": c - sign * 2 * atr,
            "method": f"2 ATR from the close (no {behind} level within 3 ATR)",
        }
    found = sorted(
        (
            lv
            for lv in mv["levels"]
            if lv["kind"] == ahead and sign * (lv["price"] - c) >= 0.5 * atr
        ),
        key=lambda x: abs(x["price"] - c),
    )[:2]
    if found:
        targets = [{"price": lv["price"], "method": f"{ahead} level ({lv['touches']} touches)"}
                   for lv in found]  # fmt: skip
    else:
        targets = [
            {
                "price": c + sign * k * atr,
                "method": f"{k} ATR from the close (no {ahead} level ahead)",
            }
            for k in (2, 3)
        ]
    return entry, stop, targets


def _size(
    inst: Instrument, s: RiskSettings, entry: float, econ: dict, adv: float | None
) -> dict | None:
    cap = s.capital.get(inst.quote_currency.upper())
    if cap is None or s.risk_per_trade_pct is None or econ["loss_at_stop"] <= 0:
        return None
    lev = (s.max_leverage or 1) if leveraged(inst) else 1.0
    caps = {"risk per trade": cap * s.risk_per_trade_pct / 100 / econ["loss_at_stop"]}
    if s.max_position_pct is not None:
        caps["max position"] = cap * s.max_position_pct / 100 / entry
    caps["leverage"] = cap * lev / entry
    if s.max_adv_pct is not None and adv:
        caps["liquidity"] = adv * s.max_adv_pct / 100 / entry
    binding = min(caps, key=caps.get)
    step = 1e-8 if venue_kind(inst) == "ccxt" else 1.0
    qty = math.floor(caps[binding] / step) * step
    notional = qty * entry
    return {
        "quantity": qty,
        "unit_step": step,
        "notional": notional,
        "currency": inst.quote_currency,
        "loss_at_stop": qty * econ["loss_at_stop"],
        "loss_at_stop_pct_of_capital": qty * econ["loss_at_stop"] / cap * 100,
        "leverage": notional / cap,
        "binding_cap": binding,
        "caps_quantity": caps,
    }


def build_plan(db: Session, inst: Instrument, review: BoardReview | None, s: RiskSettings) -> dict:
    base = {
        "instrument_id": inst.id,
        "board_review_id": review.id if review else None,
        "board_decision": review.decision if review else None,
        "decision_as_of": decision_as_of(db, review) if review else None,
        "created_at": datetime.now(UTC).isoformat(),
    }
    if review is None:
        return base | {"status": "no_trade", "reason": "No investment-board decision yet."}
    if review.decision not in (LONG, SHORT):
        return base | {
            "status": "no_trade",
            "reason": f"The board decided {review.decision}: no trade plan is produced.",
        }
    mv = market_view(db, inst)
    if not mv["last_close"] or not mv["atr"]:
        return base | {"status": "no_trade", "reason": "Not enough daily data for levels and ATR."}
    direction = "long" if review.decision == LONG else "short"
    entry, stop, targets = _levels(mv, direction)
    econ = unit_economics(inst, direction, entry["reference"], stop["price"], targets[0]["price"],
                          s.max_holding_bars)  # fmt: skip
    since = datetime.now(UTC) - timedelta(days=30)
    filings = db.scalars(
        select(Disclosure)
        .where(Disclosure.instrument_id == inst.id, Disclosure.published_at >= since)
        .order_by(Disclosure.published_at.desc())
        .limit(5)
    ).all()
    kind = venue_kind(inst)
    limitations = [f"Daily data freshness: {mv['freshness']}.", econ["cost_note"]]
    if kind == "yahoo":
        limitations.append("Yahoo data is unofficial and may be delayed: verify the live price.")
    if kind == "tsetmc":
        limitations += [
            "Daily price limits are not stored: a limit-down gap can jump the stop, and limit "
            "queues may prevent any fill.",
            "Adjusted history: levels are in current (post-adjustment) prices.",
        ]
    if kind == "tgju":
        limitations.append("TGJU quotes are reference prices, not executable.")
    limitations.append("No order book or live spread data: fills are estimates.")
    return base | {
        "status": "plan",
        "direction": direction,
        "setup": f"{direction} after the board's {review.decision} decision "
        f"(confidence {review.confidence:.0%})",
        "as_of": mv["last_ts"],
        "last_close": mv["last_close"],
        "atr14": mv["atr"],
        "entry": entry,
        "stop": stop,
        "targets": targets,
        "economics": econ,
        "size": _size(inst, s, entry["reference"], econ, mv["adv"]),
        "setup_evidence": setup_evidence(mv, direction),
        "exits": {
            "entry_valid_bars": s.entry_valid_bars,
            "max_holding_bars": s.max_holding_bars,
            "holding_period": "Not estimated: no validated historical holding-period evidence. "
            "The time exit uses your max_holding_bars setting.",
            "cancel_if": [
                "a daily close beyond the stop before entry",
                "the entry is not filled within entry_valid_bars sessions",
                "a new analysis or board run changes the decision",
            ],
            "invalidation": review.synthesis.get("invalidation_conditions", []),
        },
        "events": [
            {"date": f.published_at_jalali, "title": f.title, "url": f.url} for f in filings
        ],
        "events_note": "Recent official filings only; no forward calendar (earnings, macro, "
        "unlocks) is connected. Check scheduled events manually.",
        "limitations": limitations,
    }
