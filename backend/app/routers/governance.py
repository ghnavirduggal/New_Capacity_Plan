"""Plan governance: baselines, drift against a baseline, readable change history and
the PDF leadership pack.

Permissions
  * Baselines have the plan's visibility (RLS, migration 008). Planners of the
    plan's business area take manual baselines; admins of that business area
    delete manual ones; approval baselines are kept. Taking a baseline does not
    touch the plan, so it never sends a submitted/approved plan back to Draft.
  * Drift, history and the PDF pack are read-only views (viewers included) and
    always use the plan of record (never a personal what-if).
  * Personal details: history and the PDF never show roster names or ids to
    callers without planner rights in the plan's business area.
"""

from __future__ import annotations

import datetime as dt
import io
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from .. import baselines as bl
from ..api_route import GuardedRoute
from ..calc import deflection as dfl
from ..calc.cache import cached_compute as compute
from ..calc.loader import hiring_actuals_for, load_inputs, plan_class_nesting, plan_settings_keys
from ..calc.periods import portfolio_shortfall, shortfall_stats
from ..calc.util import class_dropped, to_date, to_float, monday, week_shift
from ..downloads import content_disposition
from ..db import Db, get_db, jsonb
from ..domain import current_classes
from ..history import TYPE_LABELS, render, scope_matches
from ..access import tenant_visible_columns
from ..security import ROLE_ADMIN, ROLE_PLANNER, require_role
from ..store import clean, get_plan, load_table, person, plans_of_record, text, user_names
from .planning import _approval, _can_write_plan, _pid, combine_plan_results, compute_plans

router = APIRouter(route_class=GuardedRoute)
planner = require_role(ROLE_PLANNER)
admin = require_role(ROLE_ADMIN)

GRAINS = ("week", "month")
DATA_ENTITY_TYPES = ("settings", "timeseries", "budget", "headcount", "roster", "newhire", "shrinkage", "attrition", "demand",
                     "deflection")


# ---------------------------------------------------------------------------
# Baselines
# ---------------------------------------------------------------------------

def take_baseline(db: Db, plan: dict, name: str, kind: str, note: str = "") -> dict:
    """Freeze the plan of record (no what-if) at week and month grain, with its inputs."""
    pid = int(plan["id"])
    name = text(name, 120)
    inputs = load_inputs(db, plan)
    week = compute(inputs, "week")
    month = compute(inputs, "month")
    appr = _approval(db, pid)
    summary = bl.summarize(inputs, week)
    summary["approval_status"] = appr.get("status") or "draft"
    summary["plan_status"] = plan.get("status")
    outputs = {"week": {"upper": week["upper"], "tables": week["tables"]},
               "month": {"upper": month["upper"], "tables": month["tables"]}}
    row = db.one(
        "INSERT INTO app.plan_baselines (plan_id, name, kind, note, outputs, inputs, summary)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, created_at",
        (pid, name, kind, text(note, 500), jsonb(clean(outputs)), jsonb(clean(bl.freeze_inputs(inputs))),
         jsonb(clean(summary))),
    )
    db.activity(f"took {'approval ' if kind == 'approval' else ''}baseline '{name}'", "baseline", pid,
                {"name": name, "kind": kind, "baseline_id": row["id"]})
    return {"id": row["id"], "name": name, "kind": kind, "created_at": clean(row["created_at"])}


def _baseline_out(r: dict, names: dict[str, str]) -> dict:
    s = r.get("summary") or {}
    return {"id": r["id"], "plan_id": r["plan_id"], "name": r["name"], "kind": r["kind"], "note": r["note"],
            "created_at": clean(r["created_at"]), "created_by": names.get(str(r["created_by"]), ""),
            "summary": {k: s.get(k) for k in ("avg_required_fte", "avg_supply_fte", "avg_over_under", "weeks_short",
                                              "approval_status", "weeks")}}


