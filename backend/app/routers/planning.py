"""Planning workspace and plan-detail API.

Authorisation layers on every endpoint:
  1. JWT verified + coarse role gate (viewer to read, planner to write).
  2. The plan is fetched inside the caller's RLS context; plans in other
     tenants or business areas the caller lacks are simply "not found".
  3. Writes are re-checked by PostgreSQL policies (business-area planner,
     history-plan lock, creator/admin-only delete).
"""

from __future__ import annotations

import bisect
import copy
import datetime as dt
import io
import json
import logging
import math
import random
import re
import statistics
import uuid
from dataclasses import replace
from collections import defaultdict
from typing import Any, Callable

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from .. import dq, notify
from .. import feeds as feeds_mod
from ..access import access, mask_row, planner_areas, tenant_visible_columns
from ..api_route import GuardedRoute
from ..calc import engine, grain_edit
from ..calc.cache import Busy, TooMany, analysis_lane, cached_compute as compute, fingerprint as cache_fingerprint
from ..calc.periods import forward_start, shortfall_stats
from ..calc import roles as role_rules
from ..calc.engine import INPUT_METRICS
from ..calc.hours import open_days
from ..calc.cost import COST_ROWS, close_gap, to_reporting
from ..calc.lending import lending_group
from ..calc.loader import hiring_actuals_for, load_inputs, make_settings_resolver, plan_settings_keys, read_ahead
from ..calc.supply_model import ExistingClass, HiringLimits, class_phase_defaults, solve_hiring
from ..calc import version as engine_version
from ..calc.util import AmbiguousNumber, canon_channel, class_dropped, localize_dates, parse_user_number, pick, plan_channels, to_date, to_float, given_week, week_name, week_shift
from ..downloads import content_disposition
from ..erlang import TooManyAgents
from ..db import Db, get_db, jsonb
from ..history import plan_changes, row_changes, rows_summary
from ..security import _ROLE_RANK, ROLE_ADMIN, ROLE_PLANNER, require_role
from .cost import can_see_costs, can_see_costs_for
from ..scope import SCOPE_FIELDS, name_key, name_set, same_name, same_scope, scope_norm, sql_name
from ..store import (
    append_table_row,
    save_snapshot_table,
    table_version,
    COLLEAGUE,
    people,
    person,
    PLAN_TYPES,
    as_rows,
    clean,
    line,
    ds_get,
    ds_put,
    ds_scopes,
    get_plan,
    list_param,
    list_plans,
    load_table,
    name_text,
    save_table,
    text,
    user_names,
    week_shifts,
)

router = APIRouter(route_class=GuardedRoute)
planner = require_role(ROLE_PLANNER)
log = logging.getLogger("capacity.planning")

GRID_KEYS = ["fw", "hc", "attr", "shr", "train", "ratio", "seat", "bva", "nh"]
NON_GRAIN = {"emp", "bulk_files", "notes", "nh_classes"}


def _pid(payload: dict) -> int:
    pid = payload.get("plan_id") or payload.get("id")
    try:
        return int(pid)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, "plan_id is required") from None


def _suffix(grain: str, interval_date: str | None, plan: dict) -> str:
    if grain in ("", "week"):
        return ""
    if grain == "interval":
        d = to_date(interval_date) or engine.Span.of(plan).days[0]   # the day the engine shows
        return f"_interval_{d.isoformat()}"
    return f"_{grain}"


def _norm_grain(g: Any) -> str:
    g = str(g or "week").lower()
    return {"w": "week", "d": "day", "m": "month"}.get(g, g if g in ("week", "day", "month", "interval") else "week")


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------

@router.get("/api/planning/plan")
def get_plans(plan_id: int | None = None, ba: str | None = None, sba: str | None = None, channel: str | None = None,
              location: str | None = None, site: str | None = None, status: str | None = None,
              db: Db = Depends(get_db, scope="function")) -> dict:
    if plan_id:
        # Can this caller change the plan? The RLS rule itself, so the page never offers edits
        # the save refuses (RC11-3: viewers and recruiters got a fully editable plan).
        return {"plan": {**get_plan(db, plan_id), "can_edit": _can_write_plan(db, int(plan_id))}}
    return {"plans": list_plans(db, ba, sba, channel, location, site, status)}


def _gap_next_weeks(upper: Any, today: dt.date, weeks: int = 4, shift: int = 0) -> dict:
    """Average FTE Over/Under and FTE Required over the next few weeks, from a saved
    week-grain summary grid (no recompute)."""
    rows = upper if isinstance(upper, list) else []
    def series(metrics: tuple[str, ...]) -> dict[str, float]:
        # First metric the plan type has (Volume plans report "... vs MTP" / "... @ Forecast Volume").
        for metric in metrics:
            r = next((x for x in rows if isinstance(x, dict) and x.get("metric") == metric), None)
            if r:
                return {k: float(v) for k, v in r.items() if k != "metric" and isinstance(v, (int, float))}
        return {}
    gap, req = series(CARD_OVER_METRICS), series(CARD_REQ_METRICS)
    start = week_name(today, shift).isoformat()
    keys = sorted(k for k in gap if k >= start)[:weeks] or sorted(gap)[-weeks:]
    if not keys:
        return {"gap": None, "required": None, "weeks": 0, "worst": None, "weeks_short": 0, "short": False}  # guard: forward (no weeks)
    # Week by week (review RB5-11): a surplus in a later week cannot cover a short week, so
    # "short" means ANY of these weeks is short; the net average alone hid -8, -8, +9, +9.
    short_keys = [k for k in keys if gap[k] < -SHORT_TOLERANCE_FTE]
    # Not rounded here (6 decimals only drop float noise): the page rounds once, as Excel does.
    return {"gap": round(sum(gap[k] for k in keys) / len(keys), 6),
            "required": round(sum(req.get(k, 0.0) for k in keys) / len(keys), 6) if req else None,
            "weeks": len(keys), "from": keys[0], "to": keys[-1],
            "worst": round(min(gap[k] for k in keys), 6), "weeks_short": len(short_keys), "short": bool(short_keys)}  # guard: forward (next weeks from this Monday)


SHORT_TOLERANCE_FTE = 0.05   # a week shows as short from -0.1 FTE (one decimal) on


def _parse_ts(v: Any) -> dt.datetime | None:
    try:
        at = dt.datetime.fromisoformat(str(v)) if v else None
    except ValueError:
        return None
    return at.replace(tzinfo=dt.timezone.utc) if at and at.tzinfo is None else at


WORKSPACE_REFRESH_LIMIT = 20


