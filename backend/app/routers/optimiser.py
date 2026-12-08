"""Business-area cost optimiser API: the cheapest mix of hiring, overtime, agency and
cross-skill lending across the current plans of one business area.

* ``POST /api/planning/optimiser/run`` is analysis only: it reads the plans of record
  (no personal what-ifs), writes nothing and never changes a plan's approval state.
  Costs are shown only to planners and admins of the business area (403 otherwise).
* ``POST /api/planning/optimiser/apply`` writes the recommended classes as tentative
  new-hire classes (and, if asked, the recommended overtime into each plan's "Overtime
  Hours (#)" input row). That is an edit: it needs planner rights in every plan touched
  and sends submitted / approved plans back to Draft.
"""

from __future__ import annotations

import copy
import datetime as dt
import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..calc import engine
from ..calc.cost import CURRENCY_SYMBOLS, CostConfig, close_gap, rates
from ..calc.loader import load_inputs
from ..calc.optimiser import ClassOption, Levers, PlanModel, Pool, as_dict, optimise
from ..calc.util import monday, to_date, to_float
from ..db import Db, get_db
from ..history import row_changes
from ..security import ROLE_PLANNER, require_role
from ..store import get_plan, list_plans, load_table, save_table, text
from .cost import can_see_costs
from .planning import (_actor_name, _apply_overrides, _approval, _can_write_plan, _hiring_context, _next_class_ref,
                       _reopen_if_signed_off, _solve_hiring_plan)

router = APIRouter()
planner = require_role(ROLE_PLANNER)
log = logging.getLogger("capacity.optimiser")

MAX_PLANS = 40
DEFAULT_EFFICIENCY = 0.85
DEFAULT_MAX_LEND = 0.6


def _frac(v: Any, default: float) -> float:
    """A fraction from a setting stored as 0.85 or typed as 85."""
    f = to_float(v)
    if f is None:
        return default
    if f > 1.0:
        f /= 100.0
    return min(max(f, 0.0), 1.0)


def _scope_of(p: dict) -> str:
    return f"{p.get('business_area') or ''}|{p.get('sub_business_area') or ''}|{p.get('channel') or ''}".strip().lower()


def _levers(raw: Any) -> Levers:
    if raw is None:
        return Levers()
    if not isinstance(raw, dict):
        raise HTTPException(422, "levers must be an object of hiring / overtime / agency / lending: true|false")
    unknown = set(raw) - {"hiring", "overtime", "agency", "lending"}
    if unknown:
        raise HTTPException(422, f"Unknown levers: {', '.join(sorted(map(str, unknown)))[:200]}")
    return Levers(**{k: bool(v) for k, v in raw.items()})


def _parse_run(payload: dict) -> dict:
    errors: list[str] = []
    ba = text(payload.get("business_area") or payload.get("ba"))
    if not ba:
        errors.append("business_area is required")
    cov = to_float(payload.get("coverage_pct"), 100.0)
    if cov is None or isinstance(payload.get("coverage_pct"), bool) or not 50.0 <= cov <= 100.0:
        errors.append("coverage_pct must be a number between 50 and 100")
        cov = 100.0
    unmet = payload.get("unmet") or {}
    if not isinstance(unmet, dict):
        errors.append("unmet must be an object")
        unmet = {}
    mode = str(unmet.get("mode") or "cover_all")
    penalty = None
    if mode not in ("cover_all", "priced"):
        errors.append("unmet.mode must be cover_all or priced")
    elif mode == "priced":
        penalty = to_float(unmet.get("penalty_per_fte_week"))
        if penalty is None or not 0 <= penalty <= 1e7:
            errors.append("unmet.penalty_per_fte_week must be a number between 0 and 10,000,000 (reporting currency)")
    tl = to_float(payload.get("time_limit_s"), 5.0)
    if tl is None or not 0.5 <= tl <= 20:
        errors.append("time_limit_s must be between 0.5 and 20")
    policy = payload.get("policy") or {}
    if not isinstance(policy, dict):
        errors.append("policy must be an object")
        policy = {}
    for k in ("cross_skill_efficiency_pct", "max_lend_pct"):
        v = policy.get(k)
        if v not in (None, "") and (to_float(v) is None or not 0 <= (to_float(v) or 0) <= 100):
            errors.append(f"policy.{k} must be a fraction (0-1) or a percentage (0-100)")
    try:
        levers = _levers(payload.get("levers"))
    except HTTPException as e:
        errors.append(str(e.detail))
        levers = Levers()
    if errors:
        raise HTTPException(422, "; ".join(errors))
    filters = {k: text(payload.get(k)) or None for k in ("sub_business_area", "channel", "site")}
    return {"ba": ba, "coverage": cov / 100.0, "levers": levers, "penalty": penalty, "time_limit": tl,
            "policy": policy, "filters": filters}


