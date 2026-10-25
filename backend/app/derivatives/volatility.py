"""Volatility analytics for an underlying with listed options.

Realized volatility (from the underlying's daily bars, adjusted for corporate actions):
close-to-close, Parkinson and Yang-Zhang over a window matched to each expiry (trading days
to expiry, at least 10), annualized with the market's periods per year. Single-price
(limit-locked) bars make range estimators understate; their share is reported.

IV history (close-based, labelled as such): for each day an option traded, its last trade
against the underlying's last trade that day (not simultaneous), the IRR-TBILL curve dated on
or before that day (at most 7 days earlier), q = 0, T from that day's close. Days before the
underlying's latest price adjustment are excluded: contract terms are adjusted at corporate
actions, so today's strike would be wrong for them. The daily series takes, per day, the
traded contract nearest to at-the-money in the nearest expiry with at least `min_days` to run
(tenor varies: it is not a constant-maturity series).
- IV rank = (current - min) / (max - min) over the lookback;
- IV percentile = share of earlier observations below the current one.
Both need `min_obs` observations; missing days are simply absent (no filling).

Smile (one expiry, from a chain valuation): out-of-the-money side per strike (puts below the
forward, calls at or above), forward moneyness k = ln(K/F), F = S e^{(r-q)T}. ATM IV by linear
interpolation in k when strikes bracket the forward; skew = OLS slope of IV on k; curvature =
quadratic coefficient; 25-delta risk reversal and butterfly only when both wings reach 25 delta.
Term structure: ATM IV against T, its slope, the front-back spread, and whether ATM total
variance (IV^2 T) increases with T (a necessary no-calendar-arbitrage condition).
"""

import math
from datetime import UTC, date, datetime, time

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis import indicators as ind
from app.derivatives import bsm, rates
from app.derivatives.iv import implied_vol
from app.derivatives.quotes import TEHRAN
from app.models import Bar, CorporateAction, Instrument, InstrumentType

MIN_WINDOW = 10
MAX_CURVE_AGE_DAYS = 7  # a past day may use the latest curve dated up to a week earlier
MAX_IV_WIDTH = 0.25  # ask IV - bid IV allowed for a smile point


def realized(df: pd.DataFrame, n: int, ppy: float) -> dict:
    n = max(MIN_WINDOW, n)
    if len(df) < n + 1:
        return {"available": False, "reason": f"only {len(df)} daily bars (need {n + 1})"}
    w = df.iloc[-(n + 1) :]
    r = np.log(w["close"] / w["close"].shift(1)).dropna()
    ann = math.sqrt(ppy)
    pk = ind.parkinson(w["high"], w["low"], n).iloc[-1]
    yz = ind.yang_zhang(w["open"], w["high"], w["low"], w["close"], n).iloc[-1]
    locked = float((w["high"] == w["low"]).iloc[1:].mean())
    return {
        "available": True,
        "window_days": n,
        "as_of": w.index[-1].isoformat(),
        "close_to_close": float(r.std(ddof=1) * ann),
        "parkinson": float(pk * ann) if np.isfinite(pk) else None,
        "yang_zhang": float(yz * ann) if np.isfinite(yz) else None,
        "locked_share": locked,
        "note": "range estimators understate on single-price bars" if locked > 0.05 else None,
    }


def trading_days(t_years: float, ppy: float) -> int:
    return max(MIN_WINDOW, round(t_years * ppy))


def _close_ts(d: date) -> datetime:
    return datetime.combine(d, time(12, 30), tzinfo=TEHRAN)


