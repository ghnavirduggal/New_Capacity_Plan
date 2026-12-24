"""Operational dashboard and planner dataset: portfolio roll-ups across plans."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..api_route import GuardedRoute
from ..calc.util import monday, to_date
from ..db import Db, get_db
from ..scope import name_key, name_set
from ..store import list_plans
from ..calc.periods import forward_start, portfolio_shortfall, shortfall_stats
from .planning import group_levels, lending_groups, portfolio, workforce_preview

router = APIRouter(route_class=GuardedRoute)


def _list(v: Any, split: bool = False) -> list[str]:
    """The names in a filter value: a string is one name, which may contain a comma
    ("Cards, UK"); a list is several. ``split``: "A,B" is several too."""
    if isinstance(v, str):
        v = v.split(",") if split else [v]
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()][:200]
    return []


def _filtered_plans(db: Db, f: dict) -> list[dict]:
    return _filtered_plans_from(list_plans(db, status="current"), f)


def _filtered_plans_from(plans: list[dict], f: dict) -> list[dict]:
    """The plans that match the dashboard filters (one rule for the figures and the choices)."""
    bas, sbas, locs, sites, types = (name_set(_list(f.get(k))) for k in ("ba", "sba", "loc", "site", "plan_type"))
    chs = name_set(_list(f.get("ch"), split=True))        # a plan's own channels are stored as "Voice, Chat"
    out = []
    for p in plans:
        if bas and name_key(p["business_area"]) not in bas:
            continue
        if sbas and name_key(p["sub_business_area"]) not in sbas:
            continue
        if chs and not (name_set(p["channel"].split(",")) & chs):
            continue
        if locs and name_key(p["location"]) not in locs:
            continue
        if sites and name_key(p["site"]) not in sites:
            continue
        if types and name_key(p["plan_type"]) not in types:
            continue
        out.append(p)
    return out


def _bucket(date: str, grain: str) -> str:
    """The quarter ("Q") or year of a month."""
    d = to_date(date)
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}" if grain == "Q" else str(d.year)


def _dates(f: dict) -> tuple[dt.date, dt.date]:
    end = to_date(f.get("end_date")) or dt.date.today() + dt.timedelta(days=90)
    start = to_date(f.get("start_date")) or end - dt.timedelta(days=90)
    if end < start:
        start, end = end, start
    if (end - start).days > 3 * 366:
        raise HTTPException(422, "Date range is limited to 3 years")
    return start, end


ENGINE_GRAIN = {"D": "day", "W": "week", "M": "month", "Q": "month", "Y": "month"}


def _grain(f: dict) -> str:
    g = str(f.get("grain") or "D").upper()
    return g if g in ENGINE_GRAIN else "D"


def _rows(db: Db, f: dict, grain: str = "day") -> list[dict]:
    start, end = _dates(f)
    # Periods are keyed by their start date: include a week/month that
    # starts before the range but overlaps it.
    lo = monday(start) if grain == "week" else (start.replace(day=1) if grain == "month" else start)
    return portfolio(db, _filtered_plans(db, f), grain, lo, end)  # guard: whole span (the range the user chose)


def level_grain(grain: str) -> str:
    """The dashboard grain whose figures give range averages of FTE (a level, not a flow).

    At Day grain, averaging daily values mixes non-working days into the requirement but not
    the supply (review RB6-3, RB7-6: an exactly staffed back office showed 35.71 required
    against 50 supply), so every range average at Day grain is taken from the week figures for
    the same dates. Daily lines and top-days lists stay daily."""
    return "W" if grain == "D" else grain


def _is_items(ch: str) -> bool:
    return "back office" in ch.lower()


def ops_summary(db: Db, f: dict, rows: list[dict] | None = None) -> dict:
    """Required vs supply across the filtered plans.

    FTE is a level, not a flow. Each plan is computed at the engine grain that
    matches the dashboard grain (day, week or month), plans are summed per
    period, and a longer view (quarter/year, or the whole range for KPIs) is
    the average of those period totals. Averaging daily values instead would
    pull weekends (zero requirement in back office) into weekly figures.
    """
    grain = _grain(f)
    if rows is None:
        rows = _rows(db, f, ENGINE_GRAIN[grain])
    per: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))     # engine period -> totals
    dims: dict[str, dict[str, dict[str, float]]] = {k: defaultdict(lambda: defaultdict(float)) for k in ("ba", "ch", "site")}
    for r in rows:
        per[r["date"]]["req"] += r["required_fte"]
        per[r["date"]]["sup"] += r["supply_fte"]
    # Each breakdown group is weighted over its own plans' days (decision for RB12-11).
    for r in group_levels(rows, lambda r: r["ba"]):
        dims["ba"][r["ba"]][r["date"]] += r["required_fte"]
        dims["ba"][r["ba"]][r["date"] + "|sup"] += r["supply_fte"]
    for r in group_levels(rows, lambda r: r["ch"] or "(none)"):
        dims["ch"][r["ch"] or "(none)"][r["date"]] += r["required_fte"]
    for r in group_levels(rows, lambda r: r["site"] or "(no site)"):
        dims["site"][r["site"] or "(no site)"][r["date"]] += r["required_fte"]
    eng_periods = sorted(per)
    n = max(len(eng_periods), 1)
    # Display buckets (quarter/year group months; otherwise one bucket per period).
    buckets: dict[str, list[str]] = defaultdict(list)
    for p in eng_periods:
        buckets[_bucket(p, grain) if grain in ("Q", "Y") else p].append(p)
    xs = sorted(buckets)
    req_s = [sum(per[p]["req"] for p in buckets[x]) / len(buckets[x]) for x in xs]
    sup_s = [sum(per[p]["sup"] for p in buckets[x]) / len(buckets[x]) for x in xs]
    avg_req = sum(per[p]["req"] for p in eng_periods) / n if eng_periods else 0.0
    avg_sup = sum(per[p]["sup"] for p in eng_periods) / n if eng_periods else 0.0
    avg = lambda d, suffix="": sum(d.get(p + suffix, 0.0) for p in eng_periods) / n  # noqa: E731
    # Ops convention: gap = required - supply (positive = shortfall).
    gaps = [(p, per[p]["req"] - per[p]["sup"]) for p in eng_periods]
    peak_r = max(eng_periods, key=lambda p: per[p]["req"], default=None)
    peak_s = max(eng_periods, key=lambda p: per[p]["sup"], default=None)
    best = min(gaps, key=lambda g: g[1], default=None)
    # Where to act counts from the current period on (RB8-9, #75): a shortfall that is over
    # cannot be fixed, so it is not the "worst shortfall" or a top shortfall.
    # Each plan's own shortfall, added up (RB9-5): a surplus in one team (or one business area,
    # channel or site in a wide filter) cannot staff another team's shortfall.
    ahead_short = shortfall_stats(portfolio_shortfall(rows), ENGINE_GRAIN[grain])
    worst = ahead_short["worst"][0] if ahead_short["worst"] and not ahead_short["whole_span"] else None
    ba_labels = sorted(dims["ba"])
    # Calls and items are flows: count only the days inside the range, at every grain
    # (RD9-1's rule; whole edge weeks/months used to be counted at W/M/Q/Y).
    lo_d, hi_d = _dates(f)
    calls = items = 0.0
    for r in (rows if grain == "D" else _rows(db, f, "day")):
        d = to_date(r["date"])
        if d is None or not lo_d <= d <= hi_d:
            continue
        if _is_items(r["ch"]):
            items += r["volume"] or 0.0
        else:
            calls += r["volume"] or 0.0
    vol_by_period: dict[str, float] = defaultdict(float)
    for r in rows:
        vol_by_period[r["date"]] += r["volume"] or 0.0
    # Lending is forward-looking and follows the optimiser's rule, as Preview Rebalance does
    # (RB7-5): current and future periods only, lending only within each team's group.
    first_open = forward_start(ENGINE_GRAIN[grain]).isoformat()
    ahead = [r for r in rows if r["date"] >= first_open]
    ahead_periods = sorted({r["date"] for r in ahead})
    wf = workforce_preview(ahead, {}, len(ahead_periods) or None,
                           groups=lending_groups(db, _filtered_plans(db, f), False))
    out = {
        "kpis": {"required_fte": round(avg_req, 2), "supply_fte": round(avg_sup, 2), "gap_fte": round(avg_req - avg_sup, 2)},
        "insights": {
            "coverage_pct": round(avg_sup / avg_req * 100, 1) if avg_req else None,
            "total_calls": round(calls, 0),
            "total_items": round(items, 0),
            "peak_required": {"date": peak_r, "value": round(per[peak_r]["req"], 2)} if peak_r else {},
            "peak_supply": {"date": peak_s, "value": round(per[peak_s]["sup"], 2)} if peak_s else {},
            "worst_gap": {"date": worst[0], "value": round(worst[1], 2)} if worst else {},
            "best_gap": {"date": best[0], "value": round(best[1], 2)} if best else {},
            "top_shortfalls": [] if ahead_short["whole_span"] else [
                {"date": p, "required_fte": round(per[p]["req"], 2), "supply_fte": round(per[p]["sup"], 2),
                 "gap_fte": round(g, 2)} for p, g in ahead_short["worst"][:5]],
            "shortfalls_from": None if ahead_short["whole_span"] else ahead_short["from"],
            "grain": grain,
            "top_volume_days": [{"date": p, "volume": round(v, 0)} for p, v in sorted(vol_by_period.items(), key=lambda kv: -kv[1])[:5] if v],
        },
        "line": {"x": xs, "series": [
            {"name": "Required FTE", "points": [{"x": x, "y": round(v, 2)} for x, v in zip(xs, req_s)]},
            {"name": "Supply FTE", "points": [{"x": x, "y": round(v, 2)} for x, v in zip(xs, sup_s)]},
        ]},
        "bar": {"labels": ba_labels, "series": [
            {"name": "Required FTE", "values": [round(avg(dims["ba"][b]), 2) for b in ba_labels]},
            {"name": "Supply FTE", "values": [round(avg(dims["ba"][b], "|sup"), 2) for b in ba_labels]},
        ]},
        "pie": {"labels": sorted(dims["ch"]), "values": [round(avg(dims["ch"][c]), 2) for c in sorted(dims["ch"])]},
        "site": {"labels": sorted(dims["site"]), "values": [round(avg(dims["site"][x]), 2) for x in sorted(dims["site"])]},
        # One window for all four bars, so Supply + Shortfall - Surplus = Required (RB8-9).
        "waterfall": {"labels": ["Supply", "Shortfall", "Surplus", "Required"],
                      "values": [round(avg_sup, 2), round(max(avg_req - avg_sup, 0.0), 2),
                                 round(-max(avg_sup - avg_req, 0.0), 2), round(avg_req, 2)],
                      "measure": ["relative", "relative", "relative", "total"]},
        "summary": [{"date": x, "required_fte": round(r_, 2), "supply_fte": round(s_, 2), "gap_fte": round(r_ - s_, 2)}
                    for x, r_, s_ in zip(xs, req_s, sup_s)],
        "workforce": wf,
    }
    if grain == "D" and db is not None:
        # Averages at Day grain mixed non-working days into the requirement but not the
        # supply (review RB6-3: an exactly staffed back office showed 140 % coverage). The
        # range figures come from the week figures for the same dates; the line, the table
        # and the top days stay daily.
        wk = ops_summary(db, {**f, "grain": level_grain(grain)})
        for k in ("kpis", "bar", "pie", "site", "waterfall", "workforce"):
            out[k] = wk[k]
        out["insights"]["coverage_pct"] = wk["insights"]["coverage_pct"]
    return out


@router.get("/api/forecast/ops/options")
def ops_options(ba: str | None = None, sba: str | None = None, ch: str | None = None, loc: str | None = None,
                site: str | None = None, plan_type: str | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    """Choices for each dashboard filter, narrowed by every OTHER filter already chosen
    (faceted): with Location = India the Site list holds India's sites only. It used to be
    narrowed by the business area alone, so a site of another location or sub business area
    could be picked and every figure read 0."""
    plans = list_plans(db, status="current")
    chosen = {"ba": ba, "sba": sba, "ch": ch, "loc": loc, "site": site, "plan_type": plan_type}

    def matching(skip: str) -> list[dict]:
        return _filtered_plans_from(plans, {k: v for k, v in chosen.items() if k != skip and v})

    uniq = lambda ps, k: sorted({p[k] for p in ps if p.get(k)})  # noqa: E731
    channels = sorted({c.strip() for p in matching("ch") for c in p["channel"].split(",") if c.strip()})
    return {"business_areas": uniq(matching("ba"), "business_area"), "sub_business_areas": uniq(matching("sba"), "sub_business_area"),
            "channels": channels, "locations": uniq(matching("loc"), "location"), "sites": uniq(matching("site"), "site"),
            # Plan type is faceted too (RC10-5): a type no matching plan has is not offered.
            "plan_types": uniq(matching("plan_type"), "plan_type")}


@router.post("/api/forecast/ops/summary")
def ops_summary_endpoint(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    return {"status": "ready", "data": ops_summary(db, payload)}


def _on_actuals(r: dict) -> dict:
    """A portfolio row of a completed week with what really happened in place of the plan."""
    real = r["actual"]
    out = {**r, "required_fte": real["required_fte"], "planned_used": real["planned_used"]}
    if "volume" not in real["planned_used"]:
        out["volume"] = real["volume"]
        out["aht"] = r["aht"] if "AHT" in real["planned_used"] or real["aht"] is None else real["aht"]
    return out


@router.post("/api/forecast/dataset")
def dataset(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """One row per plan and day. ``series``: "forecast" is the plan's own figures; "actual" the
    completed weeks as they really went; "auto" those weeks on actuals and the rest as planned.
    A figure with no actual is the planned one, named in ``planned_used`` (spec 0006)."""
    series = str(payload.get("series") or "auto").strip().lower()
    if series not in ("auto", "actual", "forecast"):
        raise HTTPException(422, "series must be auto, actual or forecast")
    rows = [_on_actuals(r) if r["actual"] and series != "forecast" else r
            for r in _rows(db, payload, "day") if r["actual"] or series != "actual"]
    per_day: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    detail = []
    for r in rows:
        per_day[r["date"]]["total_req_fte"] += r["required_fte"]
        per_day[r["date"]]["supply_fte"] += r["supply_fte"]
        per_day[r["date"]]["volume"] += r["volume"] or 0.0
        detail.append({"date": r["date"], "business_area": r["ba"], "sub_business_area": r["sba"], "channel": r["ch"],
                       "site": r["site"], "plan": r["plan_name"], "plan_type": r["plan_type"],
                       "volume": round(r["volume"] or 0.0, 2), "aht_sec": r["aht"], "total_req_fte": round(r["required_fte"], 2),
                       "supply_fte": round(r["supply_fte"], 2), "gap_fte": round(r["required_fte"] - r["supply_fte"], 2),
                       "planned_used": ", ".join(r.get("planned_used") or ())})
    chart = [{"date": d, **{k: round(v, 2) for k, v in vals.items()}} for d, vals in sorted(per_day.items())]
    return {"rows": detail, "chart": chart}     # every row: the page shows 100 at a time