def _plan_model(db: Db, plan: dict, req_cov: float, policy: dict, today: dt.date) -> tuple[PlanModel | None, dict]:
    """The optimiser's view of one plan, plus what the response needs about it."""
    meta: dict[str, Any] = {"plan_id": plan["id"], "plan_name": plan["plan_name"], "sub_business_area": plan["sub_business_area"],
                            "channel": plan["channel"], "site": plan["site"]}
    inputs = load_inputs(db, plan, with_cost=True)
    cfg: CostConfig = inputs.cost
    hc = _hiring_context(inputs, None, no_buffer=True)
    if not hc["weeks"]:
        return None, {**meta, "excluded": "No requirement in this plan yet."}
    this_w = monday(today)
    weeks = [w for w in hc["weeks"] if dt.date.fromisoformat(w) >= this_w]
    if not weeks:
        return None, {**meta, "excluded": "The plan has no weeks from this week on."}
    ft = float(plan.get("ft_weekly_hours") or 40.0)
    cur = cfg.currency(dt.date.fromisoformat(hc["weeks"][0]))
    fx = cfg.fx(cur)
    meta.update({"currency": cur, "fx_to_reporting": fx})
    rt = {w: rates(cfg.settings_for(dt.date.fromisoformat(w)), ft) for w in weeks}
    if not any(rt[w].weekly is not None for w in weeks):
        return None, {**meta, "excluded": "No loaded cost per FTE is set for this plan (Settings › Cost)."}
    if fx is None:
        return None, {**meta, "excluded": f"No conversion rate from {cur} to the reporting currency (Settings › Cost)."}
    req, sup, ot_planned = hc["req"], hc["sup"], hc["ot_hours"]
    gap, spare, ot_cap, ot_cost, ag_cost, ag_why = {}, {}, {}, {}, {}, {}
    for w in weeks:
        g = max(req_cov * req.get(w, 0.0) - sup.get(w, 0.0), 0.0)
        gap[w] = g if g > 0.005 else 0.0
        spare[w] = max(sup.get(w, 0.0) - req.get(w, 0.0), 0.0)
        # The same overtime cap as close-the-gap: total overtime (planned + extra) within
        # the max % of contracted (non-overtime) hours.
        planned_h = max(ot_planned.get(w, 0.0), 0.0)
        contracted_h = max(sup.get(w, 0.0) * ft - planned_h, 0.0)
        ot_cap[w] = max(rt[w].max_ot_pct / 100.0 * contracted_h - planned_h, 0.0) / ft
        ot_cost[w] = ft * rt[w].overtime_hourly * fx if rt[w].overtime_hourly is not None else None
        ag_from = this_w + dt.timedelta(weeks=rt[w].agency_lead_weeks)
        if rt[w].agency_hourly is None:
            ag_cost[w], ag_why[w] = None, "no agency rate (Settings › Cost)"
        elif dt.date.fromisoformat(w) < ag_from:
            ag_cost[w], ag_why[w] = None, "agency lead time"
        else:
            ag_cost[w] = ft * rt[w].agency_hourly * fx
    weekly = {w: (rt[w].weekly or 0.0) * fx for w in weeks}
    limits, tw, nw, lead = hc["limits"], hc["tw"], hc["nw"], hc["lead"]
    soonest = this_w
    while limits.start_date(soonest) < today:
        soonest += dt.timedelta(weeks=1)
    earliest = soonest + dt.timedelta(weeks=limits.recruit_lead_weeks)
    last = dt.date.fromisoformat(weeks[-1])
    options: list[ClassOption] = []
    blackout_weeks: list[str] = []
    s = earliest
    while s + dt.timedelta(weeks=lead) <= last:
        sd = limits.start_date(s)
        if limits.blackout(sd):
            blackout_weeks.append(s.isoformat())
            s += dt.timedelta(weeks=1)
            continue
        coef = {w: v for w, v in hc["coefs"](s).items() if w in gap}
        if coef:
            st = {**engine.DEFAULT_SETTINGS, **(inputs.settings_for(s) or {})}
            tp_train, tp_nest = engine.class_throughput(st, nw > 0)
            rs = rates(cfg.settings_for(s), ft)
            w_s = (rs.weekly or 0.0) * fx
            options.append(ClassOption(
                week=s.isoformat(), start_date=sd.isoformat(), production_week=(s + dt.timedelta(weeks=lead)).isoformat(),
                coef=coef, train_weeks=[(s + dt.timedelta(weeks=k)).isoformat() for k in range(tw)],
                per_hire=rs.per_hire * fx, trainee_pay=(tw + tp_train * nw) * w_s,
                production_pay=sum(a * weekly[w] for w, a in coef.items()), graduates_per_starter=tp_train * tp_nest))
        s += dt.timedelta(weeks=1)
    s_now = hc["settings_now"]
    locked_list = policy.get("lock_critical_teams") if isinstance(policy.get("lock_critical_teams"), list) \
        else s_now.get("lock_critical_teams")
    locked = {str(x).strip().lower() for x in (locked_list or []) if str(x).strip()}
    group = str(s_now.get("cross_skill_group") or "").strip().lower() or f"channel:{str(plan.get('channel') or '').strip().lower()}"
    model = PlanModel(
        plan_id=int(plan["id"]), name=plan["plan_name"], weeks=weeks, gap=gap, spare=spare, ft_hours=ft,
        ot_cap_fte=ot_cap, ot_cost_fte=ot_cost, agency_cost_fte=ag_cost, agency_why=ag_why, options=options,
        min_size=limits.min_size, max_size=limits.max_size, min_gap_weeks=limits.min_gap_weeks,
        existing_starts=[monday(e.start).isoformat() for e in hc["existing"]],
        hire_from_week=(earliest + dt.timedelta(weeks=lead)).isoformat(),
        hire_why_late="recruiting lead time" if limits.recruit_lead_weeks else "training and nesting lead time",
        blackout_weeks=blackout_weeks, pool=str(plan.get("site") or "").strip().lower() or f"plan:{plan['id']}",
        group=group, locked=_scope_of(plan) in locked or str(plan["plan_name"]).strip().lower() in locked,
        max_lend=_frac(policy.get("max_lend_pct") if policy.get("max_lend_pct") not in (None, "") else s_now.get("max_lend_pct"),
                       DEFAULT_MAX_LEND),
        efficiency=_frac(policy.get("cross_skill_efficiency_pct") if policy.get("cross_skill_efficiency_pct") not in (None, "")
                         else s_now.get("cross_skill_efficiency_pct"), DEFAULT_EFFICIENCY))
    meta.update({"training_weeks": tw, "nesting_weeks": nw, "limits": limits.as_dict(), "levers": as_dict(model),
                 "group_label": str(s_now.get("cross_skill_group") or "").strip() or f"{plan.get('channel') or ''} (channel)",
                 "_hc": hc, "_inputs": inputs, "_limits": limits, "_existing": hc["existing"], "_fx": fx})
    return model, meta


