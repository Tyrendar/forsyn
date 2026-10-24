"""TA-4: candlesticks, chart patterns, gaps, Fibonacci and divergence. SYNTHETIC series with
known shapes (piecewise-linear paths through chosen swing points), hand-checked levels and
no-look-ahead checks for every detector."""

import numpy as np
import pandas as pd
import pytest

from app.agents.evidence import technical_pack
from app.analysis import indicators as ind
from app.analysis.candles import PATTERNS, candle_findings, detect
from app.analysis.chart_patterns import chart_patterns
from app.analysis.config import TechnicalConfig
from app.analysis.divergence import divergence_findings, divergences
from app.analysis.fibonacci import fib_report
from app.analysis.gaps import gap_events
from app.analysis.swings import alternate, confirmed_swings
from app.analysis.technical import technical_report
from app.marketdata.series import load_series
from app.marketdata.types import Timeframe
from tests.test_analysis import frame
from tests.test_quant_evidence import markets  # noqa: F401  (fixture)

CFG = TechnicalConfig()
K2 = TechnicalConfig(pivot_k=2)


def path(points: list[float], leg: int = 6, spread: float = 0.3) -> pd.DataFrame:
    """Closes moving linearly between `points`, `leg` bars per segment."""
    closes = [points[0]]
    for a, b in zip(points, points[1:], strict=False):
        closes += list(np.linspace(a, b, leg + 1)[1:])
    return frame(closes, spread=spread)


def bars(rows: list[tuple]) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="D", tz="UTC")
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype="float64")
    return df.assign(volume=1000.0, turnover=np.nan)


def downtrend(n: int = 20, start: float = 140.0) -> list[tuple]:
    return [(start - 2 * i, start - 2 * i + 0.5, start - 2 * i - 2.5, start - 2 * i - 2)
            for i in range(n)]  # fmt: skip


def uptrend(n: int = 20, start: float = 60.0) -> list[tuple]:
    return [(start + 2 * i, start + 2 * i + 2.5, start + 2 * i - 0.5, start + 2 * i + 2)
            for i in range(n)]  # fmt: skip


def names_at(df: pd.DataFrame, i: int = -1) -> set[str]:
    row = detect(df, CFG).iloc[i]
    return {k for k, v in row.items() if v}


# ---------- candlesticks ----------


def test_single_candles_and_trend_context() -> None:
    hammer = (100.0, 100.4, 96.0, 100.2)  # small body on top, long lower shadow
    assert "hammer" in names_at(bars(downtrend() + [hammer]))
    up_close = uptrend()[-1][3]
    hang = tuple(x - 100 + up_close for x in hammer)
    assert "hanging man" in names_at(bars(uptrend() + [hang]))
    star = tuple(x - 100 + up_close for x in (100.0, 104.0, 99.9, 100.2))
    assert "shooting star" in names_at(bars(uptrend() + [star]))
    assert "doji" in names_at(bars(downtrend() + [(100, 102, 98, 100.1)]))
    assert "bullish marubozu" in names_at(bars(downtrend() + [(100, 104, 100, 104)]))
    locked = bars(downtrend() + [(100, 100, 100, 100)])
    assert names_at(locked) == set()  # a limit-locked bar never forms a pattern


def test_multi_candle_patterns() -> None:
    d = downtrend()
    last = d[-1][3]
    assert "bullish engulfing" in names_at(
        bars(
            d
            + [
                (last + 1, last + 1.5, last - 0.5, last),
                (last - 0.5, last + 2.5, last - 1, last + 2),
            ]
        )
    )
    big_down = (last + 4, last + 4.2, last - 0.2, last)
    small = (last - 0.6, last - 0.3, last - 1.2, last - 0.8)
    up = (last - 0.5, last + 3.5, last - 0.7, last + 3)
    assert "morning star" in names_at(bars(d + [big_down, small, up]))
    soldiers = [(100, 102.2, 99.9, 102), (101.5, 104.2, 101.4, 104), (103.5, 106.3, 103.4, 106)]
    assert "three white soldiers" in names_at(bars(downtrend() + soldiers))
    ib = bars(downtrend() + [(100, 104, 96, 101), (101, 103, 98, 100)])
    assert {"inside bar"} <= names_at(ib)
    ob = bars(downtrend() + [(100, 101, 99, 100.5), (100.5, 103, 97, 99)])
    assert "outside bar" in names_at(ob)
    assert set(PATTERNS) == set(detect(ib, CFG).columns)


