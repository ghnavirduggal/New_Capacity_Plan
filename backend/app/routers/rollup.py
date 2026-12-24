"""Hierarchy and location roll-ups.

Business view:  Organisation > Business Area > Sub Business Area > LOB (channel) > Site
Location view:  Organisation > Location > Site

Each level returns period totals (required, supply, net over/under, gross
shortfall = hiring need) for every current plan under it, plus a breakdown of
the next level down for drill-down. Plans are read inside the caller's RLS
context, so a roll-up only ever includes plans the caller may see.

Net vs gross: net over/under = total supply - total required, which nets a
surplus in one scope against a shortfall in another. Hiring need is the sum of
each plan's own shortfall, because people can't always move between scopes.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..api_route import GuardedRoute
from ..db import Db, get_db
from ..scope import name_key, same_name
from ..store import list_plans, text
from ..calc.periods import shortfall_stats
from .planning import _norm_grain, group_levels, portfolio

router = APIRouter(route_class=GuardedRoute)

LEVELS = {
    "business": [("ba", "business_area", "Business Area"), ("sba", "sub_business_area", "Sub Business Area"),
                 ("channel", "channel", "LOB"), ("site", "site", "Site")],
    "location": [("location", "location", "Location"), ("site", "site", "Site")],
}


def _label(v: Any) -> str:
    return str(v or "").strip() or "(not set)"


@router.post("/api/planning/rollup/hierarchy")
def hierarchy_rollup(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    dimension = str(payload.get("dimension") or "business")
    if dimension not in LEVELS:
        raise HTTPException(422, "dimension must be 'business' or 'location'")
    levels = LEVELS[dimension]
    path_in = payload.get("path") or {}
    if not isinstance(path_in, dict):
        raise HTTPException(422, "path must be an object")
    grain = _norm_grain(payload.get("grain"))
    if grain == "interval":
        grain = "day"

    # The path must be a prefix of the hierarchy (no skipping levels).
    path: list[tuple[str, str, str, str]] = []
    for key, col, label in levels:
        if key not in path_in or path_in.get(key) is None:
            break
        path.append((key, col, label, text(path_in.get(key))))
    if any(path_in.get(key) is not None for key, _col, _label_ in levels[len(path):]):
        raise HTTPException(422, f"path must name every level above the one asked for: {', '.join(k for k, _c, _l in levels)}")
    depth = len(path)
    child = levels[depth] if depth < len(levels) else None

    status = payload.get("status") or "current"
    if not isinstance(status, str) or status.strip().lower() not in ("current", "history"):
        raise HTTPException(422, "status must be 'current' or 'history'")

    def under(p: dict) -> bool:
        return all(same_name(p[col], val) for _k, col, _l, val in path)

    plans = [p for p in list_plans(db, status=status) if under(p)]
    # Save-As alternatives never add into a roll-up (RB6-10); say how many were left out.
    alternatives = 0
    if status.strip().lower() == "current":
        alternatives = sum(1 for p in list_plans(db, status="active")
                           if p.get("status") == "draft" and under(p))
    excluded: list[dict] = []
    rows = portfolio(db, plans, grain, excluded=excluded)  # guard: whole span (the roll-up series shows every period)
    counted = {p["id"] for p in plans} - {x["plan_id"] for x in excluded}     # the plans the totals add up

    # Period totals.
    per: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in rows:
        t = per[r["date"]]
        t["required"] += r["required_fte"]
        t["supply"] += r["supply_fte"]
        t["shortfall"] += max(r["required_fte"] - r["supply_fte"], 0.0)
        if r.get("productive_fte") is not None:
            t["productive"] += r["productive_fte"]
        if "fte_saved" in r:
            t["fte_saved"] += r["fte_saved"]
    periods = sorted(per)
    series = {
        "required": [round(per[p]["required"], 2) for p in periods],
        "supply": [round(per[p]["supply"], 2) for p in periods],
        "over_under": [round(per[p]["supply"] - per[p]["required"], 2) for p in periods],
        "hiring_need": [round(per[p]["shortfall"], 2) for p in periods],
        "productive_required": [round(per[p]["productive"], 2) for p in periods],
    }
    if any("fte_saved" in r for r in rows):
        # Only when a plan under this node has a deflection initiative: net FTE saved
        # (a plan receiving shifted contacts counts negative).
        series["fte_saved_by_deflection"] = [round(per[p]["fte_saved"], 2) for p in periods]

    # Breakdown of the next level down.
    children = []
    if child:
        key, col, label = child
        groups: dict[str, dict] = {}
        plan_groups: dict[str, set[int]] = defaultdict(set)
        for p in plans:
            plan_groups[name_key(p[col])].add(p["id"])
            groups.setdefault(name_key(p[col]), {"value": str(p[col] or "").strip(), "label": _label(p[col])})
        # A child is weighted over its own plans' days, so it reads as it does when opened
        # (decision for RB12-11: it used the union of every plan under this node).
        group_of = {pid: gk for gk, ids in plan_groups.items() for pid in ids}
        by_plan_period: dict[int, dict[str, tuple[float, float]]] = defaultdict(dict)
        for r in group_levels(rows, lambda r: group_of.get(r["plan_id"], ("plan", r["plan_id"]))):
            by_plan_period[r["plan_id"]][r["date"]] = (r["required_fte"], r["supply_fte"])
        for gk, g in groups.items():
            ids = plan_groups[gk]
            tot: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
            for pid in ids:
                for d, (rq, sp) in by_plan_period.get(pid, {}).items():
                    tot[d][0] += rq
                    tot[d][1] += sp
                    tot[d][2] += max(rq - sp, 0.0)
            n = max(len(tot), 1)
            req = sum(v[0] for v in tot.values()) / n
            sup = sum(v[1] for v in tot.values()) / n
            ahead = shortfall_stats({d: v[2] for d, v in tot.items()}, grain)
            children.append({
                "key": key, "value": g["value"], "label": g["label"], "plans": len(ids & counted),
                "avg_required": round(req, 2), "avg_supply": round(sup, 2), "avg_over_under": round(sup - req, 2),
                # What still has to be hired counts from the current period on (RB8-5, #75).
                "peak_hiring_need": ahead["peak_shortfall"],
                "weeks_short": ahead["periods_short"],
            })
        children.sort(key=lambda c: (c["avg_over_under"], c["label"]))

    plan_list = [{"id": p["id"], "plan_name": p["plan_name"], "plan_type": p["plan_type"], "business_area": p["business_area"],
                  "sub_business_area": p["sub_business_area"], "channel": p["channel"], "location": p["location"], "site": p["site"]}
                 for p in plans]
    n = max(len(periods), 1)
    # Peak hiring need and periods short count from the current period on (RB8-5; the series
    # and averages keep every period). A history roll-up has none left: whole span, flagged.
    ahead = shortfall_stats(dict(zip(periods, series["hiring_need"])), grain)
    return {
        "dimension": dimension,
        "grain": grain,
        "path": [{"key": k, "label": lab, "value": v} for k, _c, lab, v in path],
        "child_level": {"key": child[0], "label": child[2]} if child else None,
        "periods": periods,
        "series": series,
        "summary": {
            "plans": len(counted),
            "alternatives_excluded": alternatives,
            "excluded": excluded,
            "avg_required": round(sum(series["required"]) / n, 2),
            "avg_supply": round(sum(series["supply"]) / n, 2),
            "avg_over_under": round(sum(series["over_under"]) / n, 2),
            "peak_hiring_need": ahead["peak_shortfall"],
            "periods_short": ahead["periods_short"],
            "short_from": ahead["from"],
            "short_whole_span": ahead["whole_span"],
        },
        "children": children,
        "plan_list": plan_list,
    }
