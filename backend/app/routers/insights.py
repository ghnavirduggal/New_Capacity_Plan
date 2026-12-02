"""Operational dashboard and planner dataset: portfolio roll-ups across plans."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..calc.util import monday, to_date
from ..db import Db, get_db
from ..store import list_plans
from .planning import portfolio, workforce_preview

router = APIRouter()


def _list(v: Any) -> list[str]:
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()][:200]
    return []


def _filtered_plans(db: Db, f: dict) -> list[dict]:
    ba, sba, ch, loc, site = (_list(f.get(k)) for k in ("ba", "sba", "ch", "loc", "site"))
    low = lambda xs: {x.lower() for x in xs}  # noqa: E731
    out = []
    for p in list_plans(db, status="current"):
        if ba and p["business_area"].lower() not in low(ba):
            continue
        if sba and p["sub_business_area"].lower() not in low(sba):
            continue
        if ch and not ({c.strip().lower() for c in p["channel"].split(",")} & low(ch)):
            continue
        if loc and p["location"].lower() not in low(loc):
            continue
        if site and p["site"].lower() not in low(site):
            continue
        out.append(p)
    return out


def _bucket(date: str, grain: str) -> str:
    d = to_date(date)
    g = (grain or "D").upper()
    if g == "W":
        return monday(d).isoformat()
    if g == "M":
        return d.replace(day=1).isoformat()
    if g == "Q":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    if g == "Y":
        return str(d.year)
    return d.isoformat()


def _dates(f: dict) -> tuple[dt.date, dt.date]:
    end = to_date(f.get("end_date")) or dt.date.today() + dt.timedelta(days=90)
    start = to_date(f.get("start_date")) or end - dt.timedelta(days=90)
    if end < start:
        start, end = end, start
    if (end - start).days > 3 * 366:
        raise HTTPException(422, "Date range is limited to 3 years")
    return start, end


def _rows(db: Db, f: dict) -> list[dict]:
    start, end = _dates(f)
    return portfolio(db, _filtered_plans(db, f), "day", start, end)


def ops_summary(db: Db, f: dict) -> dict:
    rows = _rows(db, f)
    grain = str(f.get("grain") or "D")
    if grain == "interval":
        grain = "D"
    by_period: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_ba: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_ch: dict[str, float] = defaultdict(float)
    by_site: dict[str, float] = defaultdict(float)
    vol_day: dict[str, float] = defaultdict(float)
    aht_num = aht_den = 0.0
    for r in rows:
        b = _bucket(r["date"], grain)
        by_period[b]["req"] += r["required_fte"]
        by_period[b]["sup"] += r["supply_fte"]
        by_period[b]["n"] += 1
        by_ba[r["ba"]]["req"] += r["required_fte"]
        by_ba[r["ba"]]["sup"] += r["supply_fte"]
        for ch in [c.strip() for c in r["ch"].split(",") if c.strip()] or ["(none)"]:
            by_ch[ch] += r["required_fte"]
        by_site[r["site"] or "(no site)"] += r["required_fte"]
        vol_day[r["date"]] += r["volume"] or 0.0
        if r.get("aht") and r["volume"]:
            aht_num += r["aht"] * r["volume"]
            aht_den += r["volume"]
    # FTE is a level, not a flow: per period, sum scopes per day then average days.
    per_day: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in rows:
        per_day[r["date"]]["req"] += r["required_fte"]
        per_day[r["date"]]["sup"] += r["supply_fte"]
    period_vals: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for d, v in per_day.items():
        period_vals[_bucket(d, grain)].append((v["req"], v["sup"]))
    xs = sorted(period_vals)
    req_s = [sum(a for a, _ in period_vals[x]) / len(period_vals[x]) for x in xs]
    sup_s = [sum(b for _, b in period_vals[x]) / len(period_vals[x]) for x in xs]
    days = sorted(per_day)
    avg_req = sum(per_day[d]["req"] for d in days) / len(days) if days else 0.0
    avg_sup = sum(per_day[d]["sup"] for d in days) / len(days) if days else 0.0
    # Ops convention: gap = required - supply (positive = shortfall).
    gaps = [(d, per_day[d]["req"] - per_day[d]["sup"]) for d in days]
    peak_r = max(days, key=lambda d: per_day[d]["req"], default=None)
    peak_s = max(days, key=lambda d: per_day[d]["sup"], default=None)
    worst = max(gaps, key=lambda g: g[1], default=None)
    best = min(gaps, key=lambda g: g[1], default=None)
    n_days = max(len(days), 1)
    ba_labels = sorted(by_ba)
    total_vol = sum(vol_day.values())
    wf = workforce_preview(rows, {})
    shortfall = wf["org_hiring"]["estimated_shortfall_fte"]
    surplus = wf["org_hiring"]["estimated_surplus_fte"]
    return {
        "kpis": {"required_fte": round(avg_req, 2), "supply_fte": round(avg_sup, 2), "gap_fte": round(avg_req - avg_sup, 2)},
        "insights": {
            "coverage_pct": round(avg_sup / avg_req * 100, 1) if avg_req else None,
            "total_calls": round(total_vol, 0),
            "total_items": round(total_vol, 0),
            "avg_aht_sec": round(aht_num / aht_den, 1) if aht_den else None,
            "peak_required": {"date": peak_r, "value": round(per_day[peak_r]["req"], 2)} if peak_r else {},
            "peak_supply": {"date": peak_s, "value": round(per_day[peak_s]["sup"], 2)} if peak_s else {},
            "worst_gap": {"date": worst[0], "value": round(worst[1], 2)} if worst else {},
            "best_gap": {"date": best[0], "value": round(best[1], 2)} if best else {},
            "top_shortfalls": [{"date": d, "required_fte": round(per_day[d]["req"], 2), "supply_fte": round(per_day[d]["sup"], 2),
                                "gap_fte": round(g, 2)} for d, g in sorted(gaps, key=lambda g: -g[1])[:5] if g > 0],
            "top_volume_days": [{"date": d, "volume": round(v, 0)} for d, v in sorted(vol_day.items(), key=lambda kv: -kv[1])[:5] if v],
        },
        "line": {"x": xs, "series": [
            {"name": "Required FTE", "points": [{"x": x, "y": round(v, 2)} for x, v in zip(xs, req_s)]},
            {"name": "Supply FTE", "points": [{"x": x, "y": round(v, 2)} for x, v in zip(xs, sup_s)]},
        ]},
        "bar": {"labels": ba_labels, "series": [
            {"name": "Required FTE", "values": [round(by_ba[b]["req"] / n_days, 2) for b in ba_labels]},
            {"name": "Supply FTE", "values": [round(by_ba[b]["sup"] / n_days, 2) for b in ba_labels]},
        ]},
        "pie": {"labels": sorted(by_ch), "values": [round(by_ch[c] / n_days, 2) for c in sorted(by_ch)]},
        "site": {"labels": sorted(by_site), "values": [round(by_site[s] / n_days, 2) for s in sorted(by_site)]},
        "waterfall": {"labels": ["Supply", "Shortfall", "Surplus", "Required"],
                      "values": [round(avg_sup, 2), round(shortfall, 2), round(-surplus, 2), round(avg_req, 2)],
                      "measure": ["relative", "relative", "relative", "total"]},
        "summary": [{"date": x, "required_fte": round(r_, 2), "supply_fte": round(s_, 2), "gap_fte": round(r_ - s_, 2)}
                    for x, r_, s_ in zip(xs, req_s, sup_s)],
        "workforce": wf,
    }


@router.get("/api/forecast/ops/options")
def ops_options(ba: str | None = None, sba: str | None = None, ch: str | None = None, loc: str | None = None,
                db: Db = Depends(get_db)) -> dict:
    plans = list_plans(db, status="current")
    sel_ba = {x.lower() for x in _list(ba)}
    in_ba = [p for p in plans if not sel_ba or p["business_area"].lower() in sel_ba]
    uniq = lambda ps, k: sorted({p[k] for p in ps if p.get(k)})  # noqa: E731
    channels = sorted({c.strip() for p in in_ba for c in p["channel"].split(",") if c.strip()})
    return {"business_areas": uniq(plans, "business_area"), "sub_business_areas": uniq(in_ba, "sub_business_area"),
            "channels": channels, "locations": uniq(in_ba, "location"), "sites": uniq(in_ba, "site")}


@router.post("/api/forecast/ops/summary")
def ops_summary_endpoint(payload: dict = Body(...), db: Db = Depends(get_db)) -> dict:
    return {"status": "ready", "data": ops_summary(db, payload)}


PARTS = {"kpis": ("kpis", "insights"), "line": ("line",), "bar": ("bar",), "pie": ("pie",), "site": ("site",),
         "waterfall": ("waterfall",), "summary": ("summary",), "workforce": ("workforce",)}


@router.post("/api/forecast/ops/summary/part")
def ops_summary_part(payload: dict = Body(...), db: Db = Depends(get_db)) -> dict:
    part = str(payload.get("part") or "")
    if part not in PARTS:
        raise HTTPException(422, "Unknown part")
    full = ops_summary(db, payload)
    return {"status": "ready", "data": {k: full[k] for k in PARTS[part]}}


@router.post("/api/forecast/dataset")
def dataset(payload: dict = Body(...), db: Db = Depends(get_db)) -> dict:
    rows = _rows(db, payload)
    per_day: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    detail = []
    for r in rows:
        per_day[r["date"]]["total_req_fte"] += r["required_fte"]
        per_day[r["date"]]["supply_fte"] += r["supply_fte"]
        per_day[r["date"]]["volume"] += r["volume"] or 0.0
        detail.append({"date": r["date"], "business_area": r["ba"], "sub_business_area": r["sba"], "channel": r["ch"],
                       "site": r["site"], "plan": r["plan_name"], "plan_type": r["plan_type"],
                       "volume": round(r["volume"] or 0.0, 2), "aht_sec": r["aht"], "total_req_fte": round(r["required_fte"], 2),
                       "supply_fte": round(r["supply_fte"], 2), "gap_fte": round(r["required_fte"] - r["supply_fte"], 2)})
    chart = [{"date": d, **{k: round(v, 2) for k, v in vals.items()}} for d, vals in sorted(per_day.items())]
    return {"rows": detail[:20000], "chart": chart}
