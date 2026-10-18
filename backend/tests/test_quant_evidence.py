"""Evidence packs across representative market types. All instruments and bars are SYNTHETIC
(made-up ids and random-walk prices); the market behaviour comes only from venue metadata."""

import re
from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.orm import Session, joinedload

from app.agents.evidence import quant_pack, technical_pack
from app.agents.runner import messages
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from app.models import AssetClass, Bar, Instrument, InstrumentType, Venue

END = date(2026, 10, 15)
BAD = re.compile(r"\b(nan|inf|NaN|None)\b")


def add_bars(db: Session, inst: Instrument, n: int, seed: int, *, every_day: bool = False,
             volume: bool = True, lock_every: int = 0, split_at: int | None = None,
             start: float = 100.0) -> None:  # fmt: skip
    """Random walk. `lock_every`: every k-th session trades at one price (+-5%, alternating
    runs). `split_at`: a 1:1 bonus issue (prices halve; ref_price carries the adjustment)."""
    rng = np.random.default_rng(seed)
    days = (pd.date_range if every_day else pd.bdate_range)(end=END, periods=n, tz="UTC")
    prev, now = start, datetime.now(UTC)
    for i, ts in enumerate(days):
        ref = prev
        if split_at is not None and i == split_at:
            prev = ref = prev / 2
        if lock_every and i % lock_every in (0, 1) and i:
            c = prev * (1.05 if (i // lock_every) % 2 else 0.95)
            o = h = lo = c
        else:
            o = prev * (1 + rng.normal(0, 0.005))
            c = prev * np.exp(rng.normal(0.0005, 0.02))
            w = abs(rng.normal(0, 0.01))
            h, lo = max(o, c) * (1 + w), min(o, c) * (1 - w)
        db.add(Bar(instrument_id=inst.id, timeframe="1d", ts=ts.to_pydatetime(), open=o, high=h,
                   low=lo, close=c, volume=float(rng.integers(1e5, 1e6)) if volume else None,
                   official_close=c, ref_price=ref, source=inst.venue.code,
                   retrieved_at=now))  # fmt: skip
        prev = c


@pytest.fixture
def markets(session: Session) -> dict[str, Instrument]:
    v = {
        code: Venue(code=code, name=f"SYNTHETIC {code}", country=cc, timezone=tz)
        for code, cc, tz in (
            ("TSE", "IR", "Asia/Tehran"), ("IFB", "IR", "Asia/Tehran"), ("kucoin", None, "UTC"),
            ("kucoin-futures", None, "UTC"), ("yahoo", None, "America/New_York"),
            ("tgju", "IR", "Asia/Tehran"),
        )
    }  # fmt: skip

    def inst(venue, ext, sym, ac, it, ccy) -> Instrument:
        return Instrument(venue=v[venue], external_id=ext, symbol=sym, name=f"SYNTHETIC {sym}",
                          asset_class=ac, instrument_type=it, quote_currency=ccy)  # fmt: skip

    E, C, F = AssetClass.EQUITY, AssetClass.CRYPTO, AssetClass.FOREX
    S, P = InstrumentType.STOCK, InstrumentType.SPOT
    items = {
        "tse": inst("TSE", "SYN-TSE-1", "SYNSTEEL", E, S, "IRR"),
        "ifb": inst("IFB", "SYN-IFB-1", "SYNTHIN", E, S, "IRR"),
        "btc": inst("kucoin", "BTC-USDT", "BTC/USDT", C, P, "USDT"),
        "eth": inst("kucoin", "SYN-ETH-USDT", "SYNETH/USDT", C, P, "USDT"),
        "perp": inst("kucoin-futures", "SYN-ETHUSDTM", "SYNETH/USDT:USDT", C,
                     InstrumentType.PERPETUAL, "USDT"),
        "spy": inst("yahoo", "SPY", "SPY", AssetClass.ETF, InstrumentType.FUND, "USD"),
        "us": inst("yahoo", "SYN-US-1", "SYNUS", E, S, "USD"),
        "fx": inst("yahoo", "SYN-EURUSD", "SYN/EURUSD", F, P, "USD"),
        "usd_irr": inst("tgju", "price_dollar_rl", "USD/IRR", F, P, "IRR"),
        "gold": inst("tgju", "sekee", "SEKEH", AssetClass.METAL, P, "IRR"),
    }  # fmt: skip
    session.add_all(items.values())
    session.flush()
    spec = {
        "tse": dict(n=700, seed=1, lock_every=15, split_at=400, start=5000),
        "ifb": dict(n=80, seed=2, lock_every=10, start=2000),
        "btc": dict(n=700, seed=3, every_day=True, start=60000),
        "eth": dict(n=700, seed=4, every_day=True, start=3000),
        "perp": dict(n=700, seed=5, every_day=True, start=3000),
        "spy": dict(n=700, seed=6),
        "us": dict(n=700, seed=7),
        "fx": dict(n=700, seed=8, volume=False, start=1.1),
        "usd_irr": dict(n=700, seed=9, volume=False, every_day=True, lock_every=25, start=5e5),
        "gold": dict(n=700, seed=10, volume=False, every_day=True, start=1e9),
    }
    for k, kw in spec.items():
        add_bars(session, items[k], **kw)
    session.commit()
    return {k: session.get(Instrument, i.id, options=[joinedload(Instrument.venue)])
            for k, i in items.items()}  # fmt: skip


def texts(pack) -> list[str]:
    return [e.statement for e in pack.items]


def has(pack, prefix: str) -> bool:
    return any(prefix in t for t in texts(pack))


def test_every_pack_builds_with_finite_numbers(session: Session, markets) -> None:
    for key, inst in markets.items():
        for pack in (technical_pack(session, inst), quant_pack(session, inst)):
            assert pack.items or pack.missing, key
            assert len(pack.ids) == len(pack.items)
            bad = [t for t in texts(pack) if BAD.search(t)]
            assert not bad, (key, pack.agent, bad)
            size = sum(len(m["content"]) for m in messages(pack.agent, pack))
            assert size < 14000, (key, pack.agent, size)  # stays compact for slow free LLMs


def test_tse_stock_with_locks_and_capital_increase(session: Session, markets) -> None:
    inst = markets["tse"]
    adj = load_series(session, inst, Timeframe.D1, adjusted=True).frame()["close"]
    assert adj.pct_change().min() > -0.2  # the bonus issue is not a -50% "return"
    q, t = quant_pack(session, inst), technical_pack(session, inst)
    for prefix in (
        "CURRENT state on",
        "Forward 5-session",
        "Forward 20-session",
        "Empirical long target-vs-stop",
        "Locked sessions (high = low",
        "P(locked down next session",
        "Volatility forecast",
        "Multiple testing",
        "trade-bootstrap 95% CI",
        "Cross-asset vs USD/IRR",
        "Cross-asset vs SEKEH",
    ):
        assert has(q, prefix), prefix  # fmt: skip
    assert not has(q, "Empirical short")  # TSE is long-only
    assert any("no daily TEDPIX" in m for m in q.missing)
    assert has(t, "[1d] Empirical long") and has(t, "[1d] Locked sessions")
    assert has(q, "entries skipped on locked sessions")


def test_ifb_thin_history_reports_small_samples(session: Session, markets) -> None:
    inst = markets["ifb"]
    q, t = quant_pack(session, inst), technical_pack(session, inst)
    assert any("Only 80 daily bars" in m and "hit rates" in m for m in q.missing)
    hit = [s for s in texts(t) if "Empirical long" in s]
    assert (hit and "SMALL SAMPLE" in hit[0]) or any("hit rates" in m for m in t.missing)


def test_crypto_spot_and_perpetual(session: Session, markets) -> None:
    spot, perp = quant_pack(session, markets["eth"]), quant_pack(session, markets["perp"])
    for q in (spot, perp):
        assert has(q, "Cross-asset vs BTC/USDT") and has(q, "Empirical long")
        assert not has(q, "Locked sessions")
        assert any("Locked-session statistics not applicable" in n for n in q.notes)
    assert not has(spot, "Empirical short") and has(perp, "Empirical short")
    btc = quant_pack(session, markets["btc"])  # its own benchmark: skipped, not "missing"
    assert not has(btc, "Cross-asset") and not any("BTC" in m for m in btc.missing)


def test_us_stock_and_fx_without_volume(session: Session, markets) -> None:
    us = quant_pack(session, markets["us"])
    assert has(us, "Cross-asset vs SPY")
    assert has(technical_pack(session, markets["us"]), "relative volume(20)")
    fx_t, fx_q = technical_pack(session, markets["fx"]), quant_pack(session, markets["fx"])
    assert any("volume" in m for m in fx_t.missing)  # liquidity stats unavailable, stated
    assert any("No cross-asset reference series" in n for n in fx_q.notes)
    assert has(fx_q, "Empirical short")  # FX is shortable


def test_tgju_reference_series_has_no_executable_stats(session: Session, markets) -> None:
    q = quant_pack(session, markets["usd_irr"])
    assert not has(q, "Empirical long")
    assert any("reference quotes, not executable" in m for m in q.missing)
    assert has(q, "Single-quote sessions") and not has(q, "exit risk")
    assert has(q, "Cross-asset vs SEKEH")
