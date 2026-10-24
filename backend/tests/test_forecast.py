"""Kronos forecast analyst: engine statistics, no look-ahead, reliability labels and guards,
optional-model behaviour, caching, workflow and board integration. The model is a SYNTHETIC
deterministic sampler (the real Kronos is only exercised by the opt-in live test)."""

import json

import numpy as np
import pandas as pd
import pytest

from app.agents.schemas import ForecastReport, check_report
from app.forecast import engine
from app.forecast.engine import ForecastConfig, classify, forecast, future_sessions, wilson
from tests.test_agents import AgentLLM, setup  # noqa: F401  (fixture)
from tests.test_board import BoardLLM, analysis

CFG = ForecastConfig(lookback=60, horizons=(2, 5), paths=10, backtest_origins=12,
                     backtest_step=5, backtest_paths=4, min_history=80)  # fmt: skip


class Sampler:
    """Extrapolates the context's last-bar return (`sign`=+1) or its opposite (-1), with a
    small seeded spread across paths. Records every context it was given."""

    name = "fake"

    def __init__(self, sign: float = 1.0):
        self.sign, self.contexts, self.calls = sign, [], 0

    def sample(self, contexts, x_ts, y_ts, horizon, n_paths, seed):
        self.calls += 1
        rng = np.random.default_rng(seed)
        out = []
        for c in contexts:
            self.contexts.append(c.index)
            last = c["close"].iloc[-1]
            r = self.sign * (c["close"].iloc[-1] / c["close"].iloc[-2] - 1)
            steps = np.arange(1, horizon + 1)
            out.append([last * (1 + r * steps) * (1 + rng.normal(0, 1e-4, horizon))
                        for _ in range(n_paths)])  # fmt: skip
        return np.array(out)


def trend(n: int = 200, daily: float = 0.002) -> pd.DataFrame:
    idx = pd.date_range("2025-01-06", periods=n, freq="B", tz="UTC")
    close = 100 * (1 + daily) ** np.arange(n)
    return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99,
                         "close": close, "volume": 1000.0}, index=idx)  # fmt: skip


def test_wilson_and_reliability_labels() -> None:
    lo, hi = wilson(18, 20)
    assert 0.68 < lo < 0.7 and 0.97 < hi < 0.98  # hand-checked 95% Wilson interval
    s = engine.HorizonSkill(5, 20, 18, 0.9, (lo, hi), 0.01, 0.02, 0.5, 0.8, "")
    assert classify(s) == "demonstrated"
    s.skill = -0.1
    assert classify(s) == "weak"  # direction only
    s.hit_ci, s.skill = (0.3, 0.7), 0.2
    assert classify(s) == "weak"  # error only
    s.skill = -0.2
    assert classify(s) == "none"
    s.n = 5
    assert classify(s) == "none"  # too few forecasts to judge


def test_future_sessions_follow_each_markets_trading_days() -> None:
    tehran = pd.DatetimeIndex([d for d in pd.date_range("2026-08-01", "2026-10-14", tz="UTC")
                               if d.dayofweek in (5, 6, 0, 1, 2)])  # Sat-Wed  # fmt: skip
    nxt = future_sessions(tehran, 5)
    assert set(nxt.dayofweek) <= {5, 6, 0, 1, 2} and len(nxt) == 5 and nxt[0] > tehran[-1]
    weekdays = pd.date_range("2026-08-03", periods=50, freq="B", tz="UTC")
    assert set(future_sessions(weekdays, 10).dayofweek) <= set(range(5))
    crypto = pd.date_range("2026-08-01", periods=60, freq="D", tz="UTC")
    assert len(set(future_sessions(crypto, 7).dayofweek)) == 7


def test_forecast_quantiles_and_no_look_ahead() -> None:
    df = trend()
    s = Sampler(+1)
    res = forecast(df, s, CFG)
    q = res.horizons[5]
    expected = (df["close"].iloc[-1] / df["close"].iloc[-2] - 1) * 5  # extrapolated 5 bars
    assert q["median"] == pytest.approx(expected, rel=0.01) and q["p_up"] == 1.0
    assert q["p10"] <= q["median"] <= q["p90"]
    # Current forecast: exactly the last `lookback` bars.
    assert s.contexts[0][-1] == df.index[-1] and len(s.contexts[0]) == CFG.lookback
    # Track record: every past context ends at its origin and leaves the outcome bars unseen.
    for ctx in s.contexts[1:]:
        end = df.index.get_loc(ctx[-1])
        assert end + max(CFG.horizons) <= len(df) - 1 and len(ctx) == CFG.lookback
    assert res.origins == CFG.backtest_origins