@router.post("/api/planning/workspace-refresh")
def workspace_refresh(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Bring the stale cards the Workspace shows as updating up to date (RC9-11), at most 20 per
    call. A card whose inputs did not change is only re-stamped; one whose inputs changed is
    recalculated. Each plan is committed on its own (RA10-6), so a colleague opening a plan
    never waits for the rest of the batch. Plans the caller cannot write, History plans and plans
    needing more agents than the calculation allows are skipped and returned as such (RC10-1)."""
    ids = [int(x) for x in list_param(payload, "plan_ids", (int,))][:WORKSPACE_REFRESH_LIMIT]
    started = _now(db)
    done: list[int] = []
    skipped: list[int] = []
    for pid in ids:
        plan = get_plan(db, int(pid))
        if plan.get("status") == "history" or not _can_write_plan(db, int(pid)):
            skipped.append(int(pid))
            continue
        # Another tab or colleague brought this card up to date after this request began
        # (RC11-8): nothing to do, and no second write.
        meta = load_table(db, int(pid), "snapshot_meta")
        meta_at = _parse_ts(meta.get("at")) if isinstance(meta, dict) else None   # as datetimes, not text (review on #129)
        if meta_at is not None and meta_at.tzinfo is None:
            meta_at = meta_at.replace(tzinfo=dt.timezone.utc)
        if meta_at is not None and meta_at >= started:
            done.append(int(pid))
            continue
        try:
            current_snapshot(db, plan, "upper", restamp=True)
        except TooManyAgents:       # opening the plan says why; the other cards still refresh (B21-10)
            skipped.append(int(pid))
            continue
        db.commit_and_release()
        done.append(int(pid))
    return {"refreshed": len(done), "refreshed_ids": done, "skipped": skipped}


@router.get("/api/planning/workspace-summary")
def workspace_summary(status: str | None = "current", db: Db = Depends(get_db, scope="function")) -> dict:
    """Card data for the Planning Workspace: per plan approval state and the FTE gap
    over the next 4 weeks (from the last saved calculation), plus per business area
    counts. Read-only; plans never calculated show no gap."""
    plans = list_plans(db, status=status)
    ids = [int(p["id"]) for p in plans]
    saved: dict[tuple[int, str], Any] = {}
    changed: dict[int, Any] = {}
    writable: set[int] = set()
    if ids:
        for r in db.all("SELECT plan_id, name, rows FROM app.plan_tables WHERE plan_id = ANY(%s)"
                        " AND name IN ('upper', 'approval', 'snapshot_meta')", (ids,)):
            saved[(int(r["plan_id"]), r["name"])] = r["rows"]
        # When anything a card depends on last changed (RC9-11): shared data and settings, the
        # plan itself, its own input tables. A card computed before that is shown as updating.
        shared = db.one("SELECT greatest((SELECT max(updated_at) FROM app.datasets), (SELECT max(updated_at) FROM app.cost_settings),"
                        " (SELECT max(updated_at) FROM app.hiring_actuals)) AS at")["at"]
        for r in db.all("SELECT p.id, greatest(p.updated_at, max(t.updated_at)) AS at FROM app.plans p"
                        " LEFT JOIN app.plan_tables t ON t.plan_id = p.id AND NOT (t.name = ANY(%s) OR t.name ~ %s)"
                        " AND NOT t.name = ANY(%s)"
                        " WHERE p.id = ANY(%s) GROUP BY p.id, p.updated_at",
                        (list(_SNAPSHOT_TABLE_NAMES), _SNAPSHOT_SUFFIXED, list(_NON_INPUT_TABLES), ids)):
            changed[int(r["id"])] = max((x for x in (r["at"], shared) if x is not None), default=None)
        writable = {int(r["id"]) for r in db.all("SELECT id FROM unnest(%s::bigint[]) AS id"
                                                 " WHERE app.can_access_plan(id, 'capacity.planner')", (ids,))}
    today = dt.date.today()
    out: dict[str, dict] = {}
    by_ba: dict[str, dict] = {}
    for p in plans:
        pid = int(p["id"])
        appr = saved.get((pid, "approval")) or {}
        g = _gap_next_weeks(saved.get((pid, "upper")), today, shift=week_shift(p))
        st = str(appr.get("status") or "draft") if isinstance(appr, dict) else "draft"
        meta = saved.get((pid, "snapshot_meta"))
        meta = meta if isinstance(meta, dict) else {}
        at = _parse_ts(meta.get("at"))
        key_parts = str(meta.get("key") or "").split("|")[1:3]
        # History plans are locked: their frozen numbers are never "updating" (RC10-1).
        stale = p.get("status") != "history" and (
            not at or (changed.get(pid) is not None and changed[pid] > at)
            or key_parts != [engine.TODAY().isoformat(), ENGINE_VERSION])
        # "refreshable": this caller may recalculate the card (planners); a viewer's stale card
        # says when it was calculated instead of "updating".
        out[str(pid)] = {"approval": st, **g, "stale": bool(stale), "computed_at": meta.get("at"),
                         "refreshable": pid in writable and p.get("status") != "history",
                         # The area on screen is refreshed first (RC11-8).
                         "business_area": text(p.get("business_area")) or ""}
        ba = text(p.get("business_area")) or "Unassigned"
        b = by_ba.setdefault(ba, {"plans": 0, "short": 0, "pending": 0})
        b["plans"] += 1
        # The red dot counts plans of record only (RC10-4): an alternative is another version
        # of the same scope. Pending approval stays for every plan: it is a real action.
        b["short"] += 1 if g["short"] and p.get("status") == "current" else 0
        b["pending"] += 1 if st == "submitted" else 0
    return {"plans": out, "business_areas": by_ba, "as_of": today.isoformat()}


@router.get("/api/planning/business-areas")
def business_areas(status: str | None = "current", db: Db = Depends(get_db, scope="function"), for_: str | None = Query(None, alias="for")) -> dict:
    """Business areas with plans the caller can see; ``for=costs`` keeps only those whose
    costs the caller may see (planners and admins: the cost optimiser's list)."""
    bas = sorted({p["business_area"] for p in list_plans(db, status=status) if p.get("business_area")})
    if for_ == "costs":
        bas = [b for b in bas if can_see_costs(db, b)]
    else:       # the caller's own areas too: an empty one is where the first plan is made (spec 0006)
        known = name_set(bas)
        bas = sorted([*bas, *(b for b in planner_areas(db.principal) if name_key(b) not in known)])
    return {"business_areas": bas}


_SAME_SCOPE_SQL = " AND ".join(f"{sql_name(f)}=%s" for f in SCOPE_FIELDS)   # with _scope_params


def _scope_params(scope: tuple) -> tuple:
    return tuple(name_key(v) for v in scope)


def _demote_current(db: Db, scope: tuple, keep_id: int | None = None) -> None:
    """Same scope can't have two current plans: demote the other one(s) to history."""
    db.run(
        "UPDATE app.plans SET status='history', is_current=false WHERE deleted_at IS NULL AND status='current'"
        f" AND {_SAME_SCOPE_SQL} AND id IS DISTINCT FROM %s",  # nosec B608 - fixed columns
        (*_scope_params(scope), keep_id),
    )


KNOWN_CHANNELS = ("Voice", "Chat", "Back Office", "Outbound", "Blended")


def _plan_hours(data: dict) -> tuple[float, float]:
    """Full- and part-time weekly hours (RC10-10): a blank or 0 used to become 40 silently, and
    81-200 h reached the user as "The data conflicts with existing records". The defaults
    apply only when the field is not sent; part-time cannot exceed full-time."""
    out = []
    for key, label, default in (("ft_weekly_hours", "Full-time weekly hours", 40.0), ("pt_weekly_hours", "Part-time weekly hours", 20.0)):
        if key not in data:
            out.append(default)
            continue
        v = to_float(data.get(key))
        if v is None or not (0 < v <= 80):
            raise HTTPException(422, f"{label} must be a number above 0 and at most 80")
        out.append(float(v))
    if out[1] > out[0]:
        raise HTTPException(422, "Part-time weekly hours cannot be more than full-time weekly hours")
    return out[0], out[1]


DEFINITION_FIELDS = ("business_area", "sub_business_area", "channel", "location", "site", "org", "business_entity",
                     "plan_name", "plan_type", "start_week", "end_week", "ft_weekly_hours", "pt_weekly_hours")


def _definition(plan: dict) -> tuple:
    """What an edit of the plan record can change (status/current flag excluded: promoting
    a plan to current is not an edit of its content)."""
    return tuple(plan.get(k) for k in DEFINITION_FIELDS) + (repr((plan.get("meta") or {}).get("tags")),)


def _confirm_demote(db: Db, data: dict, scope: tuple, keep_id: int | None = None) -> None:
    """Decision R-19: making a plan current moves the scope's current plan to (locked)
    History, so the caller must confirm it: 409 naming that plan and its owner unless
    the request carries confirm_demote=true."""
    rows = db.all(
        "SELECT id, plan_name, created_by FROM app.plans WHERE deleted_at IS NULL AND status='current'"
        f" AND {_SAME_SCOPE_SQL} AND id IS DISTINCT FROM %s ORDER BY id",  # nosec B608 - fixed columns
        (*_scope_params(scope), keep_id),
    )
    if not rows or data.get("confirm_demote") is True:
        return
    names = user_names(db, [r["created_by"] for r in rows])
    conflicts = [{"id": r["id"], "plan_name": r["plan_name"], "owner": names.get(str(r["created_by"]), "")} for r in rows]
    c = conflicts[0]
    raise HTTPException(409, {
        "code": "current_plan_exists",
        "message": f"'{c['plan_name']}' by {c['owner'] or 'another user'} is the current plan for this scope and will move to "
                   "History (locked) if this plan becomes current. Send confirm_demote to go ahead.",
        "conflicts": conflicts,
    })


MAX_PLAN_WEEKS = 156


def _check_span(start: dt.date, end: dt.date) -> None:
    """Start and end weeks are both included, so a plan has (end - start) / 7 + 1 week
    columns (the default 52-week plan is start + 51 weeks). RC-11."""
    if (end - start).days // 7 + 1 > MAX_PLAN_WEEKS:
        raise HTTPException(422, f"Plans can span at most {MAX_PLAN_WEEKS} weeks")


_SPELLING_FIELDS = {"business_area": "ba", "sub_business_area": "sba", "location": "location", "site": "site"}


def _known_spelling(db: Db, field: str, value: str) -> str:
    """The spelling already used for this name (case and spaces ignored): the most common one
    among plans, else the organisation hierarchy's; a new name keeps the caller's spelling."""
    if field not in _SPELLING_FIELDS or not name_key(value):
        return value
    row = db.one(f"SELECT {field} AS v, count(*) AS n FROM app.plans WHERE deleted_at IS NULL"  # nosec B608 - fixed columns
                 f" AND {sql_name(field)} = %s GROUP BY {field} ORDER BY n DESC, {field} LIMIT 1", (name_key(value),))
    if row and row["v"]:
        return row["v"]
    for h in ds_get(db, "hierarchy", "global"):
        v = h.get(_SPELLING_FIELDS[field]) if isinstance(h, dict) else None
        if v and same_name(v, value):
            return " ".join(str(v).split())
    return value


def _refuse_name_in_use(db: Db, ba: str, name: str, own_id: int | None = None) -> None:
    """Plan names are unique among a business area's active plans (current and alternatives),
    compared like every scope name; the answer suggests a free one. Plans that already share a
    name keep it."""
    used = {name_key(r["plan_name"]) for r in db.all(
        "SELECT plan_name FROM app.plans WHERE deleted_at IS NULL AND status IN ('current','draft')"  # guard: active plans
        f" AND {sql_name('business_area')}=%s AND id IS DISTINCT FROM %s", (name_key(ba), own_id))}  # nosec B608 - fixed column
    if name_key(name) not in used:
        return
    stem, n = re.sub(r" \(\d+\)$", "", name)[:190], 2
    while name_key(f"{stem} ({n})") in used:
        n += 1
    raise HTTPException(409, f"A plan named '{name}' already exists in {ba}. Choose another name, for example '{stem} ({n})'.")


@router.post("/api/planning/plan")
def save_plan(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    data = dict(payload or {})
    ptype = text(data.get("plan_type")) or "Volume Based"
    if ptype not in PLAN_TYPES:
        raise HTTPException(422, f"plan_type must be one of: {', '.join(PLAN_TYPES)}")
    ba = line(data.get("business_area"))
    if not ba:
        raise HTTPException(422, "business_area is required")
    name = name_text(data.get("plan_name"), "plan_name")
    if not name:
        raise HTTPException(422, "plan_name is required")
    start, end = to_date(data.get("start_week")), to_date(data.get("end_week"))
    if not start:
        given = data.get("start_week")
        raise HTTPException(422, "start_week is required" if given in (None, "")
                            else "start_week is not a valid date: write it as yyyy-mm-dd")
    if data.get("end_week") not in (None, "") and not end:
        raise HTTPException(422, "end_week is not a valid date: write it as yyyy-mm-dd")
    end = end or start + dt.timedelta(weeks=51)  # default: a 52-week plan
    shift = week_shifts(db)(ba)
    start, end = given_week(start, shift), given_week(end, shift)
    if end < start:
        raise HTTPException(422, "end_week must be on or after start_week")
    _check_span(start, end)
    channels = data.get("channels") if isinstance(data.get("channels"), list) else None
    if channels is None and isinstance(data.get("channel"), list):
        channels = data.get("channel")
    channel = ", ".join(line(c, 60) for c in channels[:10] if line(c, 60)) if channels else line(data.get("channel"), 400)
    # A channel the calculation does not know would be sized as Back Office without a word
    # (RC10-10): refused, naming the ones it knows.
    unknown = [c for c in re.split(r"[,;]", channel) if c.strip() and canon_channel(c) not in KNOWN_CHANNELS]
    if unknown:
        raise HTTPException(422, f"Unknown channel '{unknown[0].strip()[:40]}': use one of {', '.join(KNOWN_CHANNELS)}")
    ft_h, pt_h = _plan_hours(data)
    is_current = bool(data.get("is_current", True))
    status = "current" if is_current else (text(data.get("status")) or "draft")
    if status not in ("current", "draft"):
        status = "draft"
    meta = {k: data[k] for k in ("tags", "fw_lower_options", "upper_options", "hierarchy_json") if k in data}
    # A scope name already in use keeps its spelling (RC7-5): "retail" for an existing
    # "Retail" business area is stored as "Retail", so pickers and scope keys do not drift.
    ba = _known_spelling(db, "business_area", ba)
    values = (ba, _known_spelling(db, "sub_business_area", line(data.get("sub_business_area"))), channel,
              _known_spelling(db, "location", line(data.get("location"))), _known_spelling(db, "site", line(data.get("site"))),
              line(data.get("org")), line(data.get("business_entity")), name, ptype, start, end,
              ft_h, pt_h,
              status, is_current)
    if data.get("id"):
        existing = get_plan(db, data["id"])
        _require_write(db, int(existing["id"]))
        before = _definition(existing)
        if name_key(name) != name_key(existing["plan_name"]) or name_key(ba) != name_key(existing["business_area"]):
            _refuse_name_in_use(db, ba, name, existing["id"])
        if is_current:
            # Same single-current-per-scope rule as on create (excluding this plan).
            _confirm_demote(db, data, values[:5], existing["id"])
            _demote_current(db, values[:5], existing["id"])
        db.run(
            "UPDATE app.plans SET business_area=%s, sub_business_area=%s, channel=%s, location=%s, site=%s, org=%s,"
            " business_entity=%s, plan_name=%s, plan_type=%s, start_week=%s, end_week=%s, ft_weekly_hours=%s,"
            " pt_weekly_hours=%s, status=%s, is_current=%s, meta = meta || %s WHERE id=%s",
            (*values, jsonb(clean(meta)), existing["id"]),
        )
        pid = existing["id"]
        action = "updated plan"
        after = get_plan(db, pid)
        history = {"changes": plan_changes(existing, after)}
        if _definition(after) != before:
            _reopen_if_signed_off(db, pid, "plan details")
    else:
        # Same scope can't have two current plans: demote the old one to history.
        _refuse_name_in_use(db, ba, name)
        if is_current:
            _confirm_demote(db, data, values[:5])
            _demote_current(db, values[:5])
        pid = db.one(
            "INSERT INTO app.plans (business_area, sub_business_area, channel, location, site, org, business_entity, plan_name,"
            " plan_type, start_week, end_week, ft_weekly_hours, pt_weekly_hours, status, is_current, meta, created_by)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, app.current_user_id()) RETURNING id",
            (*values, jsonb(clean(meta))),
        )["id"]
        action = "created plan"
        history = {"created": True}
    db.activity(f"{action} '{name}'", "plan", pid, history)
    return {"status": "saved", "id": pid}


# Activity actors that are not people (RA12-3): shown by kind, without the key or feed name,
# to everyone but tenant admins.
MACHINE_ACTORS = {feeds_mod.KEY_ISSUER: "API key", feeds_mod.FEED_ISSUER: "Data feed"}


@router.post("/api/planning/plan/delete")
def delete_plan(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    ok = db.one("SELECT app.soft_delete_plan(%s) AS ok", (pid,))["ok"]
    if not ok:
        raise HTTPException(404, "Plan not found")
    # Scoped to the plan's business area (RA12-3: every viewer saw another area's deletions).
    db.activity("deleted plan", "plan", None, {"plan_id": pid, "scope": plan.get("business_area") or "admin"})
    return {"status": "deleted", "id": pid}


@router.get("/api/planning/plan/scope-options")
def scope_options(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    """Other plans to switch to or compare with: every plan in the same business
    area, closest scope first (same sub-area, channel, site), newest within that."""
    plan = get_plan(db, plan_id)
    rows = [p for p in list_plans(db, plan["business_area"]) if p["id"] != plan_id]

    def same(col: str, p: dict) -> bool:
        return same_name(p.get(col), plan.get(col))

    rows.sort(key=lambda p: (not same("sub_business_area", p), not same("channel", p), not same("site", p)))
    out = []
    for p in rows:
        where = " · ".join(x for x in (text(p.get("sub_business_area")), text(p.get("channel")), text(p.get("site"))) if x)
        out.append({
            "id": p["id"], "plan_name": p["plan_name"], "status": p["status"], "is_current": p["is_current"],
            "scope": where, "same_scope": same("sub_business_area", p) and same("channel", p) and same("site", p),
            "label": f"{p['plan_name']} ({where}; {p['status']})" if where else f"{p['plan_name']} ({p['status']})",
        })
    return {"options": out}


@router.post("/api/planning/plan/save-as")
def save_as(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    name = name_text(payload.get("name"))
    if not name:
        raise HTTPException(422, "name is required")
    src = get_plan(db, pid)
    _refuse_name_in_use(db, src["business_area"], name)
    new_id = db.one(
        "INSERT INTO app.plans (business_area, sub_business_area, channel, location, site, org, business_entity, plan_name,"
        " plan_type, start_week, end_week, ft_weekly_hours, pt_weekly_hours, status, is_current, meta, created_by)"
        " SELECT business_area, sub_business_area, channel, location, site, org, business_entity, %s, plan_type, start_week,"
        " end_week, ft_weekly_hours, pt_weekly_hours, 'draft', false, meta, app.current_user_id() FROM app.plans WHERE id=%s"
        " RETURNING id",
        (name, src["id"]),
    )["id"]
    db.run(
        # The copy is a new draft: never carry the source's approval state over (nor the
        # pre-R-18 plan-wide what-if, which is no longer read).
        "INSERT INTO app.plan_tables (plan_id, name, rows) SELECT %s, name, rows FROM app.plan_tables"
        " WHERE plan_id=%s AND name NOT IN ('approval', 'whatif')",
        (new_id, src["id"]),
    )
    # Recorded joiners count in the plan's supply, so the copy starts with the same figures.
    db.run("INSERT INTO app.hiring_actuals (plan_id, class_reference, requisitions, offers, offers_accepted, joined,"
           " early_dropouts, join_date, notes) SELECT %s, class_reference, requisitions, offers, offers_accepted, joined,"
           " early_dropouts, join_date, notes FROM app.hiring_actuals WHERE plan_id=%s", (new_id, src["id"]))
    db.activity(f"saved plan as '{name}'", "plan", new_id, {"source": src["id"]})
    return {"status": "created", "id": new_id}


@router.post("/api/planning/plan/extend")
def extend(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    weeks = int(to_float(payload.get("weeks"), 0) or 0)
    if not 1 <= weeks <= 104:
        raise HTTPException(422, "weeks must be between 1 and 104")
    _lock_plan(db, pid)         # two at once: the second adds to the first's end week
    plan = get_plan(db, pid)
    _require_write(db, pid)
    end = to_date(plan["end_week"]) + dt.timedelta(weeks=weeks)
    _check_span(to_date(plan["start_week"]), end)
    db.run("UPDATE app.plans SET end_week=%s WHERE id=%s", (end, pid))
    db.activity(f"extended plan by {weeks} weeks", "plan", pid,
                {"changes": [{"field": "end_week", "label": "End week", "old": str(plan["end_week"]), "new": end.isoformat()}]})
    _reopen_if_signed_off(db, pid, f"extended by {weeks} weeks")
    return {"status": "extended", "end_week": end.isoformat()}


@router.post("/api/planning/plan/segment")
def set_segment(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    _lock_plan(db, pid)
    old = get_plan(db, pid)
    seg = text(payload.get("segment"), 120)
    _require_write(db, pid)
    if seg != (old.get("segment") or ""):
        _reopen_if_signed_off(db, pid, "segment")
        db.activity("changed segment", "plan", pid,
                    {"changes": [{"field": "segment", "label": "Segment", "old": old.get("segment") or "", "new": seg}]})
    db.run("UPDATE app.plans SET meta = meta || jsonb_build_object('segment', %s::text) WHERE id=%s", (seg, pid))
    return {"status": "saved", "segment": seg}


# ---------------------------------------------------------------------------
# Custom dimensions
# ---------------------------------------------------------------------------

def _slug(v: Any) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in str(v or "").strip().lower()).strip("_")[:60]


@router.get("/api/planning/dimensions")
def get_dimensions(db: Db = Depends(get_db, scope="function")) -> dict:
    return {"dimensions": ds_get(db, "dimension_registry", "global")}


@router.post("/api/planning/dimensions")
def set_dimensions(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(require_role(ROLE_ADMIN))) -> dict:
    if not db.principal.is_admin:
        # The registry applies to every business area, so a business-area admin may not replace it.
        raise HTTPException(403, "Only a tenant-wide admin can change the dimension list")
    raw = payload.get("dimensions")
    if not isinstance(raw, list):
        raise HTTPException(422, "dimensions must be a list")
    reg = []
    for i, d in enumerate(raw[:50]):
        if not isinstance(d, dict):
            continue
        key = _slug(d.get("key") or d.get("label"))
        if key:
            values = [text(v, 120) for v in (d.get("values") or []) if text(v, 120)][:500]
            reg.append({"key": key, "label": text(d.get("label"), 120) or key, "order": int(to_float(d.get("order"), i) or i), "values": values})
    ds_put(db, "dimension_registry", "global", reg)
    return {"status": "saved", "dimensions": reg}


@router.post("/api/planning/plan/dimensions")
def set_plan_dimensions(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    _lock_plan(db, pid)
    plan = get_plan(db, pid)
    incoming = payload.get("dimensions")
    if not isinstance(incoming, dict):
        raise HTTPException(422, "'dimensions' must be an object")
    keys = {d["key"] for d in ds_get(db, "dimension_registry", "global")}
    merged = dict(plan.get("dimensions") or {})
    for k, v in list(incoming.items())[:50]:
        merged[_slug(k)] = text(v, 120)
    dims = {k: v for k, v in merged.items() if v and (not keys or k in keys)}
    _require_write(db, pid)
    if dims != (plan.get("dimensions") or {}):
        _reopen_if_signed_off(db, pid, "dimensions")
        db.activity("changed dimensions", "plan", pid,
                    {"changes": plan_changes({"dimensions": plan.get("dimensions") or {}}, {"dimensions": dims})})
    db.run("UPDATE app.plans SET meta = meta || jsonb_build_object('dimensions', %s::jsonb) WHERE id=%s", (jsonb(dims), pid))
    return {"status": "saved", "dimensions": dims}


def _scope_dimension_map(db: Db) -> dict[str, dict]:
    """Scope tags by lower-case scope key. Each scope is its own dataset row (keyed by the
    scope, so the business area's admins can edit it); the older single tenant-wide map is
    still read underneath. RLS hides other business areas' rows; the old map is filtered here."""
    acc = access(db.principal)
    legacy = ds_get(db, "scope_dimensions", "global")
    legacy = legacy[0] if legacy and isinstance(legacy[0], dict) else {}
    out = {scope_norm(k): v for k, v in legacy.items() if isinstance(v, dict) and acc.can_read_ba(str(k).split("|")[0])}
    for r in ds_scopes(db, "scope_dimensions"):
        if r["scope_key"] == "global":
            continue
        rows = r["rows"] if isinstance(r["rows"], list) else []
        dims = rows[0] if rows and isinstance(rows[0], dict) else {}
        out[scope_norm(r["scope_key"])] = dims
    return {k: v for k, v in out.items() if v}


def _dimension_value(plan: dict, dim: str, tags: dict[str, dict]) -> str | None:
    """The plan's own tag, else its scope's (Settings › Scope tags): with the site, then without."""
    team = f"{plan.get('business_area', '')}|{plan.get('sub_business_area', '')}"
    scopes = [f"{team}|{ch}{site}" for site in (f"|{plan.get('site') or ''}", "") for ch in plan_channels(plan.get("channel"))]
    return next((v for t in (plan.get("dimensions") or {}, *(tags.get(scope_norm(s), {}) for s in scopes)) if (v := t.get(dim))), None)


@router.get("/api/planning/scope/dimensions")
def get_scope_dimensions(scope_key: str | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    allmap = _scope_dimension_map(db)
    if scope_key:
        return {"scope_key": scope_key, "dimensions": allmap.get(scope_norm(scope_key), {})}
    return {"scopes": allmap}


@router.post("/api/planning/scope/dimensions")
def set_scope_dimensions(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(require_role(ROLE_ADMIN))) -> dict:
    """Tenant admins tag any scope; a business-area admin tags scopes in their own business area."""
    key = scope_norm(text(payload.get("scope_key"), 600))
    dims = payload.get("dimensions")
    if not key or not isinstance(dims, dict):
        raise HTTPException(422, "scope_key and dimensions are required")
    if key == "global":
        raise HTTPException(422, "scope_key must name a scope (business area|sub business area|channel[|site])")
    clean_dims = {_slug(k): text(v, 120) for k, v in list(dims.items())[:50] if text(v, 120)}
    ds_put(db, "scope_dimensions", key, [clean_dims])  # 403 unless admin in that business area
    return {"status": "saved", "scope_key": key, "dimensions": clean_dims}


# ---------------------------------------------------------------------------
# Activity
# ---------------------------------------------------------------------------

@router.get("/api/planning/activity")
def activity(limit: int = Query(10, ge=1, le=200), plan_id: int | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    if plan_id is not None:
        get_plan(db, plan_id)
        rows = db.all(
            "SELECT a.id, a.plan_id, a.action, a.entity_type, a.at, u.display_name, u.idp_name, u.idp_issuer,"
            " u.id::text AS actor_key FROM app.activity a JOIN app.users u ON u.id = a.actor_id WHERE a.plan_id=%s"
            " ORDER BY a.at DESC LIMIT %s", (plan_id, limit))
    else:
        rows = db.all(
            "SELECT a.id, a.plan_id, a.action, a.entity_type, a.at, u.display_name, u.idp_name, u.idp_issuer,"
            " u.id::text AS actor_key, p.plan_name FROM app.activity a JOIN app.users u ON u.id = a.actor_id"
            " LEFT JOIN app.plans p ON p.id = a.plan_id ORDER BY a.at DESC LIMIT %s", (limit,))
    out = []
    admin = db.principal.is_admin          # tenant-wide admin
    for r in rows:
        issuer = r.pop("idp_issuer", None)
        if issuer in MACHINE_ACTORS and not admin:
            # API key and feed names are for tenant admins (RA12-3, decision): others see the kind.
            r.pop("display_name"), r.pop("idp_name")
            out.append(clean({**r, "actor": MACHINE_ACTORS[issuer], "actor_renamed": False, "actor_idp_name": "",
                              "actor_key": "", "created_at": r["at"], "ts": r["at"]}))
            continue
        # Current name (never an e-mail), with a "renamed" marker when it differs from the IdP's (RA-9).
        who = person(r.pop("display_name"), r.pop("idp_name"))
        out.append(clean({**r, "actor": who["name"], "actor_renamed": who["renamed"], "actor_idp_name": who["idp_name"],
                          "created_at": r["at"], "ts": r["at"]}))
    return {"rows": out}


# ---------------------------------------------------------------------------
# Plan tables
# ---------------------------------------------------------------------------

@router.get("/api/planning/plan/table")
def get_table(plan_id: int, name: str, db: Db = Depends(get_db, scope="function")) -> dict:
    plan = get_plan(db, plan_id)
    # Week snapshots (Home cards, the plan page's first paint) are never stale (RC9-11).
    rows = current_snapshot(db, plan, name) if name in SNAPSHOT_NAMES else load_table(db, plan_id, name[:90])
    rows = rows if isinstance(rows, list) else []
    if name == "nh_classes":
        from ..domain import current_classes

        rows = current_classes(rows, lambda: _plan_class_nesting(db, plan))
    if name == "scenarios":
        rows = _scenarios_out(db, rows)
    # Lists people edit on the page carry a version: a save made from an older copy is
    # refused instead of deleting a colleague's changes (RC5-5).
    extra_out = {"version": table_version(db, plan_id, name)[0]} if name in NON_GRAIN else {}
    if name == "upper":
        # The planned figures each completed week falls back on (spec 0006), for Home's reasons.
        meta = load_table(db, plan_id, "snapshot_meta")
        extra_out["planned_used"] = (meta.get("planned_used") if isinstance(meta, dict) else None) or {}
    if name == "emp" and rows and not _can_write_plan(db, plan_id):
        # Viewers see only allow-listed roster columns (access.is_visible_column), RA-13.
        extra = tenant_visible_columns(db)
        masked = [mask_row(r, extra) if isinstance(r, dict) else r for r in rows]
        return {"rows": masked, "pii_hidden": masked != rows, **extra_out}
    return {"rows": rows, **extra_out}


def _plan_calendar(db: Db, plan: dict) -> tuple[grain_edit.Calendar, Any]:
    inputs = load_inputs(db, plan)
    ctx = engine.Ctx(inputs, None)
    return grain_edit.Calendar(weeks=ctx.span.names, workdays=ctx.workdays(), closed=set(ctx.closed), shift=ctx.shift), inputs


def _check_week_rows(plan: dict, rows: list[dict]) -> None:
    """A whole-grid save (``rows``) is only accepted at week grain: every date column
    must be one of the plan's weeks (RC-5: a month or day snapshot posted under the
    weekly name used to become week overrides)."""
    weeks = {w.isoformat() for w in engine.Span.of(plan).names}
    for row in rows:
        for col in row:
            if col == "metric" or str(col).startswith("__"):
                continue
            if to_date(col) is None or col not in weeks:
                raise HTTPException(422, f"Column '{str(col)[:40]}' is not a week of this plan. Grid rows can only be "
                                         "saved at week grain; send the changed cells with their grain instead.")


def _negative(metric: str, period: str, value: float) -> str:
    """RB5-5: every typed grid input (volumes, AHT/SUT, hours, headcount, rates, overtime,
    ratios, seats) is a quantity that cannot be below 0; refuse instead of letting a
    stray minus sign flow into roll-ups, hiring and cost. Signed rows (Over/Under,
    gaps) are calculated, never typed."""
    return f"'{metric[:80]}' must be 0 or more ({period}: {value:g})"


def _grain_cells(db: Db, plan: dict, base: str, grain: str, raw: Any,
                 skipped: list[dict] | None = None,
                 also_changed: list[dict] | None = None) -> dict[tuple[str, str], float | None]:
    """Week overrides implied by the cells a planner changed at ``grain`` (RC-5):
    {(metric, week): value, or None to clear}. At Day grain a rate typed on a
    non-working day is left out and listed in ``skipped`` (RC5-11); a save where every
    cell was skipped is refused."""
    if not isinstance(raw, list) or not raw:
        raise HTTPException(422, "cells must be a non-empty list of {metric, period, value}")
    if len(raw) > 20000:
        raise HTTPException(422, "Too many cells in one save (at most 20,000)")
    allowed = INPUT_METRICS.get(base) or set()
    cal, inputs = _plan_calendar(db, plan)
    typed: dict[str, dict[dt.date, float | None]] = {}
    try:
        for cell in raw:
            if not isinstance(cell, dict):
                raise grain_edit.GrainEditError("each cell must be an object")
            metric = str(cell.get("metric") or "")
            if metric not in allowed:
                raise grain_edit.GrainEditError(f"'{metric[:80]}' is not an input of this grid")
            period = grain_edit.parse_period(grain, cell.get("period"), cal)
            val = cell.get("value")
            try:
                # The same rule as paste and CSV (RC9-8): "12,5" is 12.5, "1.250" is refused with
                # a hint, "12%" in a % row is 12.
                num = _grid_number(metric, val)
            except AmbiguousNumber as e:
                raise grain_edit.GrainEditError(f"{e} ({metric}, {period.isoformat()})") from None
            if num is None and grain != "week":
                raise grain_edit.GrainEditError("A value can only be cleared at week grain")
            if num is not None and num < 0:
                raise grain_edit.GrainEditError(_negative(metric, period.isoformat(), num))
            typed.setdefault(metric, {})[period] = num
        if grain == "week":
            return {(m, w.isoformat()): v for m, cells in typed.items() for w, v in cells.items()}
        # Current plan-of-record values (never the caller's what-if).
        week = compute(inputs, grain="week")
        day = compute(inputs, grain="day") if grain == "day" else None
        out: dict[tuple[str, str], float | None] = {}
        for metric, cells in typed.items():
            kind = grain_edit.kind_of(base, metric, plan.get("plan_type"))
            row_w = next((r for r in week["tables"].get(base, []) if r.get("metric") == metric), {})
            cur_w = {w: to_float(row_w.get(w.isoformat())) for w in cal.weeks}
            vals = {k: v for k, v in cells.items() if v is not None}
            if grain == "month":
                in_month = None
                if kind == grain_edit.COUNT:
                    # The part of each week inside each month as the plan's day view has it.
                    day = day or compute(inputs, grain="day")
                    row_dd = next((r for r in day["tables"].get(base, []) if r.get("metric") == metric), {})
                    in_month = {}
                    for d in cal.days:
                        v = to_float(row_dd.get(d.isoformat()))
                        if v:
                            k = (week_name(d, cal.shift), d.replace(day=1))
                            in_month[k] = in_month.get(k, 0.0) + v
                res = grain_edit.month_to_weeks(kind, cal, vals, cur_w,
                                                book_on_monday=(base, metric) in grain_edit.BOOK_ON_MONDAY,
                                                in_month=in_month)
            else:
                row_d = next((r for r in day["tables"].get(base, []) if r.get("metric") == metric), {})
                cur_d = {d: to_float(row_d.get(d.isoformat())) for d in cal.days}
                bad: list[dt.date] = []
                res = grain_edit.days_to_weeks(kind, cal, vals, cur_d, cur_w, bad)
                if skipped is not None:
                    skipped.extend({"metric": metric, "period": d.isoformat(), "reason": "not a working day"} for d in bad)
            for w, v in res.items():
                out[(metric, w.isoformat())] = v
            if grain == "month" and kind != grain_edit.COUNT and also_changed is not None:
                # A week shared by two months takes a working-day-weighted mix, so the month
                # not typed can move a little too (review RB6-5): report it.
                typed_months = {k.replace(day=1) for k in vals}
                touched = {d.replace(day=1) for w in res for d in cal.week_days(w)} - typed_months
                for m in sorted(touched):
                    also_changed.append({"metric": metric, "month": m.isoformat()[:7]})
        if not out and skipped:
            s = skipped[0]
            raise grain_edit.GrainEditError(f"{s['period']} is not a working day: rates are set for working days only")
        return out
    except grain_edit.GrainEditError as e:
        raise HTTPException(422, str(e)) from None


def _row_cells(db: Db, pid: int, base: str, rows: list[dict]) -> dict[tuple[str, str], float | None]:
    """Week-grain whole-grid save (API clients): the input cells that differ from the
    last calculated value or already had an override, and blanked overrides (cleared)."""
    allowed = INPUT_METRICS.get(base) or set()
    computed = {r.get("metric"): r for r in (load_table(db, pid, base) or []) if isinstance(r, dict)}
    current = load_table(db, pid, f"input_{base}")
    ov = current if isinstance(current, dict) else {}
    out: dict[tuple[str, str], float | None] = {}
    for row in rows:
        metric = row.get("metric")
        if metric not in allowed:
            continue
        for col, val in row.items():
            if col == "metric" or to_date(col) is None:
                continue
            try:
                new = _grid_number(str(metric), val)   # RC9-8
            except AmbiguousNumber as e:
                raise HTTPException(422, f"{e} ({metric}, {col})") from None
            if new is None:
                if (ov.get(metric) or {}).get(col) is not None:
                    out[(metric, col)] = None
            else:
                old = to_float((computed.get(metric) or {}).get(col))
                if old is None or abs(new - old) > 1e-9 or (ov.get(metric) or {}).get(col) is not None:
                    if new < 0:
                        raise HTTPException(422, _negative(metric, col, new))
                    out[(metric, col)] = new
    return out


def _apply_overrides(db: Db, plan: dict, base: str, cells: dict[tuple[str, str], float | None]) -> list[dict]:
    """Store week overrides; returns the cells that changed for the change history. A
    value equal to the calculated one is not stored unless the week already had an
    override (so Save does not freeze defaults). Compared with today's figures: a stored grid
    older than a settings change made a typed value look like the calculated one."""
    pid = int(plan["id"])
    computed = {r.get("metric"): r for r in current_snapshot(db, plan, base) if isinstance(r, dict)}
    current = load_table(db, pid, f"input_{base}")
    ov: dict[str, dict[str, float]] = current if isinstance(current, dict) else {}
    changes: list[dict] = []
    for (metric, col), new in cells.items():
        old = to_float((computed.get(metric) or {}).get(col))
        prev = to_float((ov.get(metric) or {}).get(col))
        if new is None:
            if (ov.get(metric) or {}).pop(col, None) is not None:
                changes.append({"metric": metric, "week": col, "old": prev, "new": None})
            continue
        if prev is None and old is not None and abs(new - old) <= 1e-9:
            continue
        if prev is None or abs(prev - new) > 1e-9:
            changes.append({"metric": metric, "week": col, "old": prev if prev is not None else old, "new": new})
        ov.setdefault(metric, {})[col] = new
    save_table(db, pid, f"input_{base}", {m: v for m, v in ov.items() if v})
    return changes


@router.post("/api/planning/plan/table")
def post_table(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    if plan["status"] == "history":
        raise HTTPException(409, "Plan is locked (history).")
    # Write rights before the stale-copy check (RC12-2): a reader of another area's plan was told
    # "changed by someone else" because RLS hides the row the version check locks.
    if not _can_write_plan(db, pid):
        raise HTTPException(403, "You can read this plan but not change it.")
    name = str(payload.get("name") or "")[:90]
    base = name.split("_")[0]
    grain = str(payload.get("grain") or "week").lower()
    if grain not in ("week", "month", "day"):
        raise HTTPException(422, "grain must be week, month or day")
    if base in GRID_KEYS and name == base:
        skipped: list[dict] = []
        also_changed: list[dict] = []
        if "cells" in payload:
            if not INPUT_METRICS.get(base):
                raise HTTPException(422, "This grid has no inputs to save")
            cells = _grain_cells(db, plan, base, grain, payload.get("cells"), skipped, also_changed)
        else:
            if grain != "week":
                raise HTTPException(422, "Grid values can only be saved as rows at week grain; "
                                         "send the changed cells with their grain instead.")
            rows = as_rows(payload.get("rows"), 50000)
            _check_week_rows(plan, rows)
            cells = _row_cells(db, pid, base, rows)
        _lock_plan(db, pid)
        before = load_table(db, pid, f"input_{base}")
        changes = _apply_overrides(db, plan, base, cells)
        if (load_table(db, pid, f"input_{base}") or {}) != (before or {}):
            _reopen_if_signed_off(db, pid, f"{base} grid values")
        if changes:
            at = f" at {grain} level" if grain != "week" else ""
            db.activity(f"edited {GRID_LABELS.get(base, base)} grid{at} ({len(changes)} cell{'s' if len(changes) != 1 else ''})",
                        "grid", pid, {"table": base, "count": len(changes), "grain": grain, "changes": changes[:200]})
        return {"status": "saved", "grain": grain, "changed": len(changes), "skipped": skipped, "also_changed": also_changed,
                "weeks": [{"metric": m, "week": w, "value": v} for (m, w), v in sorted(cells.items())]}
    if name in APPEND_TABLES:
        # Notes and the bulk upload log are append-only, with the author and time set by
        # the server (review RA6-2: a planner could replace colleagues' notes here).
        raise HTTPException(422, f"The {TABLE_NOUNS[name]} can only be added to (append), not replaced.")
    rows = as_rows(payload.get("rows"), 50000)
    if name in NON_GRAIN:   # emp or nh_classes: the append-only lists were refused above
        _lock_plan(db, pid)
        if "base_version" in payload:
            _check_table_version(db, pid, name, payload.get("base_version"))
        before = load_table(db, pid, name)
        if not rows and not payload.get("allow_empty") and before:
            raise HTTPException(422, "Nothing to save: there are no rows. The existing list was kept.")
        # An uploaded roster's dates in one order for the whole file, as every other upload
        # (RB11-10: "03/04/2030" was 3 April but "03/14/2030" 14 March in the same file).
        dates = localize_dates(rows, dq.date_order(db))
        if dates["conflict"]:
            raise HTTPException(422, "Dates in this roster are written both day-first and month-first: "
                                     "write them as yyyy-mm-dd.")
        if name == "nh_classes":
            from ..domain import mark_classes

            rows = mark_classes(rows, lambda: _plan_class_nesting(db, plan), before)
        save_table(db, pid, name, rows)
        if (load_table(db, pid, name) or []) != (before or []):
            _reopen_if_signed_off(db, pid, "roster" if name == "emp" else "new hire classes")
        _log_rows(db, pid, name, before, rows)
        out = {"status": "saved", "rows": len(rows), "version": table_version(db, pid, name)[0]}
        if name == "emp":
            keys = plan_settings_keys(plan)
            mapping = role_rules.mapping_at(make_settings_resolver(db, keys), to_date(plan.get("start_week")), dt.date.today())
            out["warnings"] = roster_warnings(rows, mapping)
        return out
    if base not in GRID_KEYS and base != "upper":
        raise HTTPException(422, "Unknown table")
    # Calculated snapshots (other grains, calculation-only grids) are written by
    # /detail/compute only; a posted snapshot is never stored (RC-5).
    return {"status": "saved", "rows": len(rows)}


def roster_warnings(rows: list[dict], mapping: dict[str, str] | None = None) -> list[str]:
    """What the plan reads differently from what the roster may mean (RB11-3 / RB11-4): FT/PT
    values it does not recognise (counted as full-time) and roles it counts as team leaders
    or support (not production supply)."""
    unknown: dict[str, int] = {}
    classed: dict[tuple[str, str], int] = {}
    agents: dict[str, int] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        if to_float(pick(r, "ftpt_hours", "weekly_hours", "hours")) is None:
            vals = [pick(r, k) for k in ("ftpt_status", "ft_pt", "emp_type")]
            given = [str(v).strip() for v in vals if str(v or "").strip()]
            if given and all(role_rules.ftpt_class(v) is None for v in given):
                unknown[given[0][:40]] = unknown.get(given[0][:40], 0) + 1
        role = str(pick(r, "role", "position", "job_role") or "").strip()
        c = role_rules.role_class(role, mapping)
        if c in (role_rules.TEAM_LEADER, role_rules.SUPPORT):
            classed[(role[:40], c)] = classed.get((role[:40], c), 0) + 1
        elif c == role_rules.AGENT and role:
            agents[role[:40]] = agents.get(role[:40], 0) + 1
    out = []
    if unknown:
        vals = ", ".join(f'"{k}" ({n})' for k, n in sorted(unknown.items())[:5])
        out.append(f"FT/PT status not recognised, counted as full-time: {vals}. Use FT or PT, or fill the weekly hours.")
    if classed:
        vals = ", ".join(f'"{k}" ({role_rules.ROLE_CLASS_LABELS[c]}, {n})' for (k, c), n in sorted(classed.items())[:8])
        out.append(f"Not counted as production supply: {vals}. Settings › Role mapping changes how a role is read.")
    if len(agents) > 1:
        # Both directions of the reading (RB12-4: "Workforce Planner" or "Team Leaders" became
        # production supply and nothing said so).
        top = sorted(agents.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
        vals = ", ".join(f'"{k}" ({n})' for k, n in top)
        out.append(f"Counted as agents (production supply): {vals}. Settings › Role mapping changes how a role is read.")
    return out


TABLE_NOUNS = {"emp": "roster", "bulk_files": "bulk upload list", "notes": "notes", "nh_classes": "new hire classes"}
APPEND_TABLES = {"notes": 2000, "bulk_files": 500}     # name -> longest text kept per field
# The fields a client may send per appended row; the author ("user") and time ("when") are
# always set by the server (review RA6-2).
APPEND_FIELDS = {"notes": ("note",), "bulk_files": ("file_name", "ext", "size_kb", "is_valid", "status")}


def _check_table_version(db: Db, pid: int, name: str, sent: Any) -> None:
    """Optimistic check (RC5-5): the copy the client edited must still be the stored one."""
    current, row = table_version(db, pid, name, lock=True)
    if str(sent or "") == current:
        return
    who = (user_names(db, [row.get("updated_by")]).get(str(row.get("updated_by"))) or "someone else") if row else "someone else"
    when = f" at {row['at_utc']} UTC" if row else ""
    raise HTTPException(409, f"The {TABLE_NOUNS.get(name, name)} was changed by {who}{when} since you opened this plan. "
                             "Reload to see their changes, then make yours again.")


@router.post("/api/planning/plan/table/append")
def append_table(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """Add one note or bulk-upload log line without re-sending the list, so two people
    adding at the same time both keep theirs (RC5-5)."""
    pid = _pid(payload)
    plan = get_plan(db, pid)
    if plan["status"] == "history":
        raise HTTPException(409, "Plan is locked (history).")
    name = str(payload.get("name") or "")
    if name not in APPEND_TABLES:
        raise HTTPException(422, "Only notes and the bulk upload list can be appended to.")
    row = payload.get("row")
    if not isinstance(row, dict) or not row or len(row) > 20:
        raise HTTPException(422, "row must be an object with at most 20 fields")
    cap = APPEND_TABLES[name]
    row = {k: (text(row[k], cap) if isinstance(row[k], str) else row[k]) for k in APPEND_FIELDS[name]
           if k in row and (row[k] is None or isinstance(row[k], (str, int, float, bool)))}
    if name == "notes" and not str(row.get("note") or "").strip():
        raise HTTPException(422, "The note is empty.")
    row["user"] = str(db.user_id)
    row["when"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    current = load_table(db, pid, name)
    if isinstance(current, list) and len(current) >= 5000:
        raise HTTPException(422, "This list is full (5,000 entries).")
    append_table_row(db, pid, name, row)
    if name == "notes":
        db.activity("added a note", "notes", pid, {"note": row["note"][:200]})
    rows = load_table(db, pid, name)
    return {"status": "saved", "rows": rows if isinstance(rows, list) else [], "version": table_version(db, pid, name)[0]}


GRID_LABELS = {"fw": "Forecast & Workload", "hc": "Headcount", "attr": "Attrition", "shr": "Shrinkage", "ratio": "Ratios",
               "seat": "Seat Utilization", "bva": "Budget vs Actual"}


def _log_rows(db: Db, pid: int, name: str, before: Any, after: Any) -> None:
    """Activity line for a roster / new-hire class save, with the row-level changes
    (shown in the plan's History; personal details are masked there for viewers)."""
    kind = "emp" if name == "emp" else "classes"
    diff = row_changes(before if isinstance(before, list) else [], after if isinstance(after, list) else [], kind)
    noun = "roster" if kind == "emp" else "new hire classes"
    if not any(diff.get(k) for k in ("added", "removed", "changed")):
        return  # nothing changed: no History line on every plan Save (RC5-5)
    db.activity(rows_summary(diff, noun), "emp" if kind == "emp" else "newhire", pid, {"diff": diff})


# ---------------------------------------------------------------------------
# Compute
# ---------------------------------------------------------------------------

def _run(db: Db, plan: dict, grain: str, whatif: dict | None = None, interval_date: str | None = None,
         with_cost: bool = False) -> dict:
    inputs = load_inputs(db, plan, with_cost=with_cost)
    return compute(inputs, grain=grain, whatif=whatif, interval_date=interval_date)


# Changes whenever the code the calculation runs changes, so every stored snapshot is
# recalculated on its next read (RC9-11; automatic since RB12-9, see app/calc/version.py).
ENGINE_VERSION = engine_version.ENGINE_VERSION
SNAPSHOT_NAMES = frozenset({"upper", *GRID_KEYS})
_SNAPSHOT_TABLE_NAMES = frozenset({*SNAPSHOT_NAMES, "snapshot_meta", "approval"})
# Plan tables the calculation never reads (RC10-1): a note or a saved scenario does not make
# the card stale.
_NON_INPUT_TABLES = frozenset({"notes", "bulk_files", "scenarios"})
# Month/day/interval snapshots ("upper_month", "fw_day_2027-01-04"...): calculated, not inputs.
_SNAPSHOT_SUFFIXED = "^(" + "|".join(sorted(SNAPSHOT_NAMES)) + ")_"


def _snapshot_key(db: Db, plan: dict) -> str | None:
    """What a stored week snapshot was calculated from: the inputs' fingerprint (data, settings,
    overrides, holidays...), today (forward-only rules) and the engine version (RC9-11)."""
    fp = cache_fingerprint(load_inputs(db, plan))
    return f"{fp}|{engine.TODAY().isoformat()}|{ENGINE_VERSION}" if fp else None


def _save_week_snapshot(db: Db, plan: dict, record: dict, key: str | None, started: dt.datetime) -> None:
    """``started``: when the calculation began, before its inputs were read. An input changed
    after that is newer than the snapshot, so the Workspace shows the card as stale."""
    pid = int(plan["id"])
    for k, rows in record["tables"].items():
        save_snapshot_table(db, pid, k, rows)
    save_snapshot_table(db, pid, "upper", record["upper"])
    # Re-checked after the run: if the inputs moved meanwhile (an edit committed during it),
    # the snapshot is saved unstamped, so every reader and the Workspace treat it as stale.
    if key is not None and _snapshot_key(db, plan) != key:
        key = None
    save_table(db, pid, "snapshot_meta", {"key": key, "at": started.isoformat() if key else None,
                                           "planned_used": (record.get("meta") or {}).get("planned_used") or {}})


def _now(db: Db) -> dt.datetime:
    """The database's clock: snapshot times are compared with the updated_at it stamps, and the
    app server's clock may be ahead (a card then missed the uploads made just after it)."""
    return db.one("SELECT clock_timestamp() AS at")["at"]


def current_snapshot(db: Db, plan: dict, name: str, restamp: bool = False) -> list:
    """A week snapshot (upper or a lower grid) that is never stale (RC9-11): a stored snapshot is
    a cache of compute(inputs, "week"), valid only while its key matches. On a mismatch it is
    recalculated (cached_compute) and, for writers, stored again, whoever reads it. History
    plans keep their frozen snapshot. No writer (uploads, settings, scope, Apply...) has to
    remember to invalidate anything."""
    pid = int(plan["id"])
    stored = load_table(db, pid, name)
    if plan.get("status") == "history":
        return stored if isinstance(stored, list) else []
    started = _now(db)
    key = _snapshot_key(db, plan)
    meta = load_table(db, pid, "snapshot_meta")
    if key and isinstance(meta, dict) and meta.get("key") == key and isinstance(stored, list) and stored:
        # Still valid: something the Workspace watches changed (a note, another area's upload)
        # but not this plan's inputs. A refresh re-stamps it, so the card stops saying
        # "updating" (RC10-1); an ordinary read writes nothing (RC10-6).
        if restamp and _can_write_plan(db, pid):
            save_table(db, pid, "snapshot_meta", {**meta, "key": key, "at": started.isoformat()})
        return stored
    record = _run(db, plan, "week")
    if _can_write_plan(db, pid):
        _save_week_snapshot(db, plan, record, key, started)
    rows = record["upper"] if name == "upper" else record["tables"].get(name)
    return rows if isinstance(rows, list) else []


def _require_write(db: Db, pid: int) -> None:
    """403 unless the caller can change this plan (RA11-10: a planner of another area got
    "saved" from these routes, RLS changed nothing, and a false History line was written)."""
    if not _can_write_plan(db, pid):
        raise HTTPException(403, "You can view this plan, but changing it needs planner rights in its business area.")


def _can_write_plan(db: Db, pid: int) -> bool:
    """Planner (or higher) in THIS plan's business area (the RLS rule for plan tables)."""
    row = db.one("SELECT app.can_access_plan(%s, 'capacity.planner') AS ok", (pid,))
    return bool(row and row["ok"])


def _lock_plan(db: Db, pid: int) -> None:
    """Serialise changes that read a plan's list and write it back whole: the second waits, then
    reads the first's list (READ COMMITTED). Waits for the optimiser's Apply too, which locks the
    plan row. NO KEY: inserts that only refer to the plan (activity, tables) do not wait."""
    db.one("SELECT id FROM app.plans WHERE id = %s FOR NO KEY UPDATE", (pid,))


def _stored_whatif(db: Db, pid: int) -> dict | None:
    """The caller's own applied what-if for this plan (decision R-18: a personal view)."""
    row = db.one("SELECT overrides FROM app.plan_whatif WHERE plan_id=%s AND user_id=app.current_user_id()", (pid,))
    wf = row["overrides"] if row else None
    return wf if isinstance(wf, dict) and wf else None


def _set_personal_whatif(db: Db, pid: int, overrides: dict) -> None:
    if not overrides:
        db.run("DELETE FROM app.plan_whatif WHERE plan_id=%s AND user_id=app.current_user_id()", (pid,))
        return
    db.run("INSERT INTO app.plan_whatif (plan_id, user_id, overrides) VALUES (%s, app.current_user_id(), %s)"
           " ON CONFLICT (plan_id, user_id) DO UPDATE SET overrides = EXCLUDED.overrides, updated_at = now()",
           (pid, jsonb(clean(overrides))))


@router.post("/api/planning/plan/detail/compute")
def compute_detail(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    grain = _norm_grain(payload.get("grain"))
    interval_date = payload.get("interval_date")
    suffix = _suffix(grain, interval_date, plan)
    if plan["status"] == "history":
        tables = {k: load_table(db, pid, f"{k}{suffix}") for k in GRID_KEYS}
        upper = load_table(db, pid, f"upper{suffix}")
        if not upper:
            raise HTTPException(409, "Plan is locked (history) and no snapshot is available.")
        return {"status": "ready", "job": {"locked": True, "cached": True}, "data": {"grain": grain, "tables": tables, "upper": upper}}
    # A what-if sent with the request gets the same validation as an applied one. The
    # applied what-if is the caller's personal view (decision R-18).
    whatif = _clean_whatif(payload["whatif"]) if isinstance(payload.get("whatif"), dict) else _stored_whatif(db, pid)
    whatif = whatif or None
    # Costs only for planners/admins of the plan's business area; never saved with the
    # snapshot (plan tables are readable by viewers).
    show_cost = can_see_costs(db, plan["business_area"]) and grain != "interval"
    # The snapshot key is taken BEFORE the run: an input that changes meanwhile then makes the
    # saved snapshot stale (recalculated on the next read), never wrongly "fresh".
    started = _now(db)
    key_before = _snapshot_key(db, plan) if suffix == "" else None
    result = _run(db, plan, grain, whatif, interval_date, with_cost=show_cost)
    # A week snapshot whose key still matches is current: opening the plan writes nothing and
    # does not run the plan of record a second time under a what-if (RC10-6).
    saved_meta = load_table(db, pid, "snapshot_meta") if key_before else None
    saved_upper = load_table(db, pid, "upper") if key_before else None
    # The same test as current_snapshot: a matching key AND a stored grid (review on #113).
    current = (isinstance(saved_meta, dict) and saved_meta.get("key") == key_before
               and isinstance(saved_upper, list) and bool(saved_upper))
    if payload.get("persist", True) and not current and _can_write_plan(db, pid):
        # The saved snapshot (workspace cards, history) is always the plan of record.
        record = _run(db, plan, grain, None, interval_date) if whatif else result
        if suffix == "":
            _save_week_snapshot(db, plan, record, key_before, started)           # with its key (RC9-11)
        else:
            for k, rows in record["tables"].items():
                save_snapshot_table(db, pid, f"{k}{suffix}", rows)
            save_snapshot_table(db, pid, f"upper{suffix}", record["upper"])
    meta = {**result["meta"], "whatif": whatif or {}, "whatif_personal": bool(whatif), "cost_visible": show_cost}
    if grain == "day":
        # RC5-11: rate rows cannot be typed on these days (the grid shows them read-only).
        meta["non_working_days"] = grain_edit.non_working_days(_plan_calendar(db, plan)[0])
        meta["rate_metrics"] = {t: sorted(m for (tt, m), k in grain_edit.METRIC_KIND.items() if tt == t and k == grain_edit.LEVEL)
                                for t in sorted({t for t, _m in grain_edit.METRIC_KIND})}
    data = {"grain": result["grain"], "tables": result["tables"], "upper": result["upper"], "meta": meta}
    if show_cost:
        data["cost"] = result.get("cost")
    return {"status": "ready", "job": {"cached": False, "meta": meta}, "data": data}


@router.get("/api/planning/plan/debug")
def plan_dataflow(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    """Which data from the other pages feeds this plan (Options > Dataflow)."""
    plan = get_plan(db, plan_id)
    return dataflow_for(db, plan, load_inputs(db, plan))


def dataflow_for(db: Db, plan: dict, inp: Any) -> dict:
    """plan_dataflow for a plan whose inputs are already loaded (the alert bell loads them
    once for both this and the calculation; it used to load them twice per plan)."""
    from ..calc.engine import shrinkage_rows_for
    from ..calc.util import days_in_month, month_start

    keys = plan_settings_keys(plan)
    settings_scopes = []
    for k in keys:
        versions = ds_get(db, "settings", k)
        if versions:
            settings_scopes.append({"scope": k, "versions": [v.get("effective_date") for v in versions if isinstance(v, dict)][-10:]})

    def span(rows: list[dict], *fields: str) -> dict:
        dates = sorted(str(r.get(f)) for r in rows for f in fields if r.get(f))
        return {"rows": len(rows), "from": dates[0] if dates else None, "to": dates[-1] if dates else None}

    def last_day(r: dict) -> dt.date | None:
        """The last day a demand row covers, by its own grain."""
        d = to_date(r.get("date"))
        if d and r.get("_grain") == "month":
            return month_start(d) + dt.timedelta(days=days_in_month(d) - 1)
        return d + dt.timedelta(days=6 + week_shift(plan)) if d and r.get("_grain") == "week" else d

    covered = max(filter(None, map(last_day, inp.demand_rows)), default=None)
    shr = shrinkage_rows_for(plan, plan_channels(plan.get("channel")), inp.shrinkage_weekly)
    return {
        "plan": {k: plan.get(k) for k in ("id", "plan_name", "plan_type", "business_area", "sub_business_area", "channel", "location", "site",
                                          "start_week", "end_week")},
        "sources": {
            "settings": {"page": "Settings", "scopes": settings_scopes or [{"scope": "built-in defaults", "versions": []}]},
            "fte_demand": {"page": "Settings › Data uploads (FTE demand)", **span(inp.demand_rows, "date"),
                           "covered_to": covered.isoformat() if covered else None,
                           # Each channel's upload has its own grain (RB8-6): list them all.
                           "grain": ", ".join(sorted({f"{r.get('channel') or 'all'}: {r.get('_grain')}"
                                                      for r in inp.demand_rows if r.get("_grain")})) or None},
            "volume_aht": {"page": "Settings › Data uploads (Volume & AHT)", **{k: len(v) for k, v in inp.timeseries.items()}},
            "budget": {"page": "Budget / Settings › Data uploads", **span(inp.budget_rows, "week")},
            "shrinkage": {"page": "Upload Shrinkage", **span(shr, "week"), "all_uploaded_rows": len(inp.shrinkage_weekly)},
            "attrition": {"page": "Upload Shrinkage (attrition)", **span(inp.attrition_weekly, "week")},
            "holidays": {"page": "Settings › Data uploads (Holidays)", "rows": len(inp.holidays)},
            "roster": {"page": "Plan > Employee Roster", "rows": len(inp.roster)},
            "schedule": {"page": "Settings › Data uploads (Shift schedule)", **span(inp.schedule, "date")},
            "new_hire_classes": {"page": "Plan > New Hire", "rows": len(inp.classes),
                                 "grads": sum(to_float(c.get("grads_needed"), 0.0) or 0.0 for c in inp.classes)},
            "grid_overrides": {"page": "Plan grid edits", **{t: sum(len(v) for v in m.values()) for t, m in inp.overrides.items()}},
        },
    }


@router.get("/api/planning/plan/whatif")
def get_whatif(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    get_plan(db, plan_id)
    return {"overrides": _stored_whatif(db, plan_id) or {}}


WHATIF_KEYS = {"aht_delta", "shrink_delta", "attr_delta", "vol_delta", "fte_delta", "backlog_carryover", "rebalance_enabled",
               "cross_skill_efficiency_pct", "max_lend_pct", "lock_critical_teams", "deflection_delta"}
# fte_delta is an absolute number of FTE, not a percentage: only a sanity bound.
FTE_DELTA_LIMIT = 100000.0


def _clean_whatif(o: Any) -> dict:
    if not isinstance(o, dict):
        return {}
    out = {}
    for k in WHATIF_KEYS & set(o):
        v = o[k]
        if k == "lock_critical_teams":
            out[k] = [text(x, 200) for x in (v or [])][:100] if isinstance(v, list) else []
        elif isinstance(v, bool):
            out[k] = v
        else:
            f = to_float(v)
            if f is not None:
                lo, hi = (-FTE_DELTA_LIMIT, FTE_DELTA_LIMIT) if k == "fte_delta" else \
                    (-100.0, 100.0) if k == "deflection_delta" else (-100.0, 500.0)
                out[k] = max(min(f, hi), lo)
    return out


@router.post("/api/planning/plan/whatif")
def post_whatif(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Apply or clear YOUR what-if on a plan you can read. It is a personal view: it is not
    an edit of the plan and nobody else sees it."""
    pid = _pid(payload)
    plan = get_plan(db, pid)
    if plan["status"] == "history":
        raise HTTPException(409, "Plan is locked (history).")
    if str(payload.get("action") or "apply") == "clear":
        _set_personal_whatif(db, pid, {})
        return {"status": "cleared", "overrides": {}, "personal": True}
    o = _clean_whatif(payload.get("overrides"))
    _set_personal_whatif(db, pid, o)
    return {"status": "applied", "overrides": o, "personal": True}


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

def _scenarios(db: Db, pid: int) -> list[dict]:
    rows = load_table(db, pid, "scenarios")
    return rows if isinstance(rows, list) else []


def _actor_name(db: Db) -> str:
    """Name stored next to a user id in history entries (the identity provider's name, never
    an e-mail); screens show the user's current name resolved from the id (RA-9)."""
    return db.principal.name or ""


def _with_people(db: Db, entries: list[dict], id_key: str, name_key: str, show_email: bool = False) -> list[dict]:
    """Resolve ``id_key`` user ids to the current name (+ renamed marker) at read time.
    Legacy entries without an id keep their stored name, but never show an e-mail."""
    who = people(db, [e.get(id_key) for e in entries if isinstance(e, dict)], show_email)
    out = []
    for e in entries:
        if not isinstance(e, dict):
            out.append(e)
            continue
        p = who.get(str(e.get(id_key) or ""))
        if p:
            e = {**e, name_key: p["name"], f"{name_key}_renamed": p["renamed"], f"{name_key}_idp_name": p["idp_name"]}
        elif "@" in str(e.get(name_key) or "") and not show_email:
            e = {**e, name_key: COLLEAGUE}
        out.append(e)
    return out


def _scenarios_out(db: Db, rows: list[dict]) -> list[dict]:
    return _with_people(db, rows, "created_by_id", "created_by")


@router.get("/api/planning/plan/scenarios")
def list_scenarios(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    get_plan(db, plan_id)
    return {"scenarios": _scenarios_out(db, _scenarios(db, plan_id))}


@router.post("/api/planning/plan/scenarios")
def save_scenario(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    get_plan(db, pid)
    name = name_text(payload.get("name"), max_len=120)
    if not name:
        raise HTTPException(422, "name is required")
    _lock_plan(db, pid)
    rows = [s for s in _scenarios(db, pid) if s.get("name") != name]
    rows.append({"scenario_id": uuid.uuid4().hex[:12], "name": name, "note": text(payload.get("note"), 500),
                 "overrides": _clean_whatif(payload.get("overrides")), "created_by": _actor_name(db), "created_by_id": db.user_id,
                 "updated_ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    rows = rows[-50:]
    save_table(db, pid, "scenarios", rows)
    db.activity(f"saved scenario '{name}'", "scenario", pid, {"name": name})
    return {"status": "saved", "scenarios": _scenarios_out(db, rows)}


@router.post("/api/planning/plan/scenarios/delete")
def delete_scenario(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    get_plan(db, pid)
    sid = str(payload.get("scenario_id") or "")
    _lock_plan(db, pid)
    before = _scenarios(db, pid)
    gone = [s for s in before if s.get("scenario_id") == sid]
    rows = [s for s in before if s.get("scenario_id") != sid]
    save_table(db, pid, "scenarios", rows)
    if gone:
        db.activity(f"deleted scenario '{text(gone[0].get('name'), 120)}'", "scenario", pid, {"name": gone[0].get("name")})
    return {"status": "deleted", "scenarios": _scenarios_out(db, rows)}


@router.post("/api/planning/plan/scenarios/apply")
def apply_scenario(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Load a saved scenario's dials as YOUR what-if (personal view)."""
    pid = _pid(payload)
    if get_plan(db, pid)["status"] == "history":
        raise HTTPException(409, "Plan is locked (history).")
    sc = next((s for s in _scenarios(db, pid) if s.get("scenario_id") == payload.get("scenario_id")), None)
    if not sc:
        raise HTTPException(404, "Scenario not found")
    o = _clean_whatif(sc.get("overrides") or {})
    _set_personal_whatif(db, pid, o)
    return {"status": "applied", "overrides": o, "personal": True}


@router.post("/api/planning/plan/scenarios/compare")
def compare_scenarios(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    ids = payload.get("scenario_ids")
    if ids is not None and (not isinstance(ids, list) or len(ids) > 4):
        raise HTTPException(422, "Compare at most 4 scenarios at a time")
    order = [str(i) for i in (ids or [])]
    saved = {s.get("scenario_id"): s for s in _scenarios_out(db, _scenarios(db, pid))}
    chosen = [saved[i] for i in order if i in saved] if ids else list(saved.values())[:4]
    show_cost = can_see_costs(db, plan["business_area"])
    inputs = load_inputs(db, plan, with_cost=show_cost)
    res0 = compute(inputs, "week")
    base = {"scenario_id": "baseline", "name": "Baseline", "overrides": {}, "upper": res0["upper"], "_cost": res0.get("cost")}
    cols = [] if ids and "baseline" not in order else [base]
    for s in chosen:
        res = compute(inputs, "week", whatif=s.get("overrides"))
        cols.append({**s, "upper": res["upper"], "_cost": res.get("cost")})
    if ids:
        cols.sort(key=lambda c: order.index(c["scenario_id"]) if c["scenario_id"] in order else -1)
    currency = None
    for c in cols:
        c["summary"] = _scenario_summary(c["upper"], week_shift(plan))
        cost = c.pop("_cost", None)
        if show_cost and cost and cost.get("configured"):
            currency = cost["currency"]
            c["summary"]["total_cost"] = cost["totals"]["Total Cost"]
            c["summary"]["gap_cost"] = cost["totals"]["Cost of FTE Gap"]
    first = cols[0]["summary"] if cols else {}
    for c in cols:
        c["delta"] = {k: (round(v - first[k], 2) if isinstance(v, (int, float)) and isinstance(first.get(k), (int, float)) else None)
                      for k, v in c["summary"].items()}
    return {"columns": cols, "cost_visible": show_cost, "currency": currency,
            "week_start": plan.get("week_start") or 0}


def _scenario_summary(upper: list[dict], shift: int = 0) -> dict[str, float | int | None]:
    """Headline numbers of one scenario over the plan's weeks (FTE averaged; need is the peak)."""
    req = _series(upper, REQ_METRICS)
    sup = _series(upper, ("Projected Supply HC",))
    weeks = sorted(req)
    if not weeks:
        return {"avg_required": None, "avg_supply": None, "avg_over_under": None, "peak_hiring_need": None, "weeks_short": 0}  # guard: forward (no weeks)
    gaps = [sup.get(w, 0.0) - req[w] for w in weeks]
    saved = _series(upper, (engine.FTE_SAVED_ROW,))
    extra = {"avg_fte_saved": round(sum(saved.get(w, 0.0) for w in weeks) / len(weeks), 2)} if saved else {}
    return {
        "avg_required": round(sum(req.values()) / len(weeks), 2),
        "avg_supply": round(sum(sup.get(w, 0.0) for w in weeks) / len(weeks), 2),
        "avg_over_under": round(sum(gaps) / len(weeks), 2),
        # From this week on, like every other hiring need (BB8-1, #75).
        **_need_ahead({w: req[w] - sup.get(w, 0.0) for w in weeks}, shift), **extra,
    }


def _need_ahead(short: dict[str, float], shift: int = 0) -> dict:
    """``shift``: calc.util.week_shift, so "this week" is the business area's own."""
    st = shortfall_stats(short, "week", engine.TODAY() - dt.timedelta(days=shift))
    return {"peak_hiring_need": st["peak_shortfall"], "weeks_short": st["periods_short"]}


# ---------------------------------------------------------------------------
# Plan-type specific helpers on the computed upper grid
# ---------------------------------------------------------------------------

REQ_METRICS = ("FTE Required @ Forecast Volume", "FTE Required (#)", "Headcount Required With Shrinkage (#)")
OVER_METRICS = ("FTE Over/Under vs MTP", "FTE Over/Under (#)")
# Workspace cards read the canonical rows first (also present on mixed roll-ups).
CARD_REQ_METRICS = ("FTE Required (#)", "FTE Required @ Forecast Volume", "Headcount Required With Shrinkage (#)")
CARD_OVER_METRICS = ("FTE Over/Under (#)", "FTE Over/Under vs MTP")


def _series(upper: list[dict], metrics: tuple[str, ...]) -> dict[str, float]:
    for m in metrics:
        row = next((r for r in upper if r.get("metric") == m), None)
        if row:
            return {k: float(v or 0.0) for k, v in row.items() if k != "metric" and isinstance(v, (int, float))}
    return {}


def _cv(payload: dict) -> tuple[float, str]:
    """Demand coefficient of variation: typed as a fraction (0.12 = 12%; a value above 1 is
    read as a percentage); blank = a fixed 10% (it is not estimated from forecast accuracy)."""
    raw = to_float(payload.get("cv"))
    if raw is not None and raw > 0:
        return min(raw / 100.0 if raw > 1 else raw, 1.0), "manual"
    return 0.10, "default (10%)"


@router.post("/api/planning/plan/risk-band")
def risk_band(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    with analysis_lane():                      # never takes the grid's calculation share (RC9-4)
        return _risk_band(payload, db)


def _risk_band(payload: dict, db: Db) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    cv, src = _cv(payload)
    inputs = load_inputs(db, plan)
    base_upper = compute(inputs, "week")["upper"]
    base_all = _series(base_upper, REQ_METRICS)
    # Current and future weeks only (review RB5-10): the demand what-if applies from this
    # week on, and past weeks can no longer be staffed (as Monte Carlo and close-the-gap).
    this_w = week_name(engine.TODAY(), week_shift(plan)).isoformat()
    live = [w for w in base_all if w >= this_w]
    if not live:
        # The demand dial applies from this week on, so every percentile of a plan wholly in
        # the past would equal the baseline beside a demand uplift (RB9-10). Say so, as
        # Monte Carlo does.
        return {"status": "no_data", "reason": "This plan has no current or future weeks to staff.",
                "cv": cv, "cv_source": src, "percentiles": [], "past_plan": True}
    keep = set(live)
    from_week = min(keep)
    base = {w: v for w, v in base_all.items() if w in keep}
    z = {"p50": 0.5, "p75": 0.75, "p90": 0.90, "p95": 0.95}
    out = []
    for p in (list_param(payload, "percentiles") or ["p50", "p75", "p90"])[:6]:
        if p not in z:
            continue
        mult = demand_multiplier(z[p], cv)     # the same demand model as Monte Carlo (RB8-2)
        # P50 (multiplier exactly 1) is the plan itself: reuse it (RC-3; same numbers, tested).
        upper = base_upper if mult == 1 else compute(inputs, "week", whatif={"vol_delta": (mult - 1) * 100})["upper"]
        req = _series(upper, REQ_METRICS)
        vals = [v for w, v in req.items() if w in keep]
        out.append({"percentile": p.upper(), "demand_multiplier": round(mult, 4),
                    "avg": round(sum(vals) / len(vals), 2) if vals else None, "peak": round(max(vals), 2) if vals else None})
    bvals = list(base.values())
    return {"status": "ok", "cv": cv, "cv_source": src, "percentiles": out, "from_week": from_week, "past_plan": False,
            "baseline_peak": round(max(bvals), 2)}


def _sigma(cv: float) -> float:
    return math.sqrt(math.log(1 + cv * cv))


def demand_multiplier(prob: float, cv: float) -> float:
    """The demand level at a probability, for the Risk Band and Monte Carlo alike (RB8-2):
    lognormal with median 1 (the plan is the most likely outcome; demand cannot go
    negative) and coefficient of variation ``cv``. P50 is exactly the plan."""
    if prob == 0.5:
        return 1.0
    return math.exp(_sigma(cv) * statistics.NormalDist().inv_cdf(prob))


# Probabilities at which a queue-sized plan is recalculated for Monte Carlo (plus the plan
# itself at P50): Erlang requirements grow less than in proportion to volume and in whole
# agents, so scaling the requirement linearly is wrong for small queues (RB8-2). They are the
# tiles' own percentiles plus a far-tail probe; coverage is located by bisection (refine_curve).
CURVE_PROBS = (0.10, 0.90, 0.95, 0.999)


def _curve_value(ms: list[float], vals: list[float], m: float) -> float:
    """Requirement at demand multiplier m on a monotone piecewise-linear curve; in
    proportion to m beyond its ends."""
    if m <= ms[0]:
        return vals[0] * m / ms[0]
    if m >= ms[-1]:
        return vals[-1] * m / ms[-1]
    j = bisect.bisect_right(ms, m)
    a, b = ms[j - 1], ms[j]
    return vals[j - 1] + (vals[j] - vals[j - 1]) * (m - a) / (b - a)


def _curve_limit(ms: list[float], vals: list[float], supply: float) -> float:
    """The largest multiplier whose requirement the supply still covers. Between two curve
    points the requirement rises in a whole-agent step somewhere, not along a straight line
    (RB10-3: a week read 0.59 covered where the truth was 0.89), so the step is placed at the
    middle of the bracket; refine_curve narrows the brackets that matter."""
    if vals[-1] <= 0:
        return math.inf
    if supply < vals[0]:
        return ms[0] * supply / vals[0] if vals[0] > 0 else math.inf
    j = next((i for i, v in enumerate(vals) if v > supply), None)
    if j is None:
        return ms[-1] * supply / vals[-1]
    return (ms[j - 1] + ms[j]) / 2


def coverage_simulation(req: dict[str, float], sup: dict[str, float], cv: float, draws: int, seed: int,
                        from_week: dt.date, curve: list[tuple[float, dict[str, float]]] | None = None) -> dict | None:
    """Monte Carlo demand risk, week by week (review RB-9).

    Only the current and future weeks count (past weeks cannot be staffed any more). Each
    draw takes ONE demand multiplier m (demand_multiplier's lognormal, as the Risk Band)
    and applies it to every week (a level error that persists); the draw is covered when
    the requirement at m is within supply in EVERY week: a surplus in a quiet week cannot
    serve a peak week. The requirement at m is req_w x m for a plan that scales in
    proportion, else read from ``curve``: the plan recalculated at several multipliers
    (RB8-2). Returns P(every week covered), per-week coverage, the expected number of
    short weeks and the required-FTE percentiles of the peak week.
    """
    weeks = sorted(w for w in req if dt.date.fromisoformat(w) >= from_week)
    if not weeks or not any(req[w] for w in weeks):
        return None
    sigma = _sigma(cv)
    # Statistical simulation (not security-sensitive); seeded per plan for repeatable results.
    rng = random.Random(seed)  # nosec B311
    mults = sorted(math.exp(rng.gauss(0.0, sigma)) for _ in range(draws))
    supply = {w: sup.get(w, 0.0) for w in weeks}
    if curve:
        ms, line = _curve_lines(req, curve, weeks)
        req_at = lambda w, m: _curve_value(ms, line[w], m)  # noqa: E731
        limit = {w: _curve_limit(ms, line[w], supply[w]) for w in weeks}
    else:
        req_at = lambda w, m: req[w] * m  # noqa: E731
        # Week w is covered by every draw with m <= supply / required (a threshold, as m is common).
        limit = {w: (supply[w] / req[w]) if req[w] > 0 else math.inf for w in weeks}
    covered_w = {w: bisect.bisect_right(mults, limit[w] + 1e-12) / draws for w in weeks}
    all_limit = min(limit.values())
    cover_all = bisect.bisect_right(mults, all_limit + 1e-12) / draws
    short_weeks = sum(1 - covered_w[w] for w in weeks)
    # The tiles' percentiles are the demand model's exact ones, as in the Risk Band, so P50 is the
    # plan itself (RC9-4: the sample quantile of 2,000 draws was ~0.3 % off). The draws give the
    # probabilities and the mean.
    q = lambda p: demand_multiplier(p, cv)  # noqa: E731
    peak = max(weeks, key=lambda w: (req[w], req[w] - supply[w]))   # the week with the highest requirement
    # Peak at a percentile: the highest week at that demand level, which need not be the plan's
    # peak week (Erlang steps one week up first; RB9-2). The Risk Band's peak works the same way.
    peak_at = lambda m: max(req_at(w, m) for w in weeks)  # noqa: E731
    peak_p90 = max(weeks, key=lambda w: (req_at(w, q(0.90)), w == peak))
    return {
        "weeks_considered": len(weeks), "first_week": weeks[0], "peak_week": peak,
        "supply": round(supply[peak], 2), "required_peak_base": round(req[peak], 2),
        "peak_week_p90": peak_p90,
        "required_p10": round(peak_at(q(0.10)), 2), "required_p50": round(peak_at(q(0.50)), 2),
        "required_p90": round(peak_at(q(0.90)), 2), "required_p95": round(peak_at(q(0.95)), 2),
        "required_mean": round(sum(peak_at(m) for m in mults) / draws, 2),
        "coverage_prob": round(cover_all, 4), "shortfall_prob": round(1 - cover_all, 4),
        "expected_short_weeks": round(short_weeks, 2),
        "requirement_model": "recalculated" if curve else "proportional",
        "coverage_by_week": [{"week": w, "required": round(req[w], 2), "supply": round(supply[w], 2),
                              "required_p90": round(req_at(w, q(0.90)), 2), "coverage_prob": round(covered_w[w], 4)}
                             for w in weeks],
    }


def _scales_in_proportion(base: dict[str, float], probe: dict[str, float], m: float, weeks: list[str]) -> bool:
    return all(abs(probe.get(w, 0.0) - base[w] * m) <= max(0.005 * base[w] * m, 0.01) for w in weeks)


@router.post("/api/planning/plan/monte-carlo")
def monte_carlo(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    draws = int(min(max(to_float(payload.get("draws"), 2000) or 2000, 100), 10000))
    cv, src = _cv(payload)
    with analysis_lane():
        return {**plan_coverage(load_inputs(db, plan), cv, draws, pid), "cv_source": src}


def requirement_curve(inputs: Any, req: dict[str, float], cv: float, weeks: list[str]) -> list | None:
    """None when the plan's requirement scales in proportion to demand (Back Office, FTE
    demand, billable: one probe proves it and keeps the fast path); else the plan
    recalculated at the CURVE_PROBS demand levels (queue-sized plans, RB8-2)."""
    at = lambda m: _series(compute(inputs, "week", whatif={"vol_delta": (m - 1) * 100})["upper"], REQ_METRICS)  # noqa: E731
    m_hi = demand_multiplier(CURVE_PROBS[-1], cv)
    probe = at(m_hi)
    if _scales_in_proportion(req, probe, m_hi, weeks):
        return None
    return [(m_hi, probe)] + [(m, at(m)) for m in (demand_multiplier(p, cv) for p in CURVE_PROBS[:-1])]


def _curve_lines(req: dict[str, float], curve: list, weeks: list[str]) -> tuple[list[float], dict[str, list[float]]]:
    pts = sorted([(1.0, req), *curve], key=lambda t: t[0])
    ms = [m for m, _ in pts]
    line: dict[str, list[float]] = {}
    for w in weeks:
        run, vals = 0.0, []
        for _m, r in pts:
            run = max(run, float(r.get(w, 0.0)))        # never less at higher demand
            vals.append(run)
        line[w] = vals
    return ms, line


def refine_curve(inputs: Any, req: dict[str, float], sup: dict[str, float], curve: list, weeks: list[str],
                 cv: float | None = None) -> list:
    """An Erlang requirement rises in whole-agent steps; between two curve points the step can
    sit anywhere. Locate the demand level where the FIRST week runs short with a few more
    recalculations: bisection on "any week short", across all weeks (RB9-1: bisecting only the
    week that looked binding on straight lines overstated P(every week covered))."""
    def short(r: dict[str, float]) -> bool:
        return any(float(r.get(w, 0.0)) > sup.get(w, 0.0) + 1e-9 for w in weeks)

    def at(m: float) -> dict[str, float]:
        return _series(compute(inputs, "week", whatif={"vol_delta": (m - 1) * 100})["upper"], REQ_METRICS)

    out = list(curve)
    pts = sorted([(1.0, req), *curve], key=lambda t: t[0])
    bad = [m for m, r in pts if short(r)]
    if not bad:
        return out                                   # covered up to the far tail
    hi = min(bad)
    ok = [m for m, r in pts if m < hi and not short(r)]
    if ok:
        lo = max(ok)
    else:
        lo = demand_multiplier(0.001, cv) if cv else hi / 2
        r_lo = at(lo)
        out.append((lo, r_lo))
        if short(r_lo):                              # short even at the 0.1 % demand level
            return _refine_weeks(at, req, sup, out, weeks)
    for _ in range(4):
        mid = (lo + hi) / 2
        r = at(mid)
        out.append((mid, r))
        if short(r):
            hi = mid
        else:
            lo = mid
    return _refine_weeks(at, req, sup, out, weeks)


def _refine_weeks(at: Any, req: dict[str, float], sup: dict[str, float], curve: list, weeks: list[str]) -> list:
    """Per-week coverage (RB10-3, decision: a few extra recalculations): each week runs short
    at its own Erlang step. A few more recalculations, each in the bracket that the most weeks'
    steps still fall in, so per-week coverage is read off a narrow bracket, not a wide one."""
    out = list(curve)
    for _ in range(5):
        ms, line = _curve_lines(req, out, weeks)
        brackets: dict[tuple[float, float], int] = {}
        for w in weeks:
            vals, s = line[w], sup.get(w, 0.0)
            j = next((i for i, v in enumerate(vals) if v > s + 1e-9), None)
            if j and ms[j] - ms[j - 1] > 0.002 * ms[j]:
                brackets[(ms[j - 1], ms[j])] = brackets.get((ms[j - 1], ms[j]), 0) + 1
        if not brackets:
            break
        a, b = max(brackets, key=lambda k: (brackets[k], k[1] - k[0]))
        mid = (a + b) / 2
        out.append((mid, at(mid)))
    return out


def plan_coverage(inputs: Any, cv: float, draws: int, seed: int) -> dict:
    """Monte Carlo for a plan's inputs: the requirement at each demand level is the plan's
    own, recalculated where it does not scale in proportion (RB8-2)."""
    res = compute(inputs, "week")
    req = _series(res["upper"], REQ_METRICS)
    sup = _series(res["upper"], ("Projected Supply HC",))
    if not req or not any(req.values()):
        return {"status": "no_data", "reason": "No requirement in this plan yet."}
    this_w = week_name(engine.TODAY(), week_shift(inputs.plan))
    live = [w for w in req if dt.date.fromisoformat(w) >= this_w]
    curve = requirement_curve(inputs, req, cv, live) if live else None
    if curve:
        curve = refine_curve(inputs, req, sup, curve, live, cv=cv)
    sim = coverage_simulation(req, sup, cv, draws, seed, this_w, curve)
    if sim is None:
        return {"status": "no_data", "reason": "No requirement in the current or future weeks of this plan."}
    return {"status": "ok", "draws": draws, "cv": cv, "method": "every_week", **sim}


@router.post("/api/planning/plan/hiring-plan")
def hiring_plan(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    with analysis_lane():                      # never takes the grid's calculation share (RC9-4)
        return _hiring_plan(payload, db)


def _hiring_plan(payload: dict, db: Db) -> dict:
    """Constraint-aware hiring solver: schedule classes so that graduates reach
    production by each week with a shortfall, after training + nesting lead time,
    within the site's hiring limits (Settings › Hiring limits). Read-only: it never
    changes the plan (Apply does)."""
    pid = _pid(payload)
    plan = get_plan(db, pid)
    h = _solve_hiring_plan(load_inputs(db, plan), payload.get("params"))
    if not h["weeks"]:
        return {"status": "no_data", "reason": "No requirement in this plan yet."}
    weeks, shortfall, classes, residual, too_soon = h["weeks"], h["shortfall"], h["classes"], h["residual"], h["too_soon"]
    out, limits, lead, tw, nw = h["out"], h["limits"], h["lead"], h["tw"], h["nw"]
    attr_source, avg_attr = h["attr_source"], h["avg_attr"]
    return {"status": "ok", "weeks": weeks, "shortfall_before": [round(x, 2) for x in shortfall],
            "classes": classes,
            "too_soon_weeks": too_soon, "lead_weeks": lead, "training_weeks": tw, "nesting_weeks": nw,
            "attrition_source": attr_source,
            "attrition_weekly_pct": round(avg_attr, 3),
            "earliest_production_week": (dt.date.fromisoformat(out["earliest_start_week"]) + dt.timedelta(weeks=lead)).isoformat(),
            "earliest_start_week": out["earliest_start_week"],
            "limits": limits.as_dict(), "unclosed": out["unclosed"],
            "summary": {"total_grads": sum(c["grads_needed"] for c in classes), "num_classes": len(classes),
                        "total_expected_graduates": round(sum(c["expected_graduates"] for c in classes), 2),
                        "weeks_short_before": sum(1 for x in shortfall if x > 0.01),
                        "weeks_short_after": sum(1 for x in residual if x > 0.01),
                        "weeks_too_soon": len(too_soon),
                        "peak_shortfall_before": round(max(shortfall), 2), "peak_shortfall_after": round(max(residual), 2),
                        "first_uncoverable_week": too_soon[0] if too_soon else None}}


def _hiring_context(inputs: Any, p: Any, no_buffer: bool = False) -> dict:
    """Everything the hiring solves need for one plan (shared by the hiring solver,
    close-the-gap and the business-area optimiser): week-grain requirement and supply,
    training / nesting weeks, attrition eroding new hires (typed, tenure bands or the
    plan's own), the site's hiring limits and the classes already planned.

    ``keep(start, prod, week)`` is the share of a class's starters in production in
    ``week``; ``coefs(start)`` gives the same figures for every week at once (fast path
    for the optimiser, equal to ``keep`` by test)."""
    if p is not None and not isinstance(p, dict):
        raise HTTPException(422, "params must be an object")
    p = p or {}
    today = engine.TODAY()
    shift = week_shift(inputs.plan)          # the solves count in week names; the engine in days
    today_w = week_name(today, shift)
    s_now = {**engine.DEFAULT_SETTINGS, **(inputs.settings_for(today_w) or {})}
    # Training/nesting weeks: the planner's figures, else 4 and Settings nesting (0 included,
    # RB12-8: a saved 0 used to become 2).
    tw_default, nw_default = class_phase_defaults(s_now)
    tw = int(min(max(to_float(p.get("training_weeks"), tw_default) or 0, 0), 52))
    nw = int(min(max(to_float(p.get("nesting_weeks"), nw_default) or 0, 0), 52))
    buffer = 0.0 if no_buffer else (to_float(p.get("buffer_pct"), 0) or 0) / 100.0
    res = compute(inputs, "week")
    req = _series(res["upper"], REQ_METRICS)
    sup = _series(res["upper"], ("Projected Supply HC",))
    ot_hours = _series(res["tables"].get("fw", []), ("Overtime Hours (#)",))
    weeks = sorted(req)
    if not weeks:
        return {"weeks": []}
    lead = tw + nw
    # Losses before production are the training / nesting throughput (at the settings in
    # force on the class start, as the engine applies them). Attrition then erodes the
    # graduates from production on: the planner's weekly figure if given; else the
    # plan's tenure bands (tenure counted from the class start, erosion from production,
    # exactly as the engine does); else the plan's own flat planned attrition.
    typed = to_float(p.get("attrition_weekly_pct"))
    ctx = engine.Ctx(inputs, None)
    model = engine.AttritionModel(ctx)
    wk_dates = [dt.date.fromisoformat(w) for w in weeks]
    if typed is not None:
        attr_by_week = {w: min(max(typed, 0.0), 100.0) / 100.0 for w in weeks}
        attr_source = "params"
    elif model.tenure_on:
        attr_by_week = {}
        attr_source = "tenure"
    else:
        planned = _series(res["tables"].get("attr", []), ("Planned Attrition %",))
        attr_by_week = {w: min(max(planned.get(w, 0.0), 0.0), 100.0) / 100.0 for w in weeks}
        attr_source = "plan"

    tp_cache: dict[dt.date, tuple[float, float]] = {}

    def _tp(start: dt.date) -> tuple[float, float]:
        if start not in tp_cache:
            tp_cache[start] = engine.class_throughput({**engine.DEFAULT_SETTINGS, **(inputs.settings_for(start) or {})},
                                                      nw > 0)
        return tp_cache[start]

    def throughput(start: dt.date) -> float:
        tp_train, tp_nest = _tp(start)
        return tp_train * tp_nest

    # Survival of graduates between two dates, in one cumulative pass (RC12-5: keep/paid used
    # to rescan every plan week on every call, cubic in the plan length). A 100 % week is kept
    # apart, so a class reaching production after it is not wiped out (RB12-10), as in the engine.
    cum: list[tuple[float, int]] = []
    parts = (1.0, 0)
    for wj in wk_dates:
        if attr_source != "tenure":
            parts = engine.survival_step(parts, 1 - attr_by_week[wj.isoformat()])
        cum.append(parts)

    def survives(start: dt.date, prod: dt.date, week: dt.date) -> float:
        """Share of a class's graduates (production ``prod``) still there in ``week``."""
        if attr_source == "tenure":
            curve = model.survival(ctx.named(start))
            return engine.survival_between(curve.parts.get(ctx.named(prod), (1.0, 0)), curve.parts.get(ctx.named(week), (1.0, 0)))
        i, j = bisect.bisect_right(wk_dates, week) - 1, bisect.bisect_right(wk_dates, prod) - 1
        if i <= j or i < 0:
            return 1.0
        return engine.survival_between(cum[j] if j >= 0 else None, cum[i])

    limits = replace(HiringLimits.of(s_now), shift=shift)

    def days_of(week: dt.date) -> list[dt.date]:
        return [ctx.named(week) + dt.timedelta(days=i) for i in range(7)]

    def worked(week: dt.date) -> list[dt.date]:
        """The days of a week the engine averages supply over."""
        return ctx.level_days(days_of(week))

    def nest(start: dt.date, week: dt.date) -> float:
        """Share of week ``week`` a starter of the class gives while nesting, as the engine
        counts it (review RB7-3): training pass rate x nesting productivity, day by day
        from the nesting start (no attrition before production)."""
        if nw <= 0:
            return 0.0
        ne_s = limits.start_date(start) + dt.timedelta(weeks=tw)
        prod_s = ne_s + dt.timedelta(weeks=nw)
        if days_of(week)[-1] < ne_s or days_of(week)[0] >= prod_s:
            return 0.0
        tp_train = _tp(start)[0]     # the training pass rate does not depend on nesting
        ds = worked(week)
        return sum(tp_train * engine._nesting_productivity(ctx, d, ne_s) for d in ds if ne_s <= d < prod_s) / len(ds)

    def share(start: dt.date, week: dt.date) -> float:
        """Share of week ``week`` a graduate of the class starting in week ``start`` gives,
        exactly as the engine counts it (review RB-8): production starts on the class's
        start weekday (so a mid-week start gives part of its first production week) and
        the SDA ramp-up loss applies in the first production weeks."""
        prod_s = limits.start_date(start) + dt.timedelta(weeks=lead)
        ds = worked(week)
        return sum(1.0 - engine._sda_loss(ctx, d, prod_s) for d in ds if d >= prod_s) / len(ds)

    def keep(start: dt.date, prod: dt.date, week: dt.date) -> float:
        return throughput(start) * survives(start, prod, week) * share(start, week) + nest(start, week)

    def in_production(start: dt.date, week: dt.date) -> float:
        """Share of week ``week`` a graduate is in production (paid as an agent): from the class's
        production day, with no SDA ramp-up loss (people are paid in full while ramping)."""
        prod_s = limits.start_date(start) + dt.timedelta(weeks=lead)
        ds = ctx.pay_days(days_of(week))
        return sum(1 for d in ds if d >= prod_s) / len(ds)

    def paid(start: dt.date, prod: dt.date, week: dt.date) -> float:
        """Graduates paid in production in week ``week`` (RB11-5): survivors, no nesting output
        (nesting weeks are paid as trainee weeks) and no SDA share."""
        return throughput(start) * survives(start, prod, week) * in_production(start, week)

    # Weeks after the production week before a graduate counts in full (mid-week start,
    # SDA ramp-up): the solver starts classes that much earlier when it can.
    ramp_weeks = 0
    while ramp_weeks < 26 and share(today_w, today_w + dt.timedelta(weeks=lead + ramp_weeks)) < 1 - 1e-9:
        ramp_weeks += 1
    existing = []
    for c in inputs.classes:
        if class_dropped(c):
            continue
        cd = engine._class_dates(ctx, c)
        size = to_float(c.get("grads_needed"), 0.0) or 0.0
        if not cd or size <= 0:
            continue
        tr_s, tr_e = cd[0], cd[1]
        tws, t = [], week_name(tr_s, shift)
        while t <= week_name(tr_e, shift) and len(tws) < 104:
            tws.append(t)
            t += dt.timedelta(weeks=1)
        if tr_e < tr_s + dt.timedelta(days=1) and to_float(c.get("training_weeks")) in (None, 0):
            tws = []  # no training phase
        existing.append(ExistingClass(tr_s, tws, size))

    def coefs(start: dt.date) -> dict[str, float]:
        """keep(start, start + lead, week) for every plan week, in one pass."""
        prod = start + dt.timedelta(weeks=lead)
        tp = throughput(start)
        out_c: dict[str, float] = {}
        if attr_source == "tenure":
            curve = model.survival(ctx.named(start))
            base = curve.parts.get(ctx.named(prod), (1.0, 0))
        f, ramped = 1.0, False
        first = prod - dt.timedelta(weeks=nw + 1)   # nesting weeks count too (RB7-3)
        for wj in wk_dates:
            if wj < first:
                continue
            if attr_source == "tenure":
                surv = engine.survival_between(base, curve.parts.get(ctx.named(wj), (1.0, 0)))
            else:
                if prod < wj:
                    f *= 1 - attr_by_week[wj.isoformat()]
                surv = f
            # The ramp-up share only rises after production starts; once a week counts
            # in full, every later week does too.
            sh = 1.0 if ramped else share(start, wj)
            ramped = ramped or (wj > prod and sh >= 1 - 1e-12)
            v = tp * surv * sh + nest(start, wj)
            if v > 0:
                out_c[wj.isoformat()] = v
        return out_c

    return {"today": today, "today_w": today_w, "tw": tw, "nw": nw, "buffer": buffer, "res": res, "req": req,
            "sup": sup, "ot_hours": ot_hours, "weeks": weeks, "lead": lead, "attr_source": attr_source,
            "attr_by_week": attr_by_week, "model": model, "limits": limits, "keep": keep, "coefs": coefs, "paid": paid,
            "throughput": throughput, "ramp_weeks": ramp_weeks, "existing": existing, "wk_dates": wk_dates,
            "settings_now": s_now,
            # Hours one FTE can work each week (paid hours less closed holidays): overtime and
            # agency are bought in worked hours (review RB5-9).
            "avail": {w: ctx.avail_hours(ctx.named(wj).isoformat(), "week") for w, wj in zip(weeks, wk_dates)}}


def _solve_hiring_plan(inputs: Any, p: Any, no_buffer: bool = False) -> dict:
    """The limit-aware hiring solve shared by the hiring solver and close-the-gap:
    week-grain requirement and supply, attrition eroding new hires (typed, tenure
    bands or the plan's own), and the site's hiring limits."""
    hc = _hiring_context(inputs, p, no_buffer)
    if not hc["weeks"]:
        return {"weeks": []}
    today, today_w, tw, nw, buffer = hc["today"], hc["today_w"], hc["tw"], hc["nw"], hc["buffer"]
    req, sup, ot_hours, weeks, lead = hc["req"], hc["sup"], hc["ot_hours"], hc["weeks"], hc["lead"]
    attr_source, attr_by_week, model, limits = hc["attr_source"], hc["attr_by_week"], hc["model"], hc["limits"]
    keep, ramp_weeks, existing, wk_dates = hc["keep"], hc["ramp_weeks"], hc["existing"], hc["wk_dates"]
    # Weeks already over can no longer be staffed: they are not a hiring need, a "too soon"
    # warning or an unclosed gap (RB8-7, #75). The arrays stay aligned for the chart.
    first_open = today_w.isoformat()
    shortfall = [max(req[w] * (1 + buffer) - sup.get(w, 0.0), 0.0) if str(w)[:10] >= first_open else 0.0
                 for w in weeks]
    out = solve_hiring(weeks, shortfall, today_w, tw, nw, limits, keep, existing, ramp_weeks=ramp_weeks, today=today,
                       counts_nesting=True, paid=hc["paid"])
    classes, residual, too_soon = out["classes"], out["residual"], out["too_soon"]
    for c in classes:
        # Class size = starters; this many are expected to reach production.
        sd = dt.date.fromisoformat(c["start_week"])
        tp_train, tp_nest = engine.class_throughput({**engine.DEFAULT_SETTINGS, **(inputs.settings_for(sd) or {})}, nw > 0)
        c["expected_graduates"] = round(c["grads_needed"] * tp_train * tp_nest, 2)
        c["trainee_fte_weeks"] = round(c["grads_needed"] * tw + c["grads_needed"] * tp_train * nw, 4)
    avg_attr = (sum(attr_by_week.values()) / len(weeks) * 100) if attr_by_week else \
        sum(model.rate(model.ctx.named(w), model.ctx.named(today_w)) for w in wk_dates) / len(wk_dates)
    return {"weeks": weeks, "req": req, "sup": sup, "shortfall": shortfall, "classes": classes,
            "residual": residual, "too_soon": too_soon, "out": out, "limits": limits, "lead": lead,
            "tw": tw, "nw": nw, "attr_source": attr_source, "avg_attr": avg_attr, "ot_hours": ot_hours,
            "avail": hc["avail"]}


@router.post("/api/planning/plan/close-gap")
def close_the_gap(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Cost of closing the plan's shortfall by hiring (the hiring solver's classes, which
    respect the lead time), overtime (capped), agency, or a blend, side by side.

    Analysis only: nothing is saved and the plan's approval state is untouched. Uses the
    plan of record (no personal what-if), like the hiring solver."""
    pid = _pid(payload)
    plan = get_plan(db, pid)
    if not can_see_costs(db, plan["business_area"]):
        raise HTTPException(403, "Costs are visible to planners and admins of this plan's business area only.")
    inputs = load_inputs(db, plan, with_cost=True)
    # The same limit-aware solve as the hiring solver (no buffer: cost the gap itself).
    h = _solve_hiring_plan(inputs, payload.get("params"), no_buffer=True)
    if not h["weeks"]:
        return {"status": "no_data", "reason": "No requirement in this plan yet."}
    today = engine.TODAY()
    solved = {"shortfall": h["shortfall"], "added": h["out"]["added"], "added_paid": h["out"].get("added_paid"),
              "residual": h["residual"],
              "classes": h["classes"], "too_soon": h["too_soon"]}
    out = close_gap(inputs.cost, h["weeks"], h["req"], h["sup"], float(plan["ft_weekly_hours"] or 40.0), today - dt.timedelta(days=week_shift(plan)), solved,
                    h["tw"], h["nw"], h["ot_hours"], avail_hours=h.get("avail"))
    return {**out, "training_weeks": h["tw"], "nesting_weeks": h["nw"], "attrition_source": h["attr_source"]}


def _next_class_ref(db: Db, classes: list[dict], pid: int) -> str:
    """A reference no class of the plan has, nor one with recorded hiring results: those outlive
    a removed class, and a new class under its reference would take them over."""
    n = len(classes) + 1
    refs = {str(c.get("class_reference") or "").strip().lower() for c in [*classes, *hiring_actuals_for(db, [pid])]}
    while f"nh-{pid}-{n:03d}" in refs:
        n += 1
    return f"NH-{pid}-{n:03d}"


def _this_week(plan: dict) -> dt.date:
    """The name of the plan's business area's current week."""
    return week_name(engine.TODAY(), week_shift(plan))


def _plan_class_defaults(db: Db, plan: dict) -> tuple[int, int]:
    """Training and nesting weeks for a plan's new classes when none are given: 4, and the
    plan's Settings nesting weeks (0 included, RB12-8). Shared by the hiring solver's Apply
    and the optimiser."""
    keys = plan_settings_keys(plan)
    s_now = {**engine.DEFAULT_SETTINGS, **(make_settings_resolver(db, keys)(_this_week(plan)) or {})}
    return class_phase_defaults(s_now)


@router.post("/api/planning/plan/hiring-plan/apply")
def apply_hiring_plan(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    _require_write(db, pid)
    tw_d, nw_d = _plan_class_defaults(db, plan)
    tw = int(min(max(to_float(payload.get("training_weeks"), tw_d) or 0, 0), 52))
    nw = int(min(max(to_float(payload.get("nesting_weeks"), nw_d) or 0, 0), 52))
    _lock_plan(db, pid)
    classes = load_table(db, pid, "nh_classes")
    classes = classes if isinstance(classes, list) else []
    before = copy.deepcopy(classes)
    from ..domain import auto_dates

    asked = list_param(payload, "classes", (dict,))
    if len(asked) + len(classes) > 1000:
        raise HTTPException(422, "A plan can hold at most 1,000 classes.")
    for i, c in enumerate(asked, start=1):
        start = to_date(c.get("start_date")) or to_date(c.get("start_week"))
        grads = int(to_float(c.get("grads_needed"), 0) or 0)
        if not start or grads <= 0:
            raise HTTPException(422, f"Class {i} has no {'start date' if not start else 'number of starters'}. Nothing was saved.")
        if week_name(start, week_shift(plan)) < _this_week(plan):
            raise HTTPException(422, f"Class {i} starts on {start.isoformat()}, before this week. Work the hiring plan out again. "
                                     "Nothing was saved.")
        classes.append(auto_dates({"class_reference": _next_class_ref(db, classes, pid), "source_system_id": "hiring-solver",
                                   "emp_type": "full-time", "status": "tentative", "class_type": "ramp-up", "class_level": "new-agent",
                                   "grads_needed": grads, "billable_hc": 0, "training_weeks": tw, "nesting_weeks": nw,
                                   "induction_start": "", "training_start": start.isoformat(), "training_end": "",
                                   "nesting_start": "", "nesting_end": "", "production_start": "",
                                   "created_by": _actor_name(db), "created_by_id": db.user_id,
                                   "created_ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}))
    if len(classes) != len(before):
        save_table(db, pid, "nh_classes", classes)
        db.activity("applied hiring plan", "newhire", pid, {"diff": row_changes(before, classes, "classes")})
        _reopen_if_signed_off(db, pid, "hiring plan applied")
    return {"status": "saved", "rows": classes}


# ---------------------------------------------------------------------------
# New-hire classes (per plan)
# ---------------------------------------------------------------------------

CLASS_TYPES = [{"label": v.replace("-", " ").title(), "value": v} for v in ("ramp-up", "backfill", "growth", "cross-skill")]
CLASS_LEVELS = [{"label": v.replace("-", " ").title(), "value": v} for v in ("new-agent", "experienced", "upskill")]


@router.get("/api/planning/plan/new-hire/classes")
def get_classes(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    plan = get_plan(db, plan_id)
    from ..domain import current_classes

    rows = load_table(db, plan_id, "nh_classes")
    rows = current_classes(rows if isinstance(rows, list) else [], lambda: _plan_class_nesting(db, plan))
    return {"rows": rows, "class_types": CLASS_TYPES, "class_levels": CLASS_LEVELS}


def _plan_class_nesting(db: Db, plan: dict):
    from ..calc.loader import plan_class_nesting

    return plan_class_nesting(db, plan)


@router.post("/api/planning/plan/new-hire/classes")
def save_classes(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    from ..domain import normalize_new_hire

    _lock_plan(db, pid)
    rows = normalize_new_hire(as_rows(payload.get("rows"), 1000), nesting_for=_plan_class_nesting(db, plan),
                              stored=load_table(db, pid, "nh_classes"))
    before = load_table(db, pid, "nh_classes")
    save_table(db, pid, "nh_classes", rows)
    if (load_table(db, pid, "nh_classes") or []) != (before or []):
        _reopen_if_signed_off(db, pid, "new hire classes")
    _log_rows(db, pid, "nh_classes", before, rows)
    return {"status": "saved", "rows": rows}


@router.post("/api/planning/plan/new-hire/class")
def add_class(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        raise HTTPException(422, "data must be an object")
    if not to_date(data.get("training_start")):
        raise HTTPException(422, "training_start is required")
    from ..domain import normalize_new_hire

    _lock_plan(db, pid)
    classes = load_table(db, pid, "nh_classes")
    classes = classes if isinstance(classes, list) else []
    row = normalize_new_hire([{**data, "class_reference": data.get("class_reference") or _next_class_ref(db, classes, pid)}],
                             nesting_for=_plan_class_nesting(db, plan))[0]
    ref = str(row["class_reference"]).strip()
    if any(str(c.get("class_reference") or "").strip().lower() == ref.lower() for c in classes):
        raise HTTPException(409, f"This plan already has a class with the reference {ref}. Use another one.")
    row["created_by"], row["created_by_id"] = _actor_name(db), db.user_id
    row["created_ts"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    classes.append(row)
    save_table(db, pid, "nh_classes", classes)
    db.activity(f"added new hire class {row['class_reference']}", "newhire", pid,
                {"diff": row_changes(classes[:-1], classes, "classes")})
    _reopen_if_signed_off(db, pid, f"added class {row['class_reference']}")
    return {"status": "saved", "rows": classes}


@router.post("/api/planning/plan/new-hire/confirm")
def confirm_classes(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    get_plan(db, pid)
    _require_write(db, pid)
    refs = {str(v).strip().lower() for v in list_param(payload, "class_refs", (str, int)) if str(v).strip()}
    _lock_plan(db, pid)
    classes = load_table(db, pid, "nh_classes")
    classes = classes if isinstance(classes, list) else []
    changed = False
    before = copy.deepcopy(classes)
    for c in classes:
        if str(c.get("class_reference") or "").strip().lower() in refs and c.get("status") != "confirmed" and not class_dropped(c):
            c["status"] = "confirmed"
            changed = True
    if changed:
        save_table(db, pid, "nh_classes", classes)
        db.activity("confirmed new hire class", "newhire", pid, {"diff": row_changes(before, classes, "classes")})
        _reopen_if_signed_off(db, pid, "confirmed new hire class")
    return {"status": "saved", "rows": classes}


# ---------------------------------------------------------------------------
# Approval workflow
# ---------------------------------------------------------------------------

TRANSITIONS = {
    "draft": {"submit": "submitted"},
    "rejected": {"submit": "submitted"},
    "submitted": {"approve": "approved", "reject": "rejected", "withdraw": "draft"},
    "approved": {"reopen": "draft"},
}


def _approval(db: Db, pid: int) -> dict:
    st = load_table(db, pid, "approval")
    return st if isinstance(st, dict) and st else {"status": "draft", "history": []}


def _reopen_if_signed_off(db: Db, pid: int, change: str) -> None:
    """Decision R-4: any edit to the plan's inputs sends a submitted or approved plan back
    to Draft, with an attributed history entry and an activity-log line."""
    st = _approval(db, pid)
    prev = st.get("status")
    if prev not in ("submitted", "approved"):
        return
    label = "approval" if prev == "approved" else "submission"
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    actor = _actor_name(db)
    note = f"edited after {label} → draft ({change})"
    entry = {"action": "edited", "status": "draft", "from": prev, "actor": actor, "actor_id": db.user_id, "ts": now, "note": note}
    st = {**st, "status": "draft", "actor": actor, "actor_id": db.user_id, "ts": now, "note": note,
          "history": (st.get("history") or [])[-99:] + [entry]}
    submitter = st.pop("submitted_by", None)
    save_table(db, pid, "approval", st)
    db.activity(f"edited after {label} → draft", "approval", pid, {"from": prev, "change": change[:200]})
    if prev == "approved":
        notify.plan_event(db, db.settings, get_plan(db, pid), "edited", submitted_by=submitter, change=change)


def _approval_out(db: Db, st: dict, pid: int) -> dict:
    """Approval state with each actor resolved from their user id to their current name."""
    show_email = _can_write_plan(db, int(pid))
    hist = _with_people(db, list(st.get("history") or []), "actor_id", "actor", show_email)
    top = _with_people(db, [st], "actor_id", "actor", show_email)[0]
    return {**top, "history": hist}


def _actions(state: dict, db: Db, plan: dict) -> list[str]:
    acts = list(TRANSITIONS.get(state.get("status", "draft"), {}))
    # Same business-area rule as RLS (app.has_ba_role): case and surrounding spaces ignored (RA-3).
    is_admin_for_ba = access(db.principal).rank(plan["business_area"]) >= _ROLE_RANK[ROLE_ADMIN]
    if not is_admin_for_ba:
        acts = [a for a in acts if a not in ("approve", "reject", "reopen")]
    submitter = state.get("submitted_by")
    if submitter is not None and submitter == db.user_id:
        # Separation of duties: whoever submitted cannot approve or reject it.
        acts = [a for a in acts if a not in ("approve", "reject")]
    elif "withdraw" in acts and not is_admin_for_ba:
        acts = [a for a in acts if a != "withdraw"]  # only the submitter (or an admin) can withdraw
    if not _can_write_plan(db, int(plan["id"])) or plan.get("status") == "history":
        acts = []        # a History plan is frozen: nothing to submit or approve (RC12-11)
    return acts


@router.get("/api/planning/plan/approval")
def get_approval(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    plan = get_plan(db, plan_id)
    st = _approval(db, plan_id)
    return {**_approval_out(db, st, plan_id), "available_actions": _actions(st, db, plan)}


@router.post("/api/planning/plan/approval")
def post_approval(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    _lock_plan(db, pid)
    st = _approval(db, pid)
    action = str(payload.get("action") or "")
    if action in ("approve", "reject") and st.get("status") == "submitted" and st.get("submitted_by") == db.user_id:
        raise HTTPException(403, "You cannot approve or reject a plan you submitted (separation of duties)")
    if action not in _actions(st, db, plan):
        raise HTTPException(403 if action in ("approve", "reject", "reopen") else 409, f"Action '{action}' is not allowed now")
    entry_from = st.get("status", "draft")
    new_status = TRANSITIONS[entry_from][action]
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    entry = {"action": action, "status": new_status, "actor": _actor_name(db), "actor_id": db.user_id, "ts": now,
             "note": text(payload.get("note"), 500)}
    st = {**st, "status": new_status, "actor": entry["actor"], "actor_id": db.user_id, "ts": now, "note": entry["note"],
          "history": (st.get("history") or [])[-99:] + [entry]}
    if action == "submit":
        st["submitted_by"] = db.user_id
    save_table(db, pid, "approval", st)
    db.activity(f"{action} plan", "approval", pid, {"status": new_status, "from": entry_from, "note": entry["note"]})
    if new_status == "approved":
        # Freeze the approved plan as a baseline (not an edit of the plan).
        from .governance import take_baseline

        take_baseline(db, plan, name=f"Approved {now[:10]}", kind="approval", note=entry["note"])
    # Queued in a savepoint: a notification problem never undoes the approval action.
    notify.plan_event(db, db.settings, plan, action, entry["note"], submitted_by=st.get("submitted_by"))
    return {**_approval_out(db, st, pid), "available_actions": _actions(st, db, plan)}


# ---------------------------------------------------------------------------
# Compare / portfolio views
# ---------------------------------------------------------------------------

@router.post("/api/planning/plan/compare")
def compare(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    a = get_plan(db, _pid(payload))
    grain = str(payload.get("grain") or "week").lower()
    grain = grain if grain in ("interval", "day", "week", "month") else "week"
    ivl_date = text(payload.get("interval_date")) or None
    baseline = None
    b = None
    if payload.get("compare_baseline_id") not in (None, ""):
        # Compare with a frozen baseline of this plan (week or month grain only).
        from .governance import _load_baseline, baseline_upper

        if grain not in ("week", "month"):
            raise HTTPException(422, "A baseline can be compared at week or month grain")
        baseline = _load_baseline(db, payload.get("compare_baseline_id"), int(a["id"]))
    else:
        b = get_plan(db, payload.get("compare_id"))
    # Costs only plan-to-plan (a baseline stores no costs), for people allowed to see both.
    # A History plan is compared on its frozen figures, which hold no costs.
    frozen = "history" in (a["status"], (b or {}).get("status"))
    show_cost = grain != "interval" and b is not None and not frozen and can_see_costs_for(db, [a, b])

    def figures(p: dict) -> dict:
        if p["status"] != "history":
            return compute(load_inputs(db, p, with_cost=show_cost), grain, interval_date=ivl_date)
        res = frozen_result(db, p, grain, ivl_date)
        if res is None:
            raise HTTPException(409, f"{p['plan_name']}: {_no_frozen(grain)}")
        return res

    res_a = figures(a)
    res_b = None if baseline else figures(b)
    ua = res_a["upper"]
    ub = baseline_upper(baseline, grain) if baseline else res_b["upper"]
    delta = []
    for ra in ua:
        rb = next((r for r in ub if r["metric"] == ra["metric"]), None)
        if not rb:
            continue
        row = {"metric": ra["metric"]}
        for k, v in ra.items():
            if k != "metric" and isinstance(v, (int, float)) and isinstance(rb.get(k), (int, float)):
                row[k] = round(v - rb[k], 2)
        delta.append(row)
    out = {"current": ua, "compare": ub, "delta": delta, "grain": grain,
           "compare_label": f"Baseline: {baseline['name']}" if baseline else None,
           "interval_date": (res_a.get("meta") or {}).get("interval_date") if grain == "interval" else None}
    if show_cost and res_b is not None:
        out["cost"] = _compare_cost(res_a.get("cost"), res_b.get("cost"))
    return out


def _reporting_total(cost: dict | None, metric: str) -> float | None:
    rep = to_reporting(cost)
    return round(sum(rep[metric].values()), 2) if rep else None


def _compare_cost(ca: dict | None, cb: dict | None) -> dict:
    """Total cost of two plans in the reporting currency and the difference (current - compare)."""
    ta, tb = _reporting_total(ca, "Total Cost"), _reporting_total(cb, "Total Cost")
    return {"currency": (ca or cb or {}).get("reporting_currency"), "current_total": ta, "compare_total": tb,
            "difference": round(ta - tb, 2) if ta is not None and tb is not None else None,
            "gap_current": _reporting_total(ca, "Cost of FTE Gap"), "gap_compare": _reporting_total(cb, "Cost of FTE Gap"),
            "note": None if ta is not None and tb is not None
            else "Cost settings or a conversion rate are missing for one of the plans (Settings › Cost)."}


def rollup_cost(results: list[dict], plans: list[dict]) -> dict:
    """Cost rows per period summed across plans, in the reporting currency."""
    totals: dict[str, dict[str, float]] = {}
    missing: list[str] = []
    rep_cur = None
    for res, p in zip(results, plans):
        c = res.get("cost")
        rep_cur = rep_cur or (c or {}).get("reporting_currency")
        rep = to_reporting(c)
        if rep is None:
            missing.append(p["plan_name"])
            continue
        for metric, vals in rep.items():
            bucket = totals.setdefault(metric, {})
            for k, v in vals.items():
                bucket[k] = bucket.get(k, 0.0) + v
    # "Cost Saved by Deflection" only when a plan in the roll-up has a deflection initiative.
    metrics = list(COST_ROWS) + [m for m in totals if m not in COST_ROWS]
    rows = [{"metric": m, **{k: round(v, 2) for k, v in sorted(totals.get(m, {}).items())}} for m in metrics]
    return {"currency": rep_cur, "rows": rows, "plans_without_cost": missing,
            "total": round(sum(totals.get("Total Cost", {}).values()), 2) if totals else None}


def left_out(plan: dict, exc: Exception) -> dict:
    """A plan a total could not include, for the page to name (B21-10; also the optimiser)."""
    return {"plan_id": plan["id"], "plan_name": plan["plan_name"],
            "excluded": str(exc) if isinstance(exc, TooManyAgents) else "The plan could not be calculated."}


def frozen_result(db: Db, plan: dict, grain: str, interval_date: Any = None) -> dict | None:
    """A History plan's saved figures at one grain, in the shape compute() returns (no costs: they
    are not frozen), or None when none were saved at that grain."""
    suffix = _suffix(grain, interval_date, plan)
    upper = load_table(db, int(plan["id"]), f"upper{suffix}")
    if not upper:
        return None
    days: dict[str, list[str]] = {}
    shift = week_shift(plan)
    for d in engine.Span.of(plan).days:
        p = week_name(d, shift).isoformat() if grain == "week" else engine.period_of(d, grain)
        days.setdefault(p, [d.isoformat(), ""])[1] = d.isoformat()
    tables = {k: load_table(db, int(plan["id"]), f"{k}{suffix}") for k in GRID_KEYS}
    day = to_date(interval_date) or engine.Span.of(plan).days[0]
    return {"upper": upper, "tables": {k: v if isinstance(v, list) else [] for k, v in tables.items()},
            "meta": {"plan_type": plan["plan_type"], "period_days": days, "periods": list(days),
                     "workdays": sorted(open_days(make_settings_resolver(db, plan_settings_keys(plan))(engine.Span.of(plan).days[0]),
                                                    engine.plan_channels(plan.get("channel"))[0])),
                     **({"interval_date": day.isoformat()} if grain == "interval" else {})}}


def _no_frozen(grain: str) -> str:
    return (f"This plan is locked (history) and has no figures saved by {grain}."
            + ("" if grain == "week" else " Choose Week."))


def compute_plans(db: Db, plans: list[dict], *grains: str, with_cost: bool = False) -> tuple[list[dict], list[list[dict]], list[dict]]:
    """Each plan at the given grains, for a roll-up: (plans counted, their results per grain,
    plans left out). One plan that cannot be calculated (TooManyAgents: a volume that is no number) used to fail the
    whole business area; it is left out and named with the reason, as the optimiser does
    (B21-10). Any other error still fails the request."""
    used: list[dict] = []
    results: list[list[dict]] = [[] for _ in grains]
    excluded: list[dict] = []
    read_ahead(db, plans)
    for p in plans:
        if p.get("status") == "history":
            frozen = [frozen_result(db, p, g) for g in grains]
            if missing := next((g for g, r in zip(grains, frozen) if r is None), None):
                excluded.append({"plan_id": p["id"], "plan_name": p["plan_name"], "excluded": _no_frozen(missing)})
                continue
            used.append(p)
            for out, r in zip(results, frozen):
                out.append(r)
            continue
        inputs = load_inputs(db, p, with_cost=with_cost)
        try:
            res = [compute(inputs, g) for g in grains]
        except TooManyAgents as exc:
            excluded.append(left_out(p, exc))
            continue
        used.append(p)
        for out, r in zip(results, res):
            out.append(r)
    return used, results, excluded


def portfolio(db: Db, plans: list[dict], grain: str = "week", start: dt.date | None = None, end: dt.date | None = None,
              weight_levels: bool = True, excluded: list[dict] | None = None) -> list[dict]:
    """Per-plan, per-period required vs supply (used by roll-ups, ops, dataset, rebalancing).

    At month (and longer) grain a plan's FTE is its average over the days IT covers, so the
    rows' FTE fields are weighted by those days over the days any listed plan covers (RB11-6):
    summing the rows of a period gives the combined level (Σ FTE × days / days covered), not
    a full month for a plan that covers four days of it. ``weight_levels=False`` keeps each
    plan's own level (rebalancing moves FTE between plans). Plans that cannot be calculated are
    left out, and listed in ``excluded`` when given (B21-10)."""
    out = []
    read_ahead(db, plans)
    for p in plans:
        try:
            res = compute(load_inputs(db, p), grain)
        except (Busy, TooMany):
            raise   # busy is not "broken": a total missing this plan would be wrong (RC7-4)
        except Exception as exc:  # a broken plan must not take the dashboard down
            log.warning("portfolio: plan %s could not be computed", p.get("id"), exc_info=True)
            if excluded is not None:
                excluded.append(left_out(p, exc))
            continue
        req = _series(res["upper"], REQ_METRICS)
        sup = _series(res["upper"], ("Projected Supply HC",))
        saved = _series(res["upper"], (engine.FTE_SAVED_ROW,))
        prod = _series(res["upper"], ("Productive FTE Required (#)", "Billable FTE Required (#)"))
        fw = {r["metric"]: r for r in res["tables"]["fw"]}
        # Completed weeks as they really went (spec 0006); None for the week in progress and later.
        real = next((r for r in res["upper"] if r["metric"] == "FTE Over/Under vs Actual"), {})
        for period in res["meta"]["periods"]:
            d = to_date(period)
            if (start and d and d < start) or (end and d and d > end):
                continue
            vol = fw.get("Forecast", {}).get(period) or 0.0
            aht = fw.get("Forecast AHT/SUT", {}).get(period)
            over = real.get(period)
            out.append({"plan_id": p["id"], "plan_name": p["plan_name"], "ba": p["business_area"], "sba": p["sub_business_area"],
                        "ch": p["channel"], "site": p["site"], "location": p["location"], "plan_type": p["plan_type"],
                        "date": period, "required_fte": req.get(period, 0.0), "supply_fte": sup.get(period, 0.0),
                        "productive_fte": prod.get(period), "volume": vol, "aht": aht,
                        "actual": None if over is None else {
                            "required_fte": sup.get(period, 0.0) - over, "volume": fw.get("Actual Volume", {}).get(period) or 0.0,
                            "aht": fw.get("Actual AHT/SUT", {}).get(period),
                            "planned_used": res["meta"].get("planned_used", {}).get(period, [])},
                        "covered": (res["meta"].get("period_days") or {}).get(period),
                        "workdays": res["meta"].get("workdays", WEEKDAYS),
                        **({"fte_saved": saved.get(period, 0.0)} if saved else {})})
    if weight_levels and grain not in ("week", "day", "interval"):
        _weight_levels(out)
    return out


WEEKDAYS = [0, 1, 2, 3, 4]      # a result without its own working days
_LEVEL_FIELDS = ("required_fte", "supply_fte", "productive_fte", "fte_saved")


def _day_weights(rows: list[dict]) -> list[float]:
    """Each row's part of the days any of the rows covers (rows of one period)."""
    return _span_weights([r["covered"] for r in rows], [r.get("workdays", WEEKDAYS) for r in rows])


def _weight_levels(rows: list[dict]) -> None:
    """In place: each row's FTE fields × the days its plan covers / the days any plan covers
    in that period (a period with any row of unknown coverage is left as it is)."""
    by: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by[r["date"]].append(r)
    for rs in by.values():
        if not all(r.get("covered") for r in rs):
            # A period with a row of unknown coverage is left whole: weighting only some rows
            # would mix weighted and unweighted levels (review on #126), as combine_plan_results does.
            continue
        for r, w in zip(rs, _day_weights(rs)):
            r["level_weight"] = round(w, 6)
            r["own"] = {f: r[f] for f in _LEVEL_FIELDS if isinstance(r.get(f), (int, float))}
            for f in _LEVEL_FIELDS:
                if isinstance(r.get(f), (int, float)):
                    r[f] = r[f] * w


def group_levels(rows: list[dict], key: Callable[[dict], Any]) -> list[dict]:
    """Copies of portfolio rows whose FTE levels are weighted over the days covered by the plans
    of THEIR group (decision for RB12-11): a level for one plan is its own period value
    (``key`` = plan id), and a group of plans (a breakdown, a roll-up child) is Σ level × days
    covered ÷ the days covered by that group's plans, so a child reads as it does when opened.
    Totals over every row keep portfolio's weighting (over all listed plans). Rows that were not
    weighted (week grain, unknown coverage) are returned unchanged."""
    by: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        by[(key(r), r["date"])].append(r)
    out = []
    for rs in by.values():
        if not all("own" in r for r in rs):
            out += [dict(r) for r in rs]
            continue
        for r, w in zip(rs, _day_weights(rs)):
            out.append({**r, **{f: v * w for f, v in r["own"].items()}, "level_weight": round(w, 6)})
    return out


def _span_weights(spans: list[list[str]], workdays: list[list[int]]) -> list[float]:
    """The part of the days any span covers that each span covers itself, counted on that plan's
    OWN working days, as its level is an average over those (specs 0008 and 0009): a 5-day and a
    6-day team that both cover the whole month both count in full. Every day counts where the
    plan has no working day in them (a weekend)."""
    each = []
    for a, b in spans:
        first, last = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
        each.append({first + dt.timedelta(days=i) for i in range((last - first).days + 1)})
    union = set().union(*each)
    out = []
    for days, wd in zip(each, workdays):
        work = {d for d in union if d.weekday() in wd} or union
        out.append(len(days & work) / len(work))
    return out


# How a metric combines across plans in a business-area roll-up.
AHT_VOLUME = {"Forecast AHT/SUT": "Forecast", "Actual AHT/SUT": "Actual Volume", "Budgeted AHT/SUT": "Forecast",
              "AHT/SUT": "Billable Txns"}
RATIO_OF_SUMS = {"Recruitment Achievement": ("Actual New Hire HC (#)", "Planned New Hire HC (#)"),
                 "Seat Utilization %": ("Seats Required (#)", "Seats Available (#)")}
RATE_WORDS = ("%", "Ratio", "Service Level", "Occupancy", "ASA", "Gap vs Target")
RATE_INPUTS = {"Shrinkage", "Training", "Efficiency"}   # percentages typed into FTE/billable plans


# Service measures are shares of contacts (SL = answered in target / offered, ASA = wait
# per answered call): they roll up weighted by each plan's contacts, as within a plan
# from interval to month (review RB7-12), not by FTE Required.
CONTACT_WEIGHTED = {"Projected Service Level", "SL at Required Staffing", "Projected ASA (s)",
                    "Projected SL Gap vs Target (pts)", "Projected Abandon %", "Abandon % at Required"}
CONTACT_ROWS = ("Connected Contacts (#)", "Forecast")   # outbound: connected calls reach an agent


def _combine_kind(table: str, metric: str) -> str:
    if metric in CONTACT_WEIGHTED:
        return "contacts"
    if metric in AHT_VOLUME:
        return "aht"
    if metric in RATIO_OF_SUMS:
        return "ratio_of_sums"
    if any(w in metric for w in RATE_WORDS) or metric in RATE_INPUTS or (table in ("shr", "attr", "ratio") and "Variance" in metric):
        return "weighted"
    return "sum"


def _people_rates(results: list[dict], out: dict[str, list[dict]]) -> None:
    """Rates of people across plans (review RB5-4): attrition % is total leavers over total
    headcount and the TL/agent span is total agents over total team leaders, as each plan
    defines them, not an average weighted by FTE Required (which let a team staffed far
    below its requirement barely count). Planned rates are headcount-weighted."""
    def series(res: dict, table: str, metric: str) -> dict[str, float]:
        r = next((x for x in res["tables"].get(table, []) if x.get("metric") == metric), None) or {}
        return {k: float(v) for k, v in r.items() if k != "metric" and isinstance(v, (int, float))}

    hc = [series(r, "hc", "Planned/Tactical HC (#)") for r in results]

    def set_row(table: str, metric: str, values: dict[str, float | None]) -> None:
        row = next((x for x in out.get(table, []) if x.get("metric") == metric), None)
        if row is None:
            return
        for k in [k for k in row if k != "metric"]:
            row[k] = None
        row.update({p: (round(v, 2) if v is not None else None) for p, v in values.items()})

    def hc_weighted(table: str, metric: str) -> dict[str, float]:
        num: dict[str, float] = {}
        den: dict[str, float] = {}
        for i, res in enumerate(results):
            for p, v in series(res, table, metric).items():
                w = hc[i].get(p, 0.0)
                num[p] = num.get(p, 0.0) + v * w
                den[p] = den.get(p, 0.0) + w
        return {p: num[p] / den[p] for p in num if den[p]}

    if "attr" in out:
        leavers: dict[str, float] = {}
        base: dict[str, float] = {}
        for i, res in enumerate(results):
            act_pct = series(res, "attr", "Actual Attrition %")
            for p, v in series(res, "attr", "Actual Attrition HC (#)").items():
                if p in act_pct:            # only periods the plan reports an actual rate for
                    leavers[p] = leavers.get(p, 0.0) + v
                    base[p] = base.get(p, 0.0) + hc[i].get(p, 0.0)
        actual = {p: leavers[p] / base[p] * 100.0 for p in leavers if base[p]}
        planned = hc_weighted("attr", "Planned Attrition %")
        set_row("attr", "Actual Attrition %", actual)
        set_row("attr", "Planned Attrition %", planned)
        set_row("attr", "Variance vs Planned", {p: actual[p] - planned[p] for p in actual if p in planned})
    if "ratio" in out:
        agents: dict[str, float] = {}
        tls: dict[str, float] = {}
        for i, res in enumerate(results):
            for p, ratio in series(res, "ratio", "Actual TL/Agent Ratio").items():
                h = hc[i].get(p, 0.0)
                if ratio > 0 and h > 0:
                    agents[p] = agents.get(p, 0.0) + h
                    tls[p] = tls.get(p, 0.0) + h / ratio
        actual_r = {p: agents[p] / tls[p] for p in agents if tls[p]}
        planned_r = hc_weighted("ratio", "Planned TL/Agent Ratio")
        set_row("ratio", "Actual TL/Agent Ratio", actual_r)
        set_row("ratio", "Planned TL/Agent Ratio", planned_r)
        set_row("ratio", "Variance", {p: actual_r[p] - planned_r[p] for p in actual_r if p in planned_r})


# Rows that are counts over the period (summed whatever the days each plan covers); every other
# summed row is a level (FTE, HC, seats, gaps), combined over the days covered (RB11-6).
FLOW_METRICS = frozenset({
    "Forecast", "Actual Volume", "Tactical Forecast", "Overtime Hours (#)", "Productive Demand Hours (#)",
    "Total Demand Hours (#)", "In-Office Shrink Hours (#)", "OOO Shrink Hours (#)", "Actual Attrition HC (#)",
    "Planned Attrition HC (#)", "Actual New Hire HC (#)", "Planned New Hire HC (#)", "Training Start (#)",
    "Training End (#)", "Nesting Start (#)", "Nesting End (#)", "Projected Handling Capacity (#)",
    # Counts and hours the engine sums over a month (RB12-5: they were averaged as levels in
    # roll-ups). tests/test_round12_aggregation.py checks this list against the engine itself.
    "Billable Hours", "Billable Txns", "Billable Transactions", "Channel Shift In (#)", "Connected Contacts (#)",
    "Deflected Billable Hours (#)", "Deflected Volume (#)", "Gross Billable Hours", "Gross Forecast Volume",
    "Net Billable Hours", "Net Forecast Volume", "Projected Items Worked (#)",
})


def level_over_union(vals: list[tuple[int, float]], metas: list[dict], period: str) -> float:
    """Σ level × the part of the days any plan covers that the plan covers, for one period."""
    spans = [metas[i]["period_days"].get(period) for i, _v in vals]
    if not all(spans):
        return sum(v for _, v in vals)
    weights = _span_weights(spans, [metas[i].get("workdays", WEEKDAYS) for i, _v in vals])
    return sum(v * w for (_, v), w in zip(vals, weights))


def _weighted_mean(pairs: list[tuple[float, float]]) -> float:
    """Mean of (value, weight) pairs; the plain mean when the weights sum to 0."""
    den = sum(w for _, w in pairs)
    return round(sum(v * w for v, w in pairs) / den if den else sum(v for v, _ in pairs) / len(pairs), 2)


def _contacts(fw: dict[str, dict], period: str) -> float:
    src = next((fw[c] for c in CONTACT_ROWS if c in fw), {})
    return to_float(src.get(period), 0.0) or 0.0


def combine_plan_results(results: list[dict]) -> dict:
    """Combine computed plans: sum counts, volume-weight AHT, contact-weight service
    measures, FTE-weight other rates."""
    def rows_of(res: dict, table: str) -> list[dict]:
        return res["upper"] if table == "upper" else res["tables"].get(table, [])

    weights = [_series(res["upper"], REQ_METRICS) for res in results]
    # The days each plan covers per period (engine meta), when every plan reports them.
    metas = [res.get("meta") or {} for res in results]
    covered = metas if metas and all(isinstance(m.get("period_days"), dict) for m in metas) else None
    tables = sorted({t for res in results for t in res["tables"]})
    fw_lookup = [{r["metric"]: r for r in res["tables"].get("fw", [])} for res in results]
    all_billable_hours = all((res.get("meta") or {}).get("plan_type") == "Billable Hours Based" for res in results)
    out: dict[str, list[dict]] = {}
    for table in ["upper", *tables]:
        order: list[str] = []
        for res in results:
            for r in rows_of(res, table):
                if r["metric"] not in order:
                    order.append(r["metric"])
        lookup = [{r["metric"]: r for r in rows_of(res, table)} for res in results]
        combined = []
        for m in order:
            kind = _combine_kind(table, m)
            flow = m in FLOW_METRICS
            if m == "Training" and all_billable_hours:
                kind = "sum"   # hours, not a % (RB6-9)
                flow = True    # hours in the period add up; not a level (review on #126)
            periods = sorted({k for lk in lookup for k, v in (lk.get(m) or {}).items() if k != "metric" and isinstance(v, (int, float))})
            row: dict[str, Any] = {"metric": m}
            for p in periods:
                vals = [(i, lk[m].get(p)) for i, lk in enumerate(lookup) if m in lk and isinstance(lk[m].get(p), (int, float))]
                if kind == "sum" and not flow and covered:
                    # A level across plans: each plan's average weighted by the days it covers,
                    # over the days any plan covers (RB11-6, decision). Plans covering the same
                    # days add up as before.
                    row[p] = round(level_over_union(vals, covered, p), 2)
                elif kind == "sum":
                    row[p] = round(sum(v for _, v in vals), 2)
                elif kind == "aht":
                    vol_m = AHT_VOLUME[m]
                    row[p] = _weighted_mean([(v, to_float((fw_lookup[i].get(vol_m) or lookup[i].get(vol_m) or {}).get(p), 0.0) or 0.0)
                                             for i, v in vals])
                elif kind == "ratio_of_sums":
                    a_m, b_m = RATIO_OF_SUMS[m]
                    a = sum(to_float((lookup[i].get(a_m) or {}).get(p), 0.0) or 0.0 for i in range(len(results)))
                    b = sum(to_float((lookup[i].get(b_m) or {}).get(p), 0.0) or 0.0 for i in range(len(results)))
                    row[p] = round(a / b * 100, 2) if b else None
                else:
                    fte = [(v, weights[i].get(p, 0.0)) for i, v in vals]
                    if kind == "contacts":
                        contacts = [(v, _contacts(fw_lookup[i], p)) for i, v in vals]
                        fte = contacts if sum(w for _, w in contacts) else fte   # no contacts recorded: the FTE weights
                    row[p] = _weighted_mean(fte)
            combined.append(row)
        out[table] = combined
    _people_rates(results, out)
    upper = out.pop("upper")
    _add_canonical_totals(results, upper, covered)
    # Periods in which any plan's "vs Actual" figure uses a planned one (spec 0006).
    used: dict[str, set[str]] = {}
    for res in results:
        for p, names in ((res.get("meta") or {}).get("planned_used") or {}).items():
            used.setdefault(p, set()).update(names)
    return {"upper": upper, "tables": out, "planned_used": {p: sorted(n) for p, n in sorted(used.items())}}


def _add_canonical_totals(results: list[dict], upper: list[dict], covered: list[dict] | None) -> None:
    """Plans of different types report the requirement under different names (e.g.
    "FTE Required @ Forecast Volume" vs "FTE Required (#)"). When a roll-up mixes
    them, "FTE Required (#)" and "FTE Over/Under (#)" carry the total across all plans, over
    the days covered like every other level (RB11-6)."""
    def first(res: dict, metrics: tuple[str, ...]) -> str | None:
        return next((m for m in metrics if any(r.get("metric") == m for r in res["upper"])), None)

    if len({first(res, REQ_METRICS) for res in results} - {None}) < 2:
        return
    for name, metrics in (("FTE Required (#)", REQ_METRICS), ("FTE Over/Under (#)", OVER_METRICS)):
        series = [_series(res["upper"], metrics) for res in results]
        row: dict[str, Any] = {"metric": name}
        for p in sorted({p for s in series for p in s}):
            vals = [(i, s[p]) for i, s in enumerate(series) if p in s]
            row[p] = round(level_over_union(vals, covered, p) if covered else sum(v for _, v in vals), 2)
        idx = next((i for i, r in enumerate(upper) if r.get("metric") == name), None)
        if idx is None:
            upper.insert(0, row)
        else:
            upper[idx] = row


ROLLUP_LEVELS = {
    "sba": ("Sub business area", ("business_area", "sub_business_area")),
    "ba": ("Business area", ("business_area",)),
    "location": ("Location", ("location",)),
    "site": ("Site", ("location", "site")),
}


@router.post("/api/planning/plan/rollup-view")
def plan_rollup_view(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """This plan rolled up with its peers (same SBA / BA / location / site), for the
    plan page's View selector. Combines with the weighting rules; read-only."""
    plan = get_plan(db, payload.get("plan_id"))
    level = str(payload.get("level") or "")
    if level not in ROLLUP_LEVELS:
        raise HTTPException(422, "level must be one of sba, ba, location, site")
    label, keys = ROLLUP_LEVELS[level]
    grain = _norm_grain(payload.get("grain"))
    if grain == "interval":
        grain = "day"
    want = {k: name_key(plan.get(k)) for k in keys}
    peers = [p for p in list_plans(db, status="current")
             if all(name_key(p.get(k)) == v for k, v in want.items())]
    replaced = None
    if plan["id"] not in {p["id"] for p in peers}:
        # A history plan or Save-As alternative takes the place of its scope's plan of record:
        # "the roll-up if this plan were adopted" (RB7-4). Adding it on top counted the scope twice.
        replaced = next((p for p in peers if same_scope(p, plan)), None)
        peers = [p for p in peers if not same_scope(p, plan)] + [plan]
    # Other Save-As alternatives in this scope are left out of the totals (RB6-10).
    alternatives = sum(1 for p in list_plans(db, status="active")
                       if p.get("status") == "draft" and p["id"] != plan["id"]
                       and all(name_key(p.get(k)) == v for k, v in want.items()))
    show_cost = can_see_costs_for(db, peers)
    peers, (results,), excluded = compute_plans(db, peers, grain, with_cost=show_cost)
    combined = combine_plan_results(results)
    if show_cost:
        combined["cost"] = rollup_cost(results, peers)
    return {"status": "ready", "data": {**combined, "grain": grain, "level": level, "label": label,
                                        "value": " / ".join(str(plan.get(k) or "") for k in keys),
                                        "alternatives_excluded": alternatives, "excluded": excluded,
                                        "replaces_plan": ({"id": replaced["id"], "plan_name": replaced["plan_name"]}
                                                          if replaced else None),
                                        "plans": [{"id": p["id"], "plan_name": p["plan_name"], "plan_type": p["plan_type"]}
                                                  for p in sorted(peers, key=lambda x: x["plan_name"])]}}


@router.post("/api/planning/rollup")
def rollup(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    ba = text(payload.get("business_area") or payload.get("ba"))
    if not ba:
        raise HTTPException(422, "business_area is required")
    grain = _norm_grain(payload.get("grain"))
    if grain == "interval":
        raise HTTPException(422, "A roll-up is by day, week or month")
    status = payload.get("status_filter") or "current"
    if not isinstance(status, str) or status.strip().lower() not in ("current", "history"):
        raise HTTPException(422, "status_filter must be 'current' or 'history'")
    plans = list_plans(db, ba=ba, status=status)
    # Save-As alternatives never add into a roll-up (RB6-10); say how many were left out.
    alternatives = (sum(1 for p in list_plans(db, ba=ba, status="active") if p.get("status") == "draft")
                    if status.strip().lower() == "current" else 0)
    if not plans:
        return {"status": "ready", "data": {"tables": {}, "upper": [], "grain": grain, "plans": 0,
                                            "alternatives_excluded": alternatives, "excluded": []}}
    show_cost = can_see_costs_for(db, plans)
    week_start = plans[0]["week_start"]
    plans, (results,), excluded = compute_plans(db, plans, grain, with_cost=show_cost)
    combined = combine_plan_results(results)
    if show_cost:
        combined["cost"] = rollup_cost(results, plans)
    return {"status": "ready", "data": {**combined, "grain": grain, "plans": len(plans), "alternatives_excluded": alternatives,
                                        "excluded": excluded, "week_start": week_start}}


def _scope_balance(rows: list[dict], n_periods: int | None = None) -> list[dict]:
    """Per plan: average required and supply, and the shortfall / surplus measured WEEK BY
    WEEK (review RB-13): shortfall = mean over periods of max(required - supply, 0), so a
    team short in half its weeks is short even when its surplus weeks average it away
    (staff cannot be banked across weeks). Also the peak weekly shortfall. With n_periods,
    a plan that does not cover every period counts as zero there, so the per-plan figures
    add up to the portfolio averages."""
    agg: dict[int, dict] = {}
    for r in rows:
        a = agg.setdefault(r["plan_id"], {"plan_id": r["plan_id"], "plan_name": r["plan_name"], "ba": r["ba"], "sba": r["sba"],
                                          "ch": r["ch"], "site": r["site"], "required_fte": 0.0, "supply_fte": 0.0,
                                          "short": 0.0, "surplus": 0.0, "peak": 0.0, "n": 0})
        a["required_fte"] += r["required_fte"]
        a["supply_fte"] += r["supply_fte"]
        gap = r["supply_fte"] - r["required_fte"]
        a["short"] += max(-gap, 0.0)
        a["surplus"] += max(gap, 0.0)
        a["peak"] = max(a["peak"], -gap)
        a["n"] += 1
    out = []
    for a in agg.values():
        n = max(n_periods or a["n"], 1)
        req, sup = a["required_fte"] / n, a["supply_fte"] / n
        short, surplus, peak = a.pop("short") / n, a.pop("surplus") / n, max(a.pop("peak"), 0.0)
        a.pop("n", None)
        out.append({**a, "required_fte": round(req, 2), "supply_fte": round(sup, 2), "gap_fte": round(sup - req, 2),
                    "shortfall_fte": round(short, 2), "surplus_fte": round(surplus, 2), "peak_shortfall_fte": round(peak, 2)})
    return out


def _scope_of(r: dict) -> str:
    return f"{r['ba']}|{r['sba']}|{r['ch']}"


def lending_groups(db: Db, plans: list[dict], cross_site: bool = False) -> dict[Any, str]:
    """Each plan's lending group, by the cost optimiser's rule (RB5-2)."""
    out: dict[Any, str] = {}
    for p in plans:
        keys = plan_settings_keys(p)
        s_now = make_settings_resolver(db, keys)(_this_week(p)) or {}
        out[p["id"]] = lending_group(p, s_now, cross_site)[0]
    return out


def lending_rules(db: Db, plans: list[dict]) -> dict[Any, dict]:
    """Each plan's own lending Settings, read as the cost optimiser reads them."""
    from .optimiser import plan_lending

    return {p["id"]: plan_lending(p, make_settings_resolver(db, plan_settings_keys(p))(_this_week(p)) or {}) for p in plans}


def workforce_preview(rows: list[dict], policy: dict, n_periods: int | None = None,
                      groups: dict[Any, str] | None = None, rules: dict[Any, dict] | None = None) -> dict:
    """Cross-skill rebalancing, week by week (review RB-13).

    In every period, teams with spare FTE lend to teams that are short IN THAT PERIOD: a
    donor lends at most Max Lend % of its spare FTE that week, and a borrowed FTE delivers
    Cross-Skill Efficiency % of an FTE. Matching is greedy: the largest shortfall first,
    donors in the same business area, then the same channel, then the largest spare first.
    With ``groups`` (plan id -> lending group, the optimiser's rule, RB5-2) a team lends only
    to teams in its own group: same channel and site, or a named cross-skill group.
    With ``rules`` (plan id -> lending_rules) each team's own Settings apply, as in the optimiser:
    the donor's Max Lend % and lock, the borrower's efficiency; else ``policy`` applies to all.
    Moves are then summarised per donor -> receiver pair: average lend over all periods
    (lend_fte), the peak weekly lend and the number of weeks. Shortfall, hiring saved and the
    post-rebalance shortfall are averages over the periods of the weekly figures (peaks too).
    """
    balance = _scope_balance(rows, n_periods)
    eff = min(max(to_float(policy.get("cross_skill_efficiency_pct"), 0.85), 0.0), 1.0)
    max_lend = min(max(to_float(policy.get("max_lend_pct"), 0.6) or 0.0, 0.0), 1.0)
    locked = {scope_norm(x) for x in policy.get("lock_critical_teams") or [] if str(x).strip()}
    by_period: dict[str, list[dict]] = {}
    for r in rows:
        by_period.setdefault(str(r["date"]), []).append(r)
    n = max(n_periods or len(by_period), 1)
    pairs: dict[tuple[int, int], dict] = {}
    short_w, saved_w, surplus_w = [], [], []
    for period in sorted(by_period):
        prs = by_period[period]
        gap = {r["plan_id"]: r["supply_fte"] - r["required_fte"] for r in prs}
        donors = [r for r in prs if gap[r["plan_id"]] > 0
                  and not (rules[r["plan_id"]]["locked"] if rules else scope_norm(_scope_of(r)) in locked)]
        receivers = sorted([r for r in prs if gap[r["plan_id"]] < 0], key=lambda r: gap[r["plan_id"]])
        capacity = {d["plan_id"]: gap[d["plan_id"]] * (rules[d["plan_id"]]["max_lend"] if rules else max_lend) for d in donors}
        short = sum(-gap[r["plan_id"]] for r in receivers)
        saved = 0.0
        for rcv in receivers:
            need = -gap[rcv["plan_id"]]
            eff_here = rules[rcv["plan_id"]]["efficiency"] if rules else eff
            eligible = [d for d in donors if groups is None or groups.get(d["plan_id"]) == groups.get(rcv["plan_id"])]
            for d in sorted(eligible, key=lambda d: (d["ba"] != rcv["ba"], d["ch"] != rcv["ch"], -capacity[d["plan_id"]])):
                if need <= 0.01:
                    break
                give = min(capacity[d["plan_id"]], need / eff_here if eff_here else 0)
                if give <= 0.01:
                    continue
                capacity[d["plan_id"]] -= give
                need -= give * eff_here
                saved += give * eff_here
                m = pairs.setdefault((d["plan_id"], rcv["plan_id"]), {"lend": 0.0, "effective": 0.0, "peak": 0.0, "weeks": 0})
                m["lend"] += give
                m["effective"] += give * eff_here
                m["peak"] = max(m["peak"], give)
                m["weeks"] += 1
        short_w.append(short)
        saved_w.append(saved)
        surplus_w.append(sum(gap[d["plan_id"]] for d in prs if gap[d["plan_id"]] > 0))
    plans = {r["plan_id"]: r for r in rows}
    moves = []
    for (src, dst), m in sorted(pairs.items(), key=lambda kv: -kv[1]["lend"]):
        d, rcv = plans[src], plans[dst]
        moves.append({"from": d["plan_name"], "from_scope": _scope_of(d), "to": rcv["plan_name"], "to_scope": _scope_of(rcv),
                      "lend_fte": round(m["lend"] / n, 2), "effective_fte": round(m["effective"] / n, 2),
                      "peak_lend_fte": round(m["peak"], 2), "weeks": m["weeks"],
                      "same_ba": d["ba"] == rcv["ba"], "same_channel": d["ch"] == rcv["ch"]})
    req = sum(r["required_fte"] for r in rows) / n
    sup = sum(r["supply_fte"] for r in rows) / n
    short = sum(short_w) / n
    saved = sum(saved_w) / n
    post = [s_ - v for s_, v in zip(short_w, saved_w)]
    post_avg = max(sum(post) / n, 0.0)
    return {
        "org_hiring": {"required_fte": round(req, 2), "supply_fte": round(sup, 2), "estimated_shortfall_fte": round(short, 2),
                       "estimated_surplus_fte": round(sum(surplus_w) / n, 2), "potential_hiring_saved_fte": round(saved, 2),
                       "net_hiring_fte": round(post_avg, 2), "post_rebalance_shortfall_fte": round(post_avg, 2),
                       "peak_shortfall_fte": round(max(short_w, default=0.0), 2),
                       "periods": n, "method": "weekly",
                       # Each team's own Settings have no single figure.
                       "cross_skill_efficiency_pct": None if rules else round(eff * 100, 1),
                       "max_lend_pct": None if rules else round(max_lend * 100, 1),
                       "locked_critical_scope_count": sum(1 for r in rules.values() if r["locked"]) if rules else len(locked),
                       "lending_rule": "open" if groups is None else "optimiser groups"},
        "scope_balance": balance,
        "rebalancing": moves,
        "optimizer_summary": {"total_lend_fte": round(sum(m["lend_fte"] for m in moves), 2),
                              "peak_lend_fte": round(max((m["peak_lend_fte"] for m in moves), default=0.0), 2),
                              "total_effective_fte": round(saved, 2), "post_rebalance_shortfall_fte": round(post_avg, 2),
                              "within_ba_pct": round(100 * sum(1 for m in moves if m["same_ba"]) / len(moves), 1) if moves else None,
                              "within_channel_pct": round(100 * sum(1 for m in moves if m["same_channel"]) / len(moves), 1) if moves else None,
                              "donors": len({m["from"] for m in moves}), "receivers": len({m["to"] for m in moves})},
    }


def _plans_for(db: Db, payload: dict) -> list[dict]:
    if payload.get("plan_id"):
        plan = get_plan(db, payload["plan_id"])
        return list_plans(db, ba=plan["business_area"], status="current") or [plan]
    if payload.get("rollup_ba"):
        return list_plans(db, ba=text(payload["rollup_ba"]), status="current")
    return list_plans(db, status="current")


@router.post("/api/planning/plan/rebalancing")
def rebalancing(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    policy = payload.get("policy")
    if policy is not None and not isinstance(policy, dict):
        raise HTTPException(422, "policy must be an object")
    plans = _plans_for(db, payload)
    grain = _norm_grain(payload.get("grain"))
    # Current and future periods only (review RB5-2): past weeks can no longer be staffed,
    # so they must not add to the shortfall, the hiring saved or the moves (as Monte Carlo,
    # close-the-gap and the optimiser).
    start = forward_start(grain, requested=to_date(payload.get("start_date")))
    # Each plan's own month level (RB11-6): rebalancing moves FTE between individual plans.
    rows = portfolio(db, plans, grain, start, to_date(payload.get("end_date")), weight_levels=False)
    # The cost optimiser's lending rule (RB5-2): same channel and site, or a named
    # cross-skill group; "cross_site" in the policy lets same-channel teams at other sites lend.
    cross_site = bool((policy or {}).get("cross_site"))
    groups = lending_groups(db, plans, cross_site)
    return {"status": "ready", "first_period": start.isoformat(),
            "workforce": workforce_preview(rows, policy or {}, groups=groups)}


@router.post("/api/planning/plan/scope-balance-by-dimension")
def scope_balance_by_dimension(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    dim = _slug(payload.get("dimension") or payload.get("key"))
    if not dim:
        raise HTTPException(422, "A 'dimension' key is required")
    plans = _plans_for(db, payload)
    by_id = {p["id"]: p for p in plans}
    tags = _scope_dimension_map(db)
    groups: dict[str, dict] = {}
    # Current and future weeks only (RB7-10): a shortfall that is over is no longer a gap.
    for b in _scope_balance(portfolio(db, plans, "week", forward_start("week"))):
        val = _dimension_value(by_id.get(b["plan_id"], {}), dim, tags) or "(unassigned)"
        g = groups.setdefault(val, {"value": val, "scope_count": 0, "required_fte": 0.0, "supply_fte": 0.0, "gap_fte": 0.0,
                                    "shortfall_fte": 0.0, "surplus_fte": 0.0})
        # shortfall / surplus are each scope's weekly figures averaged (review RB-13), so a group's
        # shortfall is not netted against another scope's surplus.
        g["scope_count"] += 1
        for k in ("required_fte", "supply_fte", "gap_fte", "shortfall_fte", "surplus_fte"):
            g[k] = round(g[k] + b[k], 2)
    return {"dimension": dim, "groups": sorted(groups.values(), key=lambda g: g["value"]), "scope_count": len(by_id)}


@router.post("/api/planning/plan/allocate")
def allocate(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Top-down: split a target (e.g. a budgeted FTE number) across the BA's
    scopes in proportion to their required (or supply) FTE."""
    plan = get_plan(db, _pid(payload))
    target = to_float(payload.get("target"), 0.0) or 0.0
    if target <= 0:
        raise HTTPException(422, "target must be positive")
    basis = str(payload.get("basis") or "required")
    if basis not in ("required", "supply", "shortfall", "equal"):
        raise HTTPException(422, "basis must be required, supply, shortfall or equal")
    integer = bool(payload.get("integer"))
    # Split by current and future weeks only (RB7-10): hires must not go to a team that was
    # short only in weeks already gone.
    balance = _scope_balance(portfolio(db, list_plans(db, ba=plan["business_area"], status="current") or [plan],
                                       "week", forward_start("week")))
    key = {"required": "required_fte", "supply": "supply_fte", "shortfall": "shortfall_fte"}.get(basis)
    weights = [(b, 1.0 if basis == "equal" else b[key]) for b in balance]
    total = sum(w for _, w in weights)
    if total <= 0:
        return {"status": "empty", "basis": basis, "target": target, "integer": integer, "allocated_total": 0, "allocations": []}
    allocs = []
    for b, w in weights:
        share = w / total
        allocs.append({"scope": f"{b['ba']}|{b['sba']}|{b['ch']}|{b['site']}".rstrip("|"), "share_pct": round(share * 100, 2),
                       "allocation": share * target})
    if integer:  # largest-remainder rounding keeps the total exact
        floors = [math.floor(a["allocation"]) for a in allocs]
        rem = int(round(target)) - sum(floors)
        order = sorted(range(len(allocs)), key=lambda i: -(allocs[i]["allocation"] - floors[i]))
        for i in order[:max(rem, 0)]:
            floors[i] += 1
        for a, f in zip(allocs, floors):
            a["allocation"] = f
    else:
        for a in allocs:
            a["allocation"] = round(a["allocation"], 2)
    return {"status": "ok", "basis": basis, "target": target, "integer": integer,
            "allocated_total": round(sum(a["allocation"] for a in allocs), 2), "allocations": allocs}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE  # noqa: E402

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n")


def _grid_number(metric: str, val: Any) -> float | None:
    """A typed or uploaded grid value in its row's unit (RC9-8, RB10-7): "12%" in a percent row
    (engine.is_percent_metric, e.g. "Shrinkage") is 12; a "%" in any other row is refused, since
    "12%" of hours or calls has no meaning there and paste used to read it as 12."""
    pct_row = engine.is_percent_metric(metric)
    if not pct_row and isinstance(val, str) and val.strip().endswith("%"):
        raise AmbiguousNumber(f"'{val.strip()[:40]}': % is only for percent rows, type the number without %")
    return parse_user_number(val, None, percent_unit=pct_row)


def _safe_cell(v: Any) -> Any:
    """Neutralise spreadsheet formula injection (CWE-1236), also after leading spaces, and
    drop characters an .xlsx cannot hold (RA6-7: one stored control character made the
    whole export fail)."""
    if isinstance(v, (dict, list, tuple)):
        v = json.dumps(v, default=str)          # a nested cell stored before RA9-4 still exports
    if isinstance(v, str):
        v = ILLEGAL_CHARACTERS_RE.sub("", v)
    if isinstance(v, str) and (v[:1] in _FORMULA_START or v.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@")):
        return "'" + v
    return v


@router.post("/api/planning/plan/export")
def export_plan(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> StreamingResponse:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    show_cost = can_see_costs(db, plan["business_area"])
    if plan["status"] == "history":
        # The frozen figures the page shows, never today's data and Settings; costs are not frozen.
        res = {"upper": current_snapshot(db, plan, "upper"), "tables": {k: current_snapshot(db, plan, k) for k in GRID_KEYS}}
        if not res["upper"]:
            raise HTTPException(409, "Plan is locked (history) and no snapshot is available.")
    else:
        res = compute(load_inputs(db, plan, with_cost=show_cost), "week")
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    shift = week_shift(plan)
    if shift:                                  # columns headed by each week's first day
        def first_days(rows: list[dict]) -> list[dict]:
            return [{(d + dt.timedelta(days=shift)).isoformat() if (d := to_date(k)) else k: v for k, v in r.items()} for r in rows]
        res = {**res, "upper": first_days(res["upper"]), "tables": {k: first_days(v) for k, v in res["tables"].items()}}
        if res.get("cost"):
            res["cost"] = {**res["cost"], "rows": first_days(res["cost"].get("rows") or [])}
    sheets = [("Summary", res["upper"])] + [(k.upper(), v) for k, v in res["tables"].items()]
    cost = res.get("cost") if show_cost else None
    if cost and cost.get("configured"):
        # Only planners/admins of the plan's business area get the cost sheet.
        sheets.append((f"COST ({cost['currency']})", cost["rows"]))
    extra = {k: load_table(db, pid, k) for k in ("emp", "nh_classes", "notes")}
    if isinstance(extra["emp"], list) and not _can_write_plan(db, pid):
        visible_cols = tenant_visible_columns(db)
        extra["emp"] = [mask_row(r, visible_cols) if isinstance(r, dict) else r for r in extra["emp"]]
    sheets += [(k.upper(), v) for k, v in extra.items() if isinstance(v, list) and v]
    for i, (title, rows) in enumerate(sheets):
        sheet = ws if i == 0 else wb.create_sheet(title[:31])
        if not rows:
            continue
        # Every row's columns (not only the first row's); header cells are user text
        # too (roster / notes column names), so they are neutralised like values (RA-1).
        headers = list(dict.fromkeys(k for r in rows if isinstance(r, dict) for k in r))
        sheet.append([_safe_cell(str(h)) for h in headers])
        for r in rows:
            if isinstance(r, dict):
                sheet.append([_safe_cell(r.get(h)) for h in headers])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    db.activity("exported plan", "plan", pid)
    fname = f"plan_{pid}.xlsx"
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": content_disposition(fname)})
