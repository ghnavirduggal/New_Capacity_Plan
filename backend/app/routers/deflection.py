"""Settings › Automation & deflection, and the plan's deflection summary card.

Initiatives are business-area data in ``app.datasets`` (kind ``deflection_initiatives``,
scope key = the business area), so the dataset rules apply unchanged (migrations 004/005):
viewers (and recruiters) of the business area read them; planners there add, change and
delete them (API check ``store.check_dataset_write`` first for a clear 403, then RLS).

Changing an initiative is a change to reference data, like a Settings change: it flows
into every matching plan's numbers but does not reopen approved plans (they are not
edits of a plan). The plan's summary card and the ramp preview are read-only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..api_route import GuardedRoute
from ..scope import name_key, scope_norm
from ..calc import deflection as dfl
from ..calc import engine
from ..calc.cache import cached_compute as compute
from ..calc.hours import open_days
from ..calc.loader import load_inputs, make_settings_resolver, settings_scope_keys
from ..calc.util import plan_channels, to_date, to_float, week_name, week_shift
from ..db import Db, get_db
from ..security import ROLE_PLANNER, require_role
from ..store import check_dataset_write, ds_put, get_plan, text, week_shifts
from .cost import can_see_costs

router = APIRouter(route_class=GuardedRoute)
planner = require_role(ROLE_PLANNER)


def _rows_by_ba(db: Db) -> dict[str, tuple[str, list[dict]]]:
    """Readable initiative rows (RLS): normalised BA -> (stored scope key, initiatives)."""
    out: dict[str, tuple[str, list[dict]]] = {}
    for row in db.all("SELECT scope_key, rows FROM app.datasets WHERE kind = %s ORDER BY scope_key", (dfl.KIND,)):
        rows = row["rows"] if isinstance(row["rows"], list) else []
        out[scope_norm(row["scope_key"])] = (row["scope_key"], [r for r in rows if isinstance(r, dict)])
    return out


def _lock(db: Db) -> None:
    """Serialise initiative changes in this tenant (R4-13): a save or delete reads the
    business area's list and writes it back whole, so two at once would lose one. The
    transaction-scoped advisory lock makes the second wait and then read the first's
    list (READ COMMITTED: each statement sees what committed before it)."""
    key = int.from_bytes(hashlib.sha256(f"{dfl.KIND}|{db.tenant_id}".encode()).digest()[:8], "big", signed=True)
    db.one("SELECT pg_advisory_xact_lock(%s)", (key,))


def _check_version(hit: dict, sent: Any) -> None:
    """Optimistic check: the version the client last read must still be the stored one."""
    if sent in (None, "") or not hit.get("version"):
        return
    if str(sent) != str(hit.get("version")):
        raise HTTPException(409, f"'{text(hit.get('name'), 120)}' was changed by someone else since you opened it. "
                                 "Reload the list and make your change again.")


def _can_write(db: Db, ba: str) -> bool:
    r = db.one("SELECT app.can_write_dataset(%s, %s) AS ok", (dfl.KIND, ba))
    return bool(r and r["ok"])


@router.get("/api/deflection/initiatives")
def list_initiatives(business_area: str | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    by_ba = _rows_by_ba(db)
    want = scope_norm(business_area) if business_area else None
    items: list[dict] = []
    bas: list[dict] = []
    for nk, (key, rows) in sorted(by_ba.items()):
        if want and nk != want:
            continue
        can = _can_write(db, key)
        bas.append({"business_area": key, "can_edit": can, "count": len(rows)})
        items.extend({**r, "business_area": r.get("business_area") or key, "can_edit": can} for r in rows)
    if want and not bas:
        bas.append({"business_area": text(business_area), "can_edit": _can_write(db, text(business_area)), "count": 0})
    items.sort(key=lambda r: (name_key(r.get("business_area")), str(r.get("start_date") or ""), str(r.get("name") or "")))
    return {"initiatives": items, "business_areas": bas}


def _store(db: Db, ba_key: str, rows: list[dict]) -> None:
    ds_put(db, dfl.KIND, ba_key, rows, {"count": len(rows)})


@router.post("/api/deflection/initiatives")
def save_initiative(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """Add (no id, or a new id) or change an initiative. 422 lists every reason it was refused."""
    raw = payload.get("initiative") if isinstance(payload.get("initiative"), dict) else payload
    init, errors = dfl.validate(raw)
    if errors:
        raise HTTPException(422, "; ".join(errors)[:800])
    sent_version = raw.get("version") if isinstance(raw, dict) else None
    _lock(db)
    by_ba = _rows_by_ba(db)
    nk = scope_norm(init["business_area"])
    key, rows = by_ba.get(nk, (init["business_area"], []))
    check_dataset_write(db, dfl.KIND, key)
    init["business_area"] = key
    # The same id in another business area: moving it needs planner rights in both.
    before = None
    for other_nk, (other_key, other_rows) in by_ba.items():
        hit = next((r for r in other_rows if r.get("id") == init["id"]), None)
        if hit is None:
            continue
        before = hit
        _check_version(hit, sent_version)
        if other_nk != nk:
            check_dataset_write(db, dfl.KIND, other_key)
            _store(db, other_key, [r for r in other_rows if r.get("id") != init["id"]])
        break
    if before is None and sent_version not in (None, ""):
        # Storing it would bring a deleted initiative back into every matching plan.
        raise HTTPException(409, "This initiative was deleted or moved by someone else since you opened it. "
                                 "Reload the list; to keep it, add it again as a new initiative.")
    kept = [r for r in rows if r.get("id") != init["id"]]
    if len(kept) >= dfl.MAX_INITIATIVES_PER_BA:
        raise HTTPException(422, f"At most {dfl.MAX_INITIATIVES_PER_BA} initiatives per business area.")
    init["created_by_id"] = (before or {}).get("created_by_id") or db.user_id
    init["updated_by_id"] = db.user_id
    init["updated_ts"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    init["version"] = uuid.uuid4().hex[:12]
    _store(db, key, kept + [init])
    calc_before = dfl.calc_view(before) if before else None
    db.activity(f"{'changed' if before else 'added'} deflection initiative '{init['name']}'", "deflection", None,
                {"scope": key, "id": init["id"], "before": calc_before, "after": dfl.calc_view(init)})
    return {"status": "saved", "initiative": init}


@router.post("/api/deflection/initiatives/delete")
def delete_initiative(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    iid = text(payload.get("id"), 40)
    if not iid:
        raise HTTPException(422, "id is required")
    _lock(db)
    for _nk, (key, rows) in _rows_by_ba(db).items():
        hit = next((r for r in rows if r.get("id") == iid), None)
        if hit is None:
            continue
        check_dataset_write(db, dfl.KIND, key)
        _check_version(hit, payload.get("version"))
        _store(db, key, [r for r in rows if r.get("id") != iid])
        db.activity(f"deleted deflection initiative '{text(hit.get('name'), 120)}'", "deflection", None,
                    {"scope": key, "id": iid, "before": dfl.calc_view(hit)})
        return {"status": "deleted"}
    raise HTTPException(404, "Initiative not found")


@router.post("/api/deflection/preview")
def preview(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Weekly ramp of one initiative (the Settings form's chart). Nothing is saved.
    ``volume`` (optional, contacts per week) gives the contacts deflected and shifted."""
    raw = payload.get("initiative") if isinstance(payload.get("initiative"), dict) else {}
    init, errors = dfl.validate({"name": "preview", "business_area": "preview", **raw})
    errors = [e for e in errors if not e.startswith(("Name", "Business area"))]
    if errors:
        raise HTTPException(422, "; ".join(errors)[:800])
    shift = week_shifts(db)(init["business_area"])
    start = week_name(to_date(init["start_date"]), shift) + dt.timedelta(days=shift)
    weeks = int(min(max(to_float(payload.get("weeks"), 0) or (init["ramp_weeks"] + 6), 4), 156))
    vol = max(to_float(payload.get("volume"), 0.0) or 0.0, 0.0)
    keys = settings_scope_keys("", init["business_area"], init["sub_business_area"], init["channel"], init["site"])
    wd = open_days(make_settings_resolver(db, keys)(start), init["channel"])
    pts = []
    for i in range(-1, weeks):   # from the week before the start
        # Weekly average of the daily rate over the operation's working days, as a week is spread.
        d0 = start + dt.timedelta(weeks=i)
        avg = sum(dfl.rate_on(init, d) for k in range(7) if (d := d0 + dt.timedelta(days=k)).weekday() in wd) / len(wd)
        pt = {"week": d0.isoformat(), "pct": round(avg * 100, 3)}
        if vol:
            pt["deflected"] = round(vol * avg, 2)
            pt["shifted"] = round(vol * avg * (init["shift_pct"] or 0.0) / 100.0, 2)
        pts.append(pt)
    return {"points": pts, "initiative": init}