def _baseline(meta: dict, model: PlanModel, req_cov: float, levers: Levers, today: dt.date) -> dict:
    """Plan-by-plan close-the-gap (its "blend", the cheapest per-plan mix) for comparison,
    with the same coverage target and levers (no lending: close-the-gap has none)."""
    inputs, hc, fx = meta["_inputs"], meta["_hc"], meta["_fx"]
    cfg: CostConfig = inputs.cost
    if levers.hiring:
        h = _solve_hiring_plan(inputs, {"buffer_pct": (req_cov - 1.0) * 100.0})
        solved = {"shortfall": h["shortfall"], "added": h["out"]["added"], "residual": h["residual"],
                  "classes": h["classes"], "too_soon": h["too_soon"]}
    else:
        solved = {"added": [0.0] * len(hc["weeks"]), "classes": []}

    def settings_for(d: dt.date) -> dict:
        s = dict(cfg.settings_for(d))
        if not levers.overtime:
            s["max_overtime_pct"] = 0.0
        if not levers.agency:
            s.pop("agency_cost_per_hour", None)
            s.pop("agency_cost_per_week", None)
        return s

    out = close_gap(CostConfig(settings_for, as_of=cfg.as_of), hc["weeks"], {w: v * req_cov for w, v in hc["req"].items()},
                    hc["sup"], model.ft_hours, today, solved, hc["tw"], hc["nw"], hc["ot_hours"])
    if out.get("status") == "no_gap":
        return {"cost": 0.0, "uncovered_fte_weeks": 0.0, "status": "no_gap"}
    blend = next((o for o in out.get("options") or [] if o["key"] == "blend"), None)
    if not blend:
        return {"cost": None, "uncovered_fte_weeks": None, "status": out.get("status")}
    return {"cost": round((blend["cost"] or 0.0) * fx, 2), "uncovered_fte_weeks": blend["fte_weeks_uncovered"],
            "status": "ok", "parts": {k: {"fte_weeks": v["fte_weeks"], "cost": round(v["cost"] * fx, 2)}
                                      for k, v in blend["detail"]["parts"].items()}}


