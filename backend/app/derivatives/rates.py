"""Interest-rate curves: market-implied, proxy or user-entered, never invented.

- IRR-TBILL (market): zero rates implied by Iranian treasury bills (اخزا), zero-coupon bills
  that pay a face value of 1,000,000 IRR at maturity (market convention; every stored price
  must lie strictly below face). Maturity is not a separate field in TSETMC; it is read from
  the exchange's own Latin and Persian instrument names, and a bill is used only when both
  give the same date. Price = best bid/ask midpoint when two-sided, else the closing price
  (recorded as the basis). Trade-date basis: T+1 settlement is ignored (< 1 day).
- USD-CMT (proxy): FRED constant-maturity Treasury yields (bond-equivalent, semi-annual),
  used as zero rates. This is an approximation: CMT yields are par yields, not zero rates.
- <CCY>-USER (user): one flat rate the user entered, labelled as an assumption and used only
  when explicitly requested; it never silently replaces a market curve.
Rates are stored continuously compounded on ACT/365F (r_cc) and as annual effective.
Curves are interpolated linearly in r*T (log discount factor) and held flat outside the
pillars, with an `extrapolated` flag. Point-in-time: the latest curve dated on or before the
decision date is used.
"""

import csv
import io
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.derivatives.quotes import TEHRAN
from app.marketdata.service import upsert
from app.models import RatePoint
from app.persian import normalize_fa, parse_deven

FACE_IRR = 1_000_000.0
MIN_TENOR_DAYS = 7
BILL = normalize_fa("اخزا")
MARKET_CURVES = {"IRR": "IRR-TBILL", "USD": "USD-CMT"}
FRED_SERIES = {
    "DGS1MO": 30,
    "DGS3MO": 91,
    "DGS6MO": 182,
    "DGS1": 365,
    "DGS2": 730,
    "DGS5": 1826,
    "DGS10": 3652,
}
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"


def _point(
    curve: str,
    ccy: str,
    kind: str,
    as_of: date,
    maturity: date,
    r_cc: float,
    source: str,
    now: datetime,
    detail: dict,
) -> dict:
    return {
        "curve": curve,
        "currency": ccy,
        "kind": kind,
        "as_of": as_of,
        "maturity": maturity,
        "tenor_days": (maturity - as_of).days,
        "rate_cc": r_cc,
        "rate_annual": math.expm1(r_cc),
        "source": source,
        "retrieved_at": now,
        "detail": detail,
    }


# ---------- IRR treasury bills ----------


def bill_maturity(persian_name: str, latin_name: str) -> tuple[date | None, str | None]:
    """'اسناد خزانه-م1-س.قوا03-060615' (Solar yymmdd) and 'TreasuryBill270906' (Gregorian)."""
    import jdatetime

    s = re.search(r"(\d{6})\s*$", normalize_fa(persian_name or ""))
    g = re.search(r"TreasuryBill(\d{6})", latin_name or "")
    if not s or not g:
        return None, "maturity_not_in_names"
    try:
        y, m, d = (int(s.group(1)[i : i + 2]) for i in (0, 2, 4))
        solar = jdatetime.date(1400 + y, m, d).togregorian()
        y, m, d = (int(g.group(1)[i : i + 2]) for i in (0, 2, 4))
        greg = date(2000 + y, m, d)
    except ValueError:
        return None, "maturity_unparseable"
    return (solar, None) if solar == greg else (None, "maturity_names_disagree")


