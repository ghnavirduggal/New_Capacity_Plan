"""Business-area cost optimiser API: the cheapest mix of hiring, overtime, agency and
cross-skill lending across the current plans of one business area.

* ``POST /api/planning/optimiser/run`` is analysis only: it reads the plans of record
  (no personal what-ifs), writes nothing and never changes a plan's approval state.
  Costs are shown only to planners and admins of the business area (403 otherwise).
* ``POST /api/planning/optimiser/apply`` writes the recommended classes as tentative
  new-hire classes (and, if asked, the recommended overtime into each plan's "Overtime
  Hours (#)" input row). That is an edit: it needs planner rights in every plan touched
  and sends submitted / approved plans back to Draft. Each plan carries the ``version``
  the run saw; a plan that changed since (another Apply included) is refused with 409,
  so one run can be applied once.

Run loads everything it needs in one short database transaction, returns the
connection to the pool and only then solves (the solve holds no connection), within
an overall time budget of ``time_limit_s`` plus a fixed allowance for loading.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import hashlib
import json
import logging
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from ..api_route import GuardedRoute
from ..scope import name_key, same_name, scope_norm
from ..calc import engine
from ..calc.cost import CURRENCY_SYMBOLS, CostConfig, close_gap, nearest_priced, rates
from ..calc.lending import lending_group
from ..calc.loader import load_inputs, read_ahead
from ..calc.supply_model import MAX_CLASS_SIZE
from ..calc.optimiser import ClassOption, Levers, PlanModel, Pool, TooLarge, as_dict, optimise
from ..calc.util import monday, to_date, to_float, week_name, week_shift
from ..db import Db, get_db, session
from ..history import row_changes
from ..security import ROLE_PLANNER, ROLE_VIEWER, Principal, require_role
from ..store import get_plan, list_plans, load_table, save_table, text
from ..calc.cache import Busy, TooMany
from .cost import can_see_costs
from .planning import (_actor_name, _plan_class_defaults, _apply_overrides, _approval, _can_write_plan, _hiring_context, _next_class_ref,
                       _reopen_if_signed_off, _solve_hiring_plan, left_out)

router = APIRouter(route_class=GuardedRoute)
planner = require_role(ROLE_PLANNER)
log = logging.getLogger("capacity.optimiser")

MAX_PLANS = 40
DEFAULT_EFFICIENCY = 0.85
DEFAULT_MAX_LEND = 0.6
LOAD_ALLOWANCE_S = 10.0     # loading the plans counts against time_limit_s + this
_RUNNING: set[str] = set()  # one run in flight per person (this API process)
_RUNNING_LOCK = threading.Lock()


def _frac(v: Any, default: float) -> float:
    """A fraction from a setting stored as 0.85 or typed as 85."""
    f = to_float(v)
    if f is None:
        return default
    if f > 1.0:
        f /= 100.0
    return min(max(f, 0.0), 1.0)


def _scope_of(p: dict) -> str:
    return scope_norm(f"{p.get('business_area') or ''}|{p.get('sub_business_area') or ''}|{p.get('channel') or ''}")


def _levers(raw: Any) -> Levers:
    if raw is None:
        return Levers()
    if not isinstance(raw, dict):
        raise HTTPException(422, "levers must be an object of hiring / overtime / agency / lending: true|false")
    unknown = set(raw) - {"hiring", "overtime", "agency", "lending"}
    if unknown:
        raise HTTPException(422, f"Unknown levers: {', '.join(sorted(map(str, unknown)))[:200]}")
    bad = sorted(str(k) for k, v in raw.items() if not isinstance(v, bool))
    if bad:
        raise HTTPException(422, f"levers must be true or false (not text or numbers): {', '.join(bad)[:200]}")
    return Levers(**raw)


def _parse_run(payload: dict) -> dict:
    errors: list[str] = []
    ba = text(payload.get("business_area") or payload.get("ba"))
    if not ba:
        errors.append("business_area is required")
    raw_cov, raw_tl = payload.get("coverage_pct"), payload.get("time_limit_s")
    cov = 100.0 if raw_cov in (None, "") else to_float(raw_cov)
    if cov is None or isinstance(raw_cov, bool) or not 50.0 <= cov <= 100.0:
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
    tl = 5.0 if raw_tl in (None, "") else to_float(raw_tl)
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
    cross_site = payload.get("allow_cross_site_lending", False)
    if not isinstance(cross_site, bool):
        errors.append("allow_cross_site_lending must be true or false")
        cross_site = False
    raw_lc = payload.get("loan_cost_per_fte_week")
    loan_cost = 0.0 if raw_lc in (None, "") else to_float(raw_lc)
    if loan_cost is None or isinstance(raw_lc, bool) or not 0 <= loan_cost <= 1e6:
        errors.append("loan_cost_per_fte_week must be a number between 0 and 1,000,000 (reporting currency)")
        loan_cost = 0.0
    if errors:
        raise HTTPException(422, "; ".join(errors))
    filters = {k: text(payload.get(k)) or None for k in ("sub_business_area", "channel", "site")}
    return {"ba": ba, "coverage": cov / 100.0, "levers": levers, "penalty": penalty, "time_limit": tl,
            "policy": policy, "filters": filters, "cross_site": cross_site, "loan_cost": float(loan_cost)}


def plan_lending(plan: dict, s_now: dict, policy: dict | None = None) -> dict:
    """A team's lending rules (max_lend, efficiency, locked): the policy's where given, else its Settings."""
    policy = policy or {}
    names = policy["lock_critical_teams"] if isinstance(policy.get("lock_critical_teams"), list) else s_now.get("lock_critical_teams")
    locked = {scope_norm(x) for x in (names or []) if str(x).strip()}

    def share(key: str, default: float) -> float:
        return _frac(policy[key] if policy.get(key) not in (None, "") else s_now.get(key), default)
    return {"max_lend": share("max_lend_pct", DEFAULT_MAX_LEND), "efficiency": share("cross_skill_efficiency_pct", DEFAULT_EFFICIENCY),
            "locked": _scope_of(plan) in locked or str(plan["plan_name"]).strip().lower() in locked}


def _plan_model(db: Db, plan: dict, req_cov: float, policy: dict, today: dt.date,
                cross_site: bool = False) -> tuple[PlanModel | None, dict]:
    """The optimiser's view of one plan, plus what the response needs about it."""
    meta: dict[str, Any] = {"plan_id": plan["id"], "plan_name": plan["plan_name"], "sub_business_area": plan["sub_business_area"],
                            "channel": plan["channel"], "site": plan["site"]}
    inputs = load_inputs(db, plan, with_cost=True)
    cfg: CostConfig = inputs.cost
    hc = _hiring_context(inputs, None, no_buffer=True)
    if not hc["weeks"]:
        return None, {**meta, "excluded": "No requirement in this plan yet."}
    this_w = hc["today_w"]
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
    req, sup, ot_planned, avail = hc["req"], hc["sup"], hc["ot_hours"], hc.get("avail") or {}
    gap, spare, ot_cap, ot_cost, ag_cost, ag_why, ot_why = {}, {}, {}, {}, {}, {}, {}
    for w in weeks:
        g = max(req_cov * req.get(w, 0.0) - sup.get(w, 0.0), 0.0)
        gap[w] = g if g > 0.005 else 0.0
        spare[w] = max(sup.get(w, 0.0) - req.get(w, 0.0), 0.0)
        # The same overtime cap as close-the-gap: total overtime (planned + extra) within
        # the max % of contracted (non-overtime) hours.
        planned_h = max(ot_planned.get(w, 0.0), 0.0)
        # Worked hours per FTE this week (closed holidays excluded, review RB5-9).
        wh = avail.get(w) or ft
        contracted_h = max(sup.get(w, 0.0) * wh - planned_h, 0.0)
        ot_cap[w] = max(rt[w].max_ot_pct / 100.0 * contracted_h - planned_h, 0.0) / wh
        # Why the cap is 0, recorded where it is worked out (RB12-13: every zero cap said
        # "already used by planned overtime", also for a team with no supply or a 0 % setting).
        if sup.get(w, 0.0) <= 0:
            ot_why[w] = "overtime cap (no supply to work overtime)"
        elif rt[w].max_ot_pct <= 0:
            ot_why[w] = "overtime cap (max overtime % is 0, Settings › Cost)"
        else:
            ot_why[w] = "overtime cap (max overtime % already used by planned overtime)"
        ot_cost[w] = wh * rt[w].overtime_hourly * fx if rt[w].overtime_hourly is not None else None
        ag_from = this_w + dt.timedelta(weeks=rt[w].agency_lead_weeks)
        if rt[w].agency_hourly is None:
            ag_cost[w], ag_why[w] = None, "no agency rate (Settings › Cost)"
        elif dt.date.fromisoformat(w) < ag_from:
            ag_cost[w], ag_why[w] = None, "agency lead time"
        else:
            ag_cost[w] = wh * rt[w].agency_hourly * fx
    meta["_agency_rate"] = any(rt[w].agency_hourly is not None for w in weeks)   # captive tenants set none
    salary, filled = nearest_priced(rt, weeks)
    weekly = {w: v * fx for w, v in salary.items()}
    meta["salary_filled_weeks"] = filled
    limits, tw, nw, lead = hc["limits"], hc["tw"], hc["nw"], hc["lead"]
    soonest = this_w
    while limits.start_date(soonest) < today:
        soonest += dt.timedelta(weeks=1)
    earliest = soonest + dt.timedelta(weeks=limits.recruit_lead_weeks)
    last = dt.date.fromisoformat(weeks[-1])
    options: list[ClassOption] = []
    blackout_weeks: list[str] = []
    s = earliest
    while limits.max_size != 0 and s + dt.timedelta(weeks=lead) <= last:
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
            w_s = weekly.get(s.isoformat(), (rs.weekly or 0.0) * fx)
            options.append(ClassOption(
                week=s.isoformat(), start_date=sd.isoformat(), production_week=(s + dt.timedelta(weeks=lead)).isoformat(),
                coef=coef, train_weeks=[(s + dt.timedelta(weeks=k)).isoformat() for k in range(tw)],
                per_hire=rs.per_hire * fx, trainee_pay=(tw + tp_train * nw) * w_s,
                # Production pay from graduates paid in production (RB11-5): coef is OUTPUT, which
                # also counts nesting weeks (paid in trainee_pay) and leaves out the SDA ramp.
                production_pay=sum(hc["paid"](s, s + dt.timedelta(weeks=lead), dt.date.fromisoformat(w)) * weekly[w]
                                   for w in coef if dt.date.fromisoformat(w) >= s + dt.timedelta(weeks=lead)),
                graduates_per_starter=tp_train * tp_nest))
        s += dt.timedelta(weeks=1)
    s_now = hc["settings_now"]
    group, group_label = lending_group(plan, s_now, cross_site)
    model = PlanModel(
        plan_id=int(plan["id"]), name=plan["plan_name"], weeks=weeks, gap=gap, spare=spare, ft_hours=ft,
        avail_hours={w: avail.get(w) or ft for w in weeks},
        ot_cap_fte=ot_cap, ot_cost_fte=ot_cost, agency_cost_fte=ag_cost, agency_why=ag_why, ot_why=ot_why, options=options,
        min_size=limits.min_size, max_size=MAX_CLASS_SIZE if limits.max_size is None else limits.max_size, min_gap_weeks=limits.min_gap_weeks,
        existing_starts=[week_name(e.start, limits.shift).isoformat() for e in hc["existing"]],
        hire_from_week=None if limits.max_size == 0 else (earliest + dt.timedelta(weeks=lead)).isoformat(),
        hire_why_late="maximum class size" if limits.max_size == 0 else "recruiting lead time" if limits.recruit_lead_weeks else "training and nesting lead time",
        blackout_weeks=blackout_weeks, pool=name_key(plan.get("site")) or f"plan:{plan['id']}",
        group=group, **plan_lending(plan, s_now, policy))
    meta.update({"training_weeks": tw, "nesting_weeks": nw, "limits": limits.as_dict(), "levers": as_dict(model),
                 "group_label": group_label,
                 "_hc": hc, "_inputs": inputs, "_limits": limits, "_existing": hc["existing"], "_fx": fx})
    return model, meta


