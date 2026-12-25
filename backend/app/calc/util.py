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

from ..scope import header_key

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


def pct_float(value: Any) -> float | None:
    """A column measured in whole percent (attrition_pct, ooo_pct, ...): "26%" and 26 are both
    26 (RB10-6). to_float reads "26%" as the fraction 0.26, which these columns would take as
    0.26 % (a weekly attrition of 26 % became almost none, adding phantom supply)."""
    f = to_float(value)
    return f * 100 if f is not None and isinstance(value, str) and value.strip().endswith("%") else f


def overall_shrinkage(ooo: float | None, ino: float | None, on_time_left: bool = False) -> float | None:
    """The whole of the time lost, in % (spec 0008): the two parts add up, as both are shares of
    the paid hours. ``on_time_left``: the in-office part is a share of the hours left after
    absence (Back Office files with time-to-work hours), so it takes that share of the rest."""
    if ooo is None and ino is None:
        return None
    o, i = (min(max(v or 0.0, 0.0), 100.0) for v in (ooo, ino))
    return o + i * (1 - o / 100) if on_time_left else min(o + i, 100.0)


def on_time_left(channel: str, ttw: float | None, base: float | None) -> bool:
    """Whether in-office hours are measured on the hours left after absence: Back Office rows with
    time-to-work hours. A Voice-style file gives the paid hours there, with no absence taken off."""
    return channel == "Back Office" and (ttw or 0.0) > 0 and abs((ttw or 0.0) - (base or 0.0)) > 1e-6


def to_float(value: Any, default: float | None = None) -> float | None:
    """A stored or internal number. Text is read with a decimal point; thousands commas only
    where they cannot be a decimal comma ("1,250", "1,25,000"). A decimal-comma value ("12,5",
    "0,5", "1.250,5") is not a number here (RC9-8: it used to become 125, 5 or 1.2505); request
    text goes through parse_user_number, which reads the file's locale or refuses with a hint."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        f = float(value)
        return default if math.isnan(f) or math.isinf(f) else f
    s = str(value).strip()
    pct = s.endswith("%")
    if pct:
        s = s[:-1].strip()
    f = _point_number(s)
    if f is None:
        return default
    return f / 100 if pct else f


_NUM_BODY = re.compile(r"^[+-]?[\d.,]+$")
_POINT_GROUPS = re.compile(r"^[1-9]\d{0,2}(,\d{3})+$|^[1-9]\d?(,\d{2})+,\d{3}$")   # 1,250 / 1,25,000
_DOT_THOUSANDS = re.compile(r"^[+-]?[1-9]\d{0,2}\.\d{3}$")                         # 1.250: 1.25 or 1250


def _point_number(s: str) -> float | None:
    """Decimal-point reading (UK/India); None for anything that is not one, decimal commas included.
    Mirrors frontend lib/bulk-edit.ts cleanNumber."""
    t = re.sub(r"[\s\u00a0\u202f']", "", s)
    if not t or not _NUM_BODY.match(t):
        try:                                   # "1e3", "inf" and the like: plain float() rules
            f = float(t)
        except ValueError:
            return None
        return None if math.isnan(f) or math.isinf(f) else f
    sign = t[0] if t[0] in "+-" else ""
    body = t[1:] if sign else t
    whole, _, rest = body.partition(".")
    if "." in rest or "," in rest or (body.endswith(".")):
        return None
    if "," in whole and not _POINT_GROUPS.match(whole):
        return None
    try:
        return float(f"{sign}{whole.replace(',', '') or '0'}{'.' + rest if rest else ''}")
    except ValueError:
        return None


def _comma_number(t: str) -> float | None:
    """Decimal-comma reading (continental): "1.250,5" = 1250.5, "12,5" = 12.5."""
    if not re.match(r"^[+-]?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$", t):
        return None
    return float(t.replace(".", "").replace(",", "."))


def detect_number_locale(values: Any) -> str | None:
    """"comma", "point", "mixed" or None from evidence in the values themselves (mirrors frontend
    detectNumberLocale): "12,5", "0,125", "1.250,5" can only be decimal commas; "12.5", "0.125",
    "1,250.5" only decimal points."""
    comma = point = False
    for v in values:
        if not isinstance(v, str):
            continue
        t = re.sub(r"[\s\u00a0\u202f']", "", v).rstrip("%")
        if re.match(r"^[+-]?\d+,(\d{1,2}|\d{4,})$", t) or re.match(r"^[+-]?0,\d+$", t) \
                or re.match(r"^[+-]?\d{1,3}(\.\d{3})+,\d+$", t):
            comma = True
        if re.match(r"^[+-]?\d+\.(\d{1,2}|\d{4,})$", t) or re.match(r"^[+-]?0\.\d+$", t) \
                or re.match(r"^[+-]?\d{1,3}(,\d{3})+\.\d+$", t):
            point = True
    return "mixed" if comma and point else "comma" if comma else "point" if point else None


class AmbiguousNumber(ValueError):
    """Text that could be read two ways ("1.250": 1.25 or 1250) or is not a number at all."""


def parse_user_number(value: Any, locale: str | None = None, percent_unit: bool = False) -> float | None:
    """A number typed, pasted or uploaded by a person (RC9-8), the same rule as the frontend's
    cleanNumberIn. None for blank. Raises AmbiguousNumber with a hint for text that is not a
    number or could be read two ways in this locale. A trailing % is the number itself in a
    row measured in percent (``percent_unit``: "12%" = 12), else a fraction (0.12)."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if isinstance(value, bool):
        raise AmbiguousNumber("true/false is not a number")
    if isinstance(value, (int, float)):
        f = float(value)
        if math.isnan(f) or math.isinf(f):
            raise AmbiguousNumber("not a finite number")
        return f
    raw = str(value).strip()
    pct = raw.endswith("%")
    t = re.sub(r"[\s\u00a0\u202f']", "", raw[:-1] if pct else raw)
    point, comma = _point_number(t), _comma_number(t)
    if locale == "comma":
        f = comma
    elif locale == "point":
        f = point
    elif locale == "mixed":
        if point is not None and comma is not None and abs(point - comma) > 1e-12:
            raise AmbiguousNumber(f"'{raw[:40]}' could be read two ways: write it without thousands separators")
        f = point if point is not None else comma
    else:
        if _DOT_THOUSANDS.match(t):
            raise AmbiguousNumber(f"'{raw[:40]}' could be {point:g} or {comma:g}: type {t}0 for {point:g}, or {comma:g}")
        f = point if point is not None else comma         # "12,5" can only be 12.5
    if f is None:
        raise AmbiguousNumber(f"'{raw[:40]}' is not a number")
    return f if (not pct or percent_unit) else f / 100


