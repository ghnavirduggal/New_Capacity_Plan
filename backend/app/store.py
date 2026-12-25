"""Data access helpers (all queries run under the caller's RLS context)."""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import re
from typing import Any, Callable, Iterable

from fastapi import HTTPException

from .calc.util import week_shift
from .db import Db, jsonb
from .scope import datasets_by_key, name_key, name_set, scope_index, scope_norm, sql_name

# ---------------------------------------------------------------------------
# JSON hygiene
# ---------------------------------------------------------------------------

MAX_ROWS = 200_000


def clean(value: Any) -> Any:
    """Make values JSON-safe (no NaN/inf, dates as ISO strings)."""
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if hasattr(value, "item"):  # numpy scalar
        try:
            return clean(value.item())
        except Exception:
            return str(value)
    return value


def as_rows(rows: Any, limit: int = MAX_ROWS) -> list[dict]:
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise HTTPException(422, "rows must be a list of objects")
    if len(rows) > limit:
        raise HTTPException(413, f"Too many rows (max {limit})")
    out = []
    for r in rows:
        if not isinstance(r, dict):
            raise HTTPException(422, "rows must be a list of objects")
        # A cell is text, a number, true/false or blank (RA9-4: one list or object in a roster
        # or class row made the plan's Excel export fail for everyone).
        for k, v in r.items():
            if isinstance(v, (dict, list, tuple)):
                raise HTTPException(422, f"Column {str(k)[:60]!r}: a cell must be text or a number, not a list or object.")
        # Control characters are never stored in table rows either (RA6-7); tabs and line
        # breaks in values are kept.
        out.append({_CONTROL_ALL.sub("", str(k))[:200]: (_CONTROL.sub("", v) if isinstance(v, str) else v)
                    for k, v in ((k, clean(v)) for k, v in r.items())})
    return out


# Control characters are never stored (review RA5-4: a carriage return in a plan name broke
# e-mail delivery). Free text keeps tabs and line breaks; names and scope fields are one line.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")
_CONTROL_ALL = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]+")


def text(value: Any, max_len: int = 200) -> str:
    return _CONTROL.sub(" ", str(value or "")).strip()[:max_len]


def line(value: Any, max_len: int = 200) -> str:
    """Single-line text: every control character (line breaks included) becomes a space."""
    return " ".join(_CONTROL_ALL.sub(" ", str(value or "")).split())[:max_len]


def name_text(value: Any, field: str = "name", max_len: int = 200) -> str:
    """Like text(), but refuses (422) anything that is not a string or a number, so a
    list/dict/bool is not stored as its Python repr (e.g. a plan named "[None]")."""
    if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float))):
        raise HTTPException(422, f"{field} must be text")
    return line(value, max_len)


def list_param(payload: dict, key: str, item_types: tuple = (str,)) -> list:
    """payload[key] as a list (missing/null -> []); 422 unless it is a list whose
    items are all of item_types (bools are never accepted as numbers)."""
    v = payload.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        raise HTTPException(422, f"{key} must be a list")
    for x in v:
        if isinstance(x, bool) and bool not in item_types or not isinstance(x, item_types):
            names = " or ".join("text" if t is str else "an object" if t is dict else t.__name__ for t in item_types)
            raise HTTPException(422, f"{key} must be a list of {names}")
    return v


# ---------------------------------------------------------------------------
# Scope keys
# ---------------------------------------------------------------------------

def scope_key(ba: Any = "", sba: Any = "", channel: Any = "", site: Any = "") -> str:
    parts = [text(ba), text(sba), text(channel), text(site)]
    while parts and not parts[-1]:
        parts.pop()
    key = "|".join(parts)
    return key or "global"


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------

KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,60}$")


def _kind(kind: str) -> str:
    if not KIND_RE.match(kind or ""):
        raise HTTPException(422, "invalid dataset kind")
    return kind


def stored_scope_key(db: Db, kind: str, scope: str) -> str:
    """The key a dataset is stored under for this scope (review RC7-5). Scope names match
    ignoring case and spaces, so "retail|cards|voice" is the same scope as
    "Retail|Cards|Voice": reads and writes both use the spelling already stored, instead of
    a save under another spelling creating a second, parallel scope that plans never read.
    A scope with nothing stored yet keeps the caller's spelling (outer spaces trimmed)."""
    scope = scope[:600]
    if db.one("SELECT 1 AS x FROM app.datasets WHERE kind=%s AND scope_key=%s", (_kind(kind), scope)):
        return scope
    want = scope_norm(scope)
    for row in db.all("SELECT scope_key FROM app.datasets WHERE kind=%s ORDER BY updated_at DESC", (_kind(kind),)):
        if scope_norm(row["scope_key"]) == want:
            return row["scope_key"]
    tidy = "|".join(" ".join(p.split()) for p in scope.split("|"))
    return tidy if name_key(tidy) else scope