def bill_points(get: Callable[[str], object], now: datetime) -> tuple[list[dict], dict]:
    rows = get(
        "ClosingPrice/GetMarketWatch?market=0&industrialGroup=&paperTypes%5B0%5D=5"
        "&showTraded=false&withBestLimits=true&hEven=0&RefID=0"
    )
    rows = rows.get("marketwatch", []) if isinstance(rows, dict) else rows or []
    as_of = now.astimezone(TEHRAN).date()
    out, skipped = [], {}

    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    for r in rows:
        if not normalize_fa(r.get("lva") or "").startswith(BILL):
            continue
        info = (get(f"Instrument/GetInstrumentInfo/{r['insCode']}") or {}).get("instrumentInfo", {})
        maturity, why = bill_maturity(r.get("lvc") or info.get("lVal30"), info.get("lVal18"))
        if maturity is None:
            skip(why)
            continue
        best = next((x for x in r.get("blDs") or [] if x.get("n") == 1), {})
        bid, ask = best.get("pmd") or None, best.get("pmo") or None
        if bid and ask and ask >= bid:
            price, basis = (bid + ask) / 2, "midpoint"
        else:
            price, basis = r.get("pcl") or None, "close (no two-sided quote)"
        tenor = (maturity - as_of).days
        if not price or not 0.3 * FACE_IRR < price < FACE_IRR:
            skip("implausible_price")
            continue
        if tenor < MIN_TENOR_DAYS:
            skip("too_short")
            continue
        t = tenor / 365

        def yld(p: float | None, t: float = t) -> float | None:
            return math.log(FACE_IRR / p) / t if p and 0 < p < FACE_IRR else None

        out.append(
            _point(
                "IRR-TBILL",
                "IRR",
                "market",
                as_of,
                maturity,
                yld(price),
                "TSETMC treasury bills",
                now,
                {
                    "bill": r.get("lva"),
                    "ins_code": str(r["insCode"]),
                    "price": price,
                    "basis": basis,
                    "bid": bid,
                    "ask": ask,
                    "close": r.get("pcl"),
                    "bid_rate_cc": yld(bid),
                    "ask_rate_cc": yld(ask),
                },
            )
        )
    by_maturity: dict[date, dict] = {}
    for p in out:  # one point per maturity: prefer a two-sided quote
        cur = by_maturity.get(p["maturity"])
        if cur is None or (
            cur["detail"]["basis"] != "midpoint" and p["detail"]["basis"] == "midpoint"
        ):
            by_maturity[p["maturity"]] = p
    if len(by_maturity) < len(out):
        skipped["same_maturity"] = len(out) - len(by_maturity)
    return sorted(by_maturity.values(), key=lambda p: p["maturity"]), skipped


# ---------- USD constant-maturity Treasury yields (FRED) ----------


def parse_fred(text: str) -> dict[date, float]:
    out = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2 or not row[0][:1].isdigit():
            continue
        try:
            out[date.fromisoformat(row[0])] = float(row[1])
        except ValueError:
            continue  # "." or empty = no observation
    return out


def fred_points(fetch: Callable[[str], str], now: datetime) -> tuple[list[dict], dict]:
    series = {sid: parse_fred(fetch(FRED_URL.format(sid))) for sid in FRED_SERIES}
    common = (
        set.intersection(*(set(v) for v in series.values() if v)) if any(series.values()) else set()
    )
    if not common:
        return [], {"no_common_date": 1}
    as_of = max(common)
    pts = []
    for sid, tenor in FRED_SERIES.items():
        y = series[sid].get(as_of)
        if y is None:
            continue
        r_cc = 2 * math.log1p(y / 200)  # semi-annual bond-equivalent -> continuous
        pts.append(
            _point(
                "USD-CMT",
                "USD",
                "proxy",
                as_of,
                as_of + timedelta(days=tenor),
                r_cc,
                "FRED (US Treasury constant maturity)",
                now,
                {
                    "series": sid,
                    "yield_pct": y,
                    "convention": "bond-equivalent, "
                    "semi-annual; par yield used as a zero rate (approximation)",
                },
            )
        )
    return pts, {}


# ---------- storage, user override, curves ----------


def store(session: Session, points: list[dict]) -> int:
    if points:
        upsert(session, RatePoint, points, ["curve", "as_of", "maturity"])
        session.commit()
    return len(points)


def set_user_rate(
    session: Session, currency: str, rate_annual: float, note: str, now: datetime | None = None
) -> dict:
    if not -0.5 < rate_annual < 5:
        raise ValueError("rate_annual must be a decimal between -0.5 and 5 (e.g. 0.3 for 30%)")
    now = now or datetime.now(UTC)
    ccy = currency.upper()
    as_of = now.astimezone(TEHRAN if ccy == "IRR" else UTC).date()
    p = _point(
        f"{ccy}-USER",
        ccy,
        "user",
        as_of,
        as_of + timedelta(days=365),
        math.log1p(rate_annual),
        "user assumption",
        now,
        {"note": note},
    )
    session.execute(delete(RatePoint).where(RatePoint.curve == f"{ccy}-USER"))
    store(session, [p])
    return p


def clear_user_rate(session: Session, currency: str) -> int:
    n = session.execute(delete(RatePoint).where(RatePoint.curve == f"{currency.upper()}-USER"))
    session.commit()
    return n.rowcount or 0


