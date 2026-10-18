"""Paper trading and monitoring: positions from approved plans, daily simulation, exposure,
performance and alerts. Nothing here talks to a broker; live execution is not implemented."""

import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.marketdata import service as md
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from app.models import (
    Alert,
    Bar,
    Instrument,
    LlmCall,
    PaperPosition,
    TradePlan,
    WorkflowRun,
)
from app.paper.simulator import SimBar, SimPosition, pnl, step
from app.quant.presets import constraints_for, cost_preset
from app.trading import risk, settings

log = logging.getLogger(__name__)
ACTIVE = ("pending", "open")
SIM_FIELDS = ("status", "fill_price", "fill_ts", "exit_price", "exit_ts", "exit_reason",
              "bars_waiting", "bars_held")  # fmt: skip
LAST_MONITOR: dict = {}


class PaperError(ValueError):
    pass


def _inst(db: Session, iid: int) -> Instrument:
    return db.get(Instrument, iid, options=[joinedload(Instrument.venue)])


def notional(p: PaperPosition) -> float:
    ref = p.fill_price or (p.entry_high if p.direction == "long" else p.entry_low)
    return p.quantity * ref


def exposure(db: Session, currency: str) -> float:
    """Notional of open AND pending paper positions (pending orders reserve exposure)."""
    rows = db.scalars(
        select(PaperPosition).where(
            PaperPosition.status.in_(ACTIVE), PaperPosition.currency == currency.upper()
        )
    )
    return sum(notional(p) for p in rows)


def alert(db: Session, key: str, level: str, kind: str, message: str,
          instrument_id: int | None = None, position_id: int | None = None) -> bool:  # fmt: skip
    """Create an alert once per key. Returns True when it is new."""
    if db.scalar(select(Alert.id).where(Alert.key == key)):
        return False
    db.add(Alert(key=key, level=level, kind=kind, message=message,
                 instrument_id=instrument_id, position_id=position_id))  # fmt: skip
    try:
        db.flush()
    except IntegrityError:  # concurrent monitor run created it first
        db.rollback()
        return False
    return True


def open_from_plan(db: Session, plan_id: int) -> PaperPosition:
    """Open a paper position from an approved plan, after the risk gate approves it AGAIN with
    the current paper exposure and the latest data."""
    row = db.get(TradePlan, plan_id)
    if row is None:
        raise PaperError("Trade plan not found")
    if row.status != "plan" or not row.approved:
        raise PaperError("Only plans approved by the risk gate can be paper traded.")
    if db.scalar(select(PaperPosition.id).where(PaperPosition.plan_id == plan_id)):
        raise PaperError("This plan already has a paper position.")
    inst = _inst(db, row.instrument_id)
    s = settings.load(db)
    verdict = risk.evaluate(db, inst, row.plan, s, open_exposure=exposure(db, inst.quote_currency))
    if not verdict["approved"]:
        why = "; ".join(f"{c['check']}: {c['detail']}" for c in verdict["checks"]
                        if not c["passed"] and c["severity"] == "veto")  # fmt: skip
        raise PaperError(f"The risk gate now vetoes this plan: {why}")
    p, size = row.plan, row.plan["size"]
    pos = PaperPosition(
        plan_id=row.id,
        instrument_id=inst.id,
        direction=p["direction"],
        currency=inst.quote_currency.upper(),
        status="pending",
        quantity=size["quantity"],
        entry_low=p["entry"]["zone"][0],
        entry_high=p["entry"]["zone"][1],
        stop=p["stop"]["price"],
        target=p["targets"][0]["price"],
        risk_amount=size["loss_at_stop"],
        entry_valid_bars=s.entry_valid_bars,
        max_holding_bars=s.max_holding_bars,
        bars_waiting=0,
        bars_held=0,
        last_bar_ts=p["as_of"],
        events=[
            {
                "ts": p["as_of"],
                "kind": "placed",
                "price": None,
                "message": f"Paper limit order placed in zone {p['entry']['zone'][0]:.6g}–"
                f"{p['entry']['zone'][1]:.6g}",
            }
        ],  # fmt: skip
    )
    db.add(pos)
    db.commit()
    return pos


def _sim(p: PaperPosition) -> SimPosition:
    return SimPosition(p.direction, p.quantity, p.entry_low, p.entry_high, p.stop, p.target,
                       p.entry_valid_bars, p.max_holding_bars,
                       **{k: getattr(p, k) for k in SIM_FIELDS})  # fmt: skip


LEVEL = {"filled": "info", "target": "info", "stop": "warn", "time": "info",
         "expired": "info", "cancelled": "info", "no_fill": "warn", "no_exit": "warn"}  # fmt: skip