@router.post("/api/planning/optimiser/run")
def run(payload: dict = Body(...), db: Db = Depends(get_db)) -> dict:
    """Cheapest mix of levers across the business area's current plans. Read-only."""
    q = _parse_run(payload)
    if not can_see_costs(db, q["ba"]):
        raise HTTPException(403, "The optimiser shows costs: it is open to planners and admins of this business area only.")
    plans = list_plans(db, ba=q["ba"], sba=q["filters"]["sub_business_area"], channel=q["filters"]["channel"],
                       site=q["filters"]["site"], status="current")
    if not plans:
        return {"status": "no_plans", "reason": "No current plans match these filters."}
    if len(plans) > MAX_PLANS:
        raise HTTPException(422, f"{len(plans)} plans match: narrow the filters to at most {MAX_PLANS} plans.")
    today = engine.TODAY()
    models: list[PlanModel] = []
    metas: dict[int, dict] = {}
    excluded = []
    for p in sorted(plans, key=lambda x: (x["plan_name"], x["id"])):
        try:
            m, meta = _plan_model(db, p, q["coverage"], q["policy"], today)
        except HTTPException:
            raise
        except Exception:  # a broken plan must not take the optimiser down
            log.warning("optimiser: plan %s could not be prepared", p.get("id"), exc_info=True)
            m, meta = None, {"plan_id": p["id"], "plan_name": p["plan_name"], "excluded": "The plan could not be calculated."}
        if m is None:
            excluded.append({k: v for k, v in meta.items() if not k.startswith("_")})
            continue
        models.append(m)
        metas[m.plan_id] = meta
    if not models:
        return {"status": "no_plans", "reason": "None of the matching plans can be priced.", "excluded": excluded}
    pools: dict[str, Pool] = {}
    for m in models:
        meta = metas[m.plan_id]
        lim = meta["_limits"]
        pool = pools.setdefault(m.pool, Pool(m.pool))
        for cap, name in ((lim.max_trainees, "trainer capacity"), (lim.seats, "classroom seats")):
            if cap is not None and (pool.max_trainees is None or cap < pool.max_trainees):
                pool.max_trainees, pool.trainee_limit_name = cap, name
        if lim.max_classes is not None and (pool.max_classes is None or lim.max_classes < pool.max_classes):
            pool.max_classes = lim.max_classes
        for ex in meta["_existing"]:
            for t in ex.train_weeks:
                k = t.isoformat()
                pool.existing_trainees[k] = pool.existing_trainees.get(k, 0.0) + ex.size
                pool.existing_classes[k] = pool.existing_classes.get(k, 0) + 1
    result = optimise(models, pools, q["levers"], unmet_penalty=q["penalty"], time_limit=q["time_limit"])
    if result.get("status") != "ok":
        raise HTTPException(500, "The optimiser could not find a solution.")
    # Plan-by-plan close-the-gap for comparison.
    base_total, base_uncovered, base_ok = 0.0, 0.0, True
    rep_cur = None
    for m in models:
        meta = metas[m.plan_id]
        rep_cur = rep_cur or meta["_inputs"].cost.reporting_currency()
        try:
            b = _baseline(meta, m, q["coverage"], q["levers"], today)
        except Exception:
            log.warning("optimiser: baseline for plan %s failed", m.plan_id, exc_info=True)
            b = {"cost": None, "uncovered_fte_weeks": None, "status": "failed"}
        meta["baseline"] = b
        if b["cost"] is None:
            base_ok = False
        else:
            base_total += b["cost"]
            base_uncovered += b["uncovered_fte_weeks"] or 0.0
    for po in result["plans"]:
        meta = metas[po["plan_id"]]
        po.update({k: v for k, v in meta.items() if not k.startswith("_")})
        po["approval_status"] = _approval(db, po["plan_id"]).get("status") or "draft"
        po["can_apply"] = _can_write_plan(db, po["plan_id"])
    total = result["summary"]["total_cost"]
    comparison = {"plan_by_plan_cost": round(base_total, 2) if base_ok else None,
                  "plan_by_plan_uncovered_fte_weeks": round(base_uncovered, 2) if base_ok else None,
                  "optimiser_cost": total, "optimiser_uncovered_fte_weeks": result["summary"]["unmet_fte_weeks"],
                  "saving": round(base_total - total, 2) if base_ok else None,
                  "method": "Sum over plans of close-the-gap's blend (its cheapest mix per plan) with the same coverage "
                            "target and levers; close-the-gap cannot lend between teams or share a site's trainers."}
    cur = rep_cur or "GBP"
    return {**result, "status": "ok", "business_area": q["ba"], "filters": q["filters"],
            "coverage_pct": round(q["coverage"] * 100, 1), "levers": vars(q["levers"]),
            "currency": cur, "symbol": CURRENCY_SYMBOLS.get(cur, ""), "comparison": comparison, "excluded": excluded,
            "from_week": monday(today).isoformat(), "read_only": True}


