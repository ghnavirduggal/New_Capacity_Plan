"""Plan baselines and drift decomposition.

A **baseline** is a frozen copy of a plan at one moment: its computed summary
(upper) and lower grids at week and month grain, the calculation inputs, and a
plain summary of the key inputs. Baselines are taken automatically when a plan
is approved and on demand by planners ("Budget 2027", "Q1 reforecast").

**Drift** compares the plan now with a baseline, per period:

    change in FTE Required, change in Projected Supply, change in Over/Under
    (Over/Under = Projected Supply - FTE Required, so its change is
    change in supply - change in requirement).

**What changed (sequential substitution).** Starting from the baseline inputs,
the drivers below are switched one at a time, in a fixed order, to their values
now. After each switch the plan is recalculated; the change in FTE Required and
in Projected Supply from the previous step is attributed to that driver. The
steps telescope, so the driver effects add up exactly to the total change:

    total = time_and_method + plan + volume + aht + shrinkage + model + deflection
            + roster + classes + attrition + overtime + other

``time_and_method`` is the difference between the baseline as stored and the
baseline inputs recalculated today: weeks that have moved from future to past
(actual headcount, planned attrition only on future weeks) and any change in
the calculation method since the baseline was taken.

Driver order (requirement drivers first, then supply drivers) and contents:

=========  ==================================================================
plan       plan dates and FT/PT weekly hours (hours per FTE)
volume     volume uploads (forecast, actual, tactical) and FTE demand, typed
           tactical forecast / billable hours / FTE / transactions
aht        AHT/SUT in the uploads (rows matched by date and interval; a row
           with no baseline counterpart counts entirely as volume), typed
           AHT/SUT and efficiency
shrinkage  shrinkage settings, uploaded shrinkage, typed planned shrinkage,
           the leave and training calendar (planned leave %, training events)
model      occupancy, service level, capacity models, working days,
           interval length and every other requirement setting; holidays;
           typed training %
deflection automation / self-service deflection initiatives (targets, ramps,
           dates, channel shift) and the forecast rows of channels shifting
           contacts into the plan
roster     the plan roster, shift schedule and typed planned/tactical HC
classes    new-hire classes, recorded hiring results, training/nesting and
           ramp settings
attrition  attrition settings (flat and tenure bands) and uploads, typed
           planned attrition
overtime   typed overtime hours
other      anything else (budget uploads, typed budgets, seats, ratios, hiring
           limits, which only the hiring solver uses)
=========  ==================================================================

Because the order matters for interactions (e.g. a volume rise priced at the
baseline AHT, then the AHT change priced at the new volume), it is fixed and
documented here and in Help.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Callable

from .access import mask_row
from .calc import roles as role_rules
from .calc.cache import cached_compute as compute, settings_fingerprint
from .calc.engine import PlanInputs, shrinkage_rows_for
from .calc.loader import resolver_from_versions
from .calc.supply_model import HIRING_LIMIT_KEYS, LEAVE_KEYS, TENURE_KEY, TRAINING_KEY
from .calc.util import pick, plan_channels, to_date, to_float, to_hhmm

FREEZE_VERSION = 1

REQ_METRICS = ("FTE Required @ Forecast Volume", "FTE Required (#)", "Headcount Required With Shrinkage (#)")
SUPPLY_METRIC = "Projected Supply HC"

DRIVERS: list[tuple[str, str, str]] = [
    # key, label, side it mainly moves
    ("plan", "Plan dates and weekly hours", "both"),
    ("volume", "Volume / FTE demand", "requirement"),
    ("aht", "AHT / SUT", "requirement"),
    ("shrinkage", "Shrinkage", "requirement"),
    ("model", "Occupancy, service level and model settings", "requirement"),
    ("deflection", "Deflection", "requirement"),
    ("roster", "Roster changes", "supply"),
    ("classes", "Hiring classes added, moved or resized", "supply"),
    ("attrition", "Attrition", "supply"),
    ("overtime", "Overtime", "supply"),
    ("other", "Other inputs (budget, seats, ratios)", "both"),
]
TIME_DRIVER = ("time", "Passage of time and calculation updates", "both")

PLAN_FIELDS = ("id", "plan_name", "plan_type", "business_area", "sub_business_area", "channel", "location", "site",
               "start_week", "end_week", "ft_weekly_hours", "pt_weekly_hours", "meta", "hierarchy_json",
               "fw_lower_options", "upper_options")

# Typed grid inputs (table, metric) -> driver.
OVERRIDE_DRIVER = {
    ("fw", "Tactical Forecast"): "volume", ("fw", "Billable Hours"): "volume",
    ("fw", "Billable FTE Required"): "volume", ("fw", "Billable Txns"): "volume",
    ("fw", "AHT/SUT"): "aht", ("fw", "Efficiency"): "aht",
    ("fw", "Shrinkage"): "shrinkage", ("fw", "Planned Shrinkage %"): "shrinkage", ("shr", "Planned Shrinkage %"): "shrinkage",
    ("fw", "Training"): "model",
    ("fw", "Overtime Hours (#)"): "overtime",
    ("hc", "Planned/Tactical HC (#)"): "roster",
    ("attr", "Planned Attrition HC (#)"): "attrition", ("attr", "Planned Attrition %"): "attrition",
}

AHT_COLUMNS = {"ahtsec", "sutsec", "aht", "sut", "avgaht"}


def settings_driver(key: str) -> str:
    k = str(key).lower()
    if k.startswith("alert_"):
        return "other"
    # Supply-model settings first: the leave and training calendar is shrinkage (the
    # engine adds it to shrinkage), hiring limits only steer the solver.
    if k in LEAVE_KEYS or k.startswith("leave_") or k == TRAINING_KEY:
        return "shrinkage"
    if k in HIRING_LIMIT_KEYS or k.startswith("hiring_"):
        return "other"
    if k == TENURE_KEY:
        return "attrition"
    if "shrink" in k:
        return "shrinkage"
    if "attrition" in k:
        return "attrition"
    if any(w in k for w in ("nesting", "throughput", "training", "ramp", "sda_", "productivity", "aht_uplift")):
        return "classes"
    if k in ("tl_agent_ratio",):
        return "other"
    return "model"


# ---------------------------------------------------------------------------
# Freezing inputs
# ---------------------------------------------------------------------------

# Dated inputs are kept from a year (plus a week) before the plan starts to a week after
# it ends: the calculation looks back at most a year (same week last year, recent
# attrition), so drift and the PDF pack give the same numbers from the clipped copy.
LOOKBACK_DAYS = 371
MAX_MANUAL_BASELINES = 50


def _clip_rows(rows: Any, lo: dt.date | None, hi: dt.date | None, keep_last: int = 0) -> list:
    if not isinstance(rows, list) or lo is None or hi is None:
        return rows if isinstance(rows, list) else []
    keep = set(range(max(len(rows) - keep_last, 0), len(rows)))
    out = []
    for i, r in enumerate(rows):
        d = to_date(pick(r, "date", "week", "week_start", "start_week", "month", "day")) if isinstance(r, dict) else None
        if d is None or lo <= d <= hi or i in keep:
            out.append(r)
    return out


def freeze_inputs(inputs: PlanInputs) -> dict:
    """A JSON-safe copy of everything the calculation needs, bounded to what it uses:
    dated rows from a year before the plan to its end (see LOOKBACK_DAYS). Personal
    details are removed from the roster and shift schedule (the calculation never uses
    them)."""
    plan = {k: inputs.plan.get(k) for k in PLAN_FIELDS if k in inputs.plan}
    start, end = to_date(inputs.plan.get("start_week")), to_date(inputs.plan.get("end_week"))
    lo = start - dt.timedelta(days=LOOKBACK_DAYS) if start else None
    hi = end + dt.timedelta(days=6) if end else None
    return {
        "v": FREEZE_VERSION,
        "plan": plan,
        "settings_keys": list(inputs.settings_keys),
        "settings_versions": inputs.settings_versions,
        "timeseries": {k: _clip_rows(v, lo, hi) for k, v in (inputs.timeseries or {}).items()},
        "demand_rows": _clip_rows(inputs.demand_rows, lo, hi),
        "budget_rows": _clip_rows(inputs.budget_rows, lo, hi),
        # Only this plan's shrinkage rows (the upload holds every business area).
        "shrinkage_weekly": shrinkage_rows_for(inputs.plan, plan_channels(inputs.plan.get("channel")), inputs.shrinkage_weekly),
        # The engine's default rate is the average of the last 8 rows: always kept.
        "attrition_weekly": _clip_rows(inputs.attrition_weekly, lo, hi, keep_last=8),
        "roster": [mask_row(r) for r in inputs.roster if isinstance(r, dict)],
        "schedule": [mask_row(r) for r in inputs.schedule if isinstance(r, dict)],
        "classes": inputs.classes,
        "holidays": sorted(d.isoformat() for d in inputs.holidays),
        "open_holidays": sorted(d.isoformat() for d in inputs.open_holidays),
        "overrides": inputs.overrides,
        "deflection": list(inputs.deflection or []),
        "shift_rows": {k: _clip_rows(v, lo, hi) for k, v in (inputs.shift_rows or {}).items()},
    }


def thaw_inputs(frozen: dict) -> PlanInputs:
    keys = list(frozen.get("settings_keys") or ["global"])
    versions = frozen.get("settings_versions") or {}
    return PlanInputs(
        plan=dict(frozen.get("plan") or {}),
        settings_for=resolver_from_versions(keys, versions),
        timeseries=dict(frozen.get("timeseries") or {}),
        demand_rows=list(frozen.get("demand_rows") or []),
        budget_rows=list(frozen.get("budget_rows") or []),
        shrinkage_weekly=list(frozen.get("shrinkage_weekly") or []),
        attrition_weekly=list(frozen.get("attrition_weekly") or []),
        roster=list(frozen.get("roster") or []),
        schedule=list(frozen.get("schedule") or []),
        classes=list(frozen.get("classes") or []),
        holidays={d for d in (to_date(x) for x in frozen.get("holidays") or []) if d},
        open_holidays={d for d in (to_date(x) for x in frozen.get("open_holidays") or []) if d},
        overrides=dict(frozen.get("overrides") or {}),
        # Baselines taken before deflection existed have none (drift then shows any
        # initiative under the Deflection driver).
        deflection=list(frozen.get("deflection") or []),
        shift_rows=dict(frozen.get("shift_rows") or {}),
        settings_keys=keys,
        settings_versions=versions,
        settings_fp=settings_fingerprint(keys, versions),
    )


# ---------------------------------------------------------------------------
# Hybrid inputs (some drivers at their value now, the rest at the baseline)
# ---------------------------------------------------------------------------

def _row_key(row: dict) -> tuple:
    d = to_date(pick(row, "date", "week", "month", "day", "start_date"))
    return (d, to_hhmm(pick(row, "interval", "time", "interval_start", "start_time")))


def _is_aht_col(col: str) -> bool:
    return "".join(ch for ch in str(col).lower() if ch.isalnum()) in AHT_COLUMNS


def mix_volume_aht(vol_rows: list[dict], aht_rows: list[dict]) -> list[dict]:
    """Rows with the volumes of ``vol_rows`` and the AHT/SUT of ``aht_rows`` (matched by
    date and interval). Rows with no counterpart keep their own AHT."""
    by_key: dict[tuple, list[dict]] = {}
    for r in aht_rows:
        if isinstance(r, dict):
            by_key.setdefault(_row_key(r), []).append(r)
    used: dict[tuple, int] = {}
    out = []
    for r in vol_rows:
        if not isinstance(r, dict):
            continue
        k = _row_key(r)
        matches = by_key.get(k) or []
        i = used.get(k, 0)
        if i < len(matches):
            used[k] = i + 1
            src = matches[i]
            mixed = {c: v for c, v in r.items() if not _is_aht_col(c)}
            mixed.update({c: v for c, v in src.items() if _is_aht_col(c)})
            out.append(mixed)
        else:
            out.append(r)
    return out


def _mix_settings(base: Callable[[dt.date], dict], now: Callable[[dt.date], dict], switched: set[str]):
    def resolve(d: dt.date) -> dict:
        b, c = base(d) or {}, now(d) or {}
        out = {k: v for k, v in b.items() if settings_driver(k) not in switched}
        out.update({k: v for k, v in c.items() if settings_driver(k) in switched})
        return out
    return resolve


def _mix_overrides(base: dict, now: dict, switched: set[str]) -> dict:
    out: dict[str, dict[str, dict[str, float]]] = {}
    for table in set(base) | set(now):
        metrics = set((base.get(table) or {})) | set((now.get(table) or {}))
        for m in metrics:
            drv = OVERRIDE_DRIVER.get((table, m), "other")
            src = now if drv in switched else base
            vals = (src.get(table) or {}).get(m)
            if vals:
                out.setdefault(table, {})[m] = vals
    return out


SETTINGS_DRIVERS = ("shrinkage", "attrition", "classes", "other", "model")


def _hybrid_settings_fp(base: PlanInputs, now: PlanInputs, switched: set[str]) -> str | None:
    """Identity of the mixed settings resolver: the base's when both sides have the same
    settings (mixing then changes nothing), else both sides plus the settings drivers that
    are switched (the only ones _mix_settings looks at)."""
    if not base.settings_fp or not now.settings_fp:
        return None
    if base.settings_fp == now.settings_fp:
        return base.settings_fp
    return settings_fingerprint(["hybrid"], {"base": base.settings_fp, "now": now.settings_fp,
                                             "switched": sorted(d for d in switched if d in SETTINGS_DRIVERS)})


def hybrid(base: PlanInputs, now: PlanInputs, switched: set[str]) -> PlanInputs:
    """Inputs with the ``switched`` drivers taken from ``now`` and the rest from ``base``."""
    on = switched.__contains__
    if on("volume") and on("aht"):
        ts = now.timeseries
    elif on("volume"):
        ts = {k: mix_volume_aht(now.timeseries.get(k) or [], base.timeseries.get(k) or [])
              for k in set(now.timeseries) | set(base.timeseries) if now.timeseries.get(k)}
    elif on("aht"):  # not reached with the fixed order, kept for completeness
        ts = {k: mix_volume_aht(base.timeseries.get(k) or [], now.timeseries.get(k) or [])
              for k in set(now.timeseries) | set(base.timeseries) if base.timeseries.get(k)}
    else:
        ts = base.timeseries
    return dataclasses.replace(
        base,
        plan=now.plan if on("plan") else base.plan,
        settings_for=_mix_settings(base.settings_for, now.settings_for, switched),
        timeseries=ts,
        demand_rows=now.demand_rows if on("volume") else base.demand_rows,
        budget_rows=now.budget_rows if on("other") else base.budget_rows,
        shrinkage_weekly=now.shrinkage_weekly if on("shrinkage") else base.shrinkage_weekly,
        attrition_weekly=now.attrition_weekly if on("attrition") else base.attrition_weekly,
        roster=now.roster if on("roster") else base.roster,
        schedule=now.schedule if on("roster") else base.schedule,
        classes=now.classes if on("classes") else base.classes,
        holidays=now.holidays if on("model") else base.holidays,
        open_holidays=now.open_holidays if on("model") else base.open_holidays,
        overrides=_mix_overrides(base.overrides, now.overrides, switched),
        deflection=now.deflection if on("deflection") else base.deflection,
        shift_rows=now.shift_rows if on("deflection") else base.shift_rows,
        settings_fp=_hybrid_settings_fp(base, now, switched),
    )


# ---------------------------------------------------------------------------
# Series helpers
# ---------------------------------------------------------------------------

def series(upper: list[dict], metrics: tuple[str, ...]) -> dict[str, float]:
    for m in metrics:
        row = next((r for r in upper or [] if isinstance(r, dict) and r.get("metric") == m), None)
        if row:
            return {k: float(v) for k, v in row.items() if k != "metric" and isinstance(v, (int, float))}
    return {}


def req_supply(upper: list[dict]) -> tuple[dict[str, float], dict[str, float]]:
    return series(upper, REQ_METRICS), series(upper, (SUPPLY_METRIC,))


def _r(v: float | None, digits: int = 2) -> float | None:
    return None if v is None else round(v + 0.0, digits)


def _avg(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 2) if vals else None


# ---------------------------------------------------------------------------
# Drift
# ---------------------------------------------------------------------------

def decompose(base_inputs: PlanInputs | None, now_inputs: PlanInputs, base_upper: list[dict], grain: str,
              now_upper: list[dict] | None = None) -> dict:
    """Per-period drift between a stored baseline grid and the plan now, with the
    sequential-substitution attribution to drivers. ``now_upper`` may be passed
    when the current result is already computed."""
    if now_upper is None:
        now_upper = compute(now_inputs, grain)["upper"]
    req_b, sup_b = req_supply(base_upper)
    req_n, sup_n = req_supply(now_upper)
    periods = sorted(set(req_b) | set(sup_b) | set(req_n) | set(sup_n))

    rows = []
    for p in periods:
        rb, rn, sb, sn = req_b.get(p), req_n.get(p), sup_b.get(p), sup_n.get(p)
        ob = (sb or 0.0) - (rb or 0.0) if (rb is not None or sb is not None) else None
        on = (sn or 0.0) - (rn or 0.0) if (rn is not None or sn is not None) else None
        rows.append({
            "period": p,
            "req_base": _r(rb), "req_now": _r(rn), "d_req": _r((rn or 0.0) - (rb or 0.0)),
            "sup_base": _r(sb), "sup_now": _r(sn), "d_sup": _r((sn or 0.0) - (sb or 0.0)),
            "over_base": _r(ob), "over_now": _r(on), "d_over": _r((on or 0.0) - (ob or 0.0)),
            "in_baseline": p in req_b or p in sup_b, "in_plan": p in req_n or p in sup_n,
        })

    drivers: list[dict] = []
    if base_inputs is not None:
        steps: list[tuple[tuple[str, str, str], list[dict]]] = []
        prev_upper = compute(base_inputs, grain)["upper"]
        steps.append((TIME_DRIVER, prev_upper))
        switched: set[str] = set()
        for drv in DRIVERS:
            switched.add(drv[0])
            # The last step is the plan now; reuse it so the steps telescope exactly.
            res = now_upper if drv[0] == DRIVERS[-1][0] else compute(hybrid(base_inputs, now_inputs, switched), grain)["upper"]
            steps.append((drv, res))
        prev_r, prev_s = req_b, sup_b
        for (key, label, side), upper in steps:
            cur_r, cur_s = req_supply(upper)
            d_req = {p: (cur_r.get(p, 0.0) - prev_r.get(p, 0.0)) for p in periods}
            d_sup = {p: (cur_s.get(p, 0.0) - prev_s.get(p, 0.0)) for p in periods}
            drivers.append({
                "key": key, "label": label, "side": side,
                "d_req": {p: round(v, 2) for p, v in d_req.items()},
                "d_sup": {p: round(v, 2) for p, v in d_sup.items()},
                "avg_d_req": _avg(list(d_req.values())), "avg_d_sup": _avg(list(d_sup.values())),
            })
            prev_r, prev_s = cur_r, cur_s

    totals = {
        "avg_d_req": _avg([r["d_req"] for r in rows]),
        "avg_d_sup": _avg([r["d_sup"] for r in rows]),
        "avg_d_over": _avg([r["d_over"] for r in rows]),
        "periods": len(rows),
        "periods_short_base": sum(1 for r in rows if r["over_base"] is not None and r["over_base"] < -0.01),
        "periods_short_now": sum(1 for r in rows if r["over_now"] is not None and r["over_now"] < -0.01),
        "threshold": DRIVER_THRESHOLD,
    }
    return {"grain": grain, "periods": periods, "rows": rows, "drivers": drivers, "totals": totals,
            "explanation": explain(totals, drivers, grain)}


def _fmt(v: float | None) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.1f}"


# A driver "moved" a figure when its average change is at least this many FTE. One value
# for the explanation sentences and the driver bars on screen (sent as totals.threshold).
DRIVER_THRESHOLD = 0.05


def explain(totals: dict, drivers: list[dict], grain: str) -> list[str]:
    """Plain-language sentences for the drift."""
    unit = "month" if grain == "month" else "week"
    out = []
    if not totals.get("periods"):
        return ["No periods to compare."]
    out.append(f"On average per {unit}, FTE Required moved {_fmt(totals['avg_d_req'])} FTE and Projected Supply "
               f"{_fmt(totals['avg_d_sup'])} FTE, so Over/Under moved {_fmt(totals['avg_d_over'])} FTE.")
    out.append(f"{unit.title()}s short of the requirement: {totals['periods_short_base']} in the baseline, "
               f"{totals['periods_short_now']} now.")
    for side, key, what in (("requirement", "avg_d_req", "FTE Required"), ("supply", "avg_d_sup", "Projected Supply")):
        moved = sorted((d for d in drivers if abs(d.get(key) or 0.0) >= DRIVER_THRESHOLD), key=lambda d: -abs(d[key]))
        if moved:
            parts = [f"{d['label'].lower()} {_fmt(d[key])}" for d in moved[:3]]
            out.append(f"{what} change explained by: " + "; ".join(parts) + ".")
        elif drivers:
            out.append(f"No driver moved {what} by {DRIVER_THRESHOLD:g} FTE or more on average.")
    return out


# ---------------------------------------------------------------------------
# Key-input summary (stored with each baseline, shown side by side in drift)
# ---------------------------------------------------------------------------

def _row_avg(rows: list[dict], metric: str) -> float | None:
    s = series(rows, (metric,))
    vals = [v for v in s.values() if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _row_sum(rows: list[dict], metric: str) -> float | None:
    s = series(rows, (metric,))
    return round(sum(s.values()), 2) if s else None


def summarize(inputs: PlanInputs, result: dict) -> dict:
    """Key inputs and outputs in plain numbers (week grain result)."""
    upper = result.get("upper") or []
    tables = result.get("tables") or {}
    req, sup = req_supply(upper)
    weeks = sorted(req)
    roster = [r for r in inputs.roster if isinstance(r, dict)]
    # Agents and SMEs by the shared role rule (RB11-3: only a role spelled exactly "agent" counted).
    start = to_date(inputs.plan.get("start_week")) or dt.date.today()
    classify = role_rules.classifier((inputs.settings_for(start) or {}).get("role_mapping"))
    agents = sum(1 for r in roster
                 if classify(pick(r, "role", "position", "job_role")) in (role_rules.AGENT, role_rules.SME))
    plan = inputs.plan
    versions = {}
    for k, vs in (inputs.settings_versions or {}).items():
        eff = [str(v.get("effective_date") or "") for v in vs if isinstance(v, dict)]
        if eff:
            versions[k] = {"versions": len(eff), "latest_effective": max(eff)}
    fw = tables.get("fw") or []
    return {
        "plan": {k: plan.get(k) for k in ("plan_type", "start_week", "end_week", "ft_weekly_hours", "pt_weekly_hours")},
        "weeks": len(weeks),
        "avg_required_fte": _avg([req[w] for w in weeks]),
        "avg_supply_fte": _avg([sup.get(w, 0.0) for w in weeks]),
        "avg_over_under": _avg([sup.get(w, 0.0) - req[w] for w in weeks]),
        "weeks_short": sum(1 for w in weeks if sup.get(w, 0.0) - req[w] < -0.01),  # guard: whole span (a frozen copy of the whole plan)
        "demand": {
            "forecast_volume": _row_sum(fw, "Forecast"),
            "avg_forecast_aht": _row_avg(fw, "Forecast AHT/SUT"),
            "avg_productive_fte_demand": _row_avg(fw, "Productive FTE Demand (#)"),
            "avg_total_fte_demand": _row_avg(fw, "Total FTE Demand (#)"),
            "billable_hours": _row_sum(fw, "Billable Hours"),
        },
        "roster": {"rows": len(roster), "agents": agents},
        "classes": {"count": len(inputs.classes),
                    "graduates": round(sum(to_float(c.get("grads_needed"), 0.0) or 0.0 for c in inputs.classes), 2)},
        "avg_planned_shrinkage_pct": _row_avg(tables.get("shr") or [], "Planned Shrinkage %"),
        "avg_planned_attrition_pct": _row_avg(tables.get("attr") or [], "Planned Attrition %"),
        "planned_leavers": _row_sum(tables.get("attr") or [], "Planned Attrition HC (#)"),
        "settings_version": versions,
        "grid_inputs": {t: sum(len(v) for v in (m or {}).values()) for t, m in (inputs.overrides or {}).items()},
    }


SUMMARY_LABELS = [
    ("avg_required_fte", "Average FTE Required"),
    ("avg_supply_fte", "Average Projected Supply"),
    ("avg_over_under", "Average Over/Under"),
    ("weeks_short", "Weeks short"),
    ("demand.forecast_volume", "Forecast volume (total)"),
    ("demand.avg_forecast_aht", "Forecast AHT/SUT (average, seconds)"),
    ("demand.avg_productive_fte_demand", "Productive FTE demand (average)"),
    ("demand.avg_total_fte_demand", "Total FTE demand (average)"),
    ("demand.billable_hours", "Billable hours (total)"),
    ("roster.rows", "Roster rows"),
    ("roster.agents", "Roster agents"),
    ("classes.count", "New-hire classes"),
    ("classes.graduates", "Planned graduates"),
    ("avg_planned_shrinkage_pct", "Planned shrinkage % (average)"),
    ("avg_planned_attrition_pct", "Planned attrition % per week (average)"),
    ("planned_leavers", "Planned leavers (total)"),
    ("plan.ft_weekly_hours", "FT weekly hours"),
    ("plan.end_week", "End week"),
]


def _get(d: dict, path: str) -> Any:
    cur: Any = d
    for part in path.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def compare_summaries(base: dict, now: dict) -> list[dict]:
    out = []
    for path, label in SUMMARY_LABELS:
        b, n = _get(base or {}, path), _get(now or {}, path)
        if b is None and n is None:
            continue
        change = round(n - b, 2) if isinstance(b, (int, float)) and isinstance(n, (int, float)) else None
        out.append({"key": path, "label": label, "baseline": b, "now": n, "change": change, "changed": b != n})
    return out