def simulate(db: Session, p: PaperPosition) -> list[dict]:
    """Apply every stored closed daily bar after `last_bar_ts` (idempotent)."""
    inst = _inst(db, p.instrument_id)
    since = datetime.fromisoformat(p.last_bar_ts)
    bars = db.scalars(
        select(Bar)
        .where(Bar.instrument_id == inst.id, Bar.timeframe == Timeframe.D1.value, Bar.ts > since)
        .order_by(Bar.ts)
    ).all()
    if not bars:
        return []
    sim, skip = _sim(p), constraints_for(inst)[0].skip_locked
    new: list[dict] = []
    for b in bars:
        ts = b.ts.replace(tzinfo=UTC) if b.ts.tzinfo is None else b.ts
        new += step(sim, SimBar(ts.isoformat(), b.open, b.high, b.low, b.close), skip)
        p.last_bar_ts = ts.isoformat()
        if sim.status in ("closed", "cancelled"):
            break
    for k in SIM_FIELDS:
        setattr(p, k, getattr(sim, k))
    p.events = [*p.events, *new]
    p.updated_at = datetime.now(UTC)
    if p.status == "closed":
        r = pnl(sim, cost_preset(inst)[0])
        p.net_pnl, p.costs = r["net"], r["costs"]
    for e in new:
        alert(db, f"paper:{p.id}:{e['kind']}:{e['ts']}", LEVEL.get(e["kind"], "info"), e["kind"],
              f"{inst.symbol} paper {p.direction}: {e['message']}", inst.id, p.id)  # fmt: skip
    return new


def close_manually(db: Session, p: PaperPosition) -> PaperPosition:
    """Cancel a pending order, or close an open position at the last stored close."""
    if p.status == "pending":
        p.status = "cancelled"
        p.events = [*p.events, {"ts": datetime.now(UTC).isoformat(), "kind": "cancelled",
                                "price": None, "message": "Cancelled by the user"}]  # fmt: skip
    elif p.status == "open":
        last = db.scalar(
            select(Bar)
            .where(Bar.instrument_id == p.instrument_id, Bar.timeframe == Timeframe.D1.value)
            .order_by(Bar.ts.desc())
            .limit(1)
        )
        p.status, p.exit_price, p.exit_reason = "closed", last.close, "manual"
        p.exit_ts = last.ts.isoformat()
        r = pnl(_sim(p), cost_preset(_inst(db, p.instrument_id))[0])
        p.net_pnl, p.costs = r["net"], r["costs"]
        msg = f"Closed by the user at the last close {last.close:.6g}"
        p.events = [*p.events, {"ts": p.exit_ts, "kind": "manual", "price": last.close,
                                "message": msg}]  # fmt: skip
    else:
        raise PaperError(f"Position is already {p.status}.")
    p.updated_at = datetime.now(UTC)
    db.commit()
    return p


def mark(db: Session, p: PaperPosition) -> dict:
    """Position view with net P&L (realized, or unrealized at the last stored close)."""
    inst = _inst(db, p.instrument_id)
    last = db.scalar(
        select(Bar.close)
        .where(Bar.instrument_id == p.instrument_id, Bar.timeframe == Timeframe.D1.value)
        .order_by(Bar.ts.desc())
        .limit(1)
    )
    r = pnl(_sim(p), cost_preset(inst)[0], mark=last)
    net = r["net"] if r else None
    return {
        "id": p.id, "plan_id": p.plan_id, "instrument_id": p.instrument_id,
        "symbol": inst.symbol, "name": inst.name, "name_fa": inst.name_fa,
        "direction": p.direction, "currency": p.currency, "status": p.status,
        "quantity": p.quantity, "entry_zone": [p.entry_low, p.entry_high], "stop": p.stop,
        "target": p.target, "fill_price": p.fill_price, "fill_ts": p.fill_ts,
        "exit_price": p.exit_price, "exit_ts": p.exit_ts, "exit_reason": p.exit_reason,
        "bars_held": p.bars_held, "bars_waiting": p.bars_waiting, "last_close": last,
        "net_pnl": net, "costs": r["costs"] if r else None,
        "unrealized": p.status == "open",
        "r_multiple": net / p.risk_amount if net is not None and p.risk_amount else None,
        "risk_amount": p.risk_amount, "notional": notional(p), "events": p.events,
        "last_bar_ts": p.last_bar_ts,
    }  # fmt: skip


