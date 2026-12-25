"""Operational Dashboard hub: one filter set, one endpoint per tab.

Tabs: capacity, hiring, attrition_shrinkage, budget, cost, freshness (incl. alerts).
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

from ..api_route import GuardedRoute
from ..scope import is_org_wide_key, name_key, name_set
from ..calc.cache import Busy, TooMany, cached_compute as compute
from ..calc.cost import COST_ROWS, to_reporting
from ..calc.loader import load_inputs, read_ahead
from ..calc.periods import flow_in_range, forward_start, partial_buckets
from ..calc.util import demand_runs_out, monday, to_date, week_shift
from ..db import Db, get_db
from .cost import can_see_costs
from .hiring import cadence
from .insights import ENGINE_GRAIN, _dates, _filtered_plans, _grain, _list, _rows, level_grain, ops_summary
from .planning import combine_plan_results, group_levels, left_out, dataflow_for

router = APIRouter(route_class=GuardedRoute)
TABS = ("capacity", "hiring", "attrition_shrinkage", "budget", "cost", "freshness")


def _in_window(period: str, lo: dt.date, hi: dt.date, grain: str) -> bool:
    d = to_date(period)
    if d is None:
        return False
    start = monday(lo) if grain == "week" else (lo.replace(day=1) if grain == "month" else lo)
    return start <= d <= hi


def _plan_results(db: Db, plans: list[dict], grain: str, excluded: list[dict]) -> list[tuple[dict, dict]]:
    """Each plan with its result; plans that cannot be calculated are added to ``excluded``."""
    out = []
    read_ahead(db, plans)
    for p in plans:
        try:
            out.append((p, compute(load_inputs(db, p), grain)))
        except (Busy, TooMany):
            raise   # busy is not "broken": a total missing this plan would be wrong (RC7-4)
        except Exception as exc:  # noqa: BLE001 - one broken plan must not take the dashboard down
            excluded.append(left_out(p, exc))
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


def _combined_tab(db: Db, f: dict, tables: tuple[str, ...], metrics: dict[str, tuple[str, str]]) -> dict:
    """Combine plans for some grid tables, overall and per business area / sub BA / LOB / site."""
    by_dim = f.get("by") if f.get("by") in ("ba", "sba", "ch", "site") else "ba"
    lo, hi = _dates(f)
    grain = "month" if _grain(f) in ("M", "Q", "Y") else "week"
    plans = _filtered_plans(db, f)
    excluded: list[dict] = []
    results = _plan_results(db, plans, grain, excluded)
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
    return {"grain": grain, "tables": out_tables, "upper": upper, "breakdown": breakdown, "by": by_dim, "plans": len(results),
            "excluded": excluded}


def capacity_tab(db: Db, f: dict) -> dict:
    grain = _grain(f)
    excluded: list[dict] = []
    rows = _rows(db, f, ENGINE_GRAIN[grain], excluded)
    summary = ops_summary(db, f, rows)
    summary["excluded"] = excluded
    # The plan table and the breakdowns are range averages: at Day grain they come from the week
    # figures for the same dates, as the KPI cards do (RB7-6, completing RB6-3).
    lg = level_grain(grain)
    level_rows = rows if lg == grain else _rows(db, {**f, "grain": lg}, ENGINE_GRAIN[lg])
    per_plan: dict[int, dict[str, Any]] = {}
    first_open = forward_start(ENGINE_GRAIN[lg]).isoformat()
    # Each plan's own level (RB12-11: a plan's figure depended on the other plans in the filter).
    for r in group_levels(level_rows, lambda r: r["plan_id"]):
        a = per_plan.setdefault(r["plan_id"], {"plan_id": r["plan_id"], "plan_name": r["plan_name"], "business_area": r["ba"],
                                                "sub_business_area": r["sba"], "channel": r["ch"], "location": r["location"],
                                                "site": r["site"], "plan_type": r["plan_type"], "req": 0.0, "sup": 0.0,
                                                "peak_need": 0.0, "n": 0})
        a["req"] += r["required_fte"]
        a["sup"] += r["supply_fte"]
        a["n"] += 1
        if r["date"] >= first_open:   # a hiring need counts current and future periods only (RB7-10)
            a["peak_need"] = max(a["peak_need"], r["required_fte"] - r["supply_fte"])
    # Each plan is averaged over its OWN periods (RB7-6): a 4-week plan in an 8-week window used
    # to show half its required and supply. The breakdowns stay averages over the whole range,
    # where a plan that has not started counts 0.
    plans = [{**{k: v for k, v in a.items() if k not in ("req", "sup", "peak_need", "n")},
              "avg_required": round(a["req"] / a["n"], 2), "avg_supply": round(a["sup"] / a["n"], 2),
              "avg_over_under": round((a["sup"] - a["req"]) / a["n"], 2),
              "peak_hiring_need": round(max(a["peak_need"], 0.0), 2)} for a in per_plan.values()]
    by: dict[str, dict[str, dict[str, float]]] = {k: defaultdict(lambda: defaultdict(float)) for k in ("sba", "location", "plan_type")}
    # A group is weighted over its own plans' days (decision for RB12-11), as the Attrition and
    # Shrinkage tab's breakdowns are, so the parts need not add up to the total.
    # Across periods a breakdown stays an average over the whole range, where a plan that is not
    # running counts 0 (RB7-6); within a period a group is weighted over its own plans' days.
    n = max(len({r["date"] for r in level_rows}), 1)
    for dim in ("sba", "location", "plan_type"):
        for r in group_levels(level_rows, lambda r, dim=dim: r[dim] or "(not set)"):
            by[dim][r[dim] or "(not set)"]["req"] += r["required_fte"] / n
            by[dim][r[dim] or "(not set)"]["sup"] += r["supply_fte"] / n
    summary["breakdowns"] = {dim: [{"name": k, "required": round(v["req"], 2), "supply": round(v["sup"], 2)} for k, v in sorted(d.items())]
                             for dim, d in by.items()}
    summary["plans"] = sorted(plans, key=lambda p: p["avg_over_under"])
    return summary


def attrition_shrinkage_tab(db: Db, f: dict) -> dict:
    return _combined_tab(db, f, ("shr", "attr"), {
        "overall_shrinkage_pct": ("shr", "Overall Shrinkage %"), "planned_shrinkage_pct": ("shr", "Planned Shrinkage %"),
        "actual_attrition_pct": ("attr", "Actual Attrition %"), "planned_attrition_pct": ("attr", "Planned Attrition %"),
    })


def budget_tab(db: Db, f: dict) -> dict:
    return _combined_tab(db, f, ("bva",), {
        "budgeted_fte": ("bva", "Budgeted FTE (#)"), "actual_fte": ("bva", "Actual FTE (#)"), "variance": ("bva", "Variance (#)"),
    })


def cost_tab(db: Db, f: dict) -> dict:
    """Cost of the filtered plans in the reporting currency: totals per period, per business area
    and per plan, for the date range. Costs are shown only for business areas where the caller is
    a planner or admin (tenant-wide admins: every business area); the others are only named."""
    lo, hi = _dates(f)
    g = _grain(f)
    grain = {"D": "day", "W": "week", "M": "month", "Q": "quarter", "Y": "year"}.get(g, "week")
    plans = _filtered_plans(db, f)
    shown = [p for p in plans if can_see_costs(db, p["business_area"])]
    hidden = sorted({p["business_area"] for p in plans if p not in shown}, key=name_key)
    totals: dict[str, dict[str, float]] = {}
    by_ba: dict[str, dict[str, Any]] = {}
    per_plan: list[dict] = []
    currency = None
    without: list[str] = []
    excluded: list[dict] = []
    read_ahead(db, shown)
    for p in shown:
        try:
            # Day grain: cost is a flow, summed over the days inside the range exactly (RD9-1).
            res = compute(load_inputs(db, p, with_cost=True), "day")
        except (Busy, TooMany):
            raise   # busy is not "broken": a total missing this plan would be wrong (RC7-4)
        except Exception as exc:  # noqa: BLE001 - one broken plan must not take the dashboard down
            excluded.append(left_out(p, exc))
            continue
        cost = res.get("cost")
        currency = currency or (cost or {}).get("reporting_currency")
        rep = to_reporting(cost)
        if rep is None:
            without.append(p["plan_name"])
            continue
        rep = {m: flow_in_range(vals, lo, hi, g, week_shift(p)) for m, vals in rep.items()}
        for m, vals in rep.items():
            bucket = totals.setdefault(m, {})
            for k, v in vals.items():
                bucket[k] = bucket.get(k, 0.0) + v
        total = sum(rep.get("Total Cost", {}).values())
        gap = sum(rep.get("Cost of FTE Gap", {}).values())
        per_plan.append({"plan_id": p["id"], "plan_name": p["plan_name"], "business_area": p["business_area"],
                         "channel": p["channel"], "site": p["site"], "total_cost": round(total, 2), "gap_cost": round(gap, 2)})
        b = by_ba.setdefault(p["business_area"], {"name": p["business_area"], "plans": 0, "total_cost": 0.0, "gap_cost": 0.0})
        b["plans"] += 1
        b["total_cost"] += total
        b["gap_cost"] += gap
    metrics = [m for m in COST_ROWS if m in totals] + [m for m in totals if m not in COST_ROWS]
    rows = [{"metric": m, **{k: round(v, 2) for k, v in sorted(totals[m].items())}} for m in metrics]
    breakdown = [{**b, "total_cost": round(b["total_cost"], 2), "gap_cost": round(b["gap_cost"], 2)}
                 for b in sorted(by_ba.values(), key=lambda x: name_key(x["name"]))]
    return {"grain": grain, "currency": currency, "rows": rows, "breakdown": breakdown,
            "partial_periods": sorted({k for s in {week_shift(p) for p in shown} or {0} for k in partial_buckets(lo, hi, g, s)}),
            "plans": sorted(per_plan, key=lambda x: -x["total_cost"]), "plans_without_cost": without,
            "hidden_business_areas": hidden, "excluded": excluded,
            "total_cost": round(sum(b["total_cost"] for b in breakdown), 2) if breakdown else None,
            "gap_cost": round(sum(b["gap_cost"] for b in breakdown), 2) if breakdown else None}


def freshness_tab(db: Db, f: dict) -> dict:
    """Data each plan depends on, how current it is, and alerts."""
    from .alerts import compute_alerts, split_snoozed, thresholds_for

    today = dt.date.today()
    cache: dict = {}
    plans = _filtered_plans(db, f)
    rows = []
    read_ahead(db, plans)
    for p in plans:
        flow = dataflow_for(db, p, load_inputs(db, p))["sources"]
        dem, shr = flow["fte_demand"], flow["shrinkage"]
        dem_to = to_date(dem.get("covered_to"))
        shr_to = to_date(shr.get("to")) if shr.get("to") else None
        needs_demand = p["plan_type"] == "FTE Demand Based"
        row = {"plan_id": p["id"], "plan_name": p["plan_name"], "business_area": p["business_area"], "plan_type": p["plan_type"],
               "demand_rows": dem.get("rows", 0), "demand_to": dem.get("to"), "budget_to": flow["budget"].get("to"),
               "shrinkage_to": shr.get("to"), "attrition_to": flow["attrition"].get("to"), "roster": flow["roster"]["rows"],
               "classes": flow["new_hire_classes"]["rows"], "settings": ", ".join(s["scope"] for s in flow["settings"]["scopes"])}
        stale_days = int(thresholds_for(db, p, cache)["alert_stale_days"])   # the plan's own, as its alert uses
        status = "ok"
        if needs_demand and not dem.get("rows"):
            status = "missing"
        elif needs_demand and demand_runs_out(dem_to, to_date(p["end_week"]), today):
            status = "stale"
        if shr.get("all_uploaded_rows") and (not shr_to or shr_to < today - dt.timedelta(days=stale_days)):
            status = "stale" if status == "ok" else status
        row["status"] = status
        rows.append(row)
    active, snoozed = split_snoozed(db, compute_alerts(db, f))
    from ..dq import latest_status

    want = name_set(_list(f.get("ba")))
    quality = [d for d in latest_status(db) if not want or is_org_wide_key(d["scope_key"])
               or name_key(d["scope_key"].split("|", 1)[0]) in want]
    return {"plans": rows, "alerts": active, "snoozed": snoozed, "thresholds": thresholds_for(db, None), "data_quality": quality}


@router.post("/api/ops/hub")
def hub(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    tab = str(payload.get("tab") or "capacity")
    if tab not in TABS:
        raise HTTPException(422, "Unknown tab")
    f = payload.get("filters") if isinstance(payload.get("filters"), dict) else {}
    handler = {"capacity": capacity_tab, "hiring": cadence, "attrition_shrinkage": attrition_shrinkage_tab,
               "budget": budget_tab, "cost": cost_tab, "freshness": freshness_tab}[tab]
    return {"tab": tab, "data": handler(db, f)}