def _baseline(meta: dict, model: PlanModel, req_cov: float, levers: Levers, today: dt.date,
              penalty: float | None = None) -> dict:
    """Plan-by-plan close-the-gap (its "blend", the cheapest per-plan mix) for comparison,
    with the same coverage target and levers (no lending: close-the-gap has none). With a
    priced penalty (reporting currency per unmet FTE-week) the blend may also leave a week
    short when every lever costs more, exactly as the optimiser may (like for like)."""
    inputs, hc, fx = meta["_inputs"], meta["_hc"], meta["_fx"]
    cfg: CostConfig = inputs.cost
    if levers.hiring:
        h = _solve_hiring_plan(inputs, {"buffer_pct": (req_cov - 1.0) * 100.0})
        solved = {"shortfall": h["shortfall"], "added": h["out"]["added"], "added_paid": h["out"].get("added_paid"),
                  "residual": h["residual"],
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

    local_penalty = None if penalty is None else (penalty / fx if fx else None)
    out = close_gap(CostConfig(settings_for, as_of=cfg.as_of), hc["weeks"], {w: v * req_cov for w, v in hc["req"].items()},
                    hc["sup"], model.ft_hours, today - dt.timedelta(days=week_shift(inputs.plan)), solved, hc["tw"], hc["nw"], hc["ot_hours"],
                    unmet_penalty=local_penalty, avail_hours=hc.get("avail"))
    if out.get("status") == "no_gap":
        return {"cost": 0.0, "uncovered_fte_weeks": 0.0, "status": "no_gap"}
    blend = next((o for o in out.get("options") or [] if o["key"] == "blend"), None)
    if not blend:
        return {"cost": None, "uncovered_fte_weeks": None, "status": out.get("status")}
    return {"cost": round((blend["cost"] or 0.0) * fx, 2), "uncovered_fte_weeks": blend["fte_weeks_uncovered"],
            "status": "ok", "parts": {k: {"fte_weeks": v["fte_weeks"], "cost": round(v["cost"] * fx, 2)}
                                      for k, v in blend["detail"]["parts"].items()}}


def _plan_versions(db: Db, ids: list[int]) -> dict[int, str]:
    """A token per plan that changes whenever the plan or one of its inputs changes
    (classes, roster, typed inputs such as overtime): Apply refuses a stale run."""
    if not ids:
        return {}
    rows = db.all(
        "SELECT p.id, p.updated_at::text AS pu,"
        " (SELECT max(t.updated_at)::text || '/' || count(*)::text FROM app.plan_tables t"
        "   WHERE t.plan_id = p.id AND (t.name IN ('nh_classes', 'emp') OR t.name LIKE 'input\\_%%')) AS tu"
        " FROM app.plans p WHERE p.id = ANY(%s)", ([int(i) for i in ids],))
    return {int(r["id"]): hashlib.sha256(f"{r['pu']}|{r['tu']}".encode()).hexdigest()[:16] for r in rows}


def _site_load(db: Db, sites: list[str], frm: dt.date, to: dt.date) -> dict[str, tuple[dict[str, float], dict[str, int]]]:
    """Trainees and classes in training per site and week, over EVERY current plan at the
    site (all business areas; app.site_training_load returns counts only)."""
    if not sites:
        return {}
    out: dict[str, tuple[dict[str, float], dict[str, int]]] = {}
    for r in db.all("SELECT site_key, week_start, trainees, classes FROM app.site_training_load(%s, %s, %s)",
                    (sites, frm, to)):
        t, c = out.setdefault(r["site_key"], ({}, {}))
        k = r["week_start"].isoformat()
        t[k] = float(r["trainees"] or 0.0)
        c[k] = int(r["classes"] or 0)
    return out


def _load(db: Db, q: dict, today: dt.date) -> dict:
    """Everything the solve needs, read in one transaction (the connection is returned
    before solving)."""
    if not can_see_costs(db, q["ba"]):
        raise HTTPException(403, "The optimiser shows costs: it is open to planners and admins of this business area only.")
    plans = list_plans(db, ba=q["ba"], sba=q["filters"]["sub_business_area"], channel=q["filters"]["channel"],
                       site=q["filters"]["site"], status="current")
    if not plans:
        return {"status": "no_plans", "reason": "No current plans match these filters."}
    if len(plans) > MAX_PLANS:
        raise HTTPException(422, f"{len(plans)} plans match: narrow the filters to at most {MAX_PLANS} plans.")
    models: list[PlanModel] = []
    metas: dict[int, dict] = {}
    excluded = []
    read_ahead(db, plans)
    for p in sorted(plans, key=lambda x: (x["plan_name"], x["id"])):
        try:
            m, meta = _plan_model(db, p, q["coverage"], q["policy"], today, q["cross_site"])
        except (HTTPException, Busy, TooMany):
            raise
        except Exception as exc:  # a broken plan must not take the optimiser down
            log.warning("optimiser: plan %s could not be prepared", p.get("id"), exc_info=True)
            m, meta = None, left_out(p, exc)
        if m is None:
            excluded.append({k: v for k, v in meta.items() if not k.startswith("_")})
            continue
        models.append(m)
        metas[m.plan_id] = meta
    if not models:
        return {"status": "no_plans", "reason": "None of the matching plans can be priced.", "excluded": excluded}
    # Site training pools: the tightest limit among the plans at the site; classes already
    # planned by every plan at the site (any business area, filtered out or not) count.
    pools: dict[str, Pool] = {}
    for m in models:
        lim = metas[m.plan_id]["_limits"]
        pool = pools.setdefault(m.pool, Pool(m.pool))
        for cap, name in ((lim.max_trainees, "trainer capacity"), (lim.seats, "classroom seats")):
            if cap is not None and (pool.max_trainees is None or cap < pool.max_trainees):
                pool.max_trainees, pool.trainee_limit_name = cap, name
        if lim.max_classes is not None and (pool.max_classes is None or lim.max_classes < pool.max_classes):
            pool.max_classes = lim.max_classes
    sites = sorted({k for k in pools if not k.startswith("plan:")})
    last = max(dt.date.fromisoformat(m.weeks[-1]) for m in models)
    load = _site_load(db, sites, monday(today) - dt.timedelta(weeks=1), last + dt.timedelta(weeks=1))
    for m in models:
        pool = pools[m.pool]
        if m.pool.startswith("plan:"):   # no site: the plan's own classes only
            for ex in metas[m.plan_id]["_existing"]:
                for t in ex.train_weeks:
                    k = t.isoformat()
                    pool.existing_trainees[k] = pool.existing_trainees.get(k, 0.0) + ex.size
                    pool.existing_classes[k] = pool.existing_classes.get(k, 0) + 1
        elif not pool.existing_trainees and m.pool in load:
            pool.existing_trainees, pool.existing_classes = dict(load[m.pool][0]), dict(load[m.pool][1])
    versions = _plan_versions(db, [m.plan_id for m in models])
    for m in models:
        meta = metas[m.plan_id]
        meta["approval_status"] = _approval(db, m.plan_id).get("status") or "draft"
        meta["can_apply"] = _can_write_plan(db, m.plan_id)
        meta["version"] = versions.get(m.plan_id, "")
    return {"status": "ok", "models": models, "metas": metas, "pools": pools, "excluded": excluded,
            "rep_cur": metas[models[0].plan_id]["_inputs"].cost.reporting_currency(),
            "versions": versions}


def _comparison(q: dict, summary: dict, base_total: float, base_uncovered: float, base_ok: bool) -> dict:
    """Optimiser vs plan by plan on the same footing.

    Priced unmet mode: both sides may leave weeks short at the same penalty, and both
    totals include penalty x unmet FTE-weeks. Cover-where-possible mode: the totals are
    lever costs; when the two cover different FTE-weeks the saving is not like for like
    and is reported as None with a note."""
    total = summary["total_cost"]
    unmet = summary["unmet_fte_weeks"]
    out: dict[str, Any] = {
        "plan_by_plan_cost": round(base_total, 2) if base_ok else None,
        "plan_by_plan_uncovered_fte_weeks": round(base_uncovered, 2) if base_ok else None,
        "optimiser_cost": total, "optimiser_uncovered_fte_weeks": unmet,
        "unmet_mode": "priced" if q["penalty"] is not None else "cover_all",
        "saving": None, "saving_note": None, "like_for_like": False,
        "method": ("Sum over plans of close-the-gap's blend (its cheapest mix per plan) with the same coverage target and "
                   "levers; close-the-gap cannot lend between teams or share a site's trainers.")}
    if not base_ok:
        out["saving_note"] = "Plan-by-plan cost unavailable for at least one plan."
        return out
    if q["penalty"] is not None:
        pen = float(q["penalty"])
        opt_all = total + pen * unmet
        base_all = base_total + pen * base_uncovered
        out.update({"optimiser_cost_incl_unmet": round(opt_all, 2), "plan_by_plan_cost_incl_unmet": round(base_all, 2),
                    "saving": round(base_all - opt_all, 2), "like_for_like": True,
                    "method": out["method"] + " Priced mode: both sides may leave a week short when that is cheaper "
                              "than every lever, and both totals include the cost of unmet FTE-weeks."})
        return out
    diff = round(unmet - base_uncovered, 2)
    if abs(diff) <= 0.05:
        out.update({"saving": round(base_total - total, 2), "like_for_like": True})
    elif diff > 0:
        out["saving_note"] = (f"Not comparable: the optimiser leaves {diff:,.1f} more FTE-weeks unmet than plan by plan. "
                              "Price unmet FTE-weeks to compare the two.")
    else:
        out["saving_note"] = (f"Not comparable: the optimiser covers {-diff:,.1f} more FTE-weeks than plan by plan "
                              f"(extra cost {total - base_total:,.0f}).")
    return out


@router.post("/api/planning/optimiser/run")
def run(request: Request, payload: dict = Body(...), principal: Principal = Depends(require_role(ROLE_VIEWER))) -> dict:
    """Cheapest mix of levers across the business area's current plans. Read-only."""
    t0 = time.perf_counter()
    q = _parse_run(payload)
    pool = request.app.state.pool
    if pool is None:
        raise HTTPException(503, "Database is not configured")
    who = f"{principal.tenant_key}|{principal.issuer}|{principal.subject}"
    with _RUNNING_LOCK:
        if who in _RUNNING:
            raise HTTPException(429, "The optimiser is already running for you: wait for it to finish.")
        _RUNNING.add(who)
    try:
        return _run(pool, principal, q, t0)
    finally:
        with _RUNNING_LOCK:
            _RUNNING.discard(who)


def _run(pool: Any, principal: Principal, q: dict, t0: float) -> dict:
    today = engine.TODAY()
    # 1. Read (one short transaction; the connection goes back to the pool afterwards).
    with session(pool, principal) as db:
        loaded = _load(db, q, today)
    if loaded["status"] != "ok":
        return loaded
    models, metas, pools = loaded["models"], loaded["metas"], loaded["pools"]
    # No agency rate on any plan (a captive operation, RD9-5): agency is not a lever at all.
    offered = any(m["_agency_rate"] for m in metas.values())
    levers = q["levers"] if offered else dataclasses.replace(q["levers"], agency=False, agency_offered=False)
    load_s = time.perf_counter() - t0
    deadline = t0 + q["time_limit"] + LOAD_ALLOWANCE_S
    # 2. Plan-by-plan close-the-gap for comparison (no database).
    base_total, base_uncovered, base_ok = 0.0, 0.0, True
    for m in models:
        meta = metas[m.plan_id]
        try:
            b = _baseline(meta, m, q["coverage"], levers, today, q["penalty"])
        except Exception:
            log.warning("optimiser: baseline for plan %s failed", m.plan_id, exc_info=True)
            b = {"cost": None, "uncovered_fte_weeks": None, "status": "failed"}
        meta["baseline"] = b
        if b["cost"] is None:
            base_ok = False
        else:
            base_total += b["cost"]
            base_uncovered += b["uncovered_fte_weeks"] or 0.0
    # 3. Solve within what is left of the budget (no database).
    try:
        result = optimise(models, pools, levers, unmet_penalty=q["penalty"], time_limit=q["time_limit"],
                          loan_cost=q["loan_cost"], deadline=deadline)
    except TooLarge as e:
        raise HTTPException(422, str(e)) from e
    if result.get("status") != "ok":
        raise HTTPException(500, "The optimiser could not find a solution.")
    result["solver"]["load_s"] = round(load_s, 3)
    result["solver"]["total_s"] = round(time.perf_counter() - t0, 3)
    for po in result["plans"]:
        meta = metas[po["plan_id"]]
        po.update({k: v for k, v in meta.items() if not k.startswith("_")})
    comparison = _comparison(q, result["summary"], base_total, base_uncovered, base_ok)
    cur = loaded["rep_cur"] or "GBP"
    run_id = hashlib.sha256(json.dumps({"v": loaded["versions"], "q": {
        "ba": q["ba"], "filters": q["filters"], "coverage": q["coverage"], "levers": vars(levers),
        "penalty": q["penalty"], "cross_site": q["cross_site"], "loan_cost": q["loan_cost"]}},
        sort_keys=True, default=str).encode()).hexdigest()[:24]
    return {**result, "status": "ok", "run_id": run_id, "business_area": q["ba"], "filters": q["filters"],
            "coverage_pct": round(q["coverage"] * 100, 1), "levers": vars(levers),
            "allow_cross_site_lending": q["cross_site"], "loan_cost_per_fte_week": q["loan_cost"],
            "currency": cur, "symbol": CURRENCY_SYMBOLS.get(cur, ""), "comparison": comparison,
            "excluded": loaded["excluded"], "from_week": min(m.weeks[0] for m in models),
            "week_start": metas[models[0].plan_id]["_inputs"].plan.get("week_start") or 0, "read_only": True,
            # No agency rate on any plan: the page leaves agency out instead of showing zeros.
            "agency_offered": offered}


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
    out = []
    seen: set[int] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"plans[{i}] must be an object")
            continue
        bad = [k for k in ("classes", "overtime") if not isinstance(item.get(k) or [], list)]
        if bad:
            errors.append(f"plans[{i}]: {' and '.join(bad)} must be a list")
            continue
        plan = get_plan(db, item.get("plan_id"))
        if plan["id"] in seen:
            errors.append(f"plan {plan['id']} is listed twice")
            continue
        seen.add(plan["id"])
        if not same_name(plan.get("business_area"), ba):
            errors.append(f"plan {plan['id']} is not in business area {ba}")
            continue
        if plan["status"] == "history":
            raise HTTPException(409, f"Plan {plan['plan_name']} is locked (history).")
        shift = week_shift(plan)
        this_w = week_name(engine.TODAY(), shift)
        classes = []
        for j, c in enumerate((item.get("classes") or [])):
            if not isinstance(c, dict):
                errors.append(f"plans[{i}].classes[{j}] must be an object")
                continue
            week = to_date(c.get("start_week"))
            start = to_date(c.get("start_date")) or (week and week + dt.timedelta(days=shift))
            n = to_float(c.get("starters"))
            if not start or week_name(start, shift) < this_w:
                errors.append(f"plans[{i}].classes[{j}]: start_date must be a date from this week on")
            elif n is None or isinstance(c.get("starters"), bool) or int(n) != n or n < 1:
                errors.append(f"{plan['plan_name']}, class starting {start.isoformat()}: starters must be a whole number "
                              "of 1 or more")
            elif n > MAX_CLASS_SIZE:
                errors.append(f"{plan['plan_name']}, class starting {start.isoformat()}: {int(n):,} starters is more than "
                              f"one class can take ({MAX_CLASS_SIZE:,}); split it into classes of at most "
                              f"{MAX_CLASS_SIZE:,} (run the optimiser again to get them split)")
            else:
                classes.append({"start": start, "starters": int(n)})
        if len(classes) > 100:
            errors.append(f"plans[{i}]: at most 100 classes")
        overtime = []
        weeks: set[dt.date] = set()
        for j, o in enumerate((item.get("overtime") or [])):
            w = to_date(o.get("week")) if isinstance(o, dict) else None
            h = to_float(o.get("hours")) if isinstance(o, dict) else None
            if not w or w != monday(w) or w < this_w:
                errors.append(f"plans[{i}].overtime[{j}]: week must be a Monday from this week on")
            elif w in weeks:      # only the last one used to be written
                errors.append(f"plans[{i}].overtime[{j}]: week {w.isoformat()} is listed twice")
            elif h is None or not 0 < h <= 100000:
                errors.append(f"plans[{i}].overtime[{j}]: hours must be between 0 and 100,000")
            elif not to_date(plan.get("start_week")) or not (to_date(plan["start_week"]) <= w <= to_date(plan["end_week"])):
                errors.append(f"plans[{i}].overtime[{j}]: {w.isoformat()} is outside the plan")
            else:
                weeks.add(w)
                overtime.append({"week": w.isoformat(), "hours": h})
        version = item.get("version")
        if not isinstance(version, str) or not version:
            errors.append(f"plans[{i}]: version is required (run the optimiser again and apply its result)")
            continue
        # Training / nesting weeks come from the plan's settings, as the optimiser used them
        # (not from the request).
        tw, nw = _plan_class_defaults(db, plan)
        out.append({"plan": plan, "classes": classes, "overtime": overtime, "tw": tw, "nw": nw, "version": version})
    if errors:
        raise HTTPException(422, "; ".join(errors[:20])[:2000])
    return ba, out


