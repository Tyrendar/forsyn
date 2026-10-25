"""TA-7: bounded evidence digest, setup/edge output checks, report cache, read-only setup context
in trade plans. SYNTHETIC data."""

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from app.agents.evidence import ESSENTIAL, EvidencePack, _rank, bound, technical_pack
from app.agents.runner import messages
from app.agents.schemas import Level, TechnicalReport, check_report
from app.analysis import technical as T
from app.analysis.config import TechnicalConfig
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from app.models import Bar
from tests.test_agents import setup  # noqa: F401  (fixture)
from tests.test_quant_evidence import markets  # noqa: F401  (fixture)
from tests.test_trading import FULL, decide, plan

# ---------- bounded digest ----------


def test_bound_drops_lowest_ranks_keeps_essentials_and_renumbers() -> None:
    pack = EvidencePack("technical", {}, "now")
    for tf in ("1d", "4h"):
        pack.add("T", f"[{tf}] data quality: VALID", "s")
        pack.add("T", f"[{tf}] trend: uptrend; " + "x" * 200, "s")
        pack.add("T", f"[{tf}] support zone 1-2: " + "z" * 200, "s")
        pack.add("T", f"[{tf}] Elliott Wave candidates: " + "e" * 200, "s")
    assert _rank("[4h] support zone 1-2", "1d") < _rank("[1d] support zone 1-2", "1d")
    assert _rank("[4h] trend: up", "1d") == ESSENTIAL
    full = pack.size()
    bound(pack, "1d", budget=full - 300)
    kept = [e.statement[:22] for e in pack.items]
    assert pack.size() <= full - 300
    assert all(any(k.startswith(f"[{tf}] {w}") for k in kept)
               for tf in ("1d", "4h") for w in ("data quality", "trend"))  # fmt: skip
    assert not any(k.startswith("[4h] Elliott") for k in kept)  # lowest rank, secondary tf
    assert [e.id for e in pack.items] == [f"T{i}" for i in range(1, len(pack.items) + 1)]
    assert "Omitted for length" in pack.missing[-1] and "[4h]" in pack.missing[-1]
    before = pack.size()
    bound(pack, "1d", budget=10**6)  # already fits: untouched
    assert pack.size() == before


def intraday(session, inst, tf: str, n: int, seed: int) -> None:
    rng = np.random.default_rng(seed)
    idx = pd.date_range(end=datetime(2026, 10, 16, tzinfo=UTC), periods=n,
                        freq="4h" if tf == "4h" else "1h")  # fmt: skip
    c = 3000 * np.exp(np.cumsum(rng.normal(0, 0.006, n)))
    for ts, x in zip(idx, c, strict=True):
        session.add(Bar(instrument_id=inst.id, timeframe=tf, ts=ts.to_pydatetime(), open=x,
                        high=x * 1.004, low=x * 0.996, close=x, volume=1000.0,
                        source=inst.venue.code, retrieved_at=datetime.now(UTC)))  # fmt: skip


def test_three_timeframe_pack_stays_under_the_size_cap(session, markets) -> None:  # noqa: F811
    inst = markets["eth"]
    intraday(session, inst, "4h", 900, 1)
    intraday(session, inst, "1h", 900, 2)
    session.commit()
    pack = technical_pack(session, inst)
    size = sum(len(m["content"]) for m in messages("technical", pack))
    assert size < 14_000, size
    texts = [e.statement for e in pack.items]
    for tf in ("1d", "4h", "1h"):
        assert any(t.startswith(f"[{tf}] trend: ") for t in texts), tf
    assert any("event study per signal family" in t for t in texts)


# ---------- output checks ----------


def report(**kw) -> TechnicalReport:
    base = dict(bias="neutral", confidence=0.3, horizon="weeks",
                summary="Mixed picture across timeframes.",
                key_points=[{"text": "Trend is mixed", "evidence": ["T1"]}])  # fmt: skip
    return TechnicalReport(**{**base, **kw})


def run_check(r: TechnicalReport, context: dict) -> None:
    check_report(r, {"T1"}, "[1d] trend: up; close 100", None, context)


def test_edge_claims_need_a_demonstrated_family() -> None:
    none = {"validation": {"breakout long": "weak", "retest long": "none"}}
    claim = report(key_points=[{"text": "The breakout setup has an edge here", "evidence": ["T1"]}])
    with pytest.raises(ValueError, match="no signal family is 'demonstrated'"):
        run_check(claim, none)
    run_check(claim, {"validation": {"breakout long": "demonstrated"}})
    negated = report(key_points=[{"text": "There is no demonstrated edge yet", "evidence": ["T1"]}])
    run_check(negated, none)
    run_check(report(key_points=[{"text": "Price sits at the edge of the range",
                                  "evidence": ["T1"]}]), none)  # fmt: skip


def test_entries_built_on_a_live_setup_state_its_label() -> None:
    ctx = {"setups": {"new extreme long": "weak"}, "validation": {"new extreme long": "weak"}}
    bad = report(entry_candidates=[Level(price=None, description="New extreme breakout entry",
                                         evidence=["T1"])])  # fmt: skip
    with pytest.raises(ValueError, match="validation label 'weak'"):
        run_check(bad, ctx)
    desc = "New extreme long (validation weak)"
    ok = report(entry_candidates=[Level(price=None, evidence=["T1"], description=desc)])
    run_check(ok, ctx)


# ---------- report cache ----------


def test_report_cache_hits_copies_and_invalidates(session, markets) -> None:  # noqa: F811
    inst = markets["btc"]
    ls = load_series(session, inst, Timeframe.D1)
    a = T.technical_report(session, ls)
    assert len(T._cache) == 1
    a["trend"] = "mutated"
    b = T.technical_report(session, ls)
    assert len(T._cache) == 1 and b["trend"] != "mutated"  # a copy each time
    T.technical_report(session, ls, cfg=TechnicalConfig(pivot_k=3))
    assert len(T._cache) == 2  # another config is another report
    last = ls.rows[-1]
    session.add(Bar(instrument_id=inst.id, timeframe="1d",
                    ts=last.ts + pd.Timedelta(days=1), open=last.close, high=last.close * 1.01,
                    low=last.close * 0.99, close=last.close * 1.005, volume=1e5,
                    source="kucoin", retrieved_at=datetime.now(UTC)))  # fmt: skip
    session.commit()
    c = T.technical_report(session, load_series(session, inst, Timeframe.D1))
    assert len(T._cache) == 3 and c["as_of"] != b["as_of"]  # new bar: recomputed


# ---------- trade plan ----------


def test_plan_carries_read_only_setup_evidence(client, setup) -> None:  # noqa: F811
    decide(client, setup, "BUY / LONG CANDIDATE")
    assert client.put("/api/risk/settings", json=FULL).status_code == 200
    p = plan(client, setup)
    se = p["plan"]["setup_evidence"]
    assert "does not change the entry, stop, size or the risk gate" in se["note"]
    assert se["availability"] in ("available", "insufficient", "unavailable")
    assert all(x["validation"] for x in se["live_setups"])
    assert not {"breakout", "retest"} & {
        k for k, v in se["family_labels"].items() if v == "not_applicable"
    }  # long side: never n/a
    assert "setup_evidence" not in {c["check"] for c in p["risk"]["checks"]}
