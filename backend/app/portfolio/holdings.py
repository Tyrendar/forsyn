"""Risk of actual holdings (quantities), options included, by full repricing.

Holdings: {instrument_id, qty} with signed quantities (+ long, - short); options in contracts.
- Assets are marked at their latest stored close; options at the quote midpoint when there is
  one, else at their model value (labelled), with the model, volatility (midpoint IV), rate and
  carry of their Q-2/Q-4 valuation. Each option reprices from the underlying price recorded with
  its quotes, so its value and its scenarios share one reference.
- Values are converted to the base currency at the latest FX fixing.
- Risk factors: the local log returns of every asset and option underlying, and the log return
  of every FX rate needed, aligned as in `data` (FX present => weekly: fixings and closes are
  not simultaneous).
- Each historical period is a scenario: assets move by their return, options are repriced at
  the shifted underlying with one period less to expiry and unchanged volatility, then values
  convert at the shifted FX rate. VaR/ES come from that P&L distribution (one period).
- Stress: named episodes (compounded factor moves, full repricing) and user shocks (per factor
  percentage moves, an additive volatility shift for options, FX moves).
"""

import math
from dataclasses import dataclass
from datetime import UTC, datetime

import pandas as pd
from sqlalchemy.orm import Session, joinedload

from app.derivatives import strategies as E
from app.derivatives import valuation as V
from app.models import Instrument, InstrumentType
from app.portfolio import data as D
from app.portfolio import risk as K


@dataclass
class Holding:
    inst: Instrument
    qty: float
    price: float  # local, per unit
    price_basis: str
    multiplier: float
    factor: int  # instrument id of the risk factor (the asset itself or the underlying)
    currency: str
    spot: float = 0.0  # reference underlying price: the asset's close, or the option's quotes'
    leg: E.Leg | None = None
    greeks: dict | None = None


def _inst(session: Session, iid: int) -> Instrument:
    inst = session.get(Instrument, iid, options=[joinedload(Instrument.venue)])
    if inst is None:
        raise D.PortfolioError(f"instrument {iid} not found")
    return inst


def build(session: Session, positions: list[dict], as_of: datetime | None = None) -> list[Holding]:
    as_of = as_of or datetime.now(UTC)
    out = []
    for p in positions:
        inst, qty = _inst(session, p["instrument_id"]), float(p["qty"])
        if qty == 0:
            continue
        if inst.instrument_type == InstrumentType.OPTION:
            val = V.value(session, inst, as_of).to_dict()
            v = val["value"]
            if val["status"] == "unavailable" or not v.get("T_years"):
                raise D.PortfolioError(f"{inst.symbol}: cannot be valued ({val.get('reason')})")
            iv = (v.get("iv") or {}).get("mid") or {}
            if iv.get("status") != "converged":
                raise D.PortfolioError(f"{inst.symbol}: no midpoint IV to reprice it with")
            m = v.get("multiplier") or inst.contract_multiplier or 1.0
            mid = (v.get("quotes") or {}).get("mid")
            leg = E.Leg("option", qty, mid or v["theoretical"], inst.option_right, inst.strike,
                        v["T_years"], m, iv["iv"], v["rate_cc"], v["dividend_yield"],
                        val["model"], label=inst.symbol)  # fmt: skip
            out.append(Holding(inst, qty, leg.entry, "quote midpoint" if mid else "model value",
                               m, inst.underlying_id, inst.quote_currency, v["spot"], leg,
                               v.get("greeks")))  # fmt: skip
        else:
            closes = D._closes(session, inst)[0]
            if closes.empty:
                raise D.PortfolioError(f"{inst.symbol}: no daily bars stored")
            px = float(closes.iloc[-1])
            out.append(Holding(inst, qty, px, f"last close {closes.index[-1].date()}", 1.0,
                               inst.id, inst.quote_currency, px))  # fmt: skip
    if not out:
        raise D.PortfolioError("no non-zero holdings")
    return out


def _unit(h: Holding, S: float, t: float, dvol: float = 0.0) -> float:
    return E._unit(h.leg, S, t, dvol) if h.leg else S