# ---------------------------------------------------------------------------
# Plan summary card
# ---------------------------------------------------------------------------

def _row(rows: list[dict], metric: str) -> dict[str, float]:
    r = next((x for x in rows or [] if isinstance(x, dict) and x.get("metric") == metric), None)
    return {k: float(v) for k, v in (r or {}).items() if k != "metric" and isinstance(v, (int, float))}


@router.get("/api/planning/plan/deflection")
def plan_deflection(plan_id: int, db: Db = Depends(get_db, scope="function")) -> dict:
    """Plan-of-record deflection over the next 12 months of the plan (from this week):
    average FTE saved, contacts deflected and, for planners/admins of the plan's business
    area, the cost saved. Read-only (not an edit)."""
    plan = get_plan(db, plan_id)
    show_cost = can_see_costs(db, plan["business_area"])
    inputs = load_inputs(db, plan, with_cost=show_cost)
    today = engine.TODAY()
    this_week = week_name(today, week_shift(plan))
    horizon = this_week + dt.timedelta(weeks=52)
    channels = plan_channels(plan.get("channel"))
    applies = [i for i in inputs.deflection if i.get("channel") in channels or i.get("shift_channel") in channels]
    out: dict[str, Any] = {"active": bool(applies), "cost_visible": show_cost, "from": this_week.isoformat(),
                           "to": (horizon - dt.timedelta(days=1)).isoformat(), "initiatives": []}
    for i in applies:
        out["initiatives"].append({
            "id": i.get("id"), "name": i.get("name"), "channel": i.get("channel"), "target_pct": i.get("target_pct"),
            "start_date": i.get("start_date"), "end_date": i.get("end_date"),
            "role": "deflects" if i.get("channel") in channels else "shifts in",
            "shift_channel": i.get("shift_channel"), "shift_pct": i.get("shift_pct"),
            "rate_today_pct": round(dfl.rate_on(i, today) * 100, 2)})
    if not applies:
        return out
    res = compute(inputs, "week")
    weeks = [w for w in res["meta"]["periods"] if this_week.isoformat() <= w < horizon.isoformat()]
    saved = _row(res["upper"], engine.FTE_SAVED_ROW)
    fw = res["tables"]["fw"]
    cut_label = engine.DEFL_FW_ROWS[engine._defl_unit(plan["plan_type"])][1]
    cut = _row(fw, cut_label)
    shift = _row(fw, engine.SHIFT_IN_ROW)
    vals = [saved.get(w, 0.0) for w in weeks]
    out.update({
        "weeks": len(weeks),
        "avg_fte_saved": round(sum(vals) / len(vals), 2) if vals else 0.0,
        "peak_fte_saved": round(max(vals), 2) if vals else 0.0,
        "deflected": round(sum(cut.get(w, 0.0) for w in weeks), 2), "deflected_label": cut_label,
        "shifted_in": round(sum(shift.get(w, 0.0) for w in weeks), 2) if shift else None,
    })
    cost = res.get("cost") if show_cost else None
    if cost and cost.get("configured"):
        row = _row(cost["rows"], "Cost Saved by Deflection")
        out["cost_saved"] = round(sum(row.get(w, 0.0) for w in weeks), 2)
        out["currency"] = cost.get("currency")
        out["symbol"] = cost.get("symbol")
    return out
