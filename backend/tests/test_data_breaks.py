"""Data breaks on price-limited markets and same-day corporate actions. All instruments and bars
are SYNTHETIC (a random walk with one planted, unadjusted -60% break)."""

from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.evidence import quant_pack
from app.marketdata.service import merge_same_day, sync_corporate_actions
from app.marketdata.types import CorporateActionSpec
from app.models import AssetClass, Bar, CorporateAction, Instrument, InstrumentType, Venue
from app.quant import stats as qs

N, BREAK = 400, 250
DAYS = pd.bdate_range(end="2026-10-15", periods=N, tz="UTC")


def walk(seed: int = 1) -> pd.DataFrame:
    """Daily OHLC within ±4% moves, then every price from bar BREAK on divided by 2.5."""
    rng = np.random.default_rng(seed)
    close = 1000 * np.exp(np.cumsum(rng.normal(0, 0.008, N).clip(-0.04, 0.04)))
    close[BREAK:] /= 2.5
    return pd.DataFrame(
        {"open": close * 1.001, "high": close * 1.01, "low": close * 0.99, "close": close},
        index=DAYS,
    )


@pytest.fixture
def planted(session: Session) -> dict[str, int]:
    tse = Venue(code="TSE", name="SYNTHETIC TSE", country="IR", timezone="Asia/Tehran")
    kucoin = Venue(code="kucoin", name="SYNTHETIC kucoin", country=None, timezone="UTC")
    out = {}
    for key, venue, ac, it in (
        ("tse", tse, AssetClass.EQUITY, InstrumentType.STOCK),
        ("crypto", kucoin, AssetClass.CRYPTO, InstrumentType.SPOT),
    ):
        inst = Instrument(venue=venue, external_id=f"SYN-{key}", symbol=f"SYN{key.upper()}",
                          name=f"SYNTHETIC {key}", asset_class=ac, instrument_type=it,
                          quote_currency="IRR" if key == "tse" else "USDT")  # fmt: skip
        session.add(inst)
        session.flush()
        df, prev, now = walk(), None, datetime.now(UTC)
        for ts, r in df.iterrows():
            # ref_price = previous close: the exchange did not re-base, so nothing is inferred.
            session.add(Bar(instrument_id=inst.id, timeframe="1d", ts=ts.to_pydatetime(),
                            open=r.open, high=r.high, low=r.low, close=r.close, volume=1e5,
                            official_close=r.close, ref_price=prev or r.close, source="synthetic",
                            retrieved_at=now))  # fmt: skip
            prev = r.close
        out[key] = inst.id
    session.commit()
    return out


def test_neutralize_lists_the_break_and_leaves_input_unchanged() -> None:
    df = walk()
    before = df.copy()
    clean, bad = qs.neutralize_breaks(df)
    assert list(bad.index) == [DAYS[BREAK]]
    assert bad.iloc[0] == pytest.approx(np.log(1 / 2.5), abs=0.05)
    pd.testing.assert_frame_equal(df, before)  # the caller's data is not altered
    r = clean["close"].pct_change()
    assert r.iloc[BREAK] == pytest.approx(0.0)
    assert r.abs().max() < 0.05
    pd.testing.assert_frame_equal(clean.iloc[BREAK:], df.iloc[BREAK:])  # later bars untouched
    assert qs.drawdown(clean["close"]).max_drawdown < qs.drawdown(df["close"]).max_drawdown - 0.3
    assert qs.break_list(bad) == [{"date": DAYS[BREAK].isoformat(), "log_return": bad.iloc[0]}]
    same, none = qs.neutralize_breaks(clean)
    assert same is clean and none.empty


def test_quant_stats_exclude_breaks_only_on_price_limited_markets(
    client: TestClient, session: Session, planted
) -> None:
    stored = session.scalars(select(Bar.close).where(Bar.instrument_id == planted["tse"])).all()
    tse = client.get(f"/api/instruments/{planted['tse']}/analysis/quant?timeframe=1d").json()
    (ex,) = tse["data_breaks"]["excluded"]
    assert ex["date"][:10] == f"{DAYS[BREAK]:%Y-%m-%d}" and ex["log_return"] < -0.8
    assert "Stored bars are unchanged" in tse["data_breaks"]["rule"]
    assert any("1 data break" in w for w in tse["warnings"])
    assert tse["distribution"]["n"] == N - 2 and tse["distribution"]["min"] > -0.05
    assert tse["drawdown"]["max_drawdown"] < 0.4
    assert tse["tail_risk"][1]["es_historical"] < 0.05
    session.expire_all()
    assert session.scalars(select(Bar.close).where(Bar.instrument_id == planted["tse"])).all() == (
        stored
    )

    crypto = client.get(f"/api/instruments/{planted['crypto']}/analysis/quant?timeframe=1d").json()
    assert crypto["data_breaks"] is None  # no daily bands: a -60% day is possible
    assert crypto["distribution"]["min"] < -0.5 and crypto["drawdown"]["max_drawdown"] > 0.6


def test_backtest_and_evidence_use_the_same_rule(
    client: TestClient, session: Session, planted
) -> None:
    body = {"instrument_id": planted["tse"], "strategy": "buy_and_hold", "walk_forward": False}
    res = client.post("/api/backtests", json=body).json()
    assert any(f"Excluded 1: {DAYS[BREAK]:%Y-%m-%d}" in n for n in res["notes"])
    assert res["metrics"]["max_drawdown"] < 0.4

    inst = session.get(Instrument, planted["tse"])
    statements = [e.statement for e in quant_pack(session, inst).items]
    assert any(
        s.startswith("Data breaks excluded: 1") and f"{DAYS[BREAK]:%Y-%m-%d} (-" in s
        for s in statements
    )
    dd = next(s for s in statements if s.startswith("Max drawdown"))
    assert float(dd.split()[2].rstrip("%")) < 40


def test_same_day_actions_are_chained_into_one_record() -> None:
    d = date(2010, 7, 25)
    merged = merge_same_day([
        CorporateActionSpec("price_adjustment", d, price_before=1422, price_after=1345),
        CorporateActionSpec("price_adjustment", d, price_before=1663, price_after=1422),
        CorporateActionSpec("share_change", d, shares_before=13.1e9, shares_after=16e9),
    ])  # fmt: skip
    (adj,) = [a for a in merged if a.kind == "price_adjustment"]
    assert (adj.price_before, adj.price_after) == (1663, pytest.approx(1345))
    assert len(merged) == 2


def test_sync_stores_same_day_actions(session: Session, planted) -> None:
    """Regression: two adjustments on one day made the PostgreSQL upsert fail."""

    class Adapter:
        source = "synthetic"

        def fetch_corporate_actions(self, external_id: str) -> list[CorporateActionSpec]:
            d = date(2010, 7, 25)
            return [
                CorporateActionSpec("price_adjustment", d, price_before=1422, price_after=1345),
                CorporateActionSpec("price_adjustment", d, price_before=1663, price_after=1422),
            ]

    inst = session.get(Instrument, planted["tse"])
    assert sync_corporate_actions(session, inst, Adapter()) == 1
    (row,) = session.scalars(
        select(CorporateAction).where(CorporateAction.instrument_id == inst.id)
    )
    assert (row.price_before, row.price_after) == (1663, pytest.approx(1345))