def frac(value: Any, default: float) -> float:
    """Accept 0.3, 30 or '30%' and return a fraction in [0, 1)."""
    f = to_float(value, None)
    if f is None:
        return default
    if f > 1.0:
        f = f / 100.0
    return min(max(f, 0.0), 0.99)


# A clock time at the start or after a date, with an optional AM/PM.
_CLOCK = re.compile(r"(?:^|[ T])(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?(?:\s*([ap])\.?m\b)?", re.I)
HALF_DAY = re.compile(r"\d\s*[ap]\.?m\b", re.I)


def to_hhmm(value: Any) -> str | None:
    """A time of day as HH:MM, 24-hour ("1:30 PM" is 13:30); None when it is no time or could be
    read two ways. A range gives its start ("08:00-08:30" is 08:00)."""
    if value is None or value == "":
        return None
    if isinstance(value, dt.time):
        return value.strftime("%H:%M")
    if isinstance(value, dt.datetime):
        return value.strftime("%H:%M")
    s = str(value).strip()
    m = _CLOCK.search(s)
    if m:
        h, mi, half = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower()
        if not half and 1 <= h <= 12 and HALF_DAY.search(s):
            return None                   # "1:00-1:30 PM": the first time could be either half
        if half == "p" and h < 12:
            h += 12
        elif half == "a" and h >= 12:
            h = 0 if h == 12 else 24
    else:
        f = to_float(s)
        if f is None or not 0 <= f < 1:   # Excel fraction of a day
            return None
        h, mi = divmod(int(round(f * 1440)), 60)
    return f"{h:02d}:{mi:02d}" if h <= 23 and mi <= 59 else None


