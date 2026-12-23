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
from collections.abc import Iterable
from typing import Any

_SPACES = re.compile(r"\s+")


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


def stored_by_scope(db: Any, kind: str, keys: list[str]) -> list[Any]:
    """The stored rows for each scope key (same order as ``keys``), or None where there are
    none: the exact key first, else the newest key that matches under scope_norm. A dataset
    that is empty or not a list counts as none (an emptied upload does not hide another).

    Only the matching datasets are fetched: the fallback reads the kind's scope keys (no rows)
    and then the datasets of the matching keys, so a plan never pays for other scopes'
    uploads (review RC11-7)."""
    keys = [k[:600] for k in keys]
    usable = lambda v: isinstance(v, list) and bool(v)  # noqa: E731
    found: dict[str, Any] = {r["scope_key"]: r["rows"] for r in db.all(
        "SELECT scope_key, rows FROM app.datasets WHERE kind = %s AND scope_key = ANY(%s)", (kind, keys))}
    out: list[Any] = [found.get(k) if usable(found.get(k)) else None for k in keys]
    missing = [i for i, v in enumerate(out) if v is None]
    if missing:
        wanted: dict[str, list[int]] = {}
        for i in missing:
            wanted.setdefault(scope_norm(keys[i]), []).append(i)
        matches: dict[str, list[str]] = {}            # norm -> matching keys, newest first
        for row in db.all("SELECT scope_key FROM app.datasets WHERE kind = %s ORDER BY updated_at DESC, scope_key",
                          (kind,)):
            n = scope_norm(row["scope_key"])
            if n in wanted:
                matches.setdefault(n, []).append(row["scope_key"])
        every = sorted({k for ks in matches.values() for k in ks})
        if every:
            rows = {r["scope_key"]: r["rows"] for r in db.all(
                "SELECT scope_key, rows FROM app.datasets WHERE kind = %s AND scope_key = ANY(%s)", (kind, every))}
            for n, idx in wanted.items():
                best = next((rows.get(k) for k in matches.get(n, []) if usable(rows.get(k))), None)
                for i in idx:
                    out[i] = best
    return out


def rows_by_scope(db: Any, kind: str, keys: list[str]) -> list[Any]:
    """The dataset rows stored for each scope key (same order as ``keys``): the exact key
    first, else a key that matches under scope_norm; [] where there is none."""
    return [r if isinstance(r, list) else [] for r in stored_by_scope(db, kind, keys)]


def header_key(name: Any) -> str:
    """A column header as compared: case, spaces and underscores ignored ("Business area",
    "BUSINESS AREA" and "business_area" are one column)."""
    return re.sub(r"[\s_]+", " ", str(name or "")).strip().lower()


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
    return f"lower(regexp_replace(btrim({column}), '\\s+', ' ', 'g'))"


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