@router.get("/api/planning/plan/baselines")
def list_baselines(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    get_plan(db, plan_id)
    rows = db.all("SELECT id, plan_id, name, kind, note, summary, created_by, created_at FROM app.plan_baselines"
                  " WHERE plan_id=%s ORDER BY created_at DESC, id DESC", (plan_id,))
    names = user_names(db, [r["created_by"] for r in rows])
    can_delete = bool(db.one("SELECT app.can_access_plan(%s, 'capacity.admin') AS ok", (plan_id,))["ok"])
    return {"baselines": [_baseline_out(r, names) for r in rows], "can_take": _can_write_plan(db, plan_id),
            "can_delete_manual": can_delete}


@router.post("/api/planning/plan/baselines")
def create_baseline(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    pid = _pid(payload)
    plan = get_plan(db, pid)
    name = text(payload.get("name"), 200)
    if not name:
        raise HTTPException(422, "name is required (for example 'Budget 2027')")
    if len(name) > 120:
        raise HTTPException(422, "name must be at most 120 characters")
    note = str(payload.get("note") or "")
    if len(note) > 500:
        raise HTTPException(422, "note must be at most 500 characters")
    if plan["status"] == "history":
        raise HTTPException(409, "Plan is locked (history); its last snapshot is already frozen.")
    if not _can_write_plan(db, pid):
        raise HTTPException(403, f"You need planner rights in business area '{plan['business_area']}' to take a baseline.")
    n = (db.one("SELECT count(*) AS n FROM app.plan_baselines WHERE plan_id = %s AND kind = 'manual'", (pid,)) or {}).get("n") or 0
    if n >= bl.MAX_MANUAL_BASELINES:
        raise HTTPException(422, f"This plan already has {bl.MAX_MANUAL_BASELINES} baselines taken by hand (the most allowed). "
                                 "Ask an admin of the business area to delete ones you no longer need, then try again.")
    return {"status": "saved", "baseline": take_baseline(db, plan, name, "manual", note)}


@router.post("/api/planning/plan/baselines/delete")
def delete_baseline(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(admin)) -> dict:
    try:
        bid = int(payload.get("id") or payload.get("baseline_id"))
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, "id is required") from None
    row = db.one("SELECT id, plan_id, name, kind FROM app.plan_baselines WHERE id=%s", (bid,))
    if not row:
        raise HTTPException(404, "Baseline not found")
    if row["kind"] == "approval":
        raise HTTPException(409, "Approval baselines are kept as the approved record and cannot be deleted.")
    if not db.one("SELECT app.can_access_plan(%s, 'capacity.admin') AS ok", (row["plan_id"],))["ok"]:
        raise HTTPException(403, "Only an admin of this plan's business area can delete a baseline.")
    db.run("DELETE FROM app.plan_baselines WHERE id=%s", (bid,))
    db.activity(f"deleted baseline '{row['name']}'", "baseline", row["plan_id"], {"name": row["name"], "kind": row["kind"]})
    return {"status": "deleted", "id": bid}


def _load_baseline(db: Db, bid: Any, pid: int | None = None) -> dict:
    try:
        bid = int(bid)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, "baseline_id must be an integer") from None
    row = db.one("SELECT id, plan_id, name, kind, note, outputs, inputs, summary, created_by, created_at"
                 " FROM app.plan_baselines WHERE id=%s", (bid,))
    if not row or (pid is not None and int(row["plan_id"]) != pid):
        raise HTTPException(404, "Baseline not found")
    return row


def baseline_upper(row: dict, grain: str) -> list[dict]:
    out = (row.get("outputs") or {}).get(grain) or {}
    return out.get("upper") or []


def last_approval_baseline(db: Db, pid: int) -> dict | None:
    r = db.one("SELECT id FROM app.plan_baselines WHERE plan_id=%s AND kind='approval' ORDER BY created_at DESC, id DESC LIMIT 1",
               (pid,))
    return _load_baseline(db, r["id"]) if r else None


# ---------------------------------------------------------------------------
# Drift
# ---------------------------------------------------------------------------

