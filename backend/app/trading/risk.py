"""Independent deterministic risk gate. It may veto any plan regardless of model consensus.

The gate re-reads the latest market data itself and recomputes risk and reward-to-risk from the
plan's levels, rather than trusting numbers produced by the planner or the board.
"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.models import AssetClass, Instrument, PaperPosition
from app.quant.presets import constraints_for
from app.trading.planner import leveraged, market_view, unit_economics, venue_kind
from app.trading.settings import RiskSettings, missing_settings

EPS = 1e-9


class Gate:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, name: str, ok: bool, detail: str, severity: str = "veto") -> None:
        self.checks.append(
            {"check": name, "passed": bool(ok), "severity": severity, "detail": detail}
        )

    def result(self) -> dict:
        vetoes = [c for c in self.checks if not c["passed"] and c["severity"] == "veto"]
        return {
            "approved": not vetoes,
            "vetoes": len(vetoes),
            "checks": self.checks,
            "evaluated_at": datetime.now(UTC).isoformat(),
        }


ACTIVE = ("pending", "open")


def _portfolio_checks(db: Session, g: Gate, inst: Instrument, qty: float, s: RiskSettings,
                      cap: float, ccy: str) -> None:  # fmt: skip
    """Portfolio VaR/ES and concentration of the paper book plus this plan (user limits only)."""
    limits = (s.max_portfolio_var_pct, s.max_portfolio_es_pct, s.max_concentration_pct)
    if all(x is None for x in limits):
        g.add("portfolio limits", True, "No portfolio VaR/ES/concentration limits set "
              "(optional; set them on the Risk page).", "warn")  # fmt: skip
        return
    from app.portfolio import holdings
    from app.portfolio.data import PortfolioError

    book = [{"instrument_id": p.instrument_id,
             "qty": p.quantity * (1 if p.direction == "long" else -1)}
            for p in db.query(PaperPosition).filter(PaperPosition.status.in_(ACTIVE),
                                                    PaperPosition.currency == ccy)]  # fmt: skip
    book.append({"instrument_id": inst.id, "qty": qty})
    try:
        r = holdings.analyze(db, book, ccy, level=0.99)
    except PortfolioError as exc:
        g.add("portfolio risk measurable", False, f"Cannot measure the portfolio: {exc}.")
        return
    sc = r["scenarios"]
    if (s.max_portfolio_var_pct or s.max_portfolio_es_pct) and not sc["available"]:
        g.add("portfolio risk measurable", False, f"Cannot measure VaR/ES: {sc['reason']}.")
    checks = (
        ("portfolio VaR", "var", s.max_portfolio_var_pct),
        ("portfolio expected shortfall", "es", s.max_portfolio_es_pct),
    )
    for name, key, lim in checks:
        if lim is None or not sc["available"]:
            continue
        budget = cap * lim / 100
        period = "week" if sc["frequency"] == "weekly" else "day"
        g.add(name, sc[key] <= budget * (1 + EPS) + EPS,
              f"99% one-{period} {key.upper()} {sc[key]:,.2f} vs limit {budget:,.2f} {ccy} "
              f"({len(book)} positions, historical full repricing over {sc['periods']} "
              "periods).")  # fmt: skip
    if s.max_concentration_pct is not None:
        top = r["concentration"][0]
        share = (top["share_of_gross"] or 0) * 100
        g.add("concentration", share <= s.max_concentration_pct + EPS,
              f"Largest name {top['factor']}: {share:.1f}% of exposure across names vs limit "
              f"{s.max_concentration_pct}%.")  # fmt: skip


def evaluate(db: Session, inst: Instrument, plan: dict, s: RiskSettings,
             open_exposure: float = 0.0) -> dict:  # fmt: skip
    g = Gate()
    ccy = inst.quote_currency.upper()
    missing = missing_settings(s, ccy)
    g.add(
        "risk settings configured",
        not missing,
        "All required limits are set." if not missing else
        f"Not configured: {', '.join(missing)}. No defaults are assumed; "
        "set them on the Risk page.",
    )  # fmt: skip
    if plan.get("status") != "plan":
        g.add("trade plan", False, plan.get("reason") or "No trade plan.")
        return g.result()

    mv = market_view(db, inst)
    sign = 1 if plan["direction"] == "long" else -1
    entry, stop = plan["entry"]["reference"], plan["stop"]["price"]
    target = plan["targets"][0]["price"]

    g.add("data freshness", mv["freshness"] == "fresh", f"Daily data is {mv['freshness']}.")
    dq = mv["data_quality"]
    issues = "; ".join(i["message"] for i in dq["issues"] if i["severity"] != "info")
    g.add(
        "data quality",
        dq["state"] == "valid",
        f"Daily data quality: {dq['state']}" + (f" ({issues})." if issues else "."),
        "veto" if dq["state"] in ("invalid", "insufficient") else "warn",
    )
    g.add(
        "plan uses latest data",
        plan.get("as_of") == mv["last_ts"],
        f"Plan as of {plan.get('as_of')}; latest bar {mv['last_ts']}.",
    )
    d_asof = plan.get("decision_as_of")
    g.add(
        "board decision is current",
        d_asof is not None and d_asof >= (mv["last_ts"] or ""),
        f"Analysts saw data up to {d_asof}; latest bar {mv['last_ts']}. "
        + ("" if d_asof and d_asof >= (mv["last_ts"] or "") else "Re-run the analysis and board."),
    )
    kind = venue_kind(inst)
    g.add("executable prices", kind != "tgju",
          "TGJU publishes reference quotes; they cannot be traded." if kind == "tgju" else
          f"Venue kind {kind or 'unknown'}.")  # fmt: skip
    if kind == "yahoo":
        g.add(
            "real-time data",
            False,
            "Unofficial, possibly delayed data: verify before acting.",
            "warn",
        )
    if kind == "tsetmc":
        g.add("not locked at a price limit", not mv["locked_last"],
              "The last session traded at a single price (likely a limit queue); "
              "orders may not fill."
              if mv["locked_last"] else "Last session had a trading range.")  # fmt: skip
    if sign < 0:
        venue_ok = constraints_for(inst)[0].allow_short
        g.add("short selling available", venue_ok and s.allow_short,
              f"Venue allows shorts: {venue_ok}; "
              f"your settings allow shorts: {s.allow_short}.")  # fmt: skip

    atr = mv["atr"] or 0
    dist = sign * (entry - stop)
    g.add("stop on the protective side", dist > 0, f"Entry {entry:.6g}, stop {stop:.6g}.")
    g.add(
        "stop outside normal noise",
        atr > 0 and dist >= 0.5 * atr - EPS,
        f"Stop distance {dist:.6g} vs 0.5 x ATR(14) {0.5 * atr:.6g}.",
    )
    g.add(
        "targets in trade direction",
        all(sign * (t["price"] - entry) > 0 for t in plan["targets"]),
        f"Targets {[round(t['price'], 6) for t in plan['targets']]} vs entry {entry:.6g}.",
    )
    econ = unit_economics(inst, plan["direction"], entry, stop, target, s.max_holding_bars)
    rr = econ["rr_after_costs"]
    if s.min_reward_risk is not None:
        g.add(
            "reward-to-risk after costs",
            rr is not None and rr >= s.min_reward_risk - EPS,
            f"First target: {rr:.2f} after costs (minimum {s.min_reward_risk})."
            if rr is not None else "Undefined (no risk distance).",
        )  # fmt: skip

    size, cap = plan.get("size"), s.capital.get(ccy)
    if size is None or cap is None:
        g.add("position size", False, "No position size: capital or risk per trade is not set.")
        return g.result()
    qty = size["quantity"]
    notional = qty * entry
    g.add("position size above zero", qty > 0,
          f"Quantity {qty:g} (binding cap: {size['binding_cap']}).")  # fmt: skip
    loss = qty * econ["loss_at_stop"]
    if s.risk_per_trade_pct is not None:
        budget = cap * s.risk_per_trade_pct / 100
        g.add("risk per trade", loss <= budget * (1 + EPS) + EPS,
              f"Loss at stop incl. costs {loss:,.2f} vs budget {budget:,.2f} {ccy}.")  # fmt: skip
    if s.max_position_pct is not None:
        limit = cap * s.max_position_pct / 100
        g.add("position limit", notional <= limit * (1 + EPS) + EPS,
              f"Notional {notional:,.2f} vs limit {limit:,.2f} {ccy}.")  # fmt: skip
    max_lev = (s.max_leverage or 1) if leveraged(inst) else 1.0
    g.add("leverage", notional / cap <= max_lev + EPS,
          f"{notional / cap:.2f}x vs allowed {max_lev:g}x"
          + ("" if leveraged(inst) else " (no margin on this instrument)") + ".")  # fmt: skip
    if s.max_total_exposure_pct is not None:
        limit = cap * s.max_total_exposure_pct / 100
        g.add("total exposure", open_exposure + notional <= limit * (1 + EPS) + EPS,
              f"Open {open_exposure:,.2f} + new {notional:,.2f} vs limit {limit:,.2f} {ccy}. "
              "Open paper positions are tracked from M11.")  # fmt: skip
    if inst.asset_class == AssetClass.FOREX:
        g.add("liquidity", True, "FX majors: liquidity assumed adequate (no volume data).", "warn")
    elif not mv["adv"]:
        g.add("liquidity", False, "Traded value is unknown, so liquidity cannot be checked.")
    elif s.max_adv_pct is not None:
        limit = mv["adv"] * s.max_adv_pct / 100
        g.add("liquidity", notional <= limit * (1 + EPS) + EPS,
              f"Notional {notional:,.2f} vs limit {limit:,.2f} {ccy} ({s.max_adv_pct}% of the "
              f"20-day average traded value {mv['adv']:,.2f}).")  # fmt: skip
    _portfolio_checks(db, g, inst, qty * (1 if plan["direction"] == "long" else -1), s, cap, ccy)
    if s.entry_valid_bars is None or s.max_holding_bars is None:
        g.add("exit timing configured", False,
              "entry_valid_bars / max_holding_bars not set: no time-based cancellation or exit.",
              "warn")  # fmt: skip
    return g.result()