def _ds_row(db: Db, kind: str, scope: str, cols: str = "rows") -> dict | None:
    row = db.one(f"SELECT {cols} FROM app.datasets WHERE kind=%s AND scope_key=%s", (_kind(kind), scope[:600]))  # nosec B608 - fixed column lists
    if row is None:
        key = stored_scope_key(db, kind, scope)
        if key != scope[:600]:
            row = db.one(f"SELECT {cols} FROM app.datasets WHERE kind=%s AND scope_key=%s", (_kind(kind), key))  # nosec B608
    return row


def _ds_rows(db: Db, kind: str, scope: str) -> Any:
    """What is stored for a scope: under its exact key, else the newest matching one (even when empty)."""
    key = scope[:600]
    keys = scope_index(db, _kind(kind)).get(scope_norm(key), [])
    key = key if key in keys else next(iter(keys), None)
    return datasets_by_key(db, kind, [key]).get(key) if key is not None else None


def ds_get(db: Db, kind: str, scope: str = "global") -> list[dict]:
    rows = _ds_rows(db, kind, scope)
    return rows if isinstance(rows, list) else []


def ds_get_obj(db: Db, kind: str) -> dict:
    rows = _ds_rows(db, kind, "global")
    return rows if isinstance(rows, dict) else {}


def ds_meta(db: Db, kind: str, scope: str = "global") -> dict | None:
    return _ds_row(db, kind, scope, "meta, updated_at, updated_by")


def lock_scope(db: Db, kind: str, scope: str) -> None:
    """Call before reading what a save will merge into and write back whole: the second of two
    saves of one dataset waits, then reads the first's rows instead of overwriting them
    (READ COMMITTED: each statement sees what committed before it). Held until the request ends."""
    key = hashlib.sha256(f"{kind}|{db.tenant_id}|{scope_norm(scope[:600])}".encode()).digest()[:8]
    db.one("SELECT pg_advisory_xact_lock(%s)", (int.from_bytes(key, "big", signed=True),))


TENANT_WIDE_WRITE_MSG = ("Only a system administrator can change organisation-wide data (shift schedule, headcount, "
                         "new-hire register, global or location settings and holidays, organisation-wide uploads).")


def check_dataset_write(db: Db, kind: str, scope: str) -> None:
    """Same rule as the RLS policy (migrations 004/005), checked first for a clear 403:
    tenant-wide data needs a tenant admin; business-area data needs the kind's
    write role in that business area."""
    chk = db.one("SELECT app.can_write_dataset(%s, %s) AS ok, app.dataset_ba(%s) AS ba, app.dataset_write_role(%s) AS role",
                 (_kind(kind), scope[:600], scope[:600], _kind(kind)))
    if chk and not chk["ok"]:
        if chk["ba"]:
            who = "admin" if chk["role"] == "capacity.admin" else "planner"
            raise HTTPException(403, f"You need {who} rights in business area '{chk['ba']}' to change this data.")
        raise HTTPException(403, TENANT_WIDE_WRITE_MSG)


def ds_put(db: Db, kind: str, scope: str, rows: Any, meta: dict | None = None) -> None:
    scope = stored_scope_key(db, kind, scope)   # one row per scope, whatever the spelling (RC7-5)
    check_dataset_write(db, kind, scope)
    db.run(
        "INSERT INTO app.datasets (kind, scope_key, rows, meta) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (tenant_id, kind, scope_key) DO UPDATE SET rows = EXCLUDED.rows, meta = EXCLUDED.meta",
        (_kind(kind), scope, jsonb(clean(rows)), jsonb(clean(meta or {}))),
    )


def ds_scopes(db: Db, kind: str) -> list[dict]:
    return db.all(
        "SELECT scope_key, rows, meta, updated_at FROM app.datasets WHERE kind=%s ORDER BY scope_key",
        (_kind(kind),),
    )


def ds_scope_keys(db: Db, kind: str) -> list[str]:
    return [r["scope_key"] for r in db.all("SELECT scope_key FROM app.datasets WHERE kind=%s", (_kind(kind),))]


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------

PLAN_COLUMNS = (
    "id, business_area, sub_business_area, channel, location, site, org, business_entity, plan_name,"
    " plan_type, start_week, end_week, ft_weekly_hours, pt_weekly_hours, status, is_current, meta,"
    " created_by, updated_by, created_at, updated_at"
)

PLAN_TYPES = (
    "Volume Based",
    "Billable Hours Based",
    "FTE Based",
    "FTE Based Billable Transaction",
    "FTE Demand Based",
)


