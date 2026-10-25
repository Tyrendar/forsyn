"""Valuation of stored option contracts from point-in-time inputs.

Inputs and conventions:
- quotes and the underlying price: the latest quote snapshot at or before `as_of`;
- time to expiry: from `as_of` to the exchange close on the expiry date, ACT/365F calendar
  time (TSE: 12:30 Tehran);
- rate: the zero rate at T from the market curve of the quote currency (or, only when asked,
  the user override), continuously compounded;
- dividend yield: q = 0 unless known (no dividend forecast source yet; disclosed); a futures
  underlying has carry q = r;
- the engine is the one model selection chose: BSM, Black-76 or a CRR lattice (American);
- IVs from bid, ask and midpoint (and the last trade only if the contract traded); Greeks at
  the midpoint IV, or at a volatility the caller supplies;
- when the exercise style is unverified, the value the contract would have if it were
  American is reported beside the European one (`exercise_sensitivity`).
A midpoint IV is a model reading of quotes, not an executable level.
"""

import math
from datetime import UTC, datetime, time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.derivatives import black76, bsm, rates, trees
from app.derivatives.iv import implied_vol, implied_vol_lattice
from app.derivatives.quotes import TEHRAN, mid
from app.derivatives.results import Check, Input, Result
from app.derivatives.selection import TREE, Terms
from app.derivatives.selection import select as select_model
from app.models import Bar, Instrument, InstrumentType, QuoteSnapshot
from app.quant.presets import cost_preset

CLOSE = {"IRR": (time(12, 30), TEHRAN)}  # exchange close on the expiry date, by currency
PER_CONTRACT = ("delta", "gamma", "vega_pct", "theta_day", "rho_pct")
TREE_STEPS = {"value": 500, "iv": 200, "sensitivity": 200}


def expiry_ts(inst: Instrument) -> datetime:
    t, tz = CLOSE.get(inst.quote_currency, (time(23, 59), UTC))
    return datetime.combine(inst.expiry_date, t, tzinfo=tz)


def years(inst: Instrument, as_of: datetime) -> float:
    return max(0.0, (expiry_ts(inst) - as_of).total_seconds() / (365 * 86400))


def terms(inst: Instrument, underlying: Instrument | None) -> Terms:
    return Terms(
        instrument_type=str(inst.instrument_type),
        right=inst.option_right,
        strike=inst.strike,
        expiry=inst.expiry_date,
        multiplier=inst.contract_multiplier,
        exercise_style=inst.exercise_style,
        exercise_verified="unverified" not in (inst.terms_source or ""),
        settlement=inst.settlement,
        underlying_type=str(underlying.instrument_type) if underlying else None,
        dividends="unknown",
    )


def latest_snapshots(session: Session, ids: list[int], as_of: datetime) -> dict[int, QuoteSnapshot]:
    if not ids:
        return {}
    last = (
        select(QuoteSnapshot.instrument_id, func.max(QuoteSnapshot.ts).label("ts"))
        .where(QuoteSnapshot.instrument_id.in_(ids), QuoteSnapshot.ts <= as_of)
        .group_by(QuoteSnapshot.instrument_id)
        .subquery()
    )
    rows = session.scalars(
        select(QuoteSnapshot).join(
            last,
            (QuoteSnapshot.instrument_id == last.c.instrument_id) & (QuoteSnapshot.ts == last.c.ts),
        )
    )
    return {s.instrument_id: s for s in rows}