def iv_history(
    session: Session, underlying: Instrument, as_of: datetime, min_days: int = 7
) -> dict:
    """Close-based IV per traded option-day, and the nearest-ATM daily series."""
    opts = list(
        session.scalars(
            select(Instrument).where(
                Instrument.underlying_id == underlying.id,
                Instrument.instrument_type == InstrumentType.OPTION,
            )
        )
    )
    if not opts:
        return {"available": False, "reason": "no option contracts stored"}
    last_adj = session.scalar(
        select(CorporateAction.ex_date)
        .where(
            CorporateAction.instrument_id == underlying.id,
            CorporateAction.kind == "price_adjustment",
            CorporateAction.ex_date <= as_of.date(),
        )
        .order_by(CorporateAction.ex_date.desc())
        .limit(1)
    )
    ua = {
        b.ts.date(): b.close
        for b in session.scalars(
            select(Bar).where(
                Bar.instrument_id == underlying.id, Bar.timeframe == "1d", Bar.ts <= as_of
            )
        )
    }
    curves: dict[date, rates.Curve | None] = {}
    points, skipped = [], {}

    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    for o in opts:
        bars = session.scalars(
            select(Bar).where(
                Bar.instrument_id == o.id, Bar.timeframe == "1d", Bar.ts <= as_of, Bar.volume > 0
            )
        ).all()
        for b in bars:
            d = b.ts.date()
            if last_adj and d < last_adj:
                skip("before_last_adjustment")
                continue
            s = ua.get(d)
            if not s:
                skip("no_underlying_bar")
                continue
            t = max(
                0.0,
                (
                    datetime.combine(o.expiry_date, time(12, 30), tzinfo=TEHRAN) - _close_ts(d)
                ).total_seconds()
                / (365 * 86400),
            )
            if t * 365 < 1:
                skip("expiry_day")
                continue
            if d not in curves:
                curves[d] = rates.load_curve(session, "IRR", d)[0]
            c = curves[d]
            if c is None:
                skip("no_curve_that_day")
                continue
            if (d - c.as_of).days > MAX_CURVE_AGE_DAYS:
                skip("curve_too_old")
                continue
            r = c.zero(t)[0]
            res = implied_vol(b.close, s, o.strike, t, r, 0.0, o.option_right)
            if res["status"] != "converged":
                skip(f"iv_{res['status']}")
                continue
            points.append(
                {
                    "date": d,
                    "contract_id": o.id,
                    "symbol": o.symbol,
                    "right": o.option_right,
                    "strike": o.strike,
                    "T_years": t,
                    "k": math.log(o.strike / (s * math.exp(r * t))),
                    "iv": res["iv"],
                    "volume": b.volume,
                    "curve_as_of": c.as_of.isoformat(),
                }
            )
    daily = []
    for d in sorted({p["date"] for p in points}):
        cands = [p for p in points if p["date"] == d and p["T_years"] * 365 >= min_days]
        if not cands:
            continue
        near = min(p["T_years"] for p in cands)
        best = min((p for p in cands if p["T_years"] == near), key=lambda p: abs(p["k"]))
        daily.append(best)
    return {
        "available": bool(daily),
        "points": len(points),
        "daily": daily,
        "skipped": skipped,
        "excluded_before": last_adj.isoformat() if last_adj else None,
        "basis": "option last trade vs underlying last trade of the same day (not "
        "simultaneous); IRR-TBILL curve of that day; q = 0",
        "survivorship": "only contracts listed at the last sync; expired series are missing",
    }


def iv_stats(daily: list[dict], lookback: int = 250, min_obs: int = 20) -> dict:
    s = [p["iv"] for p in daily][-lookback:]
    if len(s) < min_obs:
        return {
            "available": False,
            "reason": f"{len(s)} daily observations (need {min_obs})",
            "n": len(s),
        }
    cur, hist = s[-1], s[:-1]
    lo, hi = min(s), max(s)
    return {
        "available": True,
        "n": len(s),
        "current": cur,
        "date": daily[-1]["date"].isoformat(),
        "rank": (cur - lo) / (hi - lo) if hi > lo else None,
        "percentile": sum(x < cur for x in hist) / len(hist),
        "min": lo,
        "median": float(np.median(s)),
        "max": hi,
        "p25": float(np.quantile(s, 0.25)),
        "p75": float(np.quantile(s, 0.75)),
        "change_5": cur - s[-6] if len(s) > 5 else None,
        "change_20": cur - s[-21] if len(s) > 20 else None,
        "definition": "rank = (current - min) / (max - min); percentile = share of earlier "
        f"observations below current; last {lookback} observations",
    }