def test_track_record_separates_skill_from_noise() -> None:
    good = forecast(trend(), Sampler(+1), CFG)  # extrapolating a steady trend is right
    bad = forecast(trend(), Sampler(-1), CFG)  # predicting the opposite is wrong
    g, b = good.skill[5], bad.skill[5]
    assert g["hit_rate"] == 1.0 and g["skill"] > 0 and g["reliability"] == "demonstrated"
    assert b["hit_rate"] == 0.0 and b["skill"] < 0 and b["reliability"] == "none"
    assert not any("overlap" in n for n in good.notes)  # step 5 = max horizon: independent
    tight = forecast(trend(), Sampler(+1), ForecastConfig(**{**CFG.__dict__, "backtest_step": 2}))
    assert any("overlap" in n for n in tight.notes)  # overlapping windows are disclosed


def test_too_little_history_is_refused() -> None:
    with pytest.raises(ValueError, match="at least"):
        forecast(trend(50), Sampler(), CFG)


def test_forecast_report_cannot_overstate_reliability() -> None:
    body = {
        "bias": "bullish", "confidence": 0.7, "horizon": "weeks",
        "summary": "Model paths lean up on this instrument.",
        "key_points": [{"text": "Most paths rise.", "evidence": ["K2"]}],
        "forecast_summary": [{"text": "Median path up.", "evidence": ["K2"]}],
        "reliability": "demonstrated", "reliability_reason": "Good record.",
    }  # fmt: skip
    ids, text = {"K1", "K2"}, "forecast"
    ctx = {"reliability": {"5": "weak", "10": "none"}}
    with pytest.raises(ValueError, match="exceeds the measured track record"):
        check_report(ForecastReport.model_validate(body), ids, text, None, ctx)
    weak = ForecastReport.model_validate(body | {"reliability": "weak"})
    with pytest.raises(ValueError, match="<= 0.6"):
        check_report(weak, ids, text, None, ctx)
    check_report(weak.model_copy(update={"confidence": 0.5}), ids, text, None, ctx)
    none = ForecastReport.model_validate(body | {"reliability": "none", "confidence": 0.5})
    with pytest.raises(ValueError, match="<= 0.4"):
        check_report(none, ids, text, None, ctx)


# ---------- integration ----------


@pytest.fixture
def kronos(monkeypatch):
    """Enable the forecast analyst with the fake sampler and a small config."""
    s = Sampler(+1)
    monkeypatch.setattr("app.forecast.evidence.unavailable_reason", lambda: None)
    monkeypatch.setattr("app.forecast.evidence.get_sampler", lambda cfg: s)
    monkeypatch.setattr("app.forecast.evidence.config", lambda: CFG)
    return s


def test_forecast_analyst_runs_cites_k_evidence_and_is_cached(client, setup, kronos) -> None:  # noqa: F811
    llm = AgentLLM()
    setup["install"](llm)
    run = client.post(f"/api/instruments/{setup['iid']}/agents/run").json()
    full = client.get(f"/api/agent-runs/{run['id']}").json()
    assert full["status"] == "completed", full["error"]
    fc = next(r for r in full["reports"] if r["agent"] == "forecast")
    assert fc["status"] == "ok" and fc["report"]["reliability"] == "none"
    items = fc["evidence"]["items"]
    assert items and all(e["id"].startswith("K") for e in items)
    assert any("Track record on this instrument" in e["statement"] for e in items)
    assert fc["evidence"]["context"]["reliability"]
    # The forecast analyst sees ONLY forecast evidence (independence).
    fc_chat = next(c for c in llm.chats if "FORECAST ANALYST" in c["messages"][1]["content"])
    assert '"T1"' not in json.dumps(fc_chat) and '"Q1"' not in json.dumps(fc_chat)
    calls = kronos.calls
    client.post(f"/api/instruments/{setup['iid']}/agents/run?force=true")
    assert kronos.calls == calls  # same latest bar + config -> cached forecast, no recompute


def test_board_includes_forecast_when_present(client, setup, kronos) -> None:  # noqa: F811
    llm = BoardLLM()
    setup["install"](llm)
    run = analysis(client, setup)
    b = client.post(f"/api/agent-runs/{run['id']}/board").json()
    full = client.get(f"/api/board-runs/{b['id']}").json()
    assert full["status"] == "completed", full["error"]
    assert "forecast" in full["facts"]["biases"]
    bull = next(req for stage, req in llm.board if stage == "BULL ADVOCATE")
    dossier = json.loads(bull["messages"][-1]["content"].split("\n", 1)[1])
    assert "forecast" in dossier["analyst_reports"]
    assert any(e["id"].startswith("K") for e in dossier["source_evidence"])


