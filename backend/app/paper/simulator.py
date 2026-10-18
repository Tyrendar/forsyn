"""Deterministic paper-trade simulation on daily bars (no look-ahead, conservative fills).

Rules, all per closed daily bar after the plan's data:
- Pending (limit order in the entry zone): fills when the bar trades into the zone, at the
  zone edge, or at the open if the bar gapped through it. No fill on a session locked at a
  single price (TSE limit queue / single quote). Cancelled when a close lands beyond the stop
  first, or after `entry_valid_bars` sessions without a fill.
- Open: the stop is checked before the target in the same bar (we cannot know the intrabar
  order, so assume the worse). Gaps fill at the open. A locked session cannot exit. On the fill
  bar only the stop is checked. Time exit at the close after `max_holding_bars` sessions.
- The whole position exits at the first target (no scaling out).
"""

from dataclasses import dataclass, field

from app.quant.backtest import Costs


@dataclass
class SimBar:
    ts: str
    open: float
    high: float
    low: float
    close: float


@dataclass
class SimPosition:
    direction: str  # long | short
    quantity: float
    entry_low: float
    entry_high: float
    stop: float
    target: float
    entry_valid_bars: int | None
    max_holding_bars: int | None
    status: str = "pending"  # pending | open | closed | cancelled
    fill_price: float | None = None
    fill_ts: str | None = None
    exit_price: float | None = None
    exit_ts: str | None = None
    exit_reason: str | None = None
    bars_waiting: int = 0
    bars_held: int = 0
    events: list[dict] = field(default_factory=list)

    @property
    def sign(self) -> int:
        return 1 if self.direction == "long" else -1


def _event(p: SimPosition, bar: SimBar, kind: str, msg: str, price: float | None = None) -> dict:
    e = {"ts": bar.ts, "kind": kind, "message": msg, "price": price}
    p.events.append(e)
    return e


def _exit(p: SimPosition, bar: SimBar, price: float, reason: str) -> dict:
    p.status, p.exit_price, p.exit_ts, p.exit_reason = "closed", price, bar.ts, reason
    return _event(p, bar, reason, f"Exited ({reason}) at {price:.6g}", price)


def step(p: SimPosition, bar: SimBar, skip_locked: bool) -> list[dict]:
    """Advance one closed bar. Returns the events it produced."""
    if p.status in ("closed", "cancelled"):
        return []
    locked = skip_locked and bar.high == bar.low
    s, out = p.sign, []
    if p.status == "pending":
        touched = bar.low <= p.entry_high if s > 0 else bar.high >= p.entry_low
        if touched and not locked:
            edge = p.entry_high if s > 0 else p.entry_low
            price = min(bar.open, edge) if s > 0 else max(bar.open, edge)
            p.status, p.fill_price, p.fill_ts = "open", price, bar.ts
            out.append(_event(p, bar, "filled", f"Entry filled at {price:.6g}", price))
            hit = bar.low <= p.stop if s > 0 else bar.high >= p.stop
            if hit:  # stopped on the fill bar (gap fills exit at the fill price)
                exit_px = min(p.stop, price) if s > 0 else max(p.stop, price)
                out.append(_exit(p, bar, exit_px, "stop"))
            return out
        p.bars_waiting += 1
        if (bar.close <= p.stop) if s > 0 else (bar.close >= p.stop):
            p.status = "cancelled"
            out.append(_event(p, bar, "cancelled", "Closed beyond the stop before entry"))
        elif p.entry_valid_bars and p.bars_waiting >= p.entry_valid_bars:
            p.status = "cancelled"
            out.append(
                _event(p, bar, "expired", f"Not filled within {p.entry_valid_bars} sessions")
            )
        elif locked and touched:
            out.append(_event(p, bar, "no_fill", "Session locked at a single price: no fill"))
        return out
    # open
    p.bars_held += 1
    if locked:
        out.append(_event(p, bar, "no_exit", "Session locked at a single price: cannot exit"))
        return out
    if (bar.low <= p.stop) if s > 0 else (bar.high >= p.stop):
        price = min(bar.open, p.stop) if s > 0 else max(bar.open, p.stop)
        out.append(_exit(p, bar, price, "stop"))
    elif (bar.high >= p.target) if s > 0 else (bar.low <= p.target):
        price = max(bar.open, p.target) if s > 0 else min(bar.open, p.target)
        out.append(_exit(p, bar, price, "target"))
    elif p.max_holding_bars and p.bars_held >= p.max_holding_bars:
        out.append(_exit(p, bar, bar.close, "time"))
    return out


def pnl(p: SimPosition, costs: Costs, mark: float | None = None) -> dict | None:
    """Net P&L in quote currency: fees/spread/slippage both sides, sales tax on sells, funding
    paid by perpetual longs per daily bar held. `mark` values an open position."""
    if p.fill_price is None:
        return None
    exit_px = p.exit_price if p.status == "closed" else mark
    if exit_px is None:
        return None
    q, s = p.quantity, p.sign
    sell_tax = costs.sell_extra_bps / 1e4
    entry_cost = q * p.fill_price * (costs.per_side + (sell_tax if s < 0 else 0))
    exit_cost = q * exit_px * (costs.per_side + (sell_tax if s > 0 else 0))
    funding = q * p.fill_price * costs.funding_bps_per_day / 1e4 * p.bars_held if s > 0 else 0
    gross = s * q * (exit_px - p.fill_price)
    return {
        "gross": gross,
        "costs": entry_cost + exit_cost + funding,
        "net": gross - entry_cost - exit_cost - funding,
        "exit_price": exit_px,
    }
