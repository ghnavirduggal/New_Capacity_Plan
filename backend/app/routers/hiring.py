"""Hiring cadence: what to hire (from the plans) vs what HR has delivered.

* Requirement comes from the plans: each plan's new-hire classes (planned
  graduates, training start) and its remaining hiring need after those classes.
* HR (capacity.recruiter) records hiring results per class in
  app.hiring_actuals; RLS limits writes to plans in the recruiter's business
  areas. Recorded joiners then replace planned graduates in the plan's supply.

Definitions (also shown on the page):
  achievement % = joined / planned graduates, over classes whose training has started
  in pipeline   = offers accepted, not yet joined, for classes that have not started
  RAG per class = joined (started) or accepted offers, or joined if more (not started) / planned graduates:
                  green >= 95%, amber >= alert threshold (Settings, default 80%), red below.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from .. import dq
from ..api_route import GuardedRoute
from ..calc.loader import hiring_actuals_for, plan_class_nesting, plan_tables, read_ahead
from ..calc.periods import forward_start
from ..calc.util import class_dropped, monday, to_date, to_float, week_name, week_shift
from ..db import Db, get_db
from ..domain import current_classes
from ..security import ROLE_RECRUITER, require_role
from ..store import get_plan, load_table, text
from .insights import _filtered_plans
from .planning import portfolio

router = APIRouter(route_class=GuardedRoute)
recruiter = require_role(ROLE_RECRUITER)

ACTUAL_FIELDS = ("requisitions", "offers", "offers_accepted", "joined", "early_dropouts")


def _window(f: dict) -> tuple[dt.date, dt.date]:
    today = dt.date.today()
    start = to_date(f.get("start_date")) or monday(today) - dt.timedelta(weeks=12)
    end = to_date(f.get("end_date")) or monday(today) + dt.timedelta(weeks=26)
    if end < start:
        start, end = end, start
    if (end - start).days > 3 * 366:
        raise HTTPException(422, "Date range is limited to 3 years")
    return start, end


def _rag(planned: float, started: bool, joined: float | None, accepted: float | None, start: dt.date, threshold: float) -> tuple[str, float | None]:
    if planned <= 0:
        return "n/a", None
    # Somebody who joined before the class starts has accepted an offer, whether or not it was recorded.
    got = joined if started else max((v for v in (accepted, joined) if v is not None), default=None)
    if got is None:
        if not started and (start - dt.date.today()).days > 28:
            return "upcoming", None
        got = 0.0
    pct = got / planned * 100.0
    if pct >= 95.0:
        return "green", round(pct, 1)
    return ("amber" if pct >= threshold else "red"), round(pct, 1)


def cadence(db: Db, f: dict) -> dict[str, Any]:
    start, end = _window(f)
    plans = _filtered_plans(db, f)
    from .alerts import thresholds_for

    alerts = thresholds_for(db, None)
    scoped: dict = {}
    today = dt.date.today()
    actuals = {(a["plan_id"], str(a["class_reference"]).strip().lower()): a for a in hiring_actuals_for(db, [p["id"] for p in plans])}
    # Per plan, from the same rule as RLS (RD12-2: one global flag offered edit boxes for
    # every class to a recruiter of any area); History plans are frozen (RD12-1).
    editable = _editable_plans(db, plans)
    rows: list[dict] = []
    weekly: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    nest_cache: dict = {}
    read_ahead(db, plans)
    for p in plans:
        classes = plan_tables(db, p["id"]).get("nh_classes")
        # Dates from Settings follow today's Settings, as in the plan (#145).
        classes = current_classes(classes if isinstance(classes, list) else [], lambda p=p: plan_class_nesting(db, p, nest_cache))
        for c in classes:
            st = str(c.get("status") or "").lower()
            tr_s = to_date(c.get("training_start"))
            if not tr_s or class_dropped(c) or not (start <= tr_s <= end):
                continue
            ref = str(c.get("class_reference") or "")
            a = actuals.get((p["id"], ref.strip().lower()), {})
            planned = to_float(c.get("grads_needed"), 0.0) or 0.0
            started = tr_s <= today
            joined = a.get("joined")
            plan_alerts = thresholds_for(db, p, scoped)
            rag, pct = _rag(planned, started, joined, a.get("offers_accepted"), tr_s, plan_alerts["alert_achievement_pct"])
            rows.append({
                "plan_id": p["id"], "plan_name": p["plan_name"], "business_area": p["business_area"],
                "sub_business_area": p["sub_business_area"], "channel": p["channel"], "location": p["location"], "site": p["site"],
                "can_edit": p["id"] in editable,
                "class_reference": ref, "class_status": st or "tentative", "training_start": tr_s.isoformat(),
                "production_start": c.get("production_start") or "", "planned": planned,
                **{k: a.get(k) for k in ACTUAL_FIELDS},
                "join_date": a["join_date"].isoformat() if a.get("join_date") else None, "notes": a.get("notes") or "",
                "started": started, "achievement_pct": pct, "rag": rag,
                "updated_at": a["updated_at"].isoformat(timespec="minutes") if a.get("updated_at") else None,
            })
            weekly[week_name(tr_s, week_shift(p)).isoformat()]["planned"] += planned
            if joined is not None:
                jd = a.get("join_date") or tr_s
                weekly[week_name(jd, week_shift(p)).isoformat()]["joined"] += joined
    # Remaining hiring need after the classes already planned (gross: per plan).
    # The weekly chart shows the whole window; the remaining need counts the current week and
    # later only (RB7-11): a shortfall in a week already gone is no longer a hiring need.
    need_by_plan: dict[int, float] = defaultdict(float)
    first_open = forward_start("week").isoformat()
    for r in portfolio(db, plans, "week", monday(start), end):  # guard: whole span (chart; need filtered below)
        gap = max(r["required_fte"] - r["supply_fte"], 0.0)
        weekly[r["date"]]["hiring_need"] += gap
        if r["date"] >= first_open:
            need_by_plan[r["plan_id"]] = max(need_by_plan[r["plan_id"]], gap)
    due = [r for r in rows if r["started"]]
    planned_due = sum(r["planned"] for r in due)
    joined_due = sum(r["joined"] or 0 for r in due)
    total = lambda k: sum((r[k] or 0) for r in rows)  # noqa: E731
    # Every week a business area has days of inside the range, by its name (spec 0011).
    shifts = {0, *(week_shift(p) for p in plans)}
    lo, hi = (pick(week_name(d, s) for s in shifts).isoformat() for pick, d in ((min, start), (max, end)))
    weeks = sorted(w for w in weekly if lo <= w <= hi)
    return {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "alerts": alerts,
        "kpis": {
            "planned_hires": round(total("planned"), 1),
            "further_hiring_need": round(sum(need_by_plan.values()), 1),
            # Accepted offers for classes that have not started yet (after the start, a missing joiner is a no-show).
            "in_pipeline": round(sum(max((r["offers_accepted"] or 0) - (r["joined"] or 0), 0) for r in rows if not r["started"]), 1),
            "joined": round(total("joined"), 1),
            "achievement_pct": round(joined_due / planned_due * 100.0, 1) if planned_due else None,
            "classes": len(rows),
            "classes_at_risk": sum(1 for r in rows if r["rag"] == "red"),
        },
        "funnel": [
            {"stage": "Planned hires", "value": total("planned")},
            {"stage": "Requisitions", "value": total("requisitions")},
            {"stage": "Offers", "value": total("offers")},
            {"stage": "Offers accepted", "value": total("offers_accepted")},
            {"stage": "Joined", "value": total("joined")},
            {"stage": "Retained after early drop-outs", "value": total("joined") - total("early_dropouts")},
        ],
        "weekly": [{"week": w, "planned": round(weekly[w]["planned"], 1), "joined": round(weekly[w]["joined"], 1),
                    "hiring_need": round(weekly[w]["hiring_need"], 1)} for w in weeks],
        "classes": sorted(rows, key=lambda r: (r["training_start"], r["plan_name"], r["class_reference"])),
        "can_edit": bool(editable),      # some row can be edited (the Save bar)
    }


def _editable_plans(db: Db, plans: list[dict]) -> set[int]:
    """Plans whose hiring results this caller may record: recruiter (or higher) in the plan's
    business area, by the database's own rule, and not History."""
    ids = [int(p["id"]) for p in plans if p.get("status") != "history"]
    if not ids:
        return set()
    rows = db.all("SELECT id FROM unnest(%s::bigint[]) AS id WHERE app.can_access_plan(id, 'capacity.recruiter')", (ids,))
    return {int(r["id"]) for r in rows}


