"""Readable change history for a plan.

Plan writes record an activity row (``app.activity``) whose payload carries the
before and after values (plan details, typed grid cells, roster rows, new-hire
classes, hiring results, approvals, baselines). This module builds those
payloads and turns activity rows back into plain-language entries.

Personal details: roster entries name the employee (employee id or name) and
may include personal fields. They are shown only to callers with planner rights
in the plan's business area; everyone else sees "Employee 1, 2 ..." and only the
fields on the allow-list (role, FT/PT, status, dates, business area ...;
access.ROSTER_SAFE_FIELDS plus the tenant's extra visible columns), with "(hidden)" for every other field (names,
managers, supervisors, team leads, contact details, ...).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from .scope import row_in_scope, scope_norm
from .access import column_value_visible, is_safe_roster_field
from .calc.util import canon_channel, pick, plan_channels

MAX_DETAILS = 200

PLAN_FIELD_LABELS = {
    "plan_name": "Plan name", "business_area": "Business area", "sub_business_area": "Sub business area",
    "channel": "Channel", "location": "Location", "site": "Site", "org": "Organisation",
    "business_entity": "Business entity", "plan_type": "Plan type", "start_week": "Start week", "end_week": "End week",
    "ft_weekly_hours": "FT weekly hours", "pt_weekly_hours": "PT weekly hours", "status": "Status",
    "is_current": "Current plan", "tags": "Tags", "segment": "Segment", "dimensions": "Dimensions",
}

GRID_LABELS = {
    "fw": "Forecast & Workload", "hc": "Headcount", "attr": "Attrition", "shr": "Shrinkage", "train": "Training Lifecycle",
    "ratio": "Ratios", "seat": "Seat Utilization", "bva": "Budget vs Actual", "nh": "New Hire",
}

# entity_type (as stored) -> history type shown and filtered on.
TYPE_OF = {
    "plan": "plan", "grid": "grid", "emp": "roster", "roster": "roster", "nh_classes": "classes", "newhire": "classes",
    "classes": "classes", "approval": "approval", "baseline": "baseline", "hiring": "hiring", "scenario": "scenario",
    "export": "export",
}
TYPE_LABELS = {
    "plan": "Plan details", "grid": "Grid edits", "roster": "Roster", "classes": "New-hire classes",
    "approval": "Approval", "baseline": "Baselines", "hiring": "Hiring results", "scenario": "Scenarios",
    "data": "Reference data", "export": "Exports",
}

CLASS_FIELDS = ("grads_needed", "training_start", "training_end", "nesting_start", "nesting_end", "production_start",
                "training_weeks", "nesting_weeks", "status", "class_type", "class_level", "emp_type", "billable_hc")
SKIP_ROW_FIELDS = {"created_ts", "created_by", "updated_ts", "updated_by", "_joined", "_early_dropouts", "_join_date"}
ROSTER_KEYS = ("brid", "employee_id", "emp_id", "staff_id", "agent_id", "id")


def _plain(v: Any) -> Any:
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    if isinstance(v, dict):
        return ", ".join(f"{k}: {x}" for k, x in v.items())
    return v


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return str(_plain(a) if a is not None else "") == str(_plain(b) if b is not None else "")


def plan_changes(before: dict, after: dict) -> list[dict]:
    out = []
    for f, label in PLAN_FIELD_LABELS.items():
        a, b = before.get(f), after.get(f)
        if not _same(a, b):
            out.append({"field": f, "label": label, "old": _plain(a), "new": _plain(b)})
    return out


def _roster_key(row: dict, i: int) -> str:
    v = pick(row, *ROSTER_KEYS)
    return str(v).strip() if v not in (None, "") else f"#{i + 1}"


def row_changes(before: list, after: list, kind: str) -> dict:
    """Added / removed / changed rows between two versions of the roster ("emp") or the
    new-hire classes ("classes")."""
    def keyed(rows: list) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i, r in enumerate(rows or []):
            if not isinstance(r, dict):
                continue
            k = str(r.get("class_reference") or f"#{i + 1}").strip() if kind == "classes" else _roster_key(r, i)
            while k in out:
                k += "'"
            out[k] = r
        return out

    b, a = keyed(before), keyed(after)
    items: list[dict] = []
    added = [k for k in a if k not in b]
    removed = [k for k in b if k not in a]
    changed = 0
    for k in added:
        items.append({"op": "added", "who": k, "fields": _describe(a[k], kind)})
    for k in removed:
        items.append({"op": "removed", "who": k, "fields": []})
    for k in a:
        if k in b:
            fields = []
            for f in sorted(set(a[k]) | set(b[k])):
                if f in SKIP_ROW_FIELDS or (kind == "classes" and f not in CLASS_FIELDS):
                    continue
                if not _same(b[k].get(f), a[k].get(f)):
                    fields.append({"field": f, "old": _plain(b[k].get(f)), "new": _plain(a[k].get(f))})
            if fields:
                changed += 1
                items.append({"op": "changed", "who": k, "fields": fields})
    return {"kind": kind, "added": len(added), "removed": len(removed), "changed": changed,
            "items": items[:MAX_DETAILS], "truncated": len(items) > MAX_DETAILS}


def _describe(row: dict, kind: str) -> list[dict]:
    keys = CLASS_FIELDS if kind == "classes" else ("role", "ftpt_status", "current_status", "production_start", "terminate_date")
    return [{"field": f, "old": None, "new": _plain(row.get(f))} for f in keys if row.get(f) not in (None, "")]


def rows_summary(diff: dict, noun: str) -> str:
    parts = [f"{diff[k]} {k}" for k in ("added", "removed", "changed") if diff.get(k)]
    return f"updated {noun} ({', '.join(parts)})" if parts else f"saved {noun} (no changes)"


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _fmt(v: Any) -> str:
    if v is None or v == "":
        return "blank"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def _week(p: str) -> str:
    return f"w/c {p}" if p else ""


def render(row: dict, can_see_pii: bool, visible_columns: frozenset[str] = frozenset()) -> dict:
    """One activity row -> {type, summary, details[]} in plain language."""
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    action = str(row.get("action") or "")
    etype = str(row.get("entity_type") or "")
    if action.startswith("exported"):
        typ = "export"
    elif row.get("plan_id") is None:
        typ = "data"
    else:
        typ = TYPE_OF.get(etype, "plan")
    details: list[str] = []

    if typ == "plan":
        for c in payload.get("changes") or []:
            details.append(f"{c.get('label') or c.get('field')}: {_fmt(c.get('old'))} → {_fmt(c.get('new'))}")
    elif typ == "grid":
        grid = GRID_LABELS.get(str(payload.get("table")), str(payload.get("table") or ""))
        for c in payload.get("changes") or []:
            new = "calculated value" if c.get("new") is None else _fmt(c.get("new"))
            details.append(f"{grid} › {c.get('metric')}, {_week(str(c.get('week') or ''))}: {_fmt(c.get('old'))} → {new}")
        if payload.get("count", 0) > len(payload.get("changes") or []):
            details.append(f"… and {payload['count'] - len(payload.get('changes') or [])} more cells")
    elif typ in ("roster", "classes") and isinstance(payload.get("diff"), dict):
        diff = payload["diff"]
        n = 0
        for it in diff.get("items") or []:
            who = str(it.get("who") or "")
            if typ == "roster" and not can_see_pii:
                n += 1
                who = f"Employee {n}"
            noun = "Class" if typ == "classes" else ""
            label = f"{noun} {who}".strip()
            fields = []
            for f in it.get("fields") or []:
                hide = typ == "roster" and not can_see_pii and (
                    not is_safe_roster_field(f.get("field"), visible_columns)
                    # An address-like value in an admin-added column is hidden too (RA12-7).
                    or not all(column_value_visible(f.get("field"), f.get(k), visible_columns) for k in ("old", "new")))
                old, new = ("(hidden)", "(hidden)") if hide else (_fmt(f.get("old")), _fmt(f.get("new")))
                fields.append(f"{f.get('field')} {new}" if it.get("op") == "added" else f"{f.get('field')}: {old} → {new}")
            details.append(f"{label} {it.get('op')}" + (f" ({'; '.join(fields)})" if fields else ""))
        if diff.get("truncated"):
            details.append("… more rows changed")
    elif typ == "approval":
        if payload.get("from"):
            details.append(f"Status: {payload.get('from')} → {payload.get('status') or 'draft'}")
        elif payload.get("status"):
            details.append(f"Status → {payload.get('status')}")
        if payload.get("change"):
            details.append(f"Because of: {payload['change']}")
        if payload.get("note"):
            details.append(f"Note: {payload['note']}")
    elif typ == "baseline":
        if payload.get("name"):
            details.append(f"Baseline '{payload['name']}' ({payload.get('kind') or 'manual'})")
    elif typ == "hiring":
        old = payload.get("old") if isinstance(payload.get("old"), dict) else {}
        for k in ("requisitions", "offers", "offers_accepted", "joined", "early_dropouts"):
            if k in payload and (not old or not _same(old.get(k), payload.get(k))):
                label = k.replace("_", " ")
                details.append(f"{label}: {_fmt(old.get(k))} → {_fmt(payload.get(k))}" if old
                               else f"{label}: {_fmt(payload.get(k))}")
    elif typ == "data":
        if payload.get("scope"):
            details.append(f"Scope: {payload['scope']}")
        if payload.get("effective_date"):
            details.append(f"Effective from {payload['effective_date']}")
        if payload.get("rows") is not None:
            details.append(f"{payload['rows']} rows")
    elif typ == "scenario" and payload.get("name"):
        details.append(f"Scenario '{payload['name']}'")
    # One more than the stored changes (capped at MAX_DETAILS): the "… more" line.
    return {"type": typ, "type_label": TYPE_LABELS.get(typ, typ), "summary": action, "details": details[:MAX_DETAILS + 1]}


TENANT_WIDE_UPLOADS = {"shrinkage", "attrition", "headcount", "roster"}


def scope_matches(scope: Any, plan: dict, settings_keys: list[str], entity_type: str = "") -> bool:
    """Does a reference-data change (activity payload scope) feed this plan?"""
    s = scope_norm(scope)
    if not s:
        # Organisation-wide uploads without a scope feed every plan.
        return entity_type in TENANT_WIDE_UPLOADS
    keys = {scope_norm(k) for k in settings_keys}
    if s in keys or s == "global":
        return True
    ba, sba, ch, site = (s.split("|") + ["", "", ""])[:4]
    # Volume of another channel can feed the plan through a channel shift, so it stays listed.
    ch = canon_channel(ch) if ch and entity_type != "timeseries" else ""
    return row_in_scope(plan, ba, sba, ch, site, channels=plan_channels(plan.get("channel")))