@router.post("/api/planning/optimiser/apply")
def apply(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """Write the recommended classes as tentative classes (and, with apply_overtime, the
    recommended overtime hours on top of each week's planned overtime). Agency and loans
    have no input row and stay recommendations."""
    ba, items = _parse_apply(db, payload)
    denied = [it["plan"]["plan_name"] for it in items if not _can_write_plan(db, it["plan"]["id"])]
    if denied:
        raise HTTPException(403, f"You need planner rights for every plan you apply to: {', '.join(denied)[:500]}")
    from ..domain import auto_dates

    if not isinstance(payload.get("apply_overtime", False), bool):
        raise HTTPException(422, "apply_overtime must be true or false")
    with_ot = bool(payload.get("apply_overtime"))
    if not any(it["classes"] or (with_ot and it["overtime"]) for it in items):
        raise HTTPException(422, "Nothing to apply: no classes, and overtime is not selected.")
    # One run, one Apply: lock the plans (in one order, so two Applies cannot
    # block each other), then refuse if any changed since the run.
    db.all("SELECT id FROM app.plans WHERE id = ANY(%s) ORDER BY id FOR UPDATE", ([it["plan"]["id"] for it in items],))
    now_v = _plan_versions(db, [it["plan"]["id"] for it in items])
    stale = [it["plan"]["plan_name"] for it in items if now_v.get(it["plan"]["id"]) != it["version"]]
    if stale:
        raise HTTPException(409, "These plans changed since the optimiser ran (or the result was already applied): "
                                 f"{', '.join(stale)[:500]}. Run the optimiser again before applying.")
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
                ref = _next_class_ref(db, classes, pid)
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
            ot_changes = _apply_overrides(db, plan, "fw", cells)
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