def drift_for(db: Db, plan: dict, base: dict, grain: str, decompose: bool = True) -> dict:
    now_inputs = load_inputs(db, plan)
    now_res = compute(now_inputs, grain)
    frozen = base.get("inputs") or {}
    base_inputs = bl.thaw_inputs(frozen) if decompose and frozen.get("v") else None
    res = bl.decompose(base_inputs, now_inputs, baseline_upper(base, grain), grain, now_upper=now_res["upper"])
    week_res = now_res if grain == "week" else compute(now_inputs, "week")
    res["inputs"] = bl.compare_summaries(base.get("summary") or {}, bl.summarize(now_inputs, week_res))
    return res


@router.post("/api/planning/plan/drift")
def drift(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Now vs a baseline, per week or month, with the change attributed to drivers.
    Read-only: viewers may use it, and it is not an edit."""
    pid = _pid(payload)
    plan = get_plan(db, pid)
    grain = str(payload.get("grain") or "week").lower()
    if grain not in GRAINS:
        raise HTTPException(422, "grain must be week or month")
    if plan["status"] == "history":
        raise HTTPException(409, "Plan is locked (history): drift is shown for current and draft plans.")
    base = _load_baseline(db, payload.get("baseline_id"), pid)
    res = drift_for(db, plan, base, grain)
    names = user_names(db, [base["created_by"]])
    since = base["created_at"]
    changes = _history(db, plan, date_from=since, limit=200, include_data=True)
    res["changes"], res["changes_more"] = changes["entries"], changes["more"]
    res["baseline"] = _baseline_out(base, names)
    res["method"] = ("Sequential substitution: starting from the baseline inputs, each driver is switched to its value "
                     "now, in a fixed order, and the plan is recalculated; the change at each step is that driver's "
                     "effect. The effects add up exactly to the total change.")
    return clean(res)


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

HISTORY_READ = 3000      # newest activity lines read before filtering


def _history(db: Db, plan: dict, types: set[str] | None = None, user: str | None = None,
             date_from: Any = None, date_to: Any = None, limit: int = 200, include_data: bool = False) -> dict:
    """History entries for a plan. Reference-data changes (settings and uploads feeding the plan)
    are included when asked for by type or with ``include_data``; personal what-ifs never are."""
    pid = int(plan["id"])
    where: list[str] = []
    params: list[Any] = []
    if date_from:
        where.append("a.at >= %s")
        params.append(date_from)
    if date_to:
        where.append("a.at < %s")
        params.append(date_to)
    if user:
        where.append("a.actor_id::text = %s")
        params.append(user)
    # Only fixed clauses enter the SQL text; every value is a bound parameter.
    def newest(which: str, param: Any) -> list[dict]:
        return db.all(
            "SELECT a.id, a.plan_id, a.action, a.entity_type, a.payload, a.at, u.id::text AS actor_key,"
            " u.display_name, u.idp_name, u.email FROM app.activity a JOIN app.users u ON u.id = a.actor_id"
            f" WHERE {' AND '.join([which, *where])} ORDER BY a.at DESC, a.id DESC LIMIT %s",  # nosec B608
            (param, *params, HISTORY_READ),
        )

    # Read apart: the organisation's uploads (hourly feeds) must not push out the plan's own changes.
    rows = newest("a.plan_id = %s", pid)
    own = len(rows)
    if include_data or (types and "data" in types):
        rows += newest("a.plan_id IS NULL AND a.entity_type = ANY(%s)", list(DATA_ENTITY_TYPES))
        rows.sort(key=lambda r: (r["at"], r["id"]), reverse=True)
    keys = plan_settings_keys(plan)
    pii = _can_write_plan(db, pid)
    visible_cols = tenant_visible_columns(db)
    entries, users = [], {}
    for r in rows:
        # Colleagues are named (current name, "renamed" marker when it differs from the
        # identity provider's); their e-mail only to planners (RA-9).
        who = person(r["display_name"], r["idp_name"], r["email"], pii)
        r["actor"] = who["name"]
        if r["plan_id"] is None:
            payload = r["payload"] if isinstance(r["payload"], dict) else {}
            if not scope_matches(payload.get("scope"), plan, keys, r["entity_type"]):
                continue
            if r["entity_type"] == "deflection":
                # Its scope is the whole business area; it feeds only the sub-area / site it names.
                views = [v for v in (payload.get("before"), payload.get("after")) if isinstance(v, dict)]
                if views and not any(dfl.applies_to(v, plan) for v in views):
                    continue
        if "what-if" in str(r["action"]) and r["entity_type"] not in ("baseline", "deflection"):
            # Personal view (decision R-18); older rows may still record it. A baseline or an
            # initiative is shared, and only its own name can hold these words.
            continue
        e = render(r, pii, visible_cols)
        users[r["actor_key"]] = r["actor"]
        if e["type"] == "data" and not include_data and not (types and "data" in types):
            continue
        if e["type"] == "export" and not (types and "export" in types):
            continue
        if types and e["type"] not in types:
            continue
        entries.append({"id": r["id"], "at": clean(r["at"]), "actor": r["actor"], "actor_key": r["actor_key"],
                        "actor_renamed": who["renamed"], "actor_idp_name": who["idp_name"], **e})
        if len(entries) > limit:
            break
    # Everyone who changed this plan can be picked, not only the people of the entries shown.
    for r in db.all("SELECT DISTINCT u.id::text AS actor_key, u.display_name, u.idp_name, u.email FROM app.activity a"
                    " JOIN app.users u ON u.id = a.actor_id WHERE a.plan_id = %s AND a.action NOT LIKE '%%what-if%%'", (pid,)):
        users.setdefault(r["actor_key"], person(r["display_name"], r["idp_name"], r["email"], pii)["name"])
    # Older entries exist (or were not read): the page says the list is cut.
    more = len(entries) > limit or own >= HISTORY_READ
    entries = entries[:limit]
    return {"entries": entries, "more": more, "users": [{"key": k, "name": v} for k, v in sorted(users.items(), key=lambda x: x[1] or "")],
            "types": [{"key": k, "label": v} for k, v in TYPE_LABELS.items()], "pii_hidden": not pii}


@router.get("/api/planning/plan/history")
def plan_history(plan_id: int, type: str | None = None, user: str | None = None, date_from: str | None = None,
                 date_to: str | None = None, limit: int = Query(200, ge=1, le=500), db: Db = Depends(get_db, scope="function")) -> dict:
    """Who changed what and when on this plan, in plain language (what-ifs are personal
    and never recorded). Filter by type (comma-separated), user and date range."""
    plan = get_plan(db, plan_id)
    types = {t.strip() for t in (type or "").split(",") if t.strip()} or None
    if types and not types <= set(TYPE_LABELS):
        raise HTTPException(422, f"type must be among: {', '.join(TYPE_LABELS)}")
    f, t = to_date(date_from) if date_from else None, to_date(date_to) if date_to else None
    if (date_from and not f) or (date_to and not t):
        raise HTTPException(422, "date_from / date_to must be dates (YYYY-MM-DD)")
    if f and t and t < f:
        raise HTTPException(422, "date_to must be on or after date_from")
    return _history(db, plan, types, text(user, 60) or None, f, (t + dt.timedelta(days=1)) if t else None, limit)


# ---------------------------------------------------------------------------
# PDF leadership pack
# ---------------------------------------------------------------------------

def _kpis(week_upper: list[dict], today: dt.date, short: dict[str, float] | None = None) -> dict:
    """``short``: per-week shortfall of several plans (periods.portfolio_shortfall) for a
    roll-up pack, so one team's surplus does not hide another team's shortfall (RB9-5)."""
    req, sup = bl.req_supply(week_upper)
    weeks = sorted(req)
    gaps = {w: sup.get(w, 0.0) - req[w] for w in weeks}
    nxt = [w for w in weeks if w >= monday(today).isoformat()][:12] or weeks[-12:]
    return {
        "weeks": len(weeks),
        "avg_required": bl._avg([req[w] for w in weeks]),
        "avg_supply": bl._avg([sup.get(w, 0.0) for w in weeks]),
        "avg_over_under": bl._avg(list(gaps.values())),
        # What still has to be staffed: from this week on (RB8-4; #75's rule). A plan wholly in
        # the past keeps its whole span and says so.
        **_short_stats({w: -short.get(w, 0.0) for w in weeks} if short is not None else gaps, today),
        "next12_avg_gap": bl._avg([gaps[w] for w in nxt]),
    }


def _short_stats(gaps: dict[str, float], today: dt.date) -> dict:
    st = shortfall_stats({w: -g for w, g in gaps.items()}, "week", today)
    return {"weeks_short": st["periods_short"], "peak_shortfall": st["peak_shortfall"],
            "short_from": st["from"], "short_whole_plan": st["whole_span"]}


def _risks(week_upper: list[dict], today: dt.date, limit: int = 12, short: dict[str, float] | None = None) -> list[dict]:
    req, sup = bl.req_supply(week_upper)
    st = shortfall_stats(short if short is not None else {w: req[w] - sup.get(w, 0.0) for w in req}, "week", today)
    return [{"week": w, "gap": round(-g, 2), "required": round(req[w], 2), "supply": round(sup.get(w, 0.0), 2)}
            for w, g in st["worst"][:limit]]


def _by_first_day(pack: dict, shift: int) -> dict:
    """The pack's weeks under their first day in the business area (names are Mondays, spec 0011)."""
    def day(w: str) -> str:
        return (dt.date.fromisoformat(w) + dt.timedelta(days=shift)).isoformat()
    chart, short_from = pack["chart"], pack["kpis"]["short_from"]
    return {**pack, "chart": {"periods": [day(w) for w in chart["periods"]],
                              **{k: {day(w): v for w, v in chart[k].items()} for k in ("required", "supply")}},
            "kpis": {**pack["kpis"], "short_from": day(short_from) if short_from else short_from},
            "risks": [{**r, "week": day(r["week"])} for r in pack["risks"]]}


def _monthly(month_upper: list[dict]) -> list[dict]:
    req, sup = bl.req_supply(month_upper)
    return [{"month": m, "required": round(req[m], 2), "supply": round(sup.get(m, 0.0), 2),
             "over_under": round(sup.get(m, 0.0) - req[m], 2)} for m in sorted(req)]


def _hiring_rows(db: Db, plans: list[dict]) -> list[dict]:
    actuals = {(int(a["plan_id"]), str(a["class_reference"]).strip().lower()): a
               for a in hiring_actuals_for(db, [int(p["id"]) for p in plans])}
    out = []
    nest_cache: dict = {}
    for p in plans:
        classes = load_table(db, int(p["id"]), "nh_classes")
        # Dates from Settings follow today's Settings, as in the plan (#145).
        classes = current_classes(classes if isinstance(classes, list) else [], lambda p=p: plan_class_nesting(db, p, nest_cache))
        for c in classes:
            if not isinstance(c, dict) or class_dropped(c):
                continue
            ref = str(c.get("class_reference") or "")
            a = actuals.get((int(p["id"]), ref.strip().lower())) or {}
            out.append({"plan": p["plan_name"], "class": ref, "training_start": c.get("training_start") or "",
                        "production_start": c.get("production_start") or "", "planned": to_float(c.get("grads_needed"), 0.0) or 0.0,
                        "joined": a.get("joined"), "status": c.get("status") or ""})
    out.sort(key=lambda r: str(r["training_start"]))
    return out


def _colleague(name: Any) -> str:
    """A colleague's name for the shareable PDF pack: never an e-mail address."""
    n = str(name or "").strip()
    return "A colleague" if not n or "@" in n else n


def _notes(db: Db, plan: dict) -> list[dict]:
    rows = load_table(db, int(plan["id"]), "notes")
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    keys = [str(r.get("user") or "") for r in rows]
    uuids = [k for k in keys if len(k) == 36 and k.count("-") == 4]
    names = user_names(db, uuids) if uuids else {}
    # Only a stored user id names an author; free text (notes written before RA6-2, when the
    # client set the author) is shown as unverified, never as the title it claims.
    return [{"when": str(r.get("when") or ""),
             "user": _colleague(names[str(r.get("user"))]) if str(r.get("user") or "") in names else "Unverified author",
             "note": str(r.get("note") or "")[:1000]} for r in rows][-20:]


def _drift_section(db: Db, plan: dict, decompose: bool, fallback: bool = False) -> dict | None:
    """Drift vs the last approval baseline (or, with ``fallback``, the latest baseline)."""
    base = last_approval_baseline(db, int(plan["id"]))
    if not base and fallback:
        r = db.one("SELECT id FROM app.plan_baselines WHERE plan_id=%s ORDER BY created_at DESC, id DESC LIMIT 1", (plan["id"],))
        base = _load_baseline(db, r["id"]) if r else None
    if not base or plan.get("status") == "history":
        return None
    d = drift_for(db, plan, base, "week", decompose=decompose)
    return {"name": base["name"], "kind": base["kind"], "taken": clean(base["created_at"]), "totals": d["totals"],   # read by the roll-up pack
            "drivers": [{"label": x["label"], "avg_d_req": x["avg_d_req"], "avg_d_sup": x["avg_d_sup"]} for x in d["drivers"]],
            "explanation": d["explanation"]}


ROLLUP_REQ = ("FTE Required (#)", "FTE Required @ Forecast Volume", "Headcount Required With Shrinkage (#)")


def _plans_shortfall(results: list[dict]) -> dict[str, float]:
    """Weeks short / peak / risks of a roll-up pack add each plan's own shortfall (RB9-5): the
    summed rows net one team's surplus against another's shortfall, which cannot be staffed."""
    rows = []
    for res in results:
        req, sup = bl.req_supply(_total_rows(res["upper"]))
        rows += [{"date": k, "required_fte": req[k], "supply_fte": sup.get(k, 0.0)} for k in req]
    return portfolio_shortfall(rows)


def _total_rows(upper: list[dict]) -> list[dict]:
    req, sup = bl.series(upper, ROLLUP_REQ), bl.series(upper, (bl.SUPPLY_METRIC,))
    return [{"metric": "FTE Required (#)", **req}, {"metric": bl.SUPPLY_METRIC, **sup}]


def _pdf_response(data: bytes, filename: str) -> StreamingResponse:
    return StreamingResponse(io.BytesIO(data), media_type="application/pdf",
                             headers={"Content-Disposition": content_disposition(filename), "Cache-Control": "no-store"})


@router.post("/api/planning/plan/pdf")
def plan_pdf(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> StreamingResponse:
    """One-click leadership pack for a plan (plan of record). Exporting is not an edit."""
    from ..pdf_pack import build_pack

    pid = _pid(payload)
    plan = get_plan(db, pid)
    if plan["status"] == "history":
        week = {"upper": load_table(db, pid, "upper") or []}
        month = {"upper": load_table(db, pid, "upper_month") or []}
    else:
        inputs = load_inputs(db, plan)
        week, month = compute(inputs, "week"), compute(inputs, "month")
    appr = _approval(db, pid)
    today = dt.date.today()
    week_day = today - dt.timedelta(days=week_shift(plan))      # its Monday names this week
    # Only while the plan is approved: after an edit it is a Draft nobody has approved.
    approved = next((h for h in reversed(appr.get("history") or []) if h.get("action") == "approve"), None) \
        if appr.get("status") == "approved" else None
    req, sup = bl.req_supply(week["upper"])
    pack = {
        "title": plan["plan_name"],
        "kind": "plan",
        "scope": [("Business area", plan["business_area"]), ("Sub business area", plan["sub_business_area"]),
                  ("Channel", plan["channel"]), ("Location", plan["location"]), ("Site", plan["site"]),
                  ("Plan type", plan["plan_type"]), ("Weeks", " to ".join((to_date(plan[k]) + dt.timedelta(days=week_shift(plan))).isoformat() for k in ("start_week", "end_week"))),
                  # "Draft" is kept for approval only (review RC5-12): the lifecycle is a plain answer.
                  ("Plan of record", {"current": "Yes", "history": "No (history, locked)"}.get(plan["status"],
                                                                                            "No (alternative)")),
                  ("Owner", _colleague(plan.get("owner")) if plan.get("owner") else "")],
        "approval": {"status": appr.get("status") or "draft",
                     "by": _colleague((approved or {}).get("actor")) if (approved or {}).get("actor") else None,
                     "at": (approved or {}).get("ts"), "note": (approved or {}).get("note")},
        "kpis": _kpis(week["upper"], week_day),
        "chart": {"periods": sorted(req), "required": req, "supply": sup},
        "monthly": _monthly(month["upper"]),
        "hiring": _hiring_rows(db, [plan]),
        "risks": _risks(week["upper"], week_day),
        "drift": _drift_section(db, plan, decompose=True, fallback=True),
        "notes": _notes(db, plan),
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "generated_by": _colleague(db.principal.name),
    }
    data = build_pack(_by_first_day(pack, week_shift(plan)))
    db.activity("exported PDF leadership pack", "export", pid)
    safe = "".join(ch if ch.isalnum() else "_" for ch in plan["plan_name"])[:60] or f"plan_{pid}"
    return _pdf_response(data, f"{safe}_leadership_pack.pdf")


@router.post("/api/planning/rollup/pdf")
def rollup_pdf(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> StreamingResponse:
    """Leadership pack for a business area: its current plans combined (roll-up rules)."""
    from ..pdf_pack import build_pack

    ba = text(payload.get("business_area") or payload.get("ba"))
    if not ba:
        raise HTTPException(422, "business_area is required")
    plans = plans_of_record(db, ba=ba)
    if not plans:
        raise HTTPException(404, "No current plans in this business area")
    plans, (weeks, months), excluded = compute_plans(db, plans, "week", "month")
    if not plans:
        raise HTTPException(422, f"No plan in this business area can be calculated. {excluded[0]['plan_name']}: {excluded[0]['excluded']}")
    # Requirement and supply summed across plans (canonical totals when plan types are mixed).
    week = {"upper": _total_rows(combine_plan_results(weeks)["upper"])}
    short = _plans_shortfall(weeks)
    month = {"upper": _total_rows(combine_plan_results(months)["upper"])}
    shift = week_shift(plans[0])          # one business area
    week_day = dt.date.today() - dt.timedelta(days=shift)
    approvals = {int(p["id"]): (_approval(db, int(p["id"])).get("status") or "draft") for p in plans}
    per_plan = []
    for p, w in zip(plans, weeks):
        k = _kpis(w["upper"], week_day)
        d = _drift_section(db, p, decompose=False)
        per_plan.append({"plan": p["plan_name"], "approval": approvals[int(p["id"])], "avg_over_under": k["avg_over_under"],
                         "weeks_short": k["weeks_short"],  # guard: forward (from _kpis)
                         "drift_req": (d or {}).get("totals", {}).get("avg_d_req"), "drift_sup": (d or {}).get("totals", {}).get("avg_d_sup")})
    counts: dict[str, int] = {}
    for st in approvals.values():
        counts[st] = counts.get(st, 0) + 1
    req, sup = bl.req_supply(week["upper"])
    pack = {
        "title": f"{ba} roll-up",
        "kind": "rollup",
        "scope": [("Business area", ba), ("Plans", str(len(plans))),
                  *[("Plan left out", f"{x['plan_name']}: {x['excluded']}") for x in excluded],
                  ("Approval", ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))],
        "approval": None,
        "kpis": _kpis(week["upper"], week_day, short),
        "chart": {"periods": sorted(req), "required": req, "supply": sup},
        "monthly": _monthly(month["upper"]),
        "hiring": _hiring_rows(db, plans),
        "risks": _risks(week["upper"], week_day, short=short),
        "plans": per_plan,
        "drift": None,
        "notes": [],
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "generated_by": _colleague(db.principal.name),
    }
    data = build_pack(_by_first_day(pack, shift))
    # Scoped to the business area (RA11-6: an unscoped line was readable by every viewer).
    db.activity(f"exported PDF leadership pack for {ba}", "export", None, {"business_area": ba, "scope": ba})
    safe = "".join(ch if ch.isalnum() else "_" for ch in ba)[:60]
    return _pdf_response(data, f"{safe}_rollup_leadership_pack.pdf")