def analyze(session: Session, positions: list[dict], base: str, level: float = 0.99,
            frequency: str = "auto", shocks: dict | None = None, vol_shift: float = 0.0,
            fx_shocks: dict | None = None, as_of: datetime | None = None) -> dict:  # fmt: skip
    hs = build(session, positions, as_of)
    base = D._norm(base)
    fx_now, fx_notes = {}, []
    for c in {D._norm(h.currency or base) for h in hs}:
        rate, n = D.fx_rate(session, c, base)
        fx_now[c] = 1.0 if rate is None else float(rate.iloc[-1])
        fx_notes += n
    rows, gross = [], 0.0
    for h in hs:
        fx = fx_now[D._norm(h.currency or base)]
        value = h.qty * h.multiplier * h.price * fx
        delta = (h.greeks or {}).get("delta", 1.0) if h.leg else 1.0
        exposure = h.qty * h.multiplier * delta * h.spot * fx  # delta-equivalent
        gross += abs(exposure)
        rows.append({"id": h.inst.id, "symbol": h.inst.symbol, "qty": h.qty,
                     "price": h.price, "price_basis": h.price_basis, "currency": h.currency,
                     "value": value, "delta_exposure": exposure, "factor": h.factor,
                     "model": h.leg.model if h.leg else None,
                     "sigma": h.leg.sigma if h.leg else None})  # fmt: skip
    names = {}
    for r in rows:
        names.setdefault(r["factor"], 0.0)
        names[r["factor"]] += r["delta_exposure"]
    net_total = sum(abs(v) for v in names.values())
    conc = [{"factor": _inst(session, k).symbol, "net_exposure": v,
             "share_of_gross": abs(v) / net_total if net_total else None}
            for k, v in names.items()]  # fmt: skip
    conc.sort(key=lambda x: -(x["share_of_gross"] or 0))
    # risk factors: local returns of each factor, FX log returns per non-base currency
    series, keys, ppys = {}, [], []
    for fid in names:
        inst = _inst(session, fid)
        r, info = D.asset_returns(session, inst, inst.quote_currency or base)
        series[f"f{fid}"] = r
        keys.append(info["calendar"])
        ppys.append(info["ppy"])
    for c in fx_now:
        lr, _ = D.fx_log_returns(session, c, base)
        if lr is not None:
            series[f"fx{c}"] = lr
            keys.append("FX")
            ppys.append(None)
    total = sum(r["value"] for r in rows)
    out = {"base": base, "level": level, "holdings": rows, "total_value": total,
           "gross_delta_exposure": gross, "concentration": conc, "fx": fx_notes}  # fmt: skip
    try:
        X, freq, ppy, notes = D.align(series, keys, ppys, frequency)
    except D.PortfolioError as exc:
        out["scenarios"] = {"available": False, "reason": str(exc)}
        return out
    dt = 1 / ppy  # calendar years per period (365/ppy days), for option time decay

    def revalue(f_lr: dict, fx_lr: dict, t: float, dvol: float = 0.0) -> float:
        tot = 0.0
        for h in hs:
            c = D._norm(h.currency or base)
            S = h.spot * math.exp(f_lr.get(h.factor, 0.0))
            fx = fx_now[c] * math.exp(fx_lr.get(c, 0.0))
            tot += h.qty * h.multiplier * _unit(h, S, t, dvol) * fx
        return tot

    v0 = revalue({}, {}, 0.0)
    pnl = []
    for _, row in X.iterrows():
        f = {fid: row[f"f{fid}"] for fid in names}
        x = {c: row[f"fx{c}"] for c in fx_now if f"fx{c}" in X}
        pnl.append(revalue(f, x, dt) - v0)
    pnl = pd.Series(pnl, index=X.index)
    var, es = K.var_es(pnl.to_numpy(), level, "historical")  # in base currency
    scale = abs(v0) if abs(v0) > 1e-12 else None
    out["scenarios"] = {
        "available": True, "frequency": freq, "periods": len(X),
        "first": X.index[0].isoformat(), "last": X.index[-1].isoformat(),
        "var": var, "es": es,
        "var_pct_of_value": var / scale if scale else None,
        "es_pct_of_value": es / scale if scale else None,
        "worst": [{"date": d.isoformat(), "pnl": float(v)} for d, v in pnl.nsmallest(3).items()],
        "theta_effect": revalue({}, {}, dt) - v0, "notes": notes,
        "method": "historical full repricing, one period, volatility unchanged",
    }  # fmt: skip
    eps = []
    for name, a, b in K.EPISODES:
        lo, hi = pd.Timestamp(a, tz="UTC"), pd.Timestamp(b, tz="UTC")
        sub = X[(X.index > lo) & (X.index <= hi + pd.Timedelta(days=6))]
        if X.index[0] > lo or sub.empty:
            eps.append({"episode": name, "window": [a, b], "covered": False})
            continue
        f = {fid: float(sub[f"f{fid}"].sum()) for fid in names}
        x = {c: float(sub[f"fx{c}"].sum()) for c in fx_now if f"fx{c}" in sub}
        eps.append({"episode": name, "window": [a, b], "covered": True,
                    "pnl": revalue(f, x, len(sub) * dt) - v0})  # fmt: skip
    out["episodes"] = eps
    if shocks or vol_shift or fx_shocks:
        factor_of = {h.inst.id: h.factor for h in hs}  # a shock on an option moves its underlying
        f = {factor_of.get(int(k), int(k)): math.log1p(v) for k, v in (shocks or {}).items()}
        x = {D._norm(k): math.log1p(v) for k, v in (fx_shocks or {}).items()}
        per = []
        for h in hs:
            c = D._norm(h.currency or base)
            S = h.spot * math.exp(f.get(h.factor, 0.0))
            fx = fx_now[c] * math.exp(x.get(c, 0.0))
            new = h.qty * h.multiplier * _unit(h, S, 0.0, vol_shift) * fx
            old = h.qty * h.multiplier * _unit(h, h.spot, 0.0) * fx_now[c]
            per.append({"symbol": h.inst.symbol, "pnl": new - old})
        out["user_shock"] = {"shocks": shocks or {}, "vol_shift": vol_shift,
                             "fx_shocks": fx_shocks or {}, "positions": per,
                             "total": sum(p["pnl"] for p in per)}  # fmt: skip
    return out