def hhmm_minutes(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


@functools.lru_cache(maxsize=65536)
def monday(d: dt.date) -> dt.date:
    # Pure and called for every day of every plan: answers are kept (performance pass).
    return d - dt.timedelta(days=d.weekday())


def week_shift(plan: dict) -> int:
    """Days from a week's name, always a Monday, to its first day (spec 0011): 0 for a business
    area whose week starts on Monday, -1 for Sunday, +2 for Wednesday (Wednesday to Tuesday). The
    seven days are those of its own weeks that share the most days with the Monday week."""
    k = int(plan.get("week_start") or 0) % 7
    return k if k <= 3 else k - 7


def week_name(d: dt.date, shift: int = 0) -> dt.date:
    """The Monday naming the week that holds the day ``d``."""
    return monday(d - dt.timedelta(days=shift))


def given_week(d: dt.date, shift: int) -> dt.date:
    """The week a date typed or uploaded for a week means: a Monday is a week's name (what the app
    stores and lists), any other day is a day of that week."""
    return d if d.weekday() == 0 else week_name(d, shift)


def settings_in_force(versions: list[dict], d: dt.date, is_global: bool) -> dict[str, Any]:
    """The set (not blank) values of one scope's version in force on ``d`` (``versions`` sorted
    by effective date). The organisation baseline has nothing to fall back to, so its first
    version also covers earlier dates; scoped versions apply strictly from their effective date."""
    chosen = None
    for v in versions:
        if (to_date(v.get("effective_date")) or dt.date.min) <= d:
            chosen = v
    if chosen is None and is_global and versions:
        chosen = versions[0]
    return {k: v for k, v in ((chosen or {}).get("settings") or {}).items() if v not in (None, "")}


def month_start(d: dt.date) -> dt.date:
    return d.replace(day=1)


def days_in_month(d: dt.date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


def daterange(start: dt.date, end: dt.date) -> list[dt.date]:
    return [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]


@functools.lru_cache(maxsize=4096)
def _columns(names: tuple) -> dict[str, Any]:
    """Compared header -> column, for one set of column names: the rows of an upload share it."""
    return {header_key(str(k)): k for k in names}


def pick(row: dict, *names: str) -> Any:
    """Column lookup without case, spaces or punctuation: the one header rule (scope.header_key,
    cached there: rosters repeat the same few column names thousands of times, review RC-3)."""
    if not row:
        return None
    norm = _columns(tuple(row))
    for n in names:
        k = norm.get(header_key(n))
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


def class_dropped(row: dict) -> bool:
    """A cancelled or closed new-hire class: it gives a plan nothing and is listed nowhere
    (app.site_training_load has the same rule in SQL)."""
    return str(row.get("status") or "").strip().lower() in {"cancelled", "canceled", "closed"}


def channel_label_variants(channel: str) -> list[str]:
    """The names a channel goes by in uploaded data."""
    return {"Back Office": ["Back Office", "BackOffice", "Backoffice", "BO"], "Chat": ["Chat", "MessageUs"],
            "Outbound": ["Outbound", "OB"]}.get(channel, [channel])


def channel_kind(channel: str) -> str:
    return {"Voice": "voice", "Back Office": "bo", "Chat": "chat", "Outbound": "ob"}.get(channel, "bo")


def demand_runs_out(covered_to: dt.date | None, end_week: dt.date, today: dt.date) -> bool:
    """Uploaded demand ends within 4 weeks, and before the plan's last week (after which
    none is needed). One rule for the alert and the freshness table."""
    return covered_to is not None and covered_to < end_week and covered_to < today + dt.timedelta(weeks=4)


def detect_grain(dates: Iterable[dt.date], has_interval: bool) -> str:
    if has_interval:
        return "interval"
    ds = sorted(set(dates))
    if len(ds) <= 1:
        return "day"             # one Monday in a date column is a day: weeks have a week column
    if all(d.day == 1 for d in ds):
        return "month"
    if all(d.weekday() == 0 for d in ds):
        return "week"
    return "day"


def r(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return round(float(value), digits)

_IMMUTABLE = (str, int, float, bool, type(None), dt.date, dt.datetime, dt.time)
_PLAIN = frozenset(_IMMUTABLE)


def plain_copy(x):
    """A deep copy of plan inputs or results (dicts and lists of plain values): several
    times faster than copy.deepcopy, which cost the alert bell ~200 ms per call
    (performance pass). Anything that is not a plain container or value (e.g. cost
    settings) is deep-copied as before; functions (the settings resolver) are shared."""
    t = type(x)
    # Most values are plain numbers and text: they need no call of their own.
    if t is dict:
        return {k: v if type(v) in _PLAIN else plain_copy(v) for k, v in x.items()}
    if t is list:
        return [v if type(v) in _PLAIN else plain_copy(v) for v in x]
    if isinstance(x, _IMMUTABLE):
        return x
    if t is set or t is frozenset:
        return t(plain_copy(v) for v in x)
    if t is tuple:
        return tuple(plain_copy(v) for v in x)
    if callable(x) and not dataclasses.is_dataclass(x):
        return x                      # the settings resolver: a function, shared as before
    return copy.deepcopy(x)


# One character class under one star, with a length cap: linear on any input (RA10-2). The
# earlier pattern had overlapping runs around a required digit and took minutes on a 900-character
# cell of spaces and digits, holding the whole API.
NUMBER_CELL_MAX = 40
_NUMBER_CHARS = re.compile(r"[+-]?[\d.,\s\u00a0\u202f']+%?")
# dd.mm.yyyy / yyyy.mm.dd: a date written with dots, never a number (RA10-3: a continental date of
# birth is not refused as a two-way number).
_DOTTED_DATE = re.compile(r"\d{1,4}\.\d{1,2}\.\d{2,4}")


def numberish(v: Any) -> bool:
    """A text cell that looks like a number with a separator ("1.250", "12,5%"), cheaply."""
    if not isinstance(v, str):
        return False
    s = v.strip()
    if not s or len(s) > NUMBER_CELL_MAX or ("." not in s and "," not in s):
        return False
    return (_NUMBER_CHARS.fullmatch(s) is not None and any(c.isdigit() for c in s)
            and _DOTTED_DATE.fullmatch(s) is None)


# A date written with numbers only, day and month in either order: 03/04/2027, 3-4-27, 03.04.2027.
_NUMERIC_DATE = re.compile(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|\d{2})")


def detect_date_order(values: Iterable[str]) -> str | None:
    """How a file writes its numeric dates (RB10-8, the backend twin of lib/bulk-edit.ts
    detectDateOrder): "dmy" when some first part is above 12, "mdy" when some second part is,
    "conflict" when both, None when every date fits both orders."""
    dm = md = False
    for v in values:
        m = _NUMERIC_DATE.fullmatch(v.strip())
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(3))
        dm |= a > 12 and b <= 12
        md |= b > 12 and a <= 12
    return "conflict" if dm and md else "dmy" if dm else "mdy" if md else None


def localize_dates(rows: list[dict], default_order: str = "dmy", headers: bool = False) -> dict:
    """Read a whole uploaded file's numeric dates in ONE order (RB10-8): a US file (01/13/2027)
    was read day-first value by value, so 132 days of a year landed on other dates. The order
    comes from the file itself; a file whose dates all fit both orders uses ``default_order``
    (the organisation's setting, day-first unless set). A column is read only when every value
    in it is such a date, so numbers are never taken for dates. Cells are rewritten in place as
    yyyy-mm-dd. With ``headers`` (a shift schedule, one column per day), numeric date HEADERS
    are read with the values in the same order and renamed (RB11-10). Returns {"order": used,
    "conflict": example or None, "assumed": bool}."""
    cols: dict[str, list[str]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        for k, v in r.items():
            if isinstance(v, str) and v.strip():
                cols.setdefault(k, []).append(v)
    date_cols = [k for k, vs in cols.items()
                 if all(_NUMERIC_DATE.fullmatch(v.strip()) for v in vs)]
    values = [v for k in date_cols for v in cols[k]]
    head = sorted({k for r in rows if isinstance(r, dict) for k in r
                   if isinstance(k, str) and _NUMERIC_DATE.fullmatch(k.strip())}) if headers else []
    values += head
    if not values:
        return {"order": None, "conflict": None, "assumed": False}
    found = detect_date_order(values)
    if found == "conflict":
        ex = next((v for v in values if int(_NUMERIC_DATE.fullmatch(v.strip()).group(1)) > 12), values[0])
        return {"order": None, "conflict": ex.strip(), "assumed": False}
    order = found or (default_order if default_order in ("dmy", "mdy") else "dmy")
    for r in rows:
        if not isinstance(r, dict):
            continue
        for k in date_cols:
            v = r.get(k)
            iso = _iso_in(v, order) if isinstance(v, str) else None
            if iso:                       # else left as written: the date check names it
                r[k] = iso
    if head:
        renamed = {k: _iso_in(k, order) for k in head}
        # Two columns that are the same day ("04/01/2030" and "4/1/2030", or one next to its
        # yyyy-mm-dd twin) with values in both: refused, never one silently dropped (review on #123).
        by_target: dict[str, list[str]] = {}
        for k, t in renamed.items():
            if t:
                by_target.setdefault(t, []).append(k)
        for t, srcs in by_target.items():
            cols = srcs + ([t] if t not in srcs and any(isinstance(r, dict) and t in r for r in rows) else [])
            if len(cols) > 1 and any(isinstance(r, dict) and sum(1 for c in cols if str(r.get(c) or "").strip()) > 1
                                     for r in rows):
                return {"order": order, "conflict": None, "assumed": False, "same_day": f"{cols[0]} and {cols[1]}"}
        for r in rows:
            if isinstance(r, dict) and any(k in r for k in renamed):
                items = [(renamed.get(k) or k, v) for k, v in r.items()]
                r.clear()
                for k, v in items:
                    if k not in r or not str(r[k] or "").strip():
                        r[k] = v
    return {"order": order, "conflict": None, "assumed": found is None}


def _iso_in(text: str, order: str) -> str | None:
    """A numeric date read in ``order`` as yyyy-mm-dd (None when it is no real date)."""
    m = _NUMERIC_DATE.fullmatch(text.strip())
    if not m:
        return None
    a, b, y = int(m.group(1)), int(m.group(3)), int(m.group(4))
    day, month = (a, b) if order == "dmy" else (b, a)
    # Two-digit years as strptime reads them: 69-99 are 1969-1999, 00-68 are 2000-2068.
    year = y if y >= 100 else (1900 + y if y >= 69 else 2000 + y)
    try:
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return None


# h:mm:ss with minutes 00-59, or mm:ss with up to 3-digit minutes ("1:75:00" is no time, review on #123).
_DURATION = re.compile(r"(?:(\d{1,2}):([0-5]\d)|()(\d{1,3})):([0-5]\d)(?:[.,]\d+)?")


def duration_seconds(v: Any) -> float | None:
    """A handling time as seconds: "05:30" (mm:ss) is 330, "1:02:03" (h:mm:ss) 3,723; a plain
    number is already seconds (RB11-9: "mm:ss" AHT cells were refused)."""
    if isinstance(v, str):
        m = _DURATION.fullmatch(v.strip())
        if m:
            h = int(m.group(1)) if m.group(1) else 0
            mnt = int(m.group(2) if m.group(2) is not None else m.group(4))
            sec = int(m.group(5))
            return float(h * 3600 + mnt * 60 + sec)
    return to_float(v)


def csv_delimiter(text: str) -> str:
    """Comma, tab or semicolon (continental Excel's CSV, RC9-8): whichever the header line has most of."""
    head = text[:4096].split("\n", 1)[0]
    return max(("\t", ";", ","), key=lambda d: (head.count(d), d == ","))


def two_way_numbers(cells: list[str]) -> str:
    """What is wrong with the numbers ``localize_numbers`` returned, for the person uploading."""
    if "a decimal comma and" in cells[0]:
        return f"This file writes decimals in two ways: {cells[0]}. Write them all the same way."
    return (f"{len(cells)} value(s) could be read two ways (e.g. {cells[0]}): write numbers without thousands "
            "separators, or with a decimal point.")


def localize_numbers(rows: list[dict], quote: bool = True) -> list[str]:
    """Read a whole uploaded file's numbers in its own locale (RC9-8, RB9-7's rule on the server):
    when the file shows a decimal comma ("12,5", "1.250,5"), its number-like text cells are
    converted in place ("1.250" -> 1250.0); a cell that still reads two ways is left as it is and
    named in the returned list (the caller refuses the upload with it). Other cells are untouched,
    so to_float reads them as before. With quote=False (personal files) a cell is named by its
    column and row, never by its value (RA10-3)."""
    cells = [(i, r, k, v) for i, r in enumerate(rows, start=1) if isinstance(r, dict) for k, v in r.items()
             if numberish(v)]
    locale = detect_number_locale(v for _i, _r, _k, v in cells)
    ambiguous: list[str] = []
    if locale == "mixed":         # nothing is converted: name one cell of each kind
        for kind in ("comma", "point"):
            i, _r, k, v = next(c for c in cells if detect_number_locale([c[3]]) == kind)
            ambiguous.append(f"{str(k)[:40]} '{v.strip()[:20]}'" if quote else f"{str(k)[:40]} (row {i})")
        return [f"{ambiguous[0]} has a decimal comma and {ambiguous[1]} a decimal point"]
    for i, r, k, v in cells:
        try:
            f = parse_user_number(v, locale)
        except AmbiguousNumber:
            ambiguous.append(f"{str(k)[:40]} '{v.strip()[:20]}'" if quote else f"{str(k)[:40]} (row {i})")
            continue
        if locale == "comma" and f is not None:
            # A percent keeps its sign, so the reader still divides by 100 ("30,5%" -> "30.5%").
            r[k] = f"{format(f * 100, '.12g')}%" if v.strip().endswith("%") else f
    return ambiguous