def underlying_locked(session: Session, under: Instrument, as_of: datetime) -> bool:
    """True when the underlying's latest daily bar at or before as_of has high == low."""
    bar = session.scalar(
        select(Bar)
        .where(Bar.instrument_id == under.id, Bar.timeframe == "1d", Bar.ts <= as_of)
        .order_by(Bar.ts.desc())
        .limit(1)
    )
    return bool(bar is not None and bar.high == bar.low)


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def value(
    session: Session,
    inst: Instrument,
    as_of: datetime | None = None,
    *,
    sigma: float | None = None,
    user_rate: bool = False,
    snap: QuoteSnapshot | None = None,
    curve=None,
) -> Result:
    as_of = _aware(as_of or datetime.now(UTC))
    under = session.get(Instrument, inst.underlying_id) if inst.underlying_id else None
    sel = select_model(terms(inst, under), as_of.astimezone(TEHRAN).date())
    res = Result(
        sel.status,
        "valuation",
        sel.model,
        sel.version,
        assumptions=list(sel.assumptions),
        alternatives=sel.alternatives,
    )
    res.value["selection"] = {"reasons": sel.reasons, "rejected": sel.rejected}
    if sel.status == "unavailable":
        res.reason = "; ".join(sel.reasons)
        return res
    snap = snap or latest_snapshots(session, [inst.id], as_of).get(inst.id)
    if snap is None or not snap.underlying_price:
        res.degrade("unavailable", "no quote snapshot with an underlying price at or before as_of")
        res.reason = "no market inputs at the valuation time"
        return res
    ts = _aware(snap.ts)
    S, K, T = snap.underlying_price, inst.strike, years(inst, as_of)
    if curve is None:
        curve, why = rates.load_curve(
            session, inst.quote_currency, as_of.astimezone(TEHRAN).date(), user_rate
        )
        if curve is None:
            res.degrade("unavailable", why)
            res.reason = f"no rate curve: {why}"
            return res
    r, rflags = curve.zero(max(T, 1 / 365))
    futures = sel.carry == "futures"
    q = r if futures else 0.0
    lattice = sel.model == TREE
    if curve.kind != "market":
        res.degrade("indicative", f"rate from a {curve.kind} curve ({curve.curve})")
    if rflags:
        res.degrade("indicative", f"rate {', '.join(rflags)} beyond the curve's pillars")
    res.inputs = [
        Input(
            "futures_price" if futures else "spot",
            S,
            f"{snap.source} (underlying last trade)",
            ts.isoformat(),
        ),  # fmt: skip
        Input("strike", K, "contract terms", None, "observed"),
        Input(
            "T_years",
            T,
            "ACT/365F to the exchange close on expiry",
            as_of.isoformat(),
            "convention",
        ),
        Input(
            "rate_cc",
            r,
            f"{curve.curve} ({curve.kind}) zero rate",
            curve.as_of.isoformat(),
            "derived" if curve.kind == "market" else curve.kind,
        ),
        Input("carry_q", q, "futures carry: q = r", None, "convention")
        if futures
        else Input(
            "dividend_yield", q, "assumption: no dividend forecast source", None, "convention"
        ),
    ]
    if "outside_session" in (snap.flags or []):
        res.warnings.append("quotes are from the last session (snapshot taken outside hours)")
    res.warnings.append(
        "TSETMC gives no per-quote timestamps: option and underlying prices are "
        "not proven to be simultaneous"
    )
    if under is not None and underlying_locked(session, under, as_of):
        res.degrade(
            "indicative",
            "the underlying's last daily bar traded at one price (limit "
            "queue): its last price may not be tradable",
        )
    if T == 0:
        res.value |= {"T_years": 0.0, "intrinsic": bsm.intrinsic(S, K, inst.option_right)}
        res.reason = "at expiry: intrinsic value only"
        return res
    right = inst.option_right
    lo, hi = bsm.bounds(S, K, T, r, q, right)
    if lattice:  # American: never below intrinsic; capped by the spot (call) or strike (put)
        lo, hi = max(lo, bsm.intrinsic(S, K, right)), S if right == "call" else K
    quotes = {"bid": snap.bid, "ask": snap.ask, "mid": mid(snap.bid, snap.ask)}
    if snap.volume and snap.last:
        quotes["last"] = snap.last
    solve = (
        (lambda v: implied_vol_lattice(v, S, K, T, r, q, right, steps=TREE_STEPS["iv"]))
        if lattice
        else (lambda v: implied_vol(v, S, K, T, r, q, right))
    )
    ivs = {k: solve(v) if v else None for k, v in quotes.items()}
    res.checks += [
        Check(
            "ask at or above the lower bound",
            not (snap.ask and snap.ask < lo),
            f"ask {snap.ask} vs lower bound {lo:.6g}" if snap.ask else "no ask",
        ),
        Check(
            "bid at or below the upper bound",
            not (snap.bid and snap.bid > hi),
            f"bid {snap.bid} vs upper bound {hi:.6g}" if snap.bid else "no bid",
        ),
    ]
    vol, vol_src = sigma, "caller-supplied volatility"
    if vol is None and ivs["mid"] and ivs["mid"]["status"] == "converged":
        vol, vol_src = ivs["mid"]["iv"], "midpoint implied volatility"
    m = inst.contract_multiplier or 1.0
    out = {
        "T_years": T,
        "spot": S,
        "rate_cc": r,
        "dividend_yield": q,
        "intrinsic": bsm.intrinsic(S, K, inst.option_right),
        "lower_bound": lo,
        "upper_bound": hi,
        "quotes": quotes,
        "iv": ivs,
        "quote_flags": snap.flags,
        "multiplier": m,
    }
    if vol is None:
        res.degrade(
            "indicative",
            "no volatility: Greeks and theoretical value not computed "
            "(no converged midpoint IV and none supplied)",
        )
    else:
        if lattice:
            tr = trees.price(S, K, T, r, q, vol, right, steps=TREE_STEPS["value"])
            theo, g = tr["price"], tr["greeks"]
            out["lattice"] = {
                k: tr[k]
                for k in ("steps", "early_exercise_premium", "error_estimate", "convergence",
                          "lattice_error_european", "exercise_boundary")
            }  # fmt: skip
        else:
            theo = bsm.price(S, K, T, r, q, vol, right).price
            g = (
                black76.greeks(S, K, T, r, vol, right)
                if futures
                else bsm.greeks(S, K, T, r, q, vol, right)
            )
        out |= {
            "sigma": vol,
            "sigma_source": vol_src,
            "theoretical": theo,
            "time_value": theo - bsm.intrinsic(S, K, right),
            "greeks": g,
            "greeks_per_contract": {
                k: g[k] * m if g.get(k) is not None else None for k in PER_CONTRACT
            },
        }
        if sigma is not None:
            res.assumptions.append(f"volatility {sigma:.4g} supplied by the caller")
        if (
            not lattice
            and inst.exercise_style == "european"
            and "unverified" in (inst.terms_source or "")
        ):
            n = TREE_STEPS["sensitivity"]
            am, eu = (trees.value(S, K, T, r, q, vol, right, style=x, steps=n)
                      for x in ("american", "european"))  # fmt: skip
            out["exercise_sensitivity"] = {
                "american_premium": am - eu,
                "american_value": theo + am - eu,
                "steps": n,
                "note": "value if the contract were American (the exercise style is unverified)",
            }
    res.value |= out
    return res


