"""When an operation is open (spec 0010): an optional table of opening and closing times per
weekday, else the number of working days (from Monday) and of open hours per day.

``opening_hours`` = {"mon": ["08:00", "22:00"], ..., "sat": ["08:00", "17:00"]}: a weekday left
out is closed. A closing time at or before the opening time is on the next day, so
00:00 to 00:00 is round the clock."""

from __future__ import annotations

import re
from typing import Any

from .util import to_float

DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_HOURS_KEY = {"Back Office": ("bo_hours_per_day", 8.0), "Outbound": ("ob_hours_per_day", 8.0)}


def _minutes(v: Any) -> int | None:
    m = _TIME.fullmatch(v) if isinstance(v, str) else None
    return int(m[1]) * 60 + int(m[2]) if m else None


def opening_table(s: dict) -> dict[int, tuple[int, int]]:
    """Weekday (0 = Monday) -> (opening minute, minutes open); empty when no table is set."""
    raw = s.get("opening_hours")
    out = {}
    for i, key in enumerate(DAY_KEYS):
        pair = raw.get(key) if isinstance(raw, dict) else None
        a, b = (_minutes(x) for x in pair) if isinstance(pair, list) and len(pair) == 2 else (None, None)
        if a is not None and b is not None:
            out[i] = (a, (b - a) % 1440 or 1440)
    return out


def open_days(s: dict, channel: str) -> frozenset[int]:
    """The weekdays the operation works (0 = Monday)."""
    if table := opening_table(s):
        return frozenset(table)
    n = to_float(s.get("bo_workdays_per_week" if channel == "Back Office" else "workdays_per_week"), 5)
    return frozenset(range(min(max(int(n or 5), 1), 7)))


def open_hours(s: dict, channel: str, weekday: int) -> float:
    """Hours open on a weekday. A closed day that has work all the same (uploaded for that date)
    counts as an average open day."""
    if table := opening_table(s):
        mean = sum(m for _, m in table.values()) / len(table)
        return (table[weekday][1] if weekday in table else mean) / 60.0
    key, default = _HOURS_KEY.get(channel, ("open_hours_per_day", 10.0))
    return float(to_float(s.get(key), default) or default)


def opens_at(s: dict, weekday: int) -> str:
    start = opening_table(s).get(weekday, (480, 0))[0]
    return f"{start // 60:02d}:{start % 60:02d}"


def validate_opening_hours(raw: Any) -> list[str]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, dict) or not raw or set(raw) - set(DAY_KEYS):
        return [f"opening_hours must give at least one open weekday ({', '.join(DAY_KEYS)}), each with its opening and closing time"]
    bad = [k for k, v in raw.items() if not isinstance(v, list) or len(v) != 2 or None in (_minutes(v[0]), _minutes(v[1]))]
    return [f"opening_hours: {', '.join(bad)} must be an opening and a closing time such as [\"08:00\", \"22:00\"]"] if bad else []