# ---------------------------------------------------------------------------
# Apply (an edit: plans return to Draft)
# ---------------------------------------------------------------------------

def _parse_apply(db: Db, payload: dict) -> tuple[str, list[dict]]:
    ba = text(payload.get("business_area") or payload.get("ba"))
    if not ba:
        raise HTTPException(422, "business_area is required")
    raw = payload.get("plans")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_PLANS:
        raise HTTPException(422, f"plans must be a list of 1 to {MAX_PLANS} plans")
    errors: list[str] = []
    this_w = monday(engine.TODAY())
    out = []
    seen: set[int] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"plans[{i}] must be an object")
            continue
        plan = get_plan(db, item.get("plan_id"))
        if plan["id"] in seen:
            errors.append(f"plan {plan['id']} is listed twice")
            continue
        seen.add(plan["id"])
        if str(plan.get("business_area") or "").strip().lower() != ba.lower():
            errors.append(f"plan {plan['id']} is not in business area {ba}")
            continue
        if plan["status"] == "history":
            raise HTTPException(409, f"Plan {plan['plan_name']} is locked (history).")
        classes = []
        for j, c in enumerate((item.get("classes") or [])):
            if not isinstance(c, dict):
                errors.append(f"plans[{i}].classes[{j}] must be an object")
                continue
            start = to_date(c.get("start_date")) or to_date(c.get("start_week"))
            n = to_float(c.get("starters"))
            if not start or start < this_w:
                errors.append(f"plans[{i}].classes[{j}]: start_date must be a date from this week on")
            elif n is None or isinstance(c.get("starters"), bool) or int(n) != n or not 1 <= n <= 1000:
                errors.append(f"plans[{i}].classes[{j}]: starters must be a whole number between 1 and 1000")
            else:
                classes.append({"start": start, "starters": int(n)})
        if len(classes) > 100:
            errors.append(f"plans[{i}]: at most 100 classes")
        overtime = []
        for j, o in enumerate((item.get("overtime") or [])):
            w = to_date(o.get("week")) if isinstance(o, dict) else None
            h = to_float(o.get("hours")) if isinstance(o, dict) else None
            if not w or w != monday(w) or w < this_w:
                errors.append(f"plans[{i}].overtime[{j}]: week must be a Monday from this week on")
            elif h is None or not 0 < h <= 100000:
                errors.append(f"plans[{i}].overtime[{j}]: hours must be between 0 and 100,000")
            elif not to_date(plan.get("start_week")) or not (to_date(plan["start_week"]) <= w <= to_date(plan["end_week"])):
                errors.append(f"plans[{i}].overtime[{j}]: {w.isoformat()} is outside the plan")
            else:
                overtime.append({"week": w.isoformat(), "hours": h})
        tw = to_float(item.get("training_weeks"), 4)
        nw = to_float(item.get("nesting_weeks"), 2)
        if tw is None or nw is None or not 0 <= tw <= 52 or not 0 <= nw <= 52:
            errors.append(f"plans[{i}]: training_weeks and nesting_weeks must be between 0 and 52")
            continue
        out.append({"plan": plan, "classes": classes, "overtime": overtime, "tw": int(tw), "nw": int(nw)})
    if errors:
        raise HTTPException(422, "; ".join(errors[:20])[:2000])
    return ba, out