def chain(
    session: Session, underlying: Instrument, as_of: datetime | None = None, user_rate: bool = False
) -> dict:
    """Valuation of every live contract on an underlying plus put-call parity per strike."""
    as_of = _aware(as_of or datetime.now(UTC))
    opts = list(
        session.scalars(
            select(Instrument)
            .where(
                Instrument.underlying_id == underlying.id,
                Instrument.instrument_type == InstrumentType.OPTION,
                Instrument.expiry_date >= as_of.astimezone(TEHRAN).date(),
            )
            .order_by(Instrument.expiry_date, Instrument.strike)
        )
    )
    snaps = latest_snapshots(session, [o.id for o in opts], as_of)
    curve, why = rates.load_curve(
        session, underlying.quote_currency, as_of.astimezone(TEHRAN).date(), user_rate
    )
    rows, by_key = [], {}
    for o in opts:
        r = (
            value(session, o, as_of, user_rate=user_rate, snap=snaps.get(o.id), curve=curve)
            if curve
            else None
        )
        d = r.to_dict() if r else {"status": "unavailable", "reason": why, "value": {}}
        v = d["value"]
        row = {
            "id": o.id,
            "symbol": o.symbol,
            "right": o.option_right,
            "strike": o.strike,
            "expiry": o.expiry_date.isoformat(),
            "status": d["status"],
            "reason": d.get("reason"),
            "T_years": v.get("T_years"),
            "quotes": v.get("quotes"),
            "quote_flags": v.get("quote_flags"),
            "iv": {
                k: (x["iv"] if x and x["status"] == "converged" else None)
                for k, x in (v.get("iv") or {}).items()
            },
            "iv_status": {k: x["status"] for k, x in (v.get("iv") or {}).items() if x},
            "greeks_per_contract": v.get("greeks_per_contract"),
            "american_premium": (v.get("exercise_sensitivity") or {}).get("american_premium"),
            "model": d.get("model"),
            "lower_bound": v.get("lower_bound"),
            "spot": v.get("spot"),
            "rate_cc": v.get("rate_cc"),
        }
        rows.append(row)
        by_key.setdefault((o.expiry_date, o.strike), {})[o.option_right] = (o, v)
    costs, cost_note = cost_preset(underlying)
    parity = []
    for (exp, k), pair in by_key.items():
        if set(pair) != {"call", "put"}:
            continue
        (_, cv), (_, pv) = pair["call"], pair["put"]
        cq, pq = cv.get("quotes") or {}, pv.get("quotes") or {}
        if not all((cq.get("bid"), cq.get("ask"), pq.get("bid"), pq.get("ask"))):
            continue
        S, T, r = cv["spot"], cv["T_years"], cv["rate_cc"]
        theo = S - k * math.exp(-r * T)  # C - P for a European pair with q = 0
        lo, hi = cq["bid"] - pq["ask"], cq["ask"] - pq["bid"]
        band = S * (costs.per_side * 2 + costs.sell_extra_bps / 1e4)  # trading the underlying
        gap = (
            0.0
            if lo - band <= theo <= hi + band
            else (lo - band - theo if theo < lo - band else theo - hi - band)
        )
        cm, pm = mid(cq["bid"], cq["ask"]), mid(pq["bid"], pq["ask"])
        arg = (S - (cm - pm)) / k
        parity.append(
            {
                "expiry": exp.isoformat(),
                "strike": k,
                "theoretical_c_minus_p": theo,
                "quoted_range": [lo, hi],
                "underlying_cost_band": band,
                "consistent": gap == 0.0,
                "gap_beyond_costs": gap,
                "implied_rate_cc": -math.log(arg) / T if arg > 0 and T > 0 else None,
            }
        )
    atm = []
    for exp in sorted({o.expiry_date for o in opts}):
        cands = [
            x
            for x in rows
            if x["expiry"] == exp.isoformat()
            and x["iv"].get("mid")
            and x["quotes"]
            and x["T_years"]
        ]
        if not cands:
            continue
        # nearest strike to the spot in log terms, among contracts with a converged mid IV
        best = min(cands, key=lambda x: abs(math.log(x["strike"] / _spot(snaps, x["id"]))))
        atm.append(
            {
                "expiry": exp.isoformat(),
                "T_years": best["T_years"],
                "strike": best["strike"],
                "right": best["right"],
                "iv_mid": best["iv"]["mid"],
            }
        )
    status = {}
    for x in rows:
        status[x["status"]] = status.get(x["status"], 0) + 1
    return {
        "underlying_id": underlying.id,
        "symbol": underlying.symbol,
        "as_of": as_of.isoformat(),
        "rate_curve": curve.to_dict() if curve else {"available": False, "reason": why},
        "contracts": rows,
        "parity": parity,
        "atm": atm,
        "status_counts": status,
        "notes": [
            "Parity uses bid/ask ranges widened by the underlying's round-trip cost "
            f"({cost_note}); option commissions are not modelled.",
            "Dividend yield q = 0 assumed; exercise style unverified; settlement unknown.",
            "Midpoint IVs are model readings of quotes, not executable levels.",
        ],
    }


def _spot(snaps: dict[int, QuoteSnapshot], oid: int) -> float:
    s = snaps.get(oid)
    return s.underlying_price if s and s.underlying_price else float("nan")