def smile(contracts: list[dict]) -> dict:
    """Smile of one expiry from chain-valuation rows. A strike enters only when its bid and
    ask both give an IV and those are within MAX_IV_WIDTH of each other: a midpoint between
    a 70% bid IV and a 250% ask IV says nothing about the smile."""
    pts, excluded = [], {}
    for c in contracts:
        iv, S, T, r = c["iv_mid"], c["spot"], c["T_years"], c["rate_cc"]
        if not (iv and S and T):
            excluded["no_mid_iv"] = excluded.get("no_mid_iv", 0) + 1
            continue
        lo, hi = (c.get("iv") or {}).get("bid"), (c.get("iv") or {}).get("ask")
        if lo is None or hi is None or hi - lo > MAX_IV_WIDTH:
            why = "bid_or_ask_iv_missing" if lo is None or hi is None else "iv_spread_too_wide"
            excluded[why] = excluded.get(why, 0) + 1
            continue
        F = S * math.exp(r * T)
        otm = (c["right"] == "put") == (c["strike"] < F)
        g = bsm.greeks(S, c["strike"], T, r, 0.0, iv, c["right"])
        pts.append(
            {
                "strike": c["strike"],
                "right": c["right"],
                "k": math.log(c["strike"] / F),
                "iv": iv,
                "delta": g["delta"],
                "otm": otm,
                "contract_id": c["id"],
            }
        )
    by_k: dict[float, dict] = {}
    for p in sorted(pts, key=lambda p: (p["strike"], not p["otm"])):
        by_k.setdefault(p["strike"], p)  # OTM side preferred, else the other one
    curve = sorted(by_k.values(), key=lambda p: p["k"])
    out = {"points": curve, "n": len(curve), "excluded": excluded, "max_iv_width": MAX_IV_WIDTH}
    if len(curve) < 2:
        return out | {
            "atm_iv": curve[0]["iv"] if curve else None,
            "atm_basis": "single point" if curve else None,
        }
    k = np.array([p["k"] for p in curve])
    v = np.array([p["iv"] for p in curve])
    if k.min() <= 0 <= k.max():
        atm, basis = float(np.interp(0.0, k, v)), "interpolated at k = 0"
    else:
        i = int(np.argmin(np.abs(k)))
        atm, basis = float(v[i]), f"nearest strike (k = {k[i]:.3f}; forward outside the strikes)"
    out |= {
        "atm_iv": atm,
        "atm_basis": basis,
        "k_range": [float(k.min()), float(k.max())],
        "skew_slope": float(np.polyfit(k, v, 1)[0]),
    }
    if len(curve) >= 3:
        out["curvature"] = float(np.polyfit(k, v, 2)[0])
    calls = sorted((p for p in pts if p["right"] == "call"), key=lambda p: p["delta"])
    puts = sorted((p for p in pts if p["right"] == "put"), key=lambda p: p["delta"])

    def at_delta(side: list[dict], target: float) -> float | None:
        ds = [p["delta"] for p in side]
        if len(side) < 2 or not min(ds) <= target <= max(ds):
            return None
        return float(np.interp(target, ds, [p["iv"] for p in side]))

    c25, p25 = at_delta(calls, 0.25), at_delta(puts, -0.25)
    if c25 is not None and p25 is not None:
        out |= {"rr25": c25 - p25, "bf25": (c25 + p25) / 2 - atm}
    else:
        out["rr25_reason"] = "both 25-delta wings are not covered by quoted strikes"
    return out


