"""Small parsing / date helpers shared by the calculation engine."""

from __future__ import annotations

import calendar
import copy
import dataclasses
import datetime as dt
import functools
import math
import re
from typing import Any, Iterable

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%b %Y", "%Y-%m")


def to_date(value: Any) -> dt.date | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    s = str(value).strip()
    if not s:
        return None
    s10 = s[:10]
    try:
        return dt.date.fromisoformat(s10)
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    # Excel serial day numbers
    try:
        n = float(s)
        if 20000 < n < 80000:
            return dt.date(1899, 12, 30) + dt.timedelta(days=int(n))
    except ValueError:
        pass
    return None


def to_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        f = float(value)
        return default if math.isnan(f) or math.isinf(f) else f
    s = str(value).strip().replace(",", "")
    pct = s.endswith("%")
    if pct:
        s = s[:-1]
    try:
        f = float(s)
    except ValueError:
        return default
    if math.isnan(f) or math.isinf(f):
        return default
    return f / 100 if pct else f


def frac(value: Any, default: float) -> float:
    """Accept 0.3, 30 or '30%' and return a fraction in [0, 1)."""
    f = to_float(value, None)
    if f is None:
        return default
    if f > 1.0:
        f = f / 100.0
    return min(max(f, 0.0), 0.99)


def to_hhmm(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.time):
        return value.strftime("%H:%M")
    if isinstance(value, dt.datetime):
        return value.strftime("%H:%M")
    s = str(value).strip()
    m = re.match(r"^(\d{1,2}):(\d{2})", s)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return f"{h:02d}:{mi:02d}"
        return None
    m = re.search(r"[ T](\d{1,2}):(\d{2})", s)
    if m:
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
    f = to_float(s)
    if f is not None and 0 <= f < 1:  # Excel fraction of a day
        mins = int(round(f * 1440))
        return f"{mins // 60:02d}:{mins % 60:02d}"
    return None


def hhmm_minutes(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


@functools.lru_cache(maxsize=65536)
def monday(d: dt.date) -> dt.date:
    # Pure and called for every day of every plan: answers are kept (performance pass).
    return d - dt.timedelta(days=d.weekday())


def month_start(d: dt.date) -> dt.date:
    return d.replace(day=1)


def days_in_month(d: dt.date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


def daterange(start: dt.date, end: dt.date) -> list[dt.date]:
    return [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]


_NON_ALNUM = re.compile(r"[^a-z0-9]")


@functools.lru_cache(maxsize=8192)
def _norm_key(name: str) -> str:
    """Column name without case, spaces or punctuation (cached: rosters repeat the same few
    column names thousands of times, review RC-3)."""
    return _NON_ALNUM.sub("", name.lower())


def pick(row: dict, *names: str) -> Any:
    """Case/spacing-insensitive column lookup."""
    if not row:
        return None
    norm = {_norm_key(str(k)): k for k in row}
    for n in names:
        k = norm.get(_norm_key(n))
        if k is not None and row[k] not in (None, ""):
            return row[k]
    return None


def canon_channel(label: Any) -> str:
    s = str(label or "").strip().lower()
    if s in {"voice", "call", "calls", "phone", "telephony", "inbound"}:
        return "Voice"
    if s in {"back office", "backoffice", "back-office", "bo", "email", "mail"}:
        return "Back Office"
    if s in {"chat", "messaging", "messageus", "message us"}:
        return "Chat"
    if s in {"outbound", "ob", "out bound"}:
        return "Outbound"
    if s == "blended":
        return "Blended"
    return str(label or "").strip() or "Back Office"


def plan_channels(channel_csv: Any) -> list[str]:
    parts = [canon_channel(p) for p in re.split(r"[,;]", str(channel_csv or "")) if p.strip()]
    out: list[str] = []
    for p in parts:
        if p == "Blended":
            for c in ("Voice", "Back Office"):
                if c not in out:
                    out.append(c)
        elif p not in out:
            out.append(p)
    return out or ["Back Office"]


def channel_kind(channel: str) -> str:
    return {"Voice": "voice", "Back Office": "bo", "Chat": "chat", "Outbound": "ob"}.get(channel, "bo")


def detect_grain(dates: Iterable[dt.date], has_interval: bool) -> str:
    if has_interval:
        return "interval"
    ds = sorted(set(dates))
    if len(ds) <= 1:
        return "day" if not ds or ds[0].weekday() != 0 else "week"
    if all(d.day == 1 for d in ds) and all((b.year * 12 + b.month) - (a.year * 12 + a.month) >= 1 for a, b in zip(ds, ds[1:])):
        gaps = [(b - a).days for a, b in zip(ds, ds[1:])]
        if min(gaps) >= 28:
            return "month"
    if all(d.weekday() == 0 for d in ds) and min((b - a).days for a, b in zip(ds, ds[1:])) >= 7:
        return "week"
    return "day"


def r(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return round(float(value), digits)

_IMMUTABLE = (str, int, float, bool, type(None), dt.date, dt.datetime, dt.time)


def plain_copy(x):
    """A deep copy of plan inputs or results (dicts and lists of plain values): several
    times faster than copy.deepcopy, which cost the alert bell ~200 ms per call
    (performance pass). Anything that is not a plain container or value (e.g. cost
    settings) is deep-copied as before; functions (the settings resolver) are shared."""
    t = type(x)
    if t is dict:
        return {k: plain_copy(v) for k, v in x.items()}
    if t is list:
        return [plain_copy(v) for v in x]
    if isinstance(x, _IMMUTABLE):
        return x
    if t is set or t is frozenset:
        return t(plain_copy(v) for v in x)
    if t is tuple:
        return tuple(plain_copy(v) for v in x)
    if callable(x) and not dataclasses.is_dataclass(x):
        return x                      # the settings resolver: a function, shared as before
    return copy.deepcopy(x)
