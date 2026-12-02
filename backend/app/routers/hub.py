"""Operational Dashboard hub: one filter set, one endpoint per tab.

Tabs: capacity, hiring, attrition_shrinkage, budget, freshness (incl. alerts).
Every tab reads the same filters (business area, sub business area, LOB,
location, site, plan type, dates, grain) and only plans the caller can read
(RLS). Numbers combine plans with the documented rules: FTE summed per period
then averaged across periods; hours and counts summed; percentages weighted.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..calc.engine import compute
from ..calc.loader import load_inputs
from ..calc.util import monday, to_date
from ..db import Db, get_db
from .hiring import alert_settings, cadence
from .insights import ENGINE_GRAIN, _dates, _filtered_plans, _grain, _rows, ops_summary
from .planning import combine_plan_results, plan_dataflow

router = APIRouter()
TABS = ("capacity", "hiring", "attrition_shrinkage", "budget", "freshness")


def _in_window(period: str, lo: dt.date, hi: dt.date, grain: str) -> bool:
    d = to_date(period)
    if d is None:
        return False
    start = monday(lo) if grain == "week" else (lo.replace(day=1) if grain == "month" else lo)
    return start <= d <= hi


def _plan_results(db: Db, plans: list[dict], grain: str) -> list[tuple[dict, dict]]:
    out = []
    for p in plans:
        try:
            out.append((p, compute(load_inputs(db, p), grain)))
        except Exception:  # noqa: BLE001 - one broken plan must not take the dashboard down
            continue
    return out


def _clip(rows: list[dict], lo: dt.date, hi: dt.date, grain: str) -> list[dict]:
    return [{"metric": r["metric"], **{k: v for k, v in r.items() if k != "metric" and _in_window(k, lo, hi, grain)}} for r in rows]


def _metric(rows: list[dict], name: str) -> dict[str, Any]:
    r = next((x for x in rows if x["metric"] == name), None)
    return {k: v for k, v in (r or {}).items() if k != "metric"}


def _avg(series: dict[str, Any]) -> float | None:
    vals = [v for v in series.values() if isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 2) if vals else None


def _combined_tab(db: Db, f: dict, tables: tuple[str, ...], by_dim: str, metrics: dict[str, tuple[str, str]]) -> dict:
    """Combine plans for some grid tables, overall and per business area / sub BA / LOB / site."""
    lo, hi = _dates(f)
    grain = "month" if _grain(f) in ("M", "Q", "Y") else "week"
    plans = _filtered_plans(db, f)
    results = _plan_results(db, plans, grain)
    overall = combine_plan_results([r for _, r in results]) if results else {"upper": [], "tables": {}}
    out_tables = {t: _clip(overall["tables"].get(t, []), lo, hi, grain) for t in tables}
    upper = _clip(overall["upper"], lo, hi, grain)
    groups: dict[str, list[dict]] = defaultdict(list)
    key = {"ba": "business_area", "sba": "sub_business_area", "ch": "channel", "site": "site"}[by_dim]
    for p, r in results:
        groups[p[key] or "(not set)"].append(r)
    breakdown = []
    for name, rs in sorted(groups.items()):
        comb = combine_plan_results(rs)
        row: dict[str, Any] = {"name": name, "plans": len(rs)}
        for label, (table, metric) in metrics.items():
            src = comb["upper"] if table == "upper" else comb["tables"].get(table, [])
            row[label] = _avg(_metric(_clip(src, lo, hi, grain), metric))
        breakdown.append(row)
    return {"grain": grain, "tables": out_tables, "upper": upper, "breakdown": breakdown, "by": by_dim, "plans": len(plans)}


def capacity_tab(db: Db, f: dict) -> dict:
    grain = _grain(f)
    rows = _rows(db, f, ENGINE_GRAIN[grain])
    summary = ops_summary(db, f, rows)
    per_plan: dict[int, dict[str, Any]] = {}
    periods = sorted({r["date"] for r in rows})
    n = max(len(periods), 1)
    for r in rows:
        a = per_plan.setdefault(r["plan_id"], {"plan_id": r["plan_id"], "plan_name": r["plan_name"], "business_area": r["ba"],
                                                "sub_business_area": r["sba"], "channel": r["ch"], "location": r["location"],
                                                "site": r["site"], "plan_type": r["plan_type"], "req": 0.0, "sup": 0.0, "peak_need": 0.0})
        a["req"] += r["required_fte"]
        a["sup"] += r["supply_fte"]
        a["peak_need"] = max(a["peak_need"], r["required_fte"] - r["supply_fte"])
    plans = [{**{k: v for k, v in a.items() if k not in ("req", "sup", "peak_need")}, "avg_required": round(a["req"] / n, 2),
              "avg_supply": round(a["sup"] / n, 2), "avg_over_under": round((a["sup"] - a["req"]) / n, 2),
              "peak_hiring_need": round(max(a["peak_need"], 0.0), 2)} for a in per_plan.values()]
    by: dict[str, dict[str, dict[str, float]]] = {k: defaultdict(lambda: defaultdict(float)) for k in ("sba", "location", "plan_type")}
    for r in rows:
        for dim, val in (("sba", r["sba"]), ("location", r["location"]), ("plan_type", r["plan_type"])):
            by[dim][val or "(not set)"]["req"] += r["required_fte"] / n
            by[dim][val or "(not set)"]["sup"] += r["supply_fte"] / n
    summary["breakdowns"] = {dim: [{"name": k, "required": round(v["req"], 2), "supply": round(v["sup"], 2)} for k, v in sorted(d.items())]
                             for dim, d in by.items()}
    summary["plans"] = sorted(plans, key=lambda p: p["avg_over_under"])
    return summary


def attrition_shrinkage_tab(db: Db, f: dict) -> dict:
    return _combined_tab(db, f, ("shr", "attr"), str(f.get("by") or "ba") if f.get("by") in ("ba", "sba", "ch", "site") else "ba", {
        "overall_shrinkage_pct": ("shr", "Overall Shrinkage %"), "planned_shrinkage_pct": ("shr", "Planned Shrinkage %"),
        "actual_attrition_pct": ("attr", "Actual Attrition %"), "planned_attrition_pct": ("attr", "Planned Attrition %"),
    })


def budget_tab(db: Db, f: dict) -> dict:
    return _combined_tab(db, f, ("bva",), str(f.get("by") or "ba") if f.get("by") in ("ba", "sba", "ch", "site") else "ba", {
        "budgeted_fte": ("bva", "Budgeted FTE (#)"), "actual_fte": ("bva", "Actual FTE (#)"), "variance": ("bva", "Variance (#)"),
    })


def freshness_tab(db: Db, f: dict) -> dict:
    """Data each plan depends on, how current it is, and alerts."""
    alerts_cfg = alert_settings(db)
    today = dt.date.today()
    stale_days = int(alerts_cfg["alert_stale_days"])
    plans = _filtered_plans(db, f)
    rows, alerts = [], []
    for p in plans:
        flow = plan_dataflow(p["id"], db)["sources"]
        dem, shr = flow["fte_demand"], flow["shrinkage"]
        dem_to = to_date(dem.get("to")) if dem.get("to") else None
        shr_to = to_date(shr.get("to")) if shr.get("to") else None
        needs_demand = p["plan_type"] == "FTE Demand Based"
        row = {"plan_id": p["id"], "plan_name": p["plan_name"], "business_area": p["business_area"], "plan_type": p["plan_type"],
               "demand_rows": dem.get("rows", 0), "demand_to": dem.get("to"), "budget_to": flow["budget"].get("to"),
               "shrinkage_to": shr.get("to"), "attrition_to": flow["attrition"].get("to"), "roster": flow["roster"]["rows"],
               "classes": flow["new_hire_classes"]["rows"], "settings": ", ".join(s["scope"] for s in flow["settings"]["scopes"])}
        status = "ok"
        if needs_demand and not dem.get("rows"):
            alerts.append({"level": "red", "kind": "stale_demand", "plan_id": p["id"], "text": f"{p['plan_name']}: no FTE demand uploaded"})
            status = "missing"
        elif needs_demand and dem_to and dem_to < today + dt.timedelta(weeks=4):
            alerts.append({"level": "amber", "kind": "stale_demand", "plan_id": p["id"],
                           "text": f"{p['plan_name']}: FTE demand runs out on {dem_to.isoformat()}"})
            status = "stale"
        if shr.get("all_uploaded_rows") and (not shr_to or shr_to < today - dt.timedelta(days=stale_days)):
            alerts.append({"level": "amber", "kind": "stale_shrinkage", "plan_id": p["id"],
                           "text": f"{p['plan_name']}: no shrinkage uploaded since {shr_to.isoformat() if shr_to else 'never'}"
                                   f" (older than {stale_days} days)"})
            status = "stale" if status == "ok" else status
        row["status"] = status
        rows.append(row)
    # Shortfall alerts: next 12 weeks, per plan (gross).
    horizon = {"start_date": monday(today).isoformat(), "end_date": (monday(today) + dt.timedelta(weeks=12)).isoformat()}
    peak: dict[int, tuple[float, str, str]] = {}
    for r in _rows(db, {**f, **horizon}, "week"):
        gap = r["required_fte"] - r["supply_fte"]
        if gap > peak.get(r["plan_id"], (0.0, "", ""))[0]:
            peak[r["plan_id"]] = (gap, r["date"], r["plan_name"])
    for pid, (gap, week, name) in sorted(peak.items(), key=lambda kv: -kv[1][0]):
        if gap > alerts_cfg["alert_shortfall_fte"]:
            alerts.append({"level": "red", "kind": "shortfall", "plan_id": pid,
                           "text": f"{name}: short by {gap:.1f} FTE in week of {week} (threshold {alerts_cfg['alert_shortfall_fte']:g})"})
    hire = cadence(db, f)
    for c in hire["classes"]:
        if c["rag"] == "red":
            alerts.append({"level": "red", "kind": "achievement", "plan_id": c["plan_id"],
                           "text": f"{c['plan_name']} / {c['class_reference']}: {c['achievement_pct'] or 0:.0f}% of {c['planned']:g} planned hires"
                                   f" (below {alerts_cfg['alert_achievement_pct']:g}%)"})
    return {"plans": rows, "alerts": alerts, "thresholds": alerts_cfg}


@router.post("/api/ops/hub")
def hub(payload: dict = Body(...), db: Db = Depends(get_db)) -> dict:
    tab = str(payload.get("tab") or "capacity")
    if tab not in TABS:
        raise HTTPException(422, "Unknown tab")
    f = payload.get("filters") if isinstance(payload.get("filters"), dict) else {}
    handler = {"capacity": capacity_tab, "hiring": cadence, "attrition_shrinkage": attrition_shrinkage_tab,
               "budget": budget_tab, "freshness": freshness_tab}[tab]
    return {"tab": tab, "data": handler(db, f)}
