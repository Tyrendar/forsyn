"""Persian text normalization and Solar Hijri (Jalali) date handling."""

import re
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import jdatetime

TEHRAN = ZoneInfo("Asia/Tehran")
ZWNJ = "‌"

# Arabic code points that Iranian sources (notably TSETMC) use in place of Persian ones.
_CHARS = str.maketrans(
    {
        "ي": "ی",  # ي -> ی
        "ى": "ی",  # ى -> ی
        "ك": "ک",  # ك -> ک
        "ة": "ه",  # ة -> ه
        **{chr(0x06F0 + i): str(i) for i in range(10)},  # Persian digits
        **{chr(0x0660 + i): str(i) for i in range(10)},  # Arabic-Indic digits
        "‏": None,  # RTL mark
        "‎": None,  # LTR mark
        "ـ": None,  # tatweel
    }
)
_SPACES = re.compile(r"\s+")


def normalize_fa(text: str) -> str:
    """Canonical Persian: Persian ی/ک, ASCII digits, single spaces. ZWNJ is preserved."""
    return _SPACES.sub(" ", text.translate(_CHARS)).strip()


def search_key(*parts: str | None) -> str:
    """Lowercased, normalized text with ZWNJ removed, so 'ایران خودرو', 'ایران‌خودرو' and
    'ايرانخودرو' all match the same stored instrument via substring search."""
    joined = " ".join(normalize_fa(p) for p in parts if p).lower()
    return joined.replace(ZWNJ, "")


def search_text(*parts: str | None, max_len: int = 600) -> str:
    """Stored search text: the search key plus a space-free copy, so a query typed with or
    without spaces between words ('فولاد مبارکه' / 'فولادمبارکه') still matches."""
    key = search_key(*parts)
    compact = key.replace(" ", "")
    return (key if compact == key else f"{key} | {compact}")[:max_len]


def search_variants(query: str) -> list[str]:
    """Query forms to match against search keys: as typed, and with spaces removed
    (users often omit or add the space/half-space between Persian words)."""
    key = search_key(query)
    return list(dict.fromkeys([key, key.replace(" ", "")]))


def parse_jalali_datetime(text: str) -> datetime:
    """'۱۴۰۵/۰۷/۰۷ ۱۸:۵۵:۳۴' (Tehran local time) -> aware UTC datetime."""
    d, _, t = normalize_fa(text).partition(" ")
    y, m, dd = (int(x) for x in d.split("/"))
    hh, mm, ss = (int(x) for x in (t or "00:00:00").split(":"))
    g = jdatetime.date(y, m, dd).togregorian()
    return datetime(g.year, g.month, g.day, hh, mm, ss, tzinfo=TEHRAN).astimezone(UTC)


def to_jalali(d: date) -> str:
    """Gregorian date -> 'YYYY/MM/DD' Solar Hijri."""
    return jdatetime.date.fromgregorian(date=d).strftime("%Y/%m/%d")


def parse_deven(value: int | str) -> date:
    """TSETMC 'dEven' (Gregorian yyyymmdd, Tehran trading date) -> date."""
    s = str(int(value))
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