def test_board_still_runs_when_forecast_is_skipped(client, setup) -> None:  # noqa: F811
    llm = BoardLLM()
    setup["install"](llm)
    run = analysis(client, setup)  # forecast unavailable (default in tests) -> skipped
    b = client.post(f"/api/agent-runs/{run['id']}/board").json()
    full = client.get(f"/api/board-runs/{b['id']}").json()
    assert full["status"] == "completed" and "forecast" not in full["facts"]["biases"]


# ---------- weight loader ----------


class FakeHF:
    """Serves one file plus the Hugging Face tree listing with its SHA-256."""

    def __init__(self, content: bytes, advertised: str):
        self.content, self.advertised, self.gets = content, advertised, 0

    def get(self, url, stream=False, timeout=None):
        self.gets += 1
        outer = self

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return [{"path": "model.safetensors", "lfs": {"oid": outer.advertised}}]

            def iter_content(self, n):
                yield outer.content

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return R()


def test_weights_are_verified_and_cached(tmp_path, monkeypatch) -> None:
    import hashlib

    from app.forecast import weights

    monkeypatch.setattr(weights, "CACHE", tmp_path)
    data = b"weights-bytes"
    bad = FakeHF(data, "0" * 64)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        weights.fetch("org/model", "rev1", "model.safetensors", bad)
    assert not list(tmp_path.rglob("model.safetensors"))  # tampered download not kept
    good = FakeHF(data, hashlib.sha256(data).hexdigest())
    p = weights.fetch("org/model", "rev1", "model.safetensors", good)
    assert p.read_bytes() == data
    n = good.gets
    assert weights.fetch("org/model", "rev1", "model.safetensors", good) == p and good.gets == n


def test_safetensors_reader_round_trip(tmp_path) -> None:
    torch = pytest.importorskip("torch")
    import struct

    from app.forecast.weights import read_safetensors

    a = torch.arange(6, dtype=torch.float32).reshape(2, 3)
    b = torch.tensor([1, -2, 3], dtype=torch.int64)
    raw_a, raw_b = a.numpy().tobytes(), b.numpy().tobytes()
    header = {
        "a": {"dtype": "F32", "shape": [2, 3], "data_offsets": [0, len(raw_a)]},
        "b": {"dtype": "I64", "shape": [3], "data_offsets": [len(raw_a), len(raw_a) + len(raw_b)]},
        "__metadata__": {"format": "pt"},
    }
    h = json.dumps(header).encode()
    f = tmp_path / "t.safetensors"
    f.write_bytes(struct.pack("<Q", len(h)) + h + raw_a + raw_b)
    out = read_safetensors(f)
    assert torch.equal(out["a"], a) and torch.equal(out["b"], b) and set(out) == {"a", "b"}


class Crash(Sampler):
    """Always forecasts -50%: far outside any steady series' historical moves."""

    def sample(self, contexts, x_ts, y_ts, horizon, n_paths, seed):
        self.calls += 1
        return np.array([[c["close"].iloc[-1] * np.linspace(0.9, 0.5, horizon)] * n_paths
                         for c in contexts])  # fmt: skip


def test_implausible_forecasts_and_extreme_context_are_flagged() -> None:
    res = forecast(trend(), Crash(), CFG)
    q = res.horizons[5]
    assert q["median"] == pytest.approx(-0.5) and q["plausible"] is False
    assert q["hist_p005"] > -0.05  # a steady 0.2%/day series never fell that much
    df = trend()
    df.iloc[-1, df.columns.get_loc("close")] *= 1.6  # last close jumps far above the window
    res = forecast(df, Sampler(+1), CFG)
    assert res.context_z > 3 and any("standard deviations" in n for n in res.notes)


def test_implausible_forecast_forces_reliability_none(client, setup, kronos, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr("app.forecast.evidence.get_sampler", lambda cfg: Crash())
    from sqlalchemy.orm import joinedload

    from app.forecast.evidence import forecast_pack
    from app.models import Instrument

    with setup["sf"]() as db:
        inst = db.get(Instrument, setup["iid"], options=[joinedload(Instrument.venue)])
        pack = forecast_pack(db, inst)
    assert set(pack.context["reliability"].values()) == {"none"}
    assert any("IMPLAUSIBLE" in e.statement for e in pack.items)
