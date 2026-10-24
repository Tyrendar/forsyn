"""Technical-analysis foundation: config, data-quality states, market rules, units, weekly and
monthly resampling, findings schema. All price data is SYNTHETIC with known properties."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import ccxt
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.agents.evidence import technical_pack
from app.analysis.config import CALC_VERSION, TechnicalConfig
from app.analysis.data_quality import assess, price_spikes, stale_runs
from app.analysis.markets import MarketRules, rules_for
from app.analysis.resample import resample
from app.analysis.technical import technical_report
from app.marketdata.ccxt_adapter import CcxtAdapter
from app.marketdata.series import load_series
from app.marketdata.tgju import TgjuAdapter
from app.marketdata.types import Timeframe
from app.marketdata.yahoo import YahooAdapter
from app.models import AssetClass, Bar, CorporateAction, Instrument, InstrumentType, Venue
from tests.test_agents import setup  # noqa: F401  (fixture)
from tests.test_quant_evidence import markets  # noqa: F401  (fixture)
from tests.test_trading import FULL, decide, plan

CFG = TechnicalConfig()
NOW = datetime(2026, 10, 24, 12, tzinfo=UTC)


# ---------- helpers ----------


def walk(n: int, seed: int = 0, every_day: bool = True, end: date = date(2026, 10, 22),
         volume: bool = True) -> pd.DataFrame:  # fmt: skip
    rng = np.random.default_rng(seed)
    idx = (pd.date_range if every_day else pd.bdate_range)(end=end, periods=n, tz="UTC")
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    o = np.r_[100, c[:-1]]
    w = np.abs(rng.normal(0, 0.005, n))
    return pd.DataFrame(
        {"open": o, "high": np.maximum(o, c) * (1 + w), "low": np.minimum(o, c) * (1 - w),
         "close": c, "volume": rng.integers(1000, 2000, n).astype(float) if volume else np.nan,
         "turnover": np.nan},
        index=pd.DatetimeIndex(idx, name="ts"),
    )  # fmt: skip


@dataclass
class FakeSeries:
    """The LoadedSeries attributes the assessment reads."""

    df: pd.DataFrame
    freshness: str = "fresh"
    bars_behind: int = 0
    gaps: list = field(default_factory=list)
    gap_basis: str = "continuous"
    adjusted: bool = False
    applied: list = field(default_factory=list)
    classified: list = field(default_factory=list)
    last_fetch: object = None
    instrument: object = None
    venue: object = None
    timeframe: Timeframe = Timeframe.H1  # not 1d: skips the adjustment-mode lookup

    def frame(self) -> pd.DataFrame:
        return self.df


def rules(**kw) -> MarketRules:
    base = dict(venue_kind="ccxt", continuous=True, timezone="UTC", week_anchor="W-SUN",
                executable=True, volume_expected=True, shortable=False,
                price_limits="none (24/7 crypto venue)", pip_size=None,
                price_unit="USDT per BTC", volume_unit="BTC", tick_size=0.1)  # fmt: skip
    return MarketRules(**{**base, **kw})


def codes(dq) -> dict[str, str]:
    return {i.code: i.severity for i in dq.issues}


# ---------- config ----------


def test_config_defaults_reproduce_previous_thresholds_and_validate() -> None:
    assert (CFG.pivot_k, CFG.level_tol_atr, CFG.breakout_n, CFG.breakout_confirm) == (5, 0.5, 20, 3)
    assert (CFG.adx_weak, CFG.adx_strong, CFG.rsi_overbought, CFG.rsi_oversold) == (20, 25, 70, 30)
    assert CFG.min_bars == 30 and CFG.trend_min_bars == 60
    with pytest.raises(ValidationError, match="adx_weak"):
        TechnicalConfig(adx_weak=30, adx_strong=25)
    with pytest.raises(ValidationError):
        TechnicalConfig(pivot_k=0)
    with pytest.raises(ValidationError):
        TechnicalConfig(unknown_threshold=1)  # typos fail loudly
    m = CFG.methodology()
    assert m["calc_version"] == CALC_VERSION and m["config"]["pivot_k"] == 5
    assert TechnicalConfig(pivot_k=3).digest() != CFG.digest()


# ---------- data quality ----------


def test_clean_series_is_valid_and_short_series_insufficient() -> None:
    dq = assess(FakeSeries(walk(300)), rules(), CFG)
    assert dq.state == "valid", dq.issues
    assert assess(FakeSeries(walk(20)), rules(), CFG).state == "insufficient"
    assert assess(FakeSeries(walk(0)), rules(), CFG).state == "insufficient"
    warm = codes(assess(FakeSeries(walk(100)), rules(), CFG))
    assert warm.get("warmup_200") == "info"


def test_invalid_ohlc_and_ordering_make_the_series_invalid() -> None:
    df = walk(100)
    df.iloc[50, df.columns.get_loc("high")] = df["low"].iloc[50] * 0.9  # high below low
    assert codes(assess(FakeSeries(df), rules(), CFG))["ohlc"] == "invalid"
    df = walk(100)
    df.iloc[10, df.columns.get_loc("close")] = 0.0
    assert assess(FakeSeries(df), rules(), CFG).state == "invalid"
    df = walk(100)
    assert assess(FakeSeries(df.iloc[::-1]), rules(), CFG).state == "invalid"


def test_spikes_bad_ticks_and_no_lookahead() -> None:
    df = walk(300, seed=1)
    df.iloc[200:, :4] *= 1.5  # a lasting +50% jump: spike, not a bad tick
    df.iloc[290, :4] *= 2.0  # a one-bar +100% that reverts next bar: bad tick
    spikes, ticks = price_spikes(df, CFG.spike_window, CFG.spike_z)
    assert list(spikes) == [df.index[200], df.index[290], df.index[291]]
    assert list(ticks) == [df.index[290]]
    dq = codes(assess(FakeSeries(df), rules(), CFG))
    assert dq["price_spike"] == "degrade" and dq["bad_tick"] == "degrade"  # within recent bars
    # A spike flag at bar t uses only bars up to t: appending the future changes nothing.
    early, _ = price_spikes(df.iloc[:250], CFG.spike_window, CFG.spike_z)
    assert list(early) == [df.index[200]]
    # An old spike is reported but does not degrade the series.
    old = codes(assess(FakeSeries(df.iloc[:280]), rules(), CFG))
    assert old["price_spike"] == "info"


def test_unadjusted_corporate_action_jump_is_not_a_spike() -> None:
    @dataclass
    class Adj:
        ts: pd.Timestamp

    df = walk(300, seed=2)
    df.iloc[150:, :4] *= 0.5
    with_action = FakeSeries(df, applied=[Adj(df.index[150])])
    assert "price_spike" not in codes(assess(with_action, rules(), CFG))
    assert "price_spike" in codes(assess(FakeSeries(df), rules(), CFG))


def test_constant_prices_stale_repeats_and_zero_volume() -> None:
    flat = walk(100)
    flat[["open", "high", "low", "close"]] = 50.0
    dq = assess(FakeSeries(flat), rules(), CFG)
    assert dq.state == "degraded"
    assert set(codes(dq)) >= {"stale_repeats", "single_price_bars"}
    assert "price_spike" not in codes(dq)  # zero dispersion: no robust z, no false spikes
    df = walk(100)
    df.iloc[95:98] = df.iloc[94].to_numpy()  # 4 identical bars (94-97)
    assert list(stale_runs(df, 3)) == [df.index[97]]
    assert list(stale_runs(df.iloc[:96], 3)) == []  # a run of 2 is not stale
    df = walk(100)
    df.iloc[-3:, df.columns.get_loc("volume")] = 0.0
    assert codes(assess(FakeSeries(df), rules(), CFG))["zero_volume"] == "degrade"


def test_volume_expectations_and_locked_sessions_follow_market_rules() -> None:
    nov = walk(200, volume=False)
    assert codes(assess(FakeSeries(nov), rules(), CFG))["volume_missing"] == "degrade"
    fx = assess(FakeSeries(nov), rules(volume_expected=False, pip_size=0.0001), CFG)
    assert fx.state == "valid" and codes(fx)["no_volume_source"] == "info"
    df = walk(200)
    for i in range(150, 200, 5):
        df.iloc[i, :4] = df["close"].iloc[i]  # high = low = open = close
    tse = rules(venue_kind="tsetmc", price_limits="daily price limits apply; inferred")
    assert codes(assess(FakeSeries(df), tse, CFG))["locked_sessions"] == "info"
    assert codes(assess(FakeSeries(df), rules(), CFG))["single_price_bars"] == "degrade"


def test_staleness_and_missing_bars() -> None:
    df = walk(300)
    assert assess(FakeSeries(df, freshness="stale", bars_behind=4), rules(), CFG).state == (
        "degraded"
    )
    few = FakeSeries(df, gaps=[(df.index[100], 2)])
    assert codes(assess(few, rules(), CFG))["missing_bars"] == "info"  # 2 of 302 < 2%
    many = FakeSeries(df, gaps=[(df.index[100], 20)])
    assert codes(assess(many, rules(), CFG))["missing_bars"] == "degrade"
    old = FakeSeries(df, gaps=[(df.index[20], 40)])  # before the last 250 bars: reported only
    assert codes(assess(old, rules(), CFG))["missing_bars"] == "info"
    unknown = assess(FakeSeries(df, freshness="unknown", gap_basis="none"), rules(), CFG)
    assert codes(unknown)["gaps_unchecked"] == "info" and unknown.state == "valid"


# ---------- resampling ----------


def test_weekly_bars_hand_checked_and_partial_week_excluded() -> None:
    df = walk(21, end=date(2026, 10, 22))  # Fri 2 Oct .. Thu 22 Oct, every day (24/7)
    w = resample(df, "1w", NOW)
    # Mon-Sun weeks. The week of 19-25 Oct is still forming at NOW and is not emitted. The
    # first week (28 Sep - 4 Oct) has ended but holds only 3 stored days: `bars` shows it.
    assert list(w.index.date) == [date(2026, 9, 28), date(2026, 10, 5), date(2026, 10, 12)]
    assert list(w["bars"]) == [3, 7, 7]
    wk = df.loc["2026-10-05":"2026-10-11"]
    row = w.iloc[1]
    assert row["open"] == wk["open"].iloc[0] and row["close"] == wk["close"].iloc[-1]
    assert row["high"] == wk["high"].max() and row["low"] == wk["low"].min()
    assert row["volume"] == wk["volume"].sum()
    assert row["first_ts"] == wk.index[0] and row["last_ts"] == wk.index[-1]
    # Sunday 25 Oct closes at Monday 00:00 UTC: only then is the week complete.
    assert resample(df, "1w", datetime(2026, 10, 25, 23, 59, tzinfo=UTC)).index[-1].day == 12
    assert resample(df, "1w", datetime(2026, 10, 26, tzinfo=UTC)).index[-1].day == 19


def test_resample_has_no_lookahead() -> None:
    df = walk(400, seed=3)
    full = resample(df, "1w", NOW)
    for cut in (100, 217, 333):
        t = df.index[cut]
        now = t + timedelta(days=1)  # just after bar `cut` closed
        part = resample(df.iloc[: cut + 1], "1w", now)
        pd.testing.assert_frame_equal(part, full.loc[part.index])
        assert part["last_ts"].max() <= t


def test_tehran_weeks_and_monthly_bars_with_missing_volume() -> None:
    days = pd.bdate_range("2026-09-01", "2026-10-21", freq="C", weekmask="Sat Sun Mon Tue Wed",
                          tz="UTC")  # fmt: skip
    df = walk(len(days)).set_axis(pd.DatetimeIndex(days, name="ts"))
    w = resample(df, "1w", NOW, week_anchor="W-FRI")  # Sat-Fri
    assert all(d.weekday() == 5 for d in w.index)  # weeks start on Saturday
    assert (w["bars"].iloc[1:] == 5).all()
    df.iloc[3, df.columns.get_loc("volume")] = np.nan
    m = resample(df, "1mo", NOW)
    assert list(m.index.date) == [date(2026, 9, 1)]  # October is not complete
    assert np.isnan(m["volume"].iloc[0])  # never treats a missing value as zero
    with pytest.raises(ValueError, match="daily bars"):
        resample(df.set_axis(df.index + timedelta(hours=1)), "1w", NOW)
    with pytest.raises(ValueError, match="unsupported"):
        resample(df, "3d", NOW)


# ---------- market rules and units ----------


def test_market_rules_across_markets(markets) -> None:  # noqa: F811
    r = {k: rules_for(i) for k, i in markets.items()}
    assert r["tse"].week_anchor == "W-FRI" and r["tse"].price_limits.startswith("daily price")
    assert r["btc"].continuous and r["btc"].week_anchor == "W-SUN"
    assert not r["usd_irr"].executable and not r["gold"].volume_expected
    assert r["fx"].pip_size == 0.0001 and not r["fx"].volume_expected
    assert r["perp"].shortable and not r["tse"].shortable
    jpy = Instrument(venue=markets["fx"].venue, external_id="X", symbol="USD/JPY", name="x",
                     asset_class=AssetClass.FOREX, instrument_type=InstrumentType.SPOT,
                     base_currency="USD", quote_currency="JPY")  # fmt: skip
    assert rules_for(jpy).pip_size == 0.01


class FakeExchange:
    precisionMode = ccxt.TICK_SIZE

    def load_markets(self, reload=False):
        return {
            "BTC-USDT": {"id": "BTC-USDT", "symbol": "BTC/USDT", "base": "BTC", "quote": "USDT",
                         "spot": True, "precision": {"price": 0.1, "amount": 1e-8}},
            "XBTUSDTM": {"id": "XBTUSDTM", "symbol": "BTC/USDT:USDT", "base": "BTC",
                         "quote": "USDT", "swap": True, "precision": {"price": 0.5}},
        }  # fmt: skip


def test_adapters_record_units_and_increments() -> None:
    spot, swap = CcxtAdapter("kucoin", "kucoin", exchange=FakeExchange()).list_instruments()
    assert (spot.price_unit, spot.volume_unit, spot.tick_size, spot.lot_size) == (
        "USDT per BTC", "BTC", 0.1, 1e-8)  # fmt: skip
    assert swap.symbol == "BTC/USDT:USDT"
    assert swap.volume_unit is None and swap.tick_size == 0.5  # derivative volume unit unknown
    ex = FakeExchange()
    ex.precisionMode = ccxt.DECIMAL_PLACES
    ex.load_markets = lambda reload=False: {"A": {"id": "A", "symbol": "A/B", "base": "A",
                                                  "quote": "B", "spot": True,
                                                  "precision": {"price": 2}}}  # fmt: skip
    assert CcxtAdapter("x", "kucoin", exchange=ex).list_instruments()[0].tick_size == 0.01
    units = {s.external_id: s.price_unit for s in TgjuAdapter().list_instruments()}
    assert units["geram18"] == "IRR per gram (18k)" and units["ons"] == "USD per troy ounce"

    class Client:
        def chart(self, symbol, **_):
            meta = {
                "GC=F": {"symbol": "GC=F", "instrumentType": "FUTURE", "currency": "USD"},
                "EURUSD=X": {"symbol": "EURUSD=X", "instrumentType": "CURRENCY", "currency": "USD"},
                "AAPL": {"symbol": "AAPL", "instrumentType": "EQUITY", "currency": "USD"},
            }
            return {"meta": meta[symbol]}  # fmt: skip

    y = YahooAdapter(Client())
    assert y.lookup("GC=F").price_unit == "USD per troy ounce"
    assert (y.lookup("EURUSD=X").price_unit, y.lookup("EURUSD=X").volume_unit) == (
        "USD per EUR", None)  # fmt: skip
    assert y.lookup("AAPL").volume_unit == "shares"


# ---------- integration across markets ----------


def test_report_quality_methodology_and_findings_across_markets(session, markets) -> None:  # noqa: F811
    for key, inst in markets.items():
        adjusted = key in ("tse", "ifb", "us", "spy")
        ls = load_series(session, inst, Timeframe.D1, adjusted=adjusted)
        r = technical_report(session, ls)
        dq = r["data_quality"]
        assert dq["state"] in ("valid", "degraded", "insufficient"), (key, dq)
        assert r["methodology"]["calc_version"] == CALC_VERSION
        assert r["market"]["executable"] == (key not in ("usd_irr", "gold"))
        issue = {i["code"] for i in dq["issues"]}
        if key in ("fx", "usd_irr", "gold"):
            assert "no_volume_source" in issue, key
        if key == "tse":
            assert "adjusted_not_executable" in issue and "locked_sessions" in issue
        for m in r["modules"]:
            if m["availability"] != "available":  # unavailable modules must say why
                assert m["reason"] and not m["findings"], m
            for f in m["findings"]:
                assert f["timeframe"] == "1d" and f["data_quality"] == dq["state"]
                if f["kind"] != "rule":  # regime labels are interpretations (checked in TA-2)
                    continue
                assert f["status"] in ("confirmed", "failed", "provisional")
                assert (f["confirmed_at"] is not None) == (f["status"] == "confirmed")
                assert f["invalidation_price"] == f["points"][0]["price"]
                assert f["data_quality"] == dq["state"]
        pack = technical_pack(session, inst)
        assert any(e.statement.startswith("[1d] data quality: ") for e in pack.items), key


def test_breakout_findings_match_legacy_breakouts(session, markets) -> None:  # noqa: F811
    ls = load_series(session, markets["btc"], Timeframe.D1)
    r = technical_report(session, ls)
    found = r["modules"][0]["findings"]
    assert len(found) == len(r["breakouts"]) > 0
    for b, f in zip(r["breakouts"], found, strict=True):
        assert f["detected_at"] == b["ts"] and f["points"][0]["price"] == b["level"]
        legacy = {"pending": "provisional"}.get(b["status"], b["status"])
        assert f["status"] == legacy
        assert f["direction"] == ("bullish" if b["direction"] == "up" else "bearish")


def test_mtf_adds_weekly_and_monthly_rows_from_daily(client, session, markets) -> None:  # noqa: F811
    rows = client.get(f"/api/instruments/{markets['btc'].id}/analysis/mtf").json()["timeframes"]
    by = {r["timeframe"]: r for r in rows}
    assert by["1w"]["derived_from"] == "1d" and by["1w"]["bars"] >= 90
    assert by["1mo"]["bars"] >= 20 and by["1mo"]["trend"]["label"] == "insufficient data"


def test_traded_value_uses_unadjusted_prices(session: Session) -> None:
    v = Venue(code="yahoo", name="SYNTHETIC yahoo", timezone="America/New_York")
    inst = Instrument(venue=v, external_id="SYN-DIV", symbol="SYNDIV", name="SYNTHETIC",
                      asset_class=AssetClass.EQUITY, instrument_type=InstrumentType.STOCK,
                      quote_currency="USD")  # fmt: skip
    session.add(inst)
    session.flush()
    days = pd.bdate_range(end="2026-10-22", periods=60, tz="UTC")
    now = datetime.now(UTC)
    for i, ts in enumerate(days):
        session.add(Bar(instrument_id=inst.id, timeframe="1d", ts=ts.to_pydatetime(), open=100,
                        high=101, low=99, close=100 + i * 0.1, volume=1000.0, source="yahoo",
                        retrieved_at=now))  # fmt: skip
    session.add(CorporateAction(instrument_id=inst.id, kind="dividend", ex_date=days[-5].date(),
                                amount=10.0, source="yahoo", retrieved_at=now))  # fmt: skip
    session.commit()
    ls = load_series(session, inst, Timeframe.D1, adjusted=True)
    assert ls.applied  # back-adjusted closes are about 10% lower before the ex-date
    raw = np.array([100 + i * 0.1 for i in range(40, 60)]) * 1000
    r = technical_report(session, ls)
    assert r["liquidity"]["avg_traded_value_20"] == pytest.approx(raw.mean())


def test_risk_gate_vetoes_invalid_and_warns_on_degraded_data(client, setup, monkeypatch) -> None:  # noqa: F811
    import app.trading.risk as risk_mod

    decide(client, setup, "BUY / LONG CANDIDATE")
    client.put("/api/risk/settings", json=FULL)
    real = risk_mod.market_view
    for state, severity, approved in (("degraded", "warn", True), ("invalid", "veto", False)):

        def mv(db, inst, state=state):
            out = real(db, inst)
            return {**out, "data_quality": {"state": state, "bars": 1, "issues": []}}

        monkeypatch.setattr(risk_mod, "market_view", mv)
        p = plan(client, setup)
        c = {x["check"]: x for x in p["risk"]["checks"]}["data quality"]
        assert not c["passed"] and c["severity"] == severity
        assert p["approved"] is approved, p["risk"]["checks"]