def test_candle_confirmation_failure_expiry_and_no_lookahead() -> None:
    hammer = (100.0, 100.4, 96.0, 100.2)
    base = downtrend() + [hammer]
    conf = bars(base + [(100.2, 101.5, 100, 101.2)])  # close above the pattern high 100.4
    f = [x for x in candle_findings(conf, CFG, "1d", "valid")[0] if x.name == "hammer"][0]
    assert f.status == "confirmed" and f.confirmed_at == conf.index[-1].isoformat()
    assert f.invalidation_price == pytest.approx(96.0)
    fail = bars(base + [(100, 100.2, 95, 95.5)])  # closes below the pattern low first
    assert [x for x in candle_findings(fail, CFG, "1d", "valid")[0]
            if x.name == "hammer"][0].status == "failed"  # fmt: skip
    pend = bars(base)
    assert [x for x in candle_findings(pend, CFG, "1d", "valid")[0]
            if x.name == "hammer"][0].status == "provisional"  # fmt: skip
    flat = bars(base + [(100.2, 100.3, 99.9, 100.1)] * 3)
    exp = [x for x in candle_findings(flat, CFG, "1d", "valid")[0] if x.name == "hammer"][0]
    assert exp.status == "failed" and "expired" in exp.details["reason"]
    rng = np.random.default_rng(3)
    df = frame(100 + np.cumsum(rng.normal(0, 1, 300)), spread=0.8)
    full = detect(df, CFG)
    for t in (60, 150, 299):
        pd.testing.assert_frame_equal(detect(df.iloc[: t + 1], CFG), full.iloc[: t + 1])


# ---------- chart patterns ----------


def patterns(df: pd.DataFrame, cfg: TechnicalConfig = K2) -> list:
    at = float(ind.atr(df["high"], df["low"], df["close"]).iloc[-1])
    raw = confirmed_swings(df["high"], df["low"], cfg.pivot_k)
    return chart_patterns(df, alternate(raw, cfg.equal_tol_atr * at), cfg, at, "1d", "valid", 50)


def by_name(found: list, name: str):
    return [f for f in found if f.name.startswith(name)]


def test_double_top_confirmed_and_failed() -> None:
    top = by_name(patterns(path([95, 110, 102, 110.3, 95, 97])), "double top")
    assert top and top[0].status == "confirmed" and top[0].direction == "bearish"
    d = top[0].details
    assert d["neckline"] == pytest.approx(101.7) and d["target"] < d["neckline"]
    fail = by_name(patterns(path([95, 110, 102, 110.3, 104, 116, 114])), "double top")
    assert fail and fail[0].status == "failed"  # closed above the higher peak first


def test_head_and_shoulders_and_inverse() -> None:
    hs = by_name(patterns(path([95, 108, 100, 115, 100, 108.2, 92, 94])), "head and shoulders")
    assert hs and hs[0].status == "confirmed"
    assert [p.label for p in hs[0].points] == ["left shoulder", "neckline 1", "head",
                                                "neckline 2", "right shoulder"]  # fmt: skip
    inv = by_name(patterns(path([115, 102, 110, 95, 110, 101.8, 118, 116])),
                  "inverse head and shoulders")  # fmt: skip
    assert inv and inv[0].direction == "bullish" and inv[0].status == "confirmed"


def test_triangles_rectangles_and_wedges() -> None:
    sym = by_name(patterns(path([90, 120, 96, 116, 100, 112, 103, 106], leg=8)),
                  "symmetrical triangle")  # fmt: skip
    assert sym and sym[0].status == "provisional"
    asc = by_name(patterns(path([90, 115, 98, 115.2, 103, 114.9, 107, 112], leg=8)),
                  "ascending triangle")  # fmt: skip
    assert asc
    rect = by_name(patterns(path([95, 110, 100, 110.2, 100.1, 109.9, 100.2, 105], leg=8)),
                   "rectangle")  # fmt: skip
    assert rect
    broke = by_name(patterns(path([90, 120, 96, 116, 100, 112, 103, 109.5, 130], leg=8)),
                    "symmetrical triangle (broke up)")  # fmt: skip
    assert broke and broke[0].status == "confirmed" and broke[0].direction == "bullish"