def term_structure(atm: list[dict]) -> dict:
    """`atm`: [{expiry, T_years, atm_iv}] sorted by T."""
    pts = [p for p in atm if p.get("atm_iv")]
    if len(pts) < 2:
        return {"n": len(pts), "points": pts, "reason": "fewer than two expiries with ATM IV"}
    w = [p["atm_iv"] ** 2 * p["T_years"] for p in pts]
    bad = [pts[i + 1]["expiry"] for i in range(len(w) - 1) if w[i + 1] < w[i]]
    return {
        "n": len(pts),
        "points": pts,
        "front_back": pts[0]["atm_iv"] - pts[-1]["atm_iv"],
        "slope_per_year": (pts[-1]["atm_iv"] - pts[0]["atm_iv"])
        / (pts[-1]["T_years"] - pts[0]["T_years"]),
        "shape": "inverted" if pts[0]["atm_iv"] > pts[-1]["atm_iv"] else "upward",
        "total_variance_increasing": not bad,
        "calendar_violations": bad,
    }


def report(
    session: Session, underlying: Instrument, as_of: datetime | None = None, user_rate: bool = False
) -> dict:
    """Smiles with SVI fits, term structure, realized vs implied and IV history for one
    underlying, all from stored data at or before `as_of`."""
    from app.analysis.technical import annualization
    from app.derivatives import svi
    from app.derivatives.valuation import chain
    from app.marketdata.series import load_series
    from app.marketdata.types import Timeframe

    as_of = as_of or datetime.now(UTC)
    ch = chain(session, underlying, as_of, user_rate)
    ls = load_series(session, underlying, Timeframe.D1, adjusted=True)
    df = ls.frame()
    df = df[df.index <= as_of] if len(df) else df
    ppy = (annualization(ls, df) if len(df) else None) or 240.0
    expiries, fits = [], []
    for exp in sorted({c["expiry"] for c in ch["contracts"]}):
        rows = [
            c | {"iv_mid": (c["iv"] or {}).get("mid")}
            for c in ch["contracts"]
            if c["expiry"] == exp and c["T_years"]
        ]
        if not rows:
            continue
        t = rows[0]["T_years"]
        sm = smile(rows)
        fit = svi.fit([{"k": p["k"], "iv": p["iv"]} for p in sm["points"]], t)
        fits.append((t, fit))
        rv = (
            realized(df, trading_days(t, ppy), ppy)
            if len(df)
            else {"available": False, "reason": "no daily bars of the underlying"}
        )
        e = {
            "expiry": exp,
            "T_years": t,
            "days": round(t * 365),
            "smile": sm,
            "svi": fit,
            "realized": rv,
        }
        if sm.get("atm_iv") and rv.get("available"):
            e["atm_iv_minus_realized"] = sm["atm_iv"] - rv["close_to_close"]
        expiries.append(e)
    hist = iv_history(session, underlying, as_of if as_of.tzinfo else as_of.replace(tzinfo=TEHRAN))
    return {
        "underlying_id": underlying.id,
        "symbol": underlying.symbol,
        "as_of": ch["as_of"],
        "rate_curve": ch["rate_curve"],
        "periods_per_year": ppy,
        "expiries": expiries,
        "term_structure": term_structure(
            [
                {"expiry": e["expiry"], "T_years": e["T_years"], "atm_iv": e["smile"].get("atm_iv")}
                for e in expiries
            ]
        ),
        "calendar_svi": svi.calendar_check(fits),
        "iv_history": {k: v for k, v in hist.items() if k != "daily"}
        | {
            "series": [
                {
                    "date": p["date"].isoformat(),
                    "iv": p["iv"],
                    "symbol": p["symbol"],
                    "T_years": p["T_years"],
                }
                for p in hist.get("daily", [])
            ]
        },
        "iv_stats": iv_stats(hist.get("daily", []))
        if hist.get("available")
        else {
            "available": False,
            "reason": hist.get("reason")
            or "no close-based IV observations: load the option history first",
        },
        "notes": [
            "Implied volatilities are BSM readings of quotes (midpoints) or of last trades; "
            "they are not forecasts and not executable levels.",
            "Realized volatility describes the past; IV minus realized is not a trading signal.",
            "SVI fits are smoothing diagnostics; quotes are never replaced by fitted values.",
        ],
    }
