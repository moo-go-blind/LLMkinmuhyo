"""日付・祝日ユーティリティ（日本の祝日を計算で求める）。"""

from __future__ import annotations

import datetime as _dt
import re
from functools import lru_cache

WEEKDAY_JA = ["月", "火", "水", "木", "金", "土", "日"]
WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def parse_date(value: str) -> _dt.date:
    return _dt.date.fromisoformat(value)


def iso(day: _dt.date) -> str:
    return day.isoformat()


def date_range(start: str, end: str) -> list[str]:
    s, e = parse_date(start), parse_date(end)
    out = []
    while s <= e:
        out.append(s.isoformat())
        s += _dt.timedelta(days=1)
    return out


def add_days(value: str, amount: int) -> str:
    return (parse_date(value) + _dt.timedelta(days=amount)).isoformat()


def month_bounds(month: str) -> tuple[str, str]:
    m = re.match(r"^(\d{4})-(\d{1,2})$", month.strip())
    if not m:
        raise ValueError(f"月は YYYY-MM 形式で指定してください: {month}")
    y, mo = int(m.group(1)), int(m.group(2))
    start = _dt.date(y, mo, 1)
    nxt = _dt.date(y + (mo == 12), 1 if mo == 12 else mo + 1, 1)
    return start.isoformat(), (nxt - _dt.timedelta(days=1)).isoformat()


def _nth_monday(year: int, month: int, nth: int) -> int:
    first = _dt.date(year, month, 1).weekday()  # Mon=0
    first_monday = 1 + ((7 - first) % 7)
    return first_monday + (nth - 1) * 7


def _spring(year: int) -> int:
    return int(20.8431 + 0.242194 * (year - 1980) - int((year - 1980) / 4))


def _autumn(year: int) -> int:
    return int(23.2488 + 0.242194 * (year - 1980) - int((year - 1980) / 4))


@lru_cache(maxsize=64)
def holidays_of_year(year: int) -> frozenset[str]:
    result: set[str] = set()

    def add(m: int, d: int) -> None:
        result.add(_dt.date(year, m, d).isoformat())

    add(1, 1)
    add(1, _nth_monday(year, 1, 2))
    add(2, 11)
    if year >= 2020:
        add(2, 23)
    add(3, _spring(year))
    add(4, 29)
    add(5, 3)
    add(5, 4)
    add(5, 5)
    add(7, _nth_monday(year, 7, 3))
    add(8, 11)
    add(9, _nth_monday(year, 9, 3))
    add(9, _autumn(year))
    add(10, _nth_monday(year, 10, 2))
    add(11, 3)
    add(11, 23)
    # 国民の休日（祝日に挟まれた平日）
    day = _dt.date(year, 1, 2)
    while day <= _dt.date(year, 12, 30):
        key = day.isoformat()
        prev = (day - _dt.timedelta(days=1)).isoformat()
        nxt = (day + _dt.timedelta(days=1)).isoformat()
        if key not in result and prev in result and nxt in result and day.weekday() != 6:
            result.add(key)
        day += _dt.timedelta(days=1)
    # 振替休日
    for key in sorted(result):
        if parse_date(key).weekday() == 6:
            sub = parse_date(key) + _dt.timedelta(days=1)
            while sub.isoformat() in result:
                sub += _dt.timedelta(days=1)
            if sub.year == year:
                result.add(sub.isoformat())
    return frozenset(result)


def is_public_holiday(value: str) -> bool:
    return value in holidays_of_year(parse_date(value).year)


def public_holidays_between(start: str, end: str) -> list[str]:
    return [d for d in date_range(start, end) if is_public_holiday(d)]


def weekday_index(value: str) -> int:
    return parse_date(value).weekday()


def label(value: str, with_weekday: bool = True) -> str:
    d = parse_date(value)
    text = f"{d.month}/{d.day}"
    if with_weekday:
        text += f"({WEEKDAY_JA[d.weekday()]})"
    return text