def test_abcd_and_gartley_ratios() -> None:
    abcd = by_name(patterns(path([95, 120, 100, 110, 90, 93], leg=8)), "bullish ABCD")
    assert abcd and abcd[0].details["cd_ab"] == pytest.approx(1.0, abs=0.1)
    g = by_name(patterns(path([110, 100, 200, 138.2, 176.4, 121.4, 125], leg=8)),
                "bullish Gartley")  # fmt: skip
    assert g
    r = g[0].details
    assert r["ab_xa"] == pytest.approx(0.618, abs=0.05) and r["ad_xa"] == pytest.approx(
        0.786, abs=0.05
    )


def test_flag_and_cup() -> None:
    pole = list(np.linspace(100, 130, 9))
    flag = frame([100.0] * 30 + pole + [129, 128.5, 128, 127.8, 128.3, 127.6, 127.9, 127.4],
                 spread=0.3)  # fmt: skip
    f = by_name(patterns(flag, CFG), "bull flag")
    assert f and f[0].details["pole"] == pytest.approx(30, abs=0.5)
    t = np.linspace(-1, 1, 41)
    cup_closes = list(100 + 20 * t**2) + [118, 116, 117, 119, 123]
    c = by_name(patterns(frame([100.0] * 10 + cup_closes, spread=0.3), K2), "cup")
    assert c and c[0].direction == "bullish" and c[0].details["quadratic_r2"] >= 0.6


def test_chart_patterns_have_no_lookahead() -> None:
    df = path([95, 110, 102, 110.3, 95, 108, 100, 115, 100, 108.2, 92, 100, 96, 104], leg=6)
    full = {
        (f.name.split(" (")[0], f.detected_at)
        for f in patterns(df)
        if f.name not in ("bull flag", "bear flag", "rounding top", "rounding bottom")
    }
    for t in range(40, len(df), 7):
        part = {
            (f.name.split(" (")[0], f.detected_at)
            for f in patterns(df.iloc[: t + 1])
            if not f.name.endswith(("flag", "pennant")) and "rounding" not in f.name
        }
        cut = df.index[t].isoformat()
        assert part <= {x for x in full if x[1] <= cut}, t  # nothing appears early


# ---------- gaps ----------


def test_gap_detection_fill_context_and_hypotheses() -> None:
    df = frame([100.0] * 30 + [101.0] * 10, spread=1.0)
    t = 30
    df.iloc[t:, df.columns.get_loc("open")] = 104.0  # gap up from 100 over ~2 ATR
    df.iloc[t:, df.columns.get_loc("low")] = 103.0
    df.iloc[t:, df.columns.get_loc("high")] = 106.0
    df.iloc[t:, df.columns.get_loc("close")] = 105.0
    df.iloc[t + 1 :, df.columns.get_loc("open")] = 105.0
    df.iloc[36, df.columns.get_loc("low")] = 99.5  # fills 6 bars later
    ev = gap_events(df, CFG, {df.index[t - 1]: 2}, "UTC", False)
    e = [x for x in ev if x["ts"] == df.index[t].isoformat()][0]
    assert e["direction"] == "up" and e["kind"] == "full"
    assert e["context"] == "reopening after 2 missing session(s)"
    assert e["hypothesis"] == "breakaway candidate"  # opened above the prior 20-bar high
    assert e["state"] == "filled" and e["bars_to_fill"] == 6 and not e["failed_quickly"]
    early = gap_events(df.iloc[: t + 3], CFG, {}, "UTC", False)
    assert early[-1]["state"] == "open (too recent to judge)"
    assert early[-1]["context"] == "next session"