def _plan_out(row: dict, names: dict[str, str] | None = None) -> dict:
    meta = row.get("meta") or {}
    out = {k: clean(v) for k, v in row.items() if k != "meta"}
    out["ft_weekly_hours"] = float(row["ft_weekly_hours"])
    out["pt_weekly_hours"] = float(row["pt_weekly_hours"])
    out["segment"] = meta.get("segment", "")
    out["dimensions"] = meta.get("dimensions", {})
    out["tags"] = meta.get("tags", [])
    out["hierarchy_json"] = meta.get("hierarchy", {})
    out["meta"] = meta
    names = names or {}
    out["owner"] = names.get(str(row.get("created_by")), "")
    out["created_by"] = names.get(str(row.get("created_by")), "")
    out["updated_by"] = names.get(str(row.get("updated_by")), "") if row.get("updated_by") else ""
    out["created_by_id"] = str(row.get("created_by") or "")
    out["vertical"] = row.get("business_area")
    return out


COLLEAGUE = "A colleague"


def person(display_name: Any, idp_name: Any, email: Any = "", show_email: bool = False) -> dict:
    """How a colleague (app user) is named on screen (round-3 review RA-9).

    The name they chose in their profile, else the name from the identity provider;
    never their e-mail unless ``show_email`` (planners/admins of the plan), else
    "A colleague". ``renamed`` is set when the chosen name differs from the identity
    provider's, which is then given in ``idp_name`` (shown as a tooltip)."""
    disp, idp = str(display_name or "").strip(), str(idp_name or "").strip()
    name = disp or idp or (str(email or "").strip() if show_email else "") or COLLEAGUE
    renamed = bool(disp and idp and disp != idp)
    return {"name": name, "renamed": renamed, "idp_name": idp if renamed else ""}


def people(db: Db, ids: Iterable[Any], show_email: bool = False) -> dict[str, dict]:
    """user id -> person() for app users visible to the caller."""
    ids = sorted({str(i) for i in ids if i and re.fullmatch(r"[0-9a-fA-F-]{36}", str(i))})
    if not ids:
        return {}
    rows = db.all("SELECT id::text AS id, display_name, idp_name, email FROM app.users WHERE id = ANY(%s::uuid[])", (ids,))
    return {r["id"]: person(r["display_name"], r["idp_name"], r["email"], show_email) for r in rows}


def user_names(db: Db, ids: Iterable[Any]) -> dict[str, str]:
    return {k: v["name"] for k, v in people(db, ids).items()}


def week_starts(db: Db) -> dict[str, list[dict]]:
    """The week start of each business area that set one (spec 0011): [{day: 0 (Monday) to 6, at}],
    oldest first, by the area's name_key."""
    return {name_key(r["scope_key"]): r["rows"] for r in db.all("SELECT scope_key, rows FROM app.datasets WHERE kind = 'week_start'")}


def week_shifts(db: Db) -> Callable[[Any], int]:
    """``shift(business area)``: calc.util.week_shift for its weeks today."""
    starts = week_starts(db)
    return lambda ba: week_shift({"week_start": (starts.get(name_key(ba)) or [{"day": 0}])[-1]["day"]})


def plans_out(db: Db, rows: list[dict]) -> list[dict]:
    names = user_names(db, [r.get("created_by") for r in rows] + [r.get("updated_by") for r in rows])
    starts = week_starts(db) if rows else {}
    out = []
    for r in rows:
        given = starts.get(name_key(r.get("business_area")), [])
        if r.get("status") == "history":       # locked: its saved weeks are those of its day
            given = [s for s in given if dt.datetime.fromisoformat(s["at"]) <= r["updated_at"]]
        out.append({**_plan_out(r, names), "week_start": given[-1]["day"] if given else 0})
    return out


def get_plan(db: Db, plan_id: Any) -> dict:
    try:
        pid = int(plan_id)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, "plan_id must be an integer") from None
    # PLAN_COLUMNS is a module constant; the id is a bound parameter.
    row = db.one(f"SELECT {PLAN_COLUMNS} FROM app.plans WHERE id=%s AND deleted_at IS NULL", (pid,))  # nosec B608
    if not row:
        # Same answer whether it does not exist or is not visible to the caller.
        raise HTTPException(404, "Plan not found")
    return plans_out(db, [row])[0]