@router.post("/api/planning/optimiser/apply")
def apply(payload: dict = Body(...), db: Db = Depends(get_db), _=Depends(planner)) -> dict:
    """Write the recommended classes as tentative classes (and, with apply_overtime, the
    recommended overtime hours on top of each week's planned overtime). Agency and loans
    have no input row and stay recommendations."""
    ba, items = _parse_apply(db, payload)
    denied = [it["plan"]["plan_name"] for it in items if not _can_write_plan(db, it["plan"]["id"])]
    if denied:
        raise HTTPException(403, f"You need planner rights for every plan you apply to: {', '.join(denied)[:500]}")
    from ..domain import auto_dates

    with_ot = bool(payload.get("apply_overtime"))
    actor = _actor_name(db)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    report = []
    for it in items:
        plan, pid = it["plan"], it["plan"]["id"]
        before_status = _approval(db, pid).get("status") or "draft"
        changed = False
        added_refs = []
        if it["classes"]:
            classes = load_table(db, pid, "nh_classes")
            classes = classes if isinstance(classes, list) else []
            before = copy.deepcopy(classes)
            for c in it["classes"]:
                ref = _next_class_ref(classes, pid)
                classes.append(auto_dates({
                    "class_reference": ref, "source_system_id": "ba-optimiser", "emp_type": "full-time",
                    "status": "tentative", "class_type": "ramp-up", "class_level": "new-agent", "grads_needed": c["starters"],
                    "billable_hc": 0, "training_weeks": it["tw"], "nesting_weeks": it["nw"], "induction_start": "",
                    "training_start": c["start"].isoformat(), "training_end": "", "nesting_start": "", "nesting_end": "",
                    "production_start": "", "created_by": actor, "created_by_id": db.user_id, "created_ts": now}))
                added_refs.append(ref)
            save_table(db, pid, "nh_classes", classes)
            db.activity(f"applied business-area optimiser ({len(it['classes'])} tentative class"
                        f"{'es' if len(it['classes']) != 1 else ''})", "newhire", pid,
                        {"diff": row_changes(before, classes, "classes")})
            changed = True
        ot_changes: list[dict] = []
        if with_ot and it["overtime"]:
            current = load_table(db, pid, "input_fw")
            ov = (current.get("Overtime Hours (#)") or {}) if isinstance(current, dict) else {}
            cells = {("Overtime Hours (#)", o["week"]): round((to_float(ov.get(o["week"]), 0.0) or 0.0) + o["hours"], 1)
                     for o in it["overtime"]}
            ot_changes = _apply_overrides(db, pid, "fw", cells)
            if ot_changes:
                db.activity(f"edited Forecast & Workload grid ({len(ot_changes)} overtime cell"
                            f"{'s' if len(ot_changes) != 1 else ''}, business-area optimiser)", "grid", pid,
                            {"table": "fw", "count": len(ot_changes), "grain": "week", "changes": ot_changes[:200]})
                changed = True
        if changed:
            _reopen_if_signed_off(db, pid, "business-area optimiser applied")
        report.append({"plan_id": pid, "plan_name": plan["plan_name"], "classes_added": added_refs,
                       "overtime_weeks_changed": [c["week"] for c in ot_changes], "status_before": before_status,
                       "status_after": _approval(db, pid).get("status") or "draft"})
    return {"status": "saved", "business_area": ba, "plans": report,
            "not_applied": ["agency FTE (no input row: arrange with your agency)",
                            "cross-skill loans (no input row: agree them with the teams)"]
                           + ([] if with_ot else ["overtime (not selected)"])}