def performance(db: Session) -> list[dict]:
    """Per currency: closed-trade statistics (realized) and open positions (unrealized)."""
    by: dict[str, dict] = defaultdict(lambda: {"closed": [], "open": []})
    for p in db.scalars(select(PaperPosition).where(PaperPosition.status.in_(("open", "closed")))):
        by[p.currency]["closed" if p.status == "closed" else "open"].append(mark(db, p))
    out = []
    for ccy, d in sorted(by.items()):
        closed, opened = d["closed"], d["open"]
        rs = [x["r_multiple"] for x in closed if x["r_multiple"] is not None]
        wins = [x for x in closed if (x["net_pnl"] or 0) > 0]
        out.append({
            "currency": ccy,
            "closed_trades": len(closed),
            "wins": len(wins),
            "win_rate": len(wins) / len(closed) if closed else None,
            "realized_net": sum(x["net_pnl"] or 0 for x in closed),
            "avg_r": sum(rs) / len(rs) if rs else None,
            "open_positions": len(opened),
            "unrealized_net": sum(x["net_pnl"] or 0 for x in opened),
            "exposure": exposure(db, ccy),
            "note": "Few trades say little about an edge; results are simulated on daily bars.",
        })  # fmt: skip
    return out


def monitor(db: Session, adapter_for: Callable | None = None, now: datetime | None = None) -> dict:
    """One monitoring pass: refresh daily bars of instruments with active positions (when an
    adapter source is given), simulate positions, and raise alerts for stale data, failed
    refreshes and incomplete workflow runs."""
    now = now or datetime.now(UTC)
    active = db.scalars(select(PaperPosition).where(PaperPosition.status.in_(ACTIVE))).all()
    summary = {"positions": len(active), "events": 0, "refreshed": [], "refresh_errors": []}
    for iid in sorted({p.instrument_id for p in active}):
        inst = _inst(db, iid)
        if adapter_for is not None:
            try:
                rep = md.refresh_bars(db, inst, Timeframe.D1, adapter_for(inst.venue.code))
                ok = rep.status != "error"
            except Exception as exc:  # network/VPN problems must not stop the monitor
                ok, rep = False, None
                log.warning("paper monitor refresh failed for %s: %s", inst.symbol, exc)
            (summary["refreshed"] if ok else summary["refresh_errors"]).append(inst.symbol)
            if not ok:
                alert(db, f"refresh:{iid}:{now.date()}", "warn", "data",
                      f"{inst.symbol}: daily data refresh failed; positions are not updated.",
                      iid)  # fmt: skip
        fresh = load_series(db, inst, Timeframe.D1, adjusted=False).freshness
        if fresh != "fresh":
            alert(db, f"stale:{iid}:{now.date()}", "warn", "data",
                  f"{inst.symbol}: daily data is {fresh} while a paper position is active.",
                  iid)  # fmt: skip
    for p in active:
        summary["events"] += len(simulate(db, p))
    week = now - timedelta(days=7)
    for run in db.scalars(
        select(WorkflowRun).where(
            WorkflowRun.status == "incomplete", WorkflowRun.created_at >= week
        )
    ):
        where = "the AI providers page" if run.kind == "llm_selftest" else "the instrument page"
        alert(db, f"workflow:{run.id}:incomplete", "warn", "workflow",
              f"{run.kind} run #{run.id} ({run.subject or '-'}) is incomplete: "
              f"{(run.error or '')[:200]}. Resume it from {where}.")  # fmt: skip
    db.commit()
    LAST_MONITOR.update(at=now.isoformat(), **summary)
    return summary


def status(db: Session) -> dict:
    """Workflow and LLM health for the monitoring page."""
    week = datetime.now(UTC) - timedelta(days=7)
    runs = db.execute(
        select(WorkflowRun.status, func.count())
        .where(WorkflowRun.created_at >= week)
        .group_by(WorkflowRun.status)
    ).all()
    recent = db.scalars(select(WorkflowRun).order_by(WorkflowRun.id.desc()).limit(15)).all()
    day = datetime.now(UTC) - timedelta(days=1)
    llm = db.execute(
        select(LlmCall.provider, LlmCall.status, func.count())
        .where(LlmCall.created_at >= day)
        .group_by(LlmCall.provider, LlmCall.status)
    ).all()
    providers: dict[str, dict] = defaultdict(lambda: {"ok": 0, "error": 0})
    for prov, st, n in llm:
        providers[prov][st] = n
    return {
        "workflow_runs_7d": {s: n for s, n in runs},
        "recent_runs": [
            {
                "id": r.id,
                "kind": r.kind,
                "subject": r.subject,
                "status": r.status,
                "error": r.error,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in recent
        ],  # fmt: skip
        "llm_calls_24h": dict(providers),
        "last_monitor": dict(LAST_MONITOR) or None,
        "unacknowledged_alerts": db.scalar(
            select(func.count()).select_from(Alert).where(Alert.acknowledged.is_(False))
        ),
    }