def list_plans(
    db: Db,
    ba: str | None = None,
    sba: str | None = None,
    channel: str | None = None,
    location: str | None = None,
    site: str | None = None,
    status: str | None = None,
) -> list[dict]:
    where = ["deleted_at IS NULL"]
    params: list[Any] = []
    for col, val in (("business_area", ba), ("sub_business_area", sba), ("location", location), ("site", site)):
        if val:
            where.append(f"{sql_name(col)} = %s")
            params.append(name_key(text(val)))
    if channel:
        # Every channel asked for is one of the plan's, names compared whole.
        where.append(f"regexp_split_to_array({sql_name('channel')}, ' ?, ?') @> %s::text[]")
        params.append(sorted(name_set(text(channel).split(","))))
    status_l = (status or "").strip().lower()
    if status_l == "current":
        # The plan of record per scope only: shared outputs (roll-ups, dashboards, alerts,
        # rebalancing, the optimiser, PDFs) never add up Save-As alternatives (review RB6-10).
        where.append("status = 'current'")
    elif status_l == "active":
        # The Planning Workspace "Active" tab: current plans and their alternatives/drafts.
        where.append("status IN ('current', 'draft')")  # guard: active plans (workspace listing)
    elif status_l == "history":
        where.append("status = 'history'")
    # Only hard-coded column names/operators enter the SQL text; every value is a
    # bound parameter.
    rows = db.all(
        f"SELECT {PLAN_COLUMNS} FROM app.plans WHERE {' AND '.join(where)} ORDER BY updated_at DESC",  # nosec B608
        tuple(params),
    )
    return plans_out(db, rows)


def plans_of_record(db: Db, **filters: Any) -> list[dict]:
    """The current plan of each scope (never a Save-As alternative): what every total,
    roll-up, dashboard, alert and optimiser run adds up (review RB6-10). Filters as
    list_plans (ba, sba, channel, location, site)."""
    return list_plans(db, status="current", **filters)


def load_table(db: Db, plan_id: int, name: str) -> Any:
    row = db.one("SELECT rows FROM app.plan_tables WHERE plan_id=%s AND name=%s", (int(plan_id), name))
    return row["rows"] if row else []


def _table_name(name: str) -> str:
    if not re.match(r"^[a-z][a-z0-9_:-]{0,80}$", name or ""):
        raise HTTPException(422, "invalid table name")
    return name


def save_table(db: Db, plan_id: int, name: str, rows: Any) -> None:
    db.run(
        "INSERT INTO app.plan_tables (plan_id, name, rows) VALUES (%s, %s, %s)"
        " ON CONFLICT (plan_id, name) DO UPDATE SET rows = EXCLUDED.rows",
        (int(plan_id), _table_name(name), jsonb(clean(rows))),
    )


def save_snapshot_table(db: Db, plan_id: int, name: str, rows: Any) -> None:
    """A calculated snapshot (what Plan Detail last showed): written only when it differs
    from the stored one. Opening a plan used to rewrite every snapshot table, and the
    audit trigger logged each write, on every view (performance pass)."""
    db.run(
        "INSERT INTO app.plan_tables (plan_id, name, rows) VALUES (%s, %s, %s)"
        " ON CONFLICT (plan_id, name) DO UPDATE SET rows = EXCLUDED.rows"
        " WHERE app.plan_tables.rows IS DISTINCT FROM EXCLUDED.rows",
        (int(plan_id), _table_name(name), jsonb(clean(rows))),
    )


_VERSION_SQL = ("SELECT updated_at::text AS at, updated_by,"
                " to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS at_utc"
                " FROM app.plan_tables WHERE plan_id=%s AND name=%s")
_VERSION_SQL_LOCK = _VERSION_SQL + " FOR UPDATE"


def table_version(db: Db, plan_id: int, name: str, lock: bool = False) -> tuple[str, dict | None]:
    """Optimistic-concurrency token of a stored plan table ("" while it has never been saved)
    and who saved it last, when (review RC5-5). ``lock`` holds the row until the transaction
    ends, so two saves of the same table cannot both pass the check."""
    row = db.one(_VERSION_SQL_LOCK if lock else _VERSION_SQL, (int(plan_id), name))
    if not row:
        return "", None
    return hashlib.sha256(row["at"].encode()).hexdigest()[:16], row


def append_table_row(db: Db, plan_id: int, name: str, row: dict) -> None:
    """Add one row to a list table in a single statement, so concurrent appends never
    overwrite each other (notes, bulk-upload log)."""
    db.run(
        "INSERT INTO app.plan_tables (plan_id, name, rows) VALUES (%s, %s, %s)"
        " ON CONFLICT (plan_id, name) DO UPDATE SET rows ="
        " CASE WHEN jsonb_typeof(app.plan_tables.rows) = 'array' THEN app.plan_tables.rows ELSE '[]'::jsonb END"
        " || EXCLUDED.rows",
        (int(plan_id), _table_name(name), jsonb([clean(row)])),
    )
