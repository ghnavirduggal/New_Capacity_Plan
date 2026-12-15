"""One rule for matching business areas, sub business areas, channels, sites, locations
and the scope keys built from them ("Retail|Cards|Voice|Glasgow").

Product rule: business-area matching ignores case and spaces. Earlier code compared names
in a dozen different ways (``.lower()``, ``.strip().lower()``, exact ``ds_get`` keys), so
one place matched "Retail " or "RETAIL|cards" and another silently did not (review RB6-6:
holidays under a lower-case scope were ignored while settings under the same key applied).
Everything that compares scope names goes through here; tests/test_guards.py keeps it so.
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


def rows_by_scope(db: Any, kind: str, keys: list[str]) -> list[Any]:
    """The dataset rows stored for each scope key (same order as ``keys``): the exact key
    first, else a key that matches under scope_norm. One query for all fallbacks."""
    from .store import ds_get

    out: list[Any] = [ds_get(db, kind, k) for k in keys]
    if not all(out):
        wanted = {scope_norm(k): i for i, k in enumerate(keys)}
        for row in db.all("SELECT scope_key, rows FROM app.datasets WHERE kind = %s", (kind,)):
            i = wanted.get(scope_norm(row["scope_key"]))
            if i is not None and not out[i] and isinstance(row["rows"], list):
                out[i] = row["rows"]
    return out


def sql_name(column: str) -> str:
    """SQL expression comparing a name column the same way (compare with name_key(value))."""
    if not re.fullmatch(r"[a-z_][a-z0-9_.]*", column):
        raise ValueError("column must be a plain identifier")
    return f"lower(regexp_replace(btrim({column}), '\\s+', ' ', 'g'))"