def test_weekend_gap_context() -> None:
    idx = pd.bdate_range("2024-01-01", periods=30, tz="UTC")  # Mon-Fri
    df = frame([100.0] * 30, spread=1.0).set_axis(idx)
    monday = int(np.flatnonzero(idx.weekday == 0)[-1])  # after the ATR warm-up
    df.iloc[monday, df.columns.get_loc("open")] = 103.0
    ev = gap_events(df, CFG, {}, "UTC", False)
    assert ev and ev[0]["context"] == "weekend/holiday"


# ---------- Fibonacci ----------


def test_fibonacci_levels_projections_and_confluence() -> None:
    df = path([110, 100, 200, 150, 160], leg=10, spread=0.0)
    raw = confirmed_swings(df["high"], df["low"], 3)
    seq = alternate(raw, 0.0)
    zone = {"low": 161.0, "high": 162.5, "sources": ["swing low test"]}
    rep = fib_report(seq, raw, df, [zone], 1.0, CFG)
    legs = {leg["leg"]: leg for leg in rep["legs"]}
    prev = legs["previous leg"]  # 100 -> 200, projected from C = 150
    lv = {(x["kind"], x["ratio"]): x for x in prev["levels"]}
    assert lv[("retracement", 0.382)]["price"] == pytest.approx(161.8)
    assert lv[("retracement", 0.382)]["confluence"] == ["swing low test"]
    assert lv[("extension", 1.618)]["price"] == pytest.approx(261.8)
    mm = [p for p in prev["projections"] if p["measured_move"]][0]
    assert mm["price"] == pytest.approx(250.0)
    assert legs["last leg"]["from"]["price"] == 200 and legs["last leg"]["to"]["price"] == 150
    assert legs["major leg"]["direction"] == "up"


# ---------- divergence ----------


def test_regular_bullish_divergence_grouped_with_confirmation_time() -> None:
    closes = list(np.linspace(140, 100, 20)) + list(np.linspace(100, 115, 10)) + \
        list(np.linspace(115, 98, 6)) + list(np.linspace(98, 108, 8))  # fmt: skip
    df = frame(closes, spread=0.3)
    raw = confirmed_swings(df["high"], df["low"], 3)
    found = divergence_findings(df, raw, CFG, 1.0, "1d", "valid")
    reg = [f for f in found if f.name == "regular bullish divergence"]
    assert reg, [f.name for f in found]
    f = reg[0]
    lows = [w for w in raw if w.kind == "low"]
    assert f.detected_at == lows[-1].confirmed_at.isoformat()  # known only at confirmation
    assert f.points[1].price < f.points[0].price  # price: lower low
    assert "RSI" in f.details["indicators"]
    rsi = f.details["indicators"]["RSI"]
    assert rsi[1] > rsi[0]  # indicator: higher low
    assert len({(x.name, x.points[1].ts) for x in found}) == len(found)  # grouped, no duplicates
    for t in range(30, len(df)):
        sub = df.iloc[: t + 1]
        part = divergences(sub, confirmed_swings(sub["high"], sub["low"], 3), CFG, 1.0)
        for d in part:
            assert d["p2"].confirmed_at <= sub.index[-1]


# ---------- integration ----------


def test_report_and_evidence_include_pattern_modules(session, markets) -> None:  # noqa: F811
    for key, inst in markets.items():
        adjusted = key in ("tse", "ifb", "us", "spy")
        r = technical_report(session, load_series(session, inst, Timeframe.D1, adjusted))
        mods = {m["module"]: m for m in r["modules"]}
        assert {"candles", "chart_patterns", "gaps", "divergence"} <= set(mods)
        for name in ("candles", "chart_patterns", "divergence"):
            for f in mods[name]["findings"]:
                assert f["status"] in ("provisional", "confirmed", "failed", "n/a")
                assert f["detected_at"] and f["method"]
                if f["direction"] != "neutral":
                    assert f["invalidation"], f
        assert isinstance(r["candle_counts"], dict) and r["fibonacci"]["legs"]
        assert r["gaps"]["summary"]["gaps_last_250"] >= 0
        pack = technical_pack(session, inst)
        assert any("Breadth divergence" in m for m in pack.missing), key
