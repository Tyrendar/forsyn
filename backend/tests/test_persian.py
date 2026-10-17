from datetime import UTC, date, datetime

import pytest

from app.persian import (
    normalize_fa,
    parse_deven,
    parse_jalali_datetime,
    search_key,
    search_variants,
    to_jalali,
)


def test_normalize_arabic_letters_and_digits() -> None:
    # TSETMC spelling (Arabic ك) vs Codal spelling (Persian ک) of the same company.
    assert normalize_fa("فولاد مباركه اصفهان") == normalize_fa("فولاد مبارکه اصفهان")
    assert normalize_fa("ايران") == "ایران"
    assert normalize_fa("۱۴۰۵/۰۷/۰۷") == "1405/07/07"
    assert normalize_fa("٣٤") == "34"
    assert normalize_fa("  آواك ‏ ") == "آواک"


def test_search_key_ignores_zwnj_and_case() -> None:
    stored = search_key("خودرو", "ايران‌خودرو")
    assert "ایرانخودرو" in stored
    assert search_key("BTC/usdt") == "btc/usdt"


def test_search_variants_cover_spacing() -> None:
    assert search_variants("ایران خودرو") == ["ایران خودرو", "ایرانخودرو"]
    assert search_variants("فولاد") == ["فولاد"]


@pytest.mark.parametrize(
    ("jalali", "utc"),
    [
        # Nowruz 1405 = 2026-03-21; Tehran is UTC+03:30 (no DST since 2022).
        ("۱۴۰۵/۰۱/۰۱ ۰۰:۰۰:۰۰", datetime(2026, 3, 20, 20, 30, tzinfo=UTC)),
        ("۱۴۰۵/۰۷/۰۷ ۱۸:۵۵:۳۴", datetime(2026, 9, 29, 15, 25, 34, tzinfo=UTC)),
        ("1404/12/29", datetime(2026, 3, 19, 20, 30, tzinfo=UTC)),
    ],
)
def test_parse_jalali_datetime(jalali: str, utc: datetime) -> None:
    assert parse_jalali_datetime(jalali) == utc


def test_jalali_round_trip_and_deven() -> None:
    assert to_jalali(date(2026, 10, 17)) == "1405/07/25"
    assert parse_deven(20261014) == date(2026, 10, 14)
    assert parse_deven("20070311") == date(2007, 3, 11)