@router.post("/api/hiring/cadence")
def hiring_cadence(payload: dict = Body(default={}), db: Db = Depends(get_db, scope="function")) -> dict:
    return cadence(db, payload if isinstance(payload, dict) else {})


def _int(v: Any, field: str) -> int | None:
    if v in (None, ""):
        return None
    f = to_float(v)
    if f is None or f < 0 or f > 100000 or abs(f - round(f)) > 1e-9:
        raise HTTPException(422, f"{field} must be a whole number between 0 and 100000")
    return int(round(f))


@router.post("/api/hiring/actuals")
def save_actuals(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(recruiter)) -> dict:
    """Record hiring results for one or more classes (HR, planners and admins).

    Body: {"rows": [{"plan_id", "class_reference", "requisitions", "offers",
    "offers_accepted", "joined", "early_dropouts", "join_date", "notes"}]}.
    Fields left out keep their saved value; an empty value clears it. ``mode`` "replace" first
    deletes every saved result of the plans named in the rows.
    """
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(422, "rows must be a non-empty list")
    if len(rows) > 2000:
        raise HTTPException(413, "At most 2000 classes per upload")
    first = rows[0] if isinstance(rows[0], dict) else {}
    gate = dq.start(db, "hiring_actuals", get_plan(db, first.get("plan_id"))["business_area"], [r for r in rows if isinstance(r, dict)])
    replace = str(payload.get("mode") or "").lower() == "replace"
    classes_cache: dict[int, dict[str, str]] = {}
    before: dict[int, dict[str, dict]] = {}       # what each plan had when the save began
    now: dict[int, dict[str, dict]] = {}
    saved = 0
    for i, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            raise HTTPException(422, f"Row {i}: expected an object")
        plan = get_plan(db, r.get("plan_id"))
        ref = str(r.get("class_reference") or "").strip()
        # Checked before anything is written, with the row named (RD12-1 / RD12-2): a History
        # plan is frozen; another area's class used to fail the whole batch with a bare 403.
        if plan["status"] == "history":
            raise HTTPException(409, f"Row {i} (plan '{text(plan['plan_name'], 60)}', class '{ref[:60]}'): the plan is "
                                     "locked (history). Record hiring results on the current plan.")
        if plan["id"] not in _editable_plans(db, [plan]):
            raise HTTPException(403, f"Row {i} (plan '{text(plan['plan_name'], 60)}', class '{ref[:60]}'): "
                                     "not in a business area where you can record hiring results.")
        if plan["id"] not in classes_cache:
            cls = load_table(db, plan["id"], "nh_classes")
            classes_cache[plan["id"]] = {str(c.get("class_reference") or "").strip().lower(): str(c.get("class_reference") or "").strip()
                                         for c in (cls if isinstance(cls, list) else [])}
            stored = db.all("SELECT class_reference, requisitions, offers, offers_accepted, joined, early_dropouts, join_date, notes"
                            " FROM app.hiring_actuals WHERE plan_id = %s ORDER BY updated_at", (plan["id"],))
            before[plan["id"]] = {a["class_reference"].strip().lower(): a for a in stored}
            now[plan["id"]] = {} if replace else dict(before[plan["id"]])
            if replace:
                db.run("DELETE FROM app.hiring_actuals WHERE plan_id = %s", (plan["id"],))
        if not ref or ref.lower() not in classes_cache[plan["id"]]:
            raise HTTPException(422, f"Row {i}: class '{ref[:60]}' is not a new-hire class of plan {plan['id']}")
        ref = classes_cache[plan["id"]][ref.lower()]   # store the class's own spelling
        key = ref.lower()
        saved_now = now[plan["id"]].get(key) or {}
        rec: dict[str, Any] = {k: saved_now.get(k) for k in (*ACTUAL_FIELDS, "join_date", "notes")}
        for k in ACTUAL_FIELDS:
            if k in r:
                rec[k] = _int(r[k], k.replace("_", " "))
        if "join_date" in r:
            rec["join_date"] = to_date(r["join_date"]) if r["join_date"] not in (None, "") else None
            if r["join_date"] not in (None, "") and rec["join_date"] is None:
                raise HTTPException(422, f"Row {i}: join date is not a valid date")
        if "notes" in r:
            rec["notes"] = str(r["notes"] or "")[:1000]
        if rec["offers"] is not None and rec["offers_accepted"] is not None and rec["offers_accepted"] > rec["offers"]:
            raise HTTPException(422, f"Row {i}: offers accepted cannot exceed offers")
        if rec["joined"] is not None and rec["early_dropouts"] is not None and rec["early_dropouts"] > rec["joined"]:
            raise HTTPException(422, f"Row {i}: early drop-outs cannot exceed joined")
        # Results saved under another spelling of the reference (the class was renamed nh-1 -> NH-1) move with it.
        db.run("DELETE FROM app.hiring_actuals WHERE plan_id = %s AND lower(btrim(class_reference)) = %s AND class_reference <> %s",
               (plan["id"], key, ref))
        db.run(
            "INSERT INTO app.hiring_actuals (plan_id, class_reference, requisitions, offers, offers_accepted, joined, early_dropouts,"
            " join_date, notes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (plan_id, class_reference) DO UPDATE SET requisitions = EXCLUDED.requisitions, offers = EXCLUDED.offers,"
            " offers_accepted = EXCLUDED.offers_accepted, joined = EXCLUDED.joined, early_dropouts = EXCLUDED.early_dropouts,"
            " join_date = EXCLUDED.join_date, notes = EXCLUDED.notes",
            (plan["id"], ref, rec["requisitions"], rec["offers"], rec["offers_accepted"], rec["joined"], rec["early_dropouts"],
             rec["join_date"], rec["notes"]),
        )
        now[plan["id"]][key] = rec
        existing = before[plan["id"]].get(key) or {}
        db.activity(f"updated hiring results for {ref[:60]}", "hiring", plan["id"],
                    payload={**{k: rec[k] for k in ACTUAL_FIELDS},
                             "old": {k: existing.get(k) for k in ACTUAL_FIELDS} if existing else {}})
        saved += 1
    for pid, had in before.items() if replace else ():
        for key in had.keys() - now[pid].keys():
            db.activity(f"deleted hiring results for {had[key]['class_reference'][:60]} (replaced by an upload)", "hiring", pid,
                        payload={"old": {k: had[key].get(k) for k in ACTUAL_FIELDS}})
    return {"status": "saved", "rows": saved, "data_quality": gate.finish([])}