@dataclass
class Curve:
    curve: str
    currency: str
    kind: str  # market | proxy | user
    as_of: date
    source: str
    pillars: list[tuple[float, float]] = field(default_factory=list)  # (T years, r_cc)

    def zero(self, t: float) -> tuple[float, list[str]]:
        """Continuously compounded zero rate for maturity t (years), with flags."""
        p = self.pillars
        if t <= p[0][0]:
            return p[0][1], ([] if len(p) == 1 and self.kind == "user" else ["extrapolated_short"])
        if t >= p[-1][0]:
            return p[-1][1], ([] if len(p) == 1 and self.kind == "user" else ["extrapolated_long"])
        for (t0, r0), (t1, r1) in zip(p, p[1:], strict=False):
            if t0 <= t <= t1:
                w = (t - t0) / (t1 - t0)
                return ((1 - w) * r0 * t0 + w * r1 * t1) / t, []
        raise AssertionError("unreachable")

    def discount(self, t: float) -> tuple[float, list[str]]:
        r, flags = self.zero(t)
        return math.exp(-r * t), flags

    def to_dict(self) -> dict:
        return {
            "curve": self.curve,
            "currency": self.currency,
            "kind": self.kind,
            "as_of": self.as_of.isoformat(),
            "source": self.source,
            "pillars": [
                {"t_years": t, "rate_cc": r, "rate_annual": math.expm1(r)} for t, r in self.pillars
            ],
        }


def load_curve(
    session: Session, currency: str, on: date | None = None, user: bool = False
) -> tuple[Curve | None, str | None]:
    """The latest curve dated on or before `on`. `user=True` asks for the user override."""
    ccy = currency.upper()
    name = f"{ccy}-USER" if user else MARKET_CURVES.get(ccy)
    if name is None:
        return None, f"no market rate curve is configured for {ccy}"
    q = select(RatePoint.as_of).where(RatePoint.curve == name)
    if on:
        q = q.where(RatePoint.as_of <= on)
    as_of = session.scalar(q.order_by(RatePoint.as_of.desc()).limit(1))
    if as_of is None:
        hint = "" if user else f"; a labelled user override ({ccy}-USER) can be set explicitly"
        return None, f"no {name} curve stored on or before {on or 'today'}{hint}"
    pts = session.scalars(
        select(RatePoint)
        .where(RatePoint.curve == name, RatePoint.as_of == as_of)
        .order_by(RatePoint.tenor_days)
    ).all()
    pillars = [(p.tenor_days / 365, p.rate_cc) for p in pts if p.tenor_days > 0]
    if not pillars:
        return None, f"{name} on {as_of} has no usable pillar"
    return Curve(name, ccy, pts[0].kind, as_of, pts[0].source, pillars), None


def bill_history(
    get: Callable[[str], object], now: datetime, have: set[date], min_bills: int = 3
) -> tuple[list[dict], dict]:
    """Past IRR-TBILL curves from the daily official closes of the bills listed today.

    Only bills still listed are available, so curves of earlier dates lack the bills that have
    matured since (fewer short pillars further back): a survivorship gap, recorded in
    `detail`. Dates already stored (`have`) and dates with fewer than `min_bills` usable bills
    are skipped. Basis: official close (no historical bid/ask)."""
    today = now.astimezone(TEHRAN).date()
    current, skipped = bill_points(get, now)
    by_day: dict[date, list[dict]] = {}
    for p in current:
        code = p["detail"]["ins_code"]
        rows = (get(f"ClosingPrice/GetClosingPriceDailyList/{code}/0") or {}).get(
            "closingPriceDaily", []
        )
        for r in rows:
            d = parse_deven(r["dEven"])
            px = r.get("pClosing") or None
            tenor = (p["maturity"] - d).days
            if d >= today or d in have or not px or not 0.3 * FACE_IRR < px < FACE_IRR:
                continue
            if tenor < MIN_TENOR_DAYS:
                continue
            r_cc = math.log(FACE_IRR / px) / (tenor / 365)
            by_day.setdefault(d, []).append(
                _point(
                    "IRR-TBILL",
                    "IRR",
                    "market",
                    d,
                    p["maturity"],
                    r_cc,
                    "TSETMC treasury bills",
                    now,
                    {
                        "bill": p["detail"]["bill"],
                        "ins_code": code,
                        "price": px,
                        "basis": "official close (historical)",
                        "survivorship": "only bills still listed today",
                    },
                )
            )
    out = []
    for pts in by_day.values():
        if len(pts) < min_bills:
            skipped["too_few_bills"] = skipped.get("too_few_bills", 0) + 1
            continue
        out += pts
    return out, skipped
