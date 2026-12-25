"""One rule for matching business areas, sub business areas, channels, sites, locations
and the scope keys built from them ("Retail|Cards|Voice|Glasgow").

Product rule: business-area matching ignores case and spaces. Earlier code compared names
in a dozen different ways (``.lower()``, ``.strip().lower()``, exact ``ds_get`` keys), so
one place matched "Retail " or "RETAIL|cards" and another silently did not (review RB6-6:
holidays under a lower-case scope were ignored while settings under the same key applied).
Everything that compares scope names goes through here; tests/test_guards.py keeps it so.

Second product rule (round 7): data uploaded for a business area is used only by that
business area's plans. A tenant-wide upload's rows each name their business area; a plan
reads the rows of its own business area and nothing else: not another business area's rows,
not rows that name no business area, not "All" rows (review RB7-1, RB7-2). ``row_in_scope``
is that test.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache
from typing import Any

_SPACES = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^0-9a-z]+")


def name_key(value: Any) -> str:
    """A scope name as compared: case-folded, outer spaces dropped, inner runs of
    whitespace collapsed to one space ("  North   West " == "north west")."""
    return _SPACES.sub(" ", str(value if value is not None else "")).strip().casefold()


def same_name(a: Any, b: Any) -> bool:
    return name_key(a) == name_key(b)


def name_set(values: Iterable[Any] | None) -> set[str]:
    """Comparable names of a filter list (blank entries dropped)."""
    return {k for k in (name_key(v) for v in (values or [])) if k}


def scope_norm(key: Any) -> str:
    """A scope key as compared: each "|"-separated part through name_key."""
    return "|".join(name_key(p) for p in str(key or "").split("|"))


# Uploads and Settings that every plan reads. Their rows are kept for the rest of a request that
# only reads; a plan's own volumes are read once and not kept.
SHARED_KINDS = frozenset({"settings", "holidays", "deflection_initiatives", "shrinkage_weekly", "attrition_weekly", "roster_long"})


def request_memory(db: Any) -> dict | None:
    """``Db.memory()``: what this request has read, or None when nothing may be remembered."""
    remembered = getattr(db, "memory", None)
    return remembered() if callable(remembered) else None


def scope_index(db: Any, kind: str) -> dict[str, list[str]]:
    """The stored scope keys of a kind (no rows), by scope_norm, newest first."""
    memory = request_memory(db)
    if memory is not None and ("scopes", kind) in memory:
        return memory["scopes", kind]
    out: dict[str, list[str]] = {}
    for row in db.all("SELECT scope_key FROM app.datasets WHERE kind = %s ORDER BY updated_at DESC, scope_key", (kind,)):
        out.setdefault(scope_norm(row["scope_key"]), []).append(row["scope_key"])
    if memory is not None:
        memory["scopes", kind] = out
    return out


def datasets_by_key(db: Any, kind: str, keys: Iterable[str]) -> dict[str, Any]:
    """The rows stored under each of these exact keys (keys with nothing stored are left out)."""
    from .calc.util import plain_copy

    memory = request_memory(db) if kind in SHARED_KINDS else None
    held: dict[str, Any] = {} if memory is None else memory.setdefault(("rows", kind), {})
    keys = list(dict.fromkeys(keys))
    missing = [k for k in keys if k not in held]
    if missing:
        held.update({r["scope_key"]: r["rows"] for r in db.all(
            "SELECT scope_key, rows FROM app.datasets WHERE kind = %s AND scope_key = ANY(%s)", (kind, missing))})
    return {k: held[k] if memory is None else plain_copy(held[k]) for k in keys if k in held}


def stored_by_scope(db: Any, kind: str, keys: list[str]) -> list[Any]:
    """The stored rows for each scope key (same order as ``keys``), or None where there are
    none: the exact key first, else the newest key that matches under scope_norm. A dataset
    that is empty or not a list counts as none (an emptied upload does not hide another).

    Only the matching datasets are fetched: the fallback reads the kind's scope keys (no rows)
    and then the datasets of the matching keys, so a plan never pays for other scopes'
    uploads (review RC11-7)."""
    keys = [k[:600] for k in keys]
    stored = scope_index(db, kind)
    # Per key, the stored keys to try in order: the exact one, then the matches, newest first.
    tries = [sorted(stored.get(scope_norm(key), []), key=lambda k, key=key: k != key) for key in keys]
    rows = datasets_by_key(db, kind, [k for t in tries for k in t])
    return [next((rows[k] for k in t if isinstance(rows.get(k), list) and rows[k]), None) for t in tries]


def rows_by_scope(db: Any, kind: str, keys: list[str]) -> list[Any]:
    """The dataset rows stored for each scope key (same order as ``keys``): the exact key
    first, else a key that matches under scope_norm; [] where there is none."""
    return [r if isinstance(r, list) else [] for r in stored_by_scope(db, kind, keys)]


@lru_cache(maxsize=4096)
def _header_key(text: str) -> str:
    return _NON_ALNUM.sub("", unicodedata.normalize("NFKC", text).casefold())


def header_key(name: Any) -> str:
    """A column header as compared: case, spaces, punctuation and invisible characters ignored
    ("Business Area", "business_area", "BusinessArea", "Business-Area" and "Busi\u200bness Area"
    are one column). The ONE header rule: the upload checks, the read filter, the normalisers
    and the engine all compare headers with it (review RA12-1: two rules disagreed, so a
    "BusinessArea" column passed the upload check but read as untagged)."""
    return _header_key(str(name if name is not None else ""))


# ---------------------------------------------------------------------------- business areas
# The columns that name a row's business area, per data kind, in the order they are read. One
# list per kind for the upload rule, the read filter and the normalisers (review RA12-1/RA12-8).
# "Level 3" is not a business area: the calculation reads it as the sub business area, so it no
# longer tags a row (decision after round 12).
BA_FIELDS: dict[str, tuple[str, ...]] = {
    "headcount": ("business area", "journey"),
    "roster_wide": ("business area",),
    "attrition_raw": ("business area", "journey"),
    "attrition_weekly": ("program", "business area"),
    "shrinkage_weekly": ("program", "business area"),
    "shrinkage_raw": ("business area", "program", "journey"),
    "new_hire": ("business area", "program"),
    "hierarchy": ("ba",),
}
NOT_A_BUSINESS_AREA = frozenset({"", "all", "*"})


def ba_values(row: dict, fields: Iterable[str]) -> list[str]:
    """Every distinct non-blank business area the row names under any spelling of ``fields``,
    in field order."""
    want = [header_key(f) for f in fields]
    found: dict[str, str] = {}
    by_field: dict[str, list[str]] = {}
    for k, v in row.items():
        hk = header_key(k)
        text = str(v if v is not None else "").strip()
        if hk in want and text:
            by_field.setdefault(hk, []).append(text)
    for f in want:
        for text in by_field.get(f, []):
            found.setdefault(name_key(text), text)
    return list(found.values())


def ba_of(row: dict, fields: Iterable[str]) -> tuple[str, bool]:
    """(the business area a row names, whether it names two different ones). Blank when it
    names none. The ONE reading: the upload rule, the read filter and the normalisers agree."""
    vals = ba_values(row, fields)
    return (vals[0] if vals else ""), len(vals) > 1


def is_org_wide_key(key: Any) -> bool:
    """A scope key that belongs to no business area: the Python twin of the database's
    ``app.dataset_ba(key) IS NULL`` (blank first part, "global" or "location|..." in any
    case). Such data is organisation-wide: every row names its own business area (RA12-5)."""
    if key is None:
        return True
    text = str(key)
    low = text.strip().lower()
    return low == "global" or text.lower().startswith("location|") or not text.split("|", 1)[0].strip()


def location_of(key: Any) -> str:
    """The location named by a "location|<name>" scope key (any case), else ""."""
    text = str(key or "")
    return text.split("|", 1)[1] if text.lower().startswith("location|") else ""


def numbered_rows(rows: Iterable[Any]) -> list[tuple[int, dict]]:
    """(spreadsheet row number, row) for every non-blank row: the header is row 1, so the
    first data row is 2. The ONE numbering for every check (review RA12-9: two bases named one
    bad row "row 2" and "row 3")."""
    out = []
    for i, r in enumerate(rows):
        if isinstance(r, dict) and any(str(v if v is not None else "").strip() for v in r.values()):
            out.append((i + 2, r))
    return out


def canonical_columns(rows: list[dict], names: Iterable[str]) -> list[dict]:
    """Rows with each header that matches one of ``names`` (header_key) renamed to that name,
    so stored files use one spelling for the columns the app reads by name."""
    want = {header_key(n): n for n in names}
    out = []
    for r in rows:
        if not isinstance(r, dict):
            out.append(r)
            continue
        fixed: dict = {}
        for k, v in r.items():
            name = want.get(header_key(k), k)
            if name != k and (name in r or name in fixed):
                fixed[k] = v              # the exact header is there too: leave this one as it is
            else:
                fixed[name] = v
        out.append(fixed)
    return out


def sql_name(column: str) -> str:
    """SQL expression comparing a name column the same way (compare with name_key(value))."""
    if not re.fullmatch(r"[a-z_][a-z0-9_.]*", column):
        raise ValueError("column must be a plain identifier")
    return f"replace(lower(regexp_replace(btrim({column}), '\\s+', ' ', 'g')), 'ß', 'ss')"


#: Values that name no particular business area, sub business area, channel or site.
_ANY = {"", "all"}


def row_in_scope(plan: dict, ba: Any, sba: Any = None, channel: Any = None, site: Any = None,
                 channels: Iterable[Any] | None = None) -> bool:
    """Does an uploaded row belong to this plan?

    The row must name the plan's business area (case and spaces ignored). Within it, a blank
    or "All" sub business area / channel / site is business-area-wide data and applies to
    every plan of that business area; a named one must match the plan's. ``channels``: the
    plan's channel names in every accepted spelling (default: its ``channel`` field)."""
    want_ba = name_key(plan.get("business_area"))
    if not want_ba or name_key(ba) != want_ba:
        return False
    s = name_key(sba)
    if s not in _ANY and s != name_key(plan.get("sub_business_area")):
        return False
    c = name_key(channel)
    if c not in _ANY:
        wanted = name_set(channels if channels is not None else str(plan.get("channel") or "").split(","))
        if c not in wanted:
            return False
    t = name_key(site)
    if t not in _ANY and name_key(plan.get("site")) and t != name_key(plan.get("site")):
        return False
    return True


#: What makes two plans the same scope: one plan of record per combination (planning._demote_current).
SCOPE_FIELDS = ("business_area", "sub_business_area", "channel", "location", "site")


def same_scope(a: dict, b: dict) -> bool:
    """Do two plans cover the same scope (business area, sub business area, channel, location,
    site; case and spaces ignored)? A scope has one plan of record."""
    return all(name_key(a.get(f)) == name_key(b.get(f)) for f in SCOPE_FIELDS)
