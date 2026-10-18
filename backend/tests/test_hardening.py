"""Coverage for failure paths and cost/constraint presets (no network; SYNTHETIC responses)."""

from types import SimpleNamespace

import pytest
import requests

from app.marketdata.codal import CodalClient
from app.marketdata.tgju import TgjuAdapter
from app.marketdata.types import AdapterError, Timeframe
from app.models import AssetClass, InstrumentType
from app.quant.presets import constraints_for, cost_preset


class Resp:
    def __init__(self, status: int, body=None, bad_json: bool = False):
        self.status_code, self._body, self._bad = status, body, bad_json

    def json(self):
        if self._bad:
            raise ValueError("not json")
        return self._body


def stub(client, outcome):
    def get(*_a, **_k):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client.http.get = get
    client.min_interval = 0
    return client


@pytest.mark.parametrize(
    ("outcome", "kind"),
    [
        (Resp(429), "rate_limited"),
        (Resp(404), "bad_request"),
        (Resp(503), "provider_error"),
        (requests.ConnectionError("down"), "unreachable"),
        (requests.Timeout("slow"), "unreachable"),
        (Resp(200, bad_json=True), "provider_error"),
    ],
)
def test_source_errors_are_classified(outcome, kind) -> None:
    for client, call in (
        (
            TgjuAdapter(),
            lambda c: c.fetch_bars("price_dollar_rl", "USD/IRR", Timeframe.D1, None, 0),
        ),
        (CodalClient(), lambda c: c.search("فولاد")),
    ):
        with pytest.raises(AdapterError) as e:
            call(stub(client, outcome))
        assert e.value.kind == kind


def test_tgju_parses_rows_and_rejects_intraday() -> None:
    rows = [["1,000", "990", "1,010", "1,005", "", "", "2026/10/14"],
            ["1,005", "1,000", "1,020", "1,015", "", "", "2026/10/15"]]  # fmt: skip
    a = stub(TgjuAdapter(), Resp(200, {"data": rows}))
    bars = a.fetch_bars("price_dollar_rl", "USD/IRR", Timeframe.D1, None, 0)
    assert [(b.open, b.low, b.high, b.close) for b in bars] == [
        (1000, 990, 1010, 1005),
        (1005, 1000, 1020, 1015),
    ]
    assert bars[0].volume is None
    with pytest.raises(AdapterError):
        a.fetch_bars("price_dollar_rl", "USD/IRR", Timeframe.H1, None, 0)
    with pytest.raises(AdapterError) as e:
        stub(TgjuAdapter(), Resp(200, {"nodata": 1})).fetch_bars(
            "price_dollar_rl", "USD/IRR", Timeframe.D1, None, 0
        )
    assert e.value.kind == "provider_error"


def inst(code: str, asset=AssetClass.CRYPTO, itype=InstrumentType.SPOT):
    return SimpleNamespace(
        venue=SimpleNamespace(code=code), asset_class=asset, instrument_type=itype
    )


@pytest.mark.parametrize(
    ("i", "fee", "funding", "short", "locked"),
    [
        (inst("kucoin"), 10, 0, False, False),
        (inst("kucoin-futures", itype=InstrumentType.PERPETUAL), 6, 3, True, False),
        (inst("TSE", AssetClass.EQUITY), 37, 0, False, True),
        (inst("yahoo", AssetClass.FOREX), 0, 0, True, False),
        (inst("yahoo", AssetClass.METAL, InstrumentType.FUTURE), 1, 0, True, False),
        (inst("yahoo", AssetClass.EQUITY), 0, 0, False, False),
        (inst("tgju", AssetClass.FOREX), 0, 0, False, True),  # reference quote: not tradable
        (inst("unknown-venue"), 10, 0, False, False),
    ],
)
def test_cost_and_constraint_presets(i, fee, funding, short, locked) -> None:
    costs, note = cost_preset(i)
    cons, notes = constraints_for(i)
    assert costs.fee_bps == fee and costs.funding_bps_per_day == funding and note
    assert cons.allow_short is short and cons.skip_locked is locked
    assert ("Short selling not allowed" in " ".join(notes)) is (not short)
