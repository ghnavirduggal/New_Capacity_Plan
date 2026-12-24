"""Business-area cost optimiser: the cheapest mix of levers across a portfolio of plans.

Close-the-gap (``calc/cost.py``) prices hiring, overtime and agency plan by plan. This
module solves the whole business area at once as one mixed-integer programme (HiGHS via
``scipy.optimize.milp``), so it can also lend spare people between compatible teams and
share a site's trainers and classrooms between plans.

Decisions, per plan and week (all costs converted to the reporting currency):

    x[p,s]   starters in new-hire classes starting in week s           (integer)
    n[p,s]   number of classes starting in week s                       (integer)
    o[p,w]   overtime FTE in week w (hours = FTE x FT weekly hours)     0 <= o <= cap
    g[p,w]   agency FTE in week w (only from the agency lead time on)   g >= 0
    l[d,q,w] FTE lent by team d to compatible team q in week w          l >= 0
    u[p,w]   FTE-weeks left uncovered (priced, so they are reported)    u >= 0

Coverage, for every plan and week with a gap (gap = coverage target x required - supply):

    sum_s coef[p,s,w] x[p,s] + o[p,w] + g[p,w] + eff[q] sum_d l[d,p,w] + u[p,w] >= gap[p,w]

``coef[p,s,w]`` is the share of a class's starters in production in week w: training
and nesting throughput, attrition from production on (flat or tenure bands) and the
ramp-up share, exactly as the plan engine counts them. A hire therefore persists into
later weeks and erodes; the class's cost covers the cost per hire (drop-outs included),
trainee pay through training and nesting, and production salary to the end of the
plan, the same way close-the-gap prices a class.

Other constraints:

    lending   sum_q l[d,q,w] <= Max Lend % x spare[d,w]   (spare = supply - required,
              never from Locked Critical Teams; only between teams in the same
              cross-skill group); the receiver gets Cross-Skill Efficiency % of each FTE
    classes   min size x n <= x <= max size x n;  at most one class start per
              ``min gap`` weeks (existing classes included); no starts before today +
              recruiting lead time or in blackout weeks
    site      trainees in training at once <= min(trainer capacity, classroom seats) and
              classes in training at once <= concurrent-class limit, per site pool,
              counting classes already planned
    overtime  o <= (max overtime % x contracted hours - planned overtime) / FT hours

Objective: first the fewest unmet FTE-weeks, then the lowest sum of lever costs (+ a tiny tie-break on loans
and class counts) that reaches it, so uncovered need has no made-up price. The solver
covers every week it can and reports the rest with the constraint that binds; a priced
value (e.g. of a lost FTE-week) is added to the costs instead and lets it leave weeks short when that is
cheaper.
"""

from __future__ import annotations

import datetime as dt
import math
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

EPS_LOAN = 0.01      # tie-break per FTE-week lent (reporting currency), so no needless loans
EPS_CLASS = 0.01     # tie-break per class, so a class is not split for nothing
TOL = 1e-6
MAX_DONORS = 10      # lending teams considered per receiving team and week (those with most to lend)
MAX_VARIABLES = 200_000
MIN_SOLVE_S = 0.5    # the solver always gets at least this long, even past the deadline


@dataclass
class ClassOption:
    """One possible class start for a plan (week = Monday, ISO)."""
    week: str
    start_date: str
    production_week: str
    coef: dict[str, float]                 # week -> FTE in production per starter
    train_weeks: list[str]                 # weeks in training (trainer capacity, seats)
    per_hire: float                        # cost per starter (reporting currency)
    trainee_pay: float                     # trainee pay per starter
    production_pay: float                  # production salary per starter to the end of the plan
    graduates_per_starter: float = 1.0

    @property
    def cost(self) -> float:
        return self.per_hire + self.trainee_pay + self.production_pay


@dataclass
class PlanModel:
    """One plan's figures for the optimiser (reporting currency, future weeks only)."""
    plan_id: int
    name: str
    weeks: list[str]
    gap: dict[str, float]                  # FTE short of the coverage target
    spare: dict[str, float]                # supply above 100% of required (lendable base)
    ft_hours: float
    avail_hours: dict[str, float] = field(default_factory=dict)   # worked hours per FTE per week (RB5-9)
    ot_cap_fte: dict[str, float] = field(default_factory=dict)
    ot_cost_fte: dict[str, float | None] = field(default_factory=dict)    # per FTE-week
    agency_cost_fte: dict[str, float | None] = field(default_factory=dict)  # None = not available
    agency_why: dict[str, str] = field(default_factory=dict)              # why agency is unavailable
    ot_why: dict[str, str] = field(default_factory=dict)                  # why overtime cap is 0 (RB12-13)
    options: list[ClassOption] = field(default_factory=list)
    min_size: int | None = None
    max_size: int | None = None
    min_gap_weeks: int = 0
    existing_starts: list[str] = field(default_factory=list)
    hire_from_week: str | None = None      # first week a new class could be in production
    hire_why_late: str = "training and nesting lead time"
    blackout_weeks: list[str] = field(default_factory=list)
    pool: str = ""
    group: str = ""
    locked: bool = False
    max_lend: float = 0.6
    efficiency: float = 0.85


@dataclass
class Pool:
    """A site's shared training capacity (None = no limit)."""
    key: str
    max_trainees: float | None = None
    trainee_limit_name: str = "trainer capacity"
    max_classes: int | None = None
    existing_trainees: dict[str, float] = field(default_factory=dict)
    existing_classes: dict[str, int] = field(default_factory=dict)


@dataclass
class Levers:
    hiring: bool = True
    overtime: bool = True
    agency: bool = True
    lending: bool = True
    # False when no plan in the run has an agency rate (a captive operation, RD9-5): agency is
    # then not a lever at all, so no unmet reason mentions it.
    agency_offered: bool = True


def _compatible(d: PlanModel, q: PlanModel) -> bool:
    return d.plan_id != q.plan_id and not d.locked and bool(d.group) and d.group == q.group


class TooLarge(ValueError):
    """The model would be too large to solve within the time budget."""


def optimise(plans: list[PlanModel], pools: dict[str, Pool], levers: Levers, unmet_penalty: float | None = None,
             time_limit: float = 5.0, mip_rel_gap: float = 1e-3, loan_cost: float = 0.0,
             deadline: float | None = None) -> dict:
    """Solve the portfolio. ``unmet_penalty`` = cost per unmet FTE-week (None: cover
    whatever can be covered, then look for the lowest cost). ``loan_cost``
    = cost per FTE-week lent (recharges, travel; reporting currency, default 0).
    ``deadline`` (a ``time.perf_counter()`` value) bounds the whole call: the solver
    gets what is left of it (at most ``time_limit``) and returns the best plan found."""
    t0 = time.perf_counter()
    loan_cost = max(float(loan_cost or 0.0), 0.0)
    cost: list[float] = []
    lb: list[float] = []
    ub: list[float] = []
    integ: list[int] = []

    def var(c: float, lo: float, hi: float, integer: bool = False) -> int:
        cost.append(c)
        lb.append(lo)
        ub.append(hi)
        integ.append(1 if integer else 0)
        return len(cost) - 1

    by_id = {p.plan_id: p for p in plans}
    gap_weeks = {p.plan_id: [w for w in p.weeks if p.gap.get(w, 0.0) > TOL] for p in plans}
    # Priced need: its typed cost. Otherwise uncovered need has no price: it is made as small as
    # possible first, and the cheapest way of doing so is found second (owner decision, spec 0005).
    cover_first = unmet_penalty is None
    penalty = 0.0 if unmet_penalty is None else float(unmet_penalty)

    x_of: dict[tuple[int, str], int] = {}
    n_of: dict[tuple[int, str], int] = {}
    o_of: dict[tuple[int, str], int] = {}
    g_of: dict[tuple[int, str], int] = {}
    u_of: dict[tuple[int, str], int] = {}
    l_of: dict[tuple[int, int, str], int] = {}
    loans_in: dict[tuple[int, str], list[int]] = {}    # (receiver, week) -> [var]
    loans_out: dict[tuple[int, str], list[int]] = {}               # (donor, week) -> [var]

    for p in plans:
        if levers.hiring and gap_weeks[p.plan_id]:
            for o in p.options:
                if not any(o.coef.get(w, 0.0) > TOL for w in gap_weeks[p.plan_id]):
                    continue   # a class that helps no short week is never worth it
                # Upper bound on starters: more than max_w gap[w] / coef[w] would over-cover
                # every week this class helps on its own, so it is never optimal (classes cost
                # money). Bounding by the *best* coefficient instead under-sizes classes whose
                # largest gap falls in a week the class has already eroded (attrition).
                need = max((p.gap[w] / o.coef[w] for w in gap_weeks[p.plan_id] if o.coef.get(w, 0.0) > TOL), default=0.0)
                big = max(math.ceil(need - 1e-9) + 1, 1)
                if p.max_size:
                    big = min(big, p.max_size * 50)
                big = min(big, 5000)
                if p.min_gap_weeks > 0 or not p.max_size:
                    nmax = 1
                else:
                    nmax = max(math.ceil(big / p.max_size), 1)
                if p.min_size and p.min_size > big:
                    big = p.min_size
                if p.max_size and p.min_gap_weeks > 0:
                    big = min(big, p.max_size)
                x_of[(p.plan_id, o.week)] = var(o.cost, 0, big, True)
                n_of[(p.plan_id, o.week)] = var(EPS_CLASS, 0, nmax, True)
        for w in gap_weeks[p.plan_id]:
            if levers.overtime and (p.ot_cost_fte.get(w) is not None) and p.ot_cap_fte.get(w, 0.0) > TOL:
                o_of[(p.plan_id, w)] = var(p.ot_cost_fte[w] or 0.0, 0, p.ot_cap_fte[w])
            if levers.agency and p.agency_cost_fte.get(w) is not None:
                g_of[(p.plan_id, w)] = var(p.agency_cost_fte[w] or 0.0, 0, np.inf)
            u_of[(p.plan_id, w)] = var(penalty, 0, np.inf)
    if levers.lending:
        by_group: dict[str, list[PlanModel]] = {}
        for d in plans:
            if d.group and not d.locked:
                by_group.setdefault(d.group, []).append(d)
        for q in plans:
            if q.efficiency <= 0:
                continue
            members = by_group.get(q.group) or []
            for w in gap_weeks[q.plan_id]:
                donors = [d for d in members if d.plan_id != q.plan_id and d.spare.get(w, 0.0) * d.max_lend > TOL]
                if len(donors) > MAX_DONORS:
                    # Keep the teams with the most to lend (a large group would otherwise make the
                    # model grow with the square of its size).
                    donors = sorted(donors, key=lambda d: (-d.spare[w] * d.max_lend, d.plan_id))[:MAX_DONORS]
                for d in donors:
                    hi = min(d.spare[w] * d.max_lend, q.gap[w] / q.efficiency + 1.0)
                    j = var(loan_cost + EPS_LOAN, 0, hi)
                    l_of[(d.plan_id, q.plan_id, w)] = j
                    loans_in.setdefault((q.plan_id, w), []).append(j)
                    loans_out.setdefault((d.plan_id, w), []).append(j)
    if len(cost) > MAX_VARIABLES:
        raise TooLarge(f"The model has {len(cost):,} decisions (limit {MAX_VARIABLES:,}): narrow the filters.")

    rows: list[int] = []
    cidx: list[int] = []
    vals: list[float] = []
    rlo: list[float] = []
    rhi: list[float] = []
    rtag: list[tuple] = []

    def row(entries: list[tuple[int, float]], lo: float, hi: float, tag: tuple) -> None:
        r = len(rlo)
        for j, a in entries:
            rows.append(r)
            cidx.append(j)
            vals.append(a)
        rlo.append(lo)
        rhi.append(hi)
        rtag.append(tag)

    # Coverage.
    for p in plans:
        for w in gap_weeks[p.plan_id]:
            ent: list[tuple[int, float]] = []
            for o in p.options:
                j = x_of.get((p.plan_id, o.week))
                a = o.coef.get(w, 0.0)
                if j is not None and a > TOL:
                    ent.append((j, a))
            for key, src in (((p.plan_id, w), o_of), ((p.plan_id, w), g_of), ((p.plan_id, w), u_of)):
                if key in src:
                    ent.append((src[key], 1.0))
            for j in loans_in.get((p.plan_id, w), ()):
                ent.append((j, p.efficiency))
            row(ent, p.gap[w], np.inf, ("cover", p.plan_id, w))
    # Lending caps per donor and week.
    for (d_id, w), js in loans_out.items():
        d = by_id[d_id]
        row([(j, 1.0) for j in js], 0, d.spare.get(w, 0.0) * d.max_lend, ("lend", d_id, w))
    # Class sizes.
    for (pid, w), j in x_of.items():
        p = by_id[pid]
        k = n_of[(pid, w)]
        cap = p.max_size if p.max_size else ub[j]
        row([(j, 1.0), (k, -float(cap))], -np.inf, 0, ("max_size", pid, w))
        if p.min_size:
            row([(j, 1.0), (k, -float(p.min_size))], 0, np.inf, ("min_size", pid, w))
    # Minimum weeks between class starts (with the plan's existing classes).
    for p in plans:
        if p.min_gap_weeks <= 0:
            continue
        opts = sorted(o.week for o in p.options if (p.plan_id, o.week) in n_of)
        if not opts:
            continue
        wd = {w: dt.date.fromisoformat(w) for w in opts}
        for w in opts:
            if _near_existing(p, w):
                ub[n_of[(p.plan_id, w)]] = 0
                ub[x_of[(p.plan_id, w)]] = 0
        for w in opts:
            window = [v for v in opts if 0 <= (wd[v] - wd[w]).days < p.min_gap_weeks * 7]
            if len(window) > 1:
                row([(n_of[(p.plan_id, v)], 1.0) for v in window], -np.inf, 1, ("min_gap", p.plan_id, w))
    # Site training capacity.
    for key, pool in pools.items():
        members = [p for p in plans if p.pool == key]
        tweeks: dict[str, list[tuple[int, int]]] = {}
        for p in members:
            for o in p.options:
                j = x_of.get((p.plan_id, o.week))
                if j is None:
                    continue
                for t in o.train_weeks:
                    tweeks.setdefault(t, []).append((j, n_of[(p.plan_id, o.week)]))
        for t, js in tweeks.items():
            if pool.max_trainees is not None:
                room = max(pool.max_trainees - pool.existing_trainees.get(t, 0.0), 0.0)
                row([(j, 1.0) for j, _ in js], -np.inf, room, ("trainees", key, t))
            if pool.max_classes is not None:
                room = max(pool.max_classes - pool.existing_classes.get(t, 0), 0)
                row([(k, 1.0) for _, k in js], -np.inf, room, ("classes", key, t))

    nvar = len(cost)
    if nvar == 0:
        return _empty(plans, levers, penalty, unmet_penalty, loan_cost, time.perf_counter() - t0)
    c = np.array(cost, dtype=float)
    integ_a = np.array(integ)
    a = coo_matrix((vals, (rows, cidx)), shape=(len(rlo), nvar)).tocsr()
    constraints = [LinearConstraint(a, np.array(rlo), np.array(rhi))]
    build_s = time.perf_counter() - t0
    left = time_limit if deadline is None else min(time_limit, deadline - time.perf_counter())
    budget = max(left, MIN_SOLVE_S)
    bounds = Bounds(np.array(lb), np.array(ub))

    def solve(objective: np.ndarray, cons: list, seconds: float, rel_gap: float):
        return milp(objective, integrality=integ_a, bounds=bounds, constraints=cons,
                    options={"time_limit": float(seconds), "mip_rel_gap": rel_gap, "disp": False})

    if cover_first and u_of:
        short = np.zeros(nvar)
        short[list(u_of.values())] = 1.0
        t1 = time.perf_counter()
        first = solve(short, constraints, budget / 2, 1e-6)
        res = first
        if first.x is not None:
            least = float(short.dot(first.x))
            cap = LinearConstraint(short.reshape(1, -1), -np.inf, least + 1e-9 * max(least, 1.0))
            second = solve(c, [*constraints, cap], max(budget - (time.perf_counter() - t1), MIN_SOLVE_S), float(mip_rel_gap))
            res = second if second.x is not None else first
            if first.status == 1:          # the least shortfall itself was not proven in time
                res.status = 1
    else:
        res = solve(c, constraints, budget, float(mip_rel_gap))
    fallback = None
    if res.x is None and integ_a.any():
        # No whole-number plan found in time: fall back to the plan without new classes
        # (a linear programme, solved in a fraction of the time).
        ub_lp = np.where(integ_a == 1, 0.0, np.array(ub, dtype=float))
        lp_c = c + (short * 1e3 * max(float(c.max()), 1.0) if cover_first and u_of else 0.0)
        res = milp(lp_c, integrality=np.zeros(nvar), bounds=Bounds(np.array(lb), ub_lp), constraints=constraints,
                   options={"time_limit": float(max(MIN_SOLVE_S, 1.0)), "disp": False})
        fallback = ("The time limit was reached before a plan with new-hire classes was found: this plan uses "
                    "overtime, agency and lending only. Narrow the filters or allow more time.")
    elapsed = time.perf_counter() - t0
    if res.x is None:
        return {"status": "failed", "solver": {"status": "failed", "message": str(res.message), "time_s": round(elapsed, 3)}}
    xv = np.where(integ_a == 1, np.round(res.x), res.x)
    gap_val = getattr(res, "mip_gap", None)
    status = "optimal" if res.status == 0 and not fallback else ("time_limit" if res.status == 1 or fallback else "stopped")
    mip_gap = None if gap_val is None or not math.isfinite(gap_val) else float(gap_val)
    note = fallback
    if status == "time_limit" and not note:
        note = ("Time limit reached: this is the best plan found so far"
                + (f", at most {mip_gap * 100:.1f}% dearer than the best possible." if mip_gap is not None else "."))
    solver = {"status": status, "optimal": status == "optimal", "mip_gap": mip_gap,
              "time_s": round(elapsed, 3), "build_s": round(build_s, 3), "time_limit_s": time_limit,
              "solve_budget_s": round(budget, 2), "variables": nvar, "constraints": len(rlo),
              "integer_variables": int(integ_a.sum()), "message": str(res.message), "note": note}
    act = a.dot(xv)
    return _report(plans, pools, levers, xv, rtag, act, rhi, x_of, n_of, o_of, g_of, u_of, l_of,
                   loans_in, loans_out, penalty, unmet_penalty, solver, loan_cost)


def _empty(plans: list[PlanModel], levers: Levers, penalty: float, unmet_penalty: float | None, loan_cost: float,
           elapsed: float) -> dict:
    solver = {"status": "optimal", "optimal": True, "mip_gap": 0.0, "time_s": round(elapsed, 3), "variables": 0,
              "constraints": 0, "integer_variables": 0, "message": "nothing to solve"}
    return _report(plans, {}, levers, np.zeros(0), [], np.zeros(0), [], {}, {}, {}, {}, {}, {}, {}, {}, penalty,
                   unmet_penalty, solver, loan_cost)


def _report(plans, pools, levers, xv, rtag, act, rhi, x_of, n_of, o_of, g_of, u_of, l_of, loans_in, loans_out,
            penalty, unmet_penalty, solver, loan_cost) -> dict:
    by_id = {p.plan_id: p for p in plans}
    val = lambda j: float(xv[j]) if j is not None else 0.0  # noqa: E731
    tight_pool_week: dict[tuple[str, str, str], bool] = {}
    tight_gap: dict[tuple[int, str], bool] = {}
    tight_lend: dict[tuple[int, str], bool] = {}
    for k, tag in enumerate(rtag):
        hi = rhi[k]
        is_tight = math.isfinite(hi) and float(act[k]) >= hi - 1e-6
        if tag[0] in ("trainees", "classes"):
            tight_pool_week[(tag[0], tag[1], tag[2])] = is_tight
        elif tag[0] == "min_gap":
            tight_gap[(tag[1], tag[2])] = is_tight
        elif tag[0] == "lend":
            tight_lend[(tag[1], tag[2])] = is_tight

    totals = {"hiring": 0.0, "overtime": 0.0, "agency": 0.0, "lending": 0.0}
    covered = {"hiring": 0.0, "overtime": 0.0, "agency": 0.0, "lending": 0.0}
    hiring_parts = {"one_off": 0.0, "trainee_pay": 0.0, "production_pay": 0.0}
    out_plans = []
    unmet_groups = []
    gap_fw = unmet_fw = 0.0
    loans_pairs: dict[tuple[int, int], dict] = {}
    for (d_id, q_id, w), j in l_of.items():
        v = val(j)
        if v <= 1e-6:
            continue
        m = loans_pairs.setdefault((d_id, q_id), {"from_plan_id": d_id, "from": by_id[d_id].name, "to_plan_id": q_id,
                                                  "to": by_id[q_id].name, "fte_weeks_lent": 0.0, "effective_fte_weeks": 0.0,
                                                  "peak_fte": 0.0, "weeks": []})
        m["fte_weeks_lent"] += v
        m["effective_fte_weeks"] += v * by_id[q_id].efficiency
        m["peak_fte"] = max(m["peak_fte"], v)
        m["weeks"].append({"week": w, "fte": round(v, 2), "effective_fte": round(v * by_id[q_id].efficiency, 2)})
    for p in plans:
        pid = p.plan_id
        classes = []
        added: dict[str, float] = {}
        pc = {"hiring": 0.0, "overtime": 0.0, "agency": 0.0, "lending": 0.0}
        for o in p.options:
            j = x_of.get((pid, o.week))
            starters = int(round(val(j))) if j is not None else 0
            if starters <= 0:
                continue
            ncls = max(int(round(val(n_of.get((pid, o.week))))), 1)
            cost_c = starters * o.cost
            pc["hiring"] += cost_c
            hiring_parts["one_off"] += starters * o.per_hire
            hiring_parts["trainee_pay"] += starters * o.trainee_pay
            hiring_parts["production_pay"] += starters * o.production_pay
            for w, a in o.coef.items():
                added[w] = added.get(w, 0.0) + starters * a
            classes.append({"start_week": o.week, "start_date": o.start_date, "production_week": o.production_week,
                            "starters": starters, "classes": ncls,
                            "class_sizes": _split(starters, ncls),
                            "expected_graduates": round(starters * o.graduates_per_starter, 2),
                            "cost": round(cost_c, 2), "cost_per_hire": round(o.per_hire, 2),
                            "trainee_pay_per_starter": round(o.trainee_pay, 2),
                            "production_pay_per_starter": round(o.production_pay, 2)})
        weeks_out = []
        unmet_weeks: list[tuple[str, float, list[str]]] = []
        raw_unmet = 0.0
        gap_total = 0.0
        for w in p.weeks:
            gap = p.gap.get(w, 0.0)
            if gap <= TOL:
                lent = sum(val(j) for j in loans_out.get((pid, w), ()))
                if lent > 1e-6:
                    weeks_out.append({"week": w, "gap_fte": 0.0, "hires_fte": round(added.get(w, 0.0), 2),
                                      "overtime_fte": 0.0, "overtime_hours": 0.0, "agency_fte": 0.0,
                                      "borrowed_fte": 0.0, "lent_fte": round(lent, 2), "unmet_fte": 0.0})
                continue
            gap_total += gap
            h = added.get(w, 0.0)
            ot = val(o_of.get((pid, w)))
            ag = val(g_of.get((pid, w)))
            lent_in = sum(val(j) for j in loans_in.get((pid, w), ()))
            borrowed = lent_in * p.efficiency
            unmet = max(gap - h - ot - ag - borrowed, 0.0)
            raw_unmet += unmet if unmet > 1e-6 else 0.0   # ignore solver round-off
            # Attribute coverage in order: hires, loans, overtime, agency (each capped by what's left).
            left = gap
            for kind, amt in (("hiring", h), ("lending", borrowed), ("overtime", ot), ("agency", ag)):
                take = min(amt, left)
                covered[kind] += take
                left -= take
            pc["overtime"] += ot * (p.ot_cost_fte.get(w) or 0.0)
            pc["agency"] += ag * (p.agency_cost_fte.get(w) or 0.0)
            pc["lending"] += lent_in * loan_cost     # the borrowing team pays for the loan
            weeks_out.append({"week": w, "gap_fte": round(gap, 2), "hires_fte": round(h, 2), "overtime_fte": round(ot, 2),
                              "overtime_hours": round(ot * (p.avail_hours.get(w) or p.ft_hours), 1), "agency_fte": round(ag, 2),
                              "borrowed_fte": round(borrowed, 2), "lent_fte": 0.0, "unmet_fte": round(unmet, 2)})
            if unmet > 0.01:
                unmet_weeks.append((w, unmet, _binding(p, w, levers, xv, x_of, n_of, o_of, g_of, l_of, pools, tight_pool_week,
                                                       tight_gap, tight_lend, by_id, unmet_penalty)))
        for k in pc:
            totals[k] += pc[k]
        # Group consecutive unmet weeks with the same reasons.
        groups: list[dict] = []
        for w, x, why in unmet_weeks:
            if groups and groups[-1]["binding"] == why and groups[-1]["weeks"][-1] == _prev_in(p.weeks, w):
                g = groups[-1]
                g["weeks"].append(w)
                g["fte_weeks"] += x
                g["peak_fte"] = max(g["peak_fte"], x)
            else:
                groups.append({"plan_id": pid, "plan": p.name, "weeks": [w], "fte_weeks": x, "peak_fte": x, "binding": why})
        for g in groups:
            g["fte_weeks"] = round(g["fte_weeks"], 2)
            g["peak_fte"] = round(g["peak_fte"], 2)
            g["from_week"], g["to_week"] = g["weeks"][0], g["weeks"][-1]
        unmet_groups.extend(groups)
        # Unrounded totals for the summary (review RB6-12: the unmet cost used per-plan
        # FTE-weeks rounded to 0.01, off by up to tens of the currency).
        gap_fw += gap_total
        unmet_fw += raw_unmet
        out_plans.append({"plan_id": pid, "plan_name": p.name, "gap_fte_weeks": round(gap_total, 2),
                          "unmet_fte_weeks": round(sum(x for _, x, _ in unmet_weeks), 2),
                          "cost": {k: round(v, 2) for k, v in pc.items()},
                          "total_cost": round(sum(pc.values()), 2), "classes": classes,
                          "starters": sum(c["starters"] for c in classes),
                          "overtime_hours": round(sum(wk["overtime_hours"] for wk in weeks_out), 1),
                          "agency_fte_weeks": round(sum(wk["agency_fte"] for wk in weeks_out), 2),
                          "borrowed_fte_weeks": round(sum(wk["borrowed_fte"] for wk in weeks_out), 2),
                          "lent_fte_weeks": round(sum(wk["lent_fte"] for wk in weeks_out), 2),
                          "weeks": weeks_out})
    loans = []
    for m in sorted(loans_pairs.values(), key=lambda m: -m["fte_weeks_lent"]):
        m["fte_weeks_lent"] = round(m["fte_weeks_lent"], 2)
        m["effective_fte_weeks"] = round(m["effective_fte_weeks"], 2)
        m["peak_fte"] = round(m["peak_fte"], 2)
        loans.append(m)
    total = sum(totals.values())
    return {"status": "ok", "solver": solver,
            "summary": {"total_cost": round(total, 2), "cost_by_lever": {k: round(v, 2) for k, v in totals.items()},
                        "hiring_cost_parts": {k: round(v, 2) for k, v in hiring_parts.items()},
                        "fte_weeks_by_lever": {k: round(v, 2) for k, v in covered.items()},
                        "gap_fte_weeks": round(gap_fw, 2), "unmet_fte_weeks": round(unmet_fw, 2),
                        "covered_pct": round(100.0 * (1 - unmet_fw / gap_fw), 1) if gap_fw > 0 else 100.0,
                        "starters": sum(p["starters"] for p in out_plans),
                        "classes": sum(c["classes"] for p in out_plans for c in p["classes"]),
                        "overtime_hours": round(sum(p["overtime_hours"] for p in out_plans), 1),
                        "agency_fte_weeks": round(sum(p["agency_fte_weeks"] for p in out_plans), 2),
                        "lent_fte_weeks": round(sum(m["fte_weeks_lent"] for m in loans), 2),
                        "unmet_penalty_per_fte_week": None if unmet_penalty is None else round(float(unmet_penalty), 2),
                        "unmet_cost": None if unmet_penalty is None else round(float(unmet_penalty) * unmet_fw, 2),
                        "loan_cost_per_fte_week": round(loan_cost, 2),
                        "unmet_mode": "cover_all" if unmet_penalty is None else "priced"},
            "plans": out_plans, "loans": loans, "unmet": unmet_groups}


def _split(total: int, n: int) -> list[int]:
    base, extra = divmod(total, n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def _prev_in(weeks: list[str], w: str) -> str | None:
    i = weeks.index(w)
    return weeks[i - 1] if i > 0 else None


def _binding(p: PlanModel, w: str, levers: Levers, xv, x_of, n_of, o_of, g_of, l_of, pools, tight_pool_week, tight_gap,
             tight_lend, by_id, unmet_penalty) -> list[str]:
    """Plain-language reasons each lever could not cover more of week ``w``."""
    why: list[str] = []
    pid = p.plan_id
    # Hiring.
    if not levers.hiring:
        why.append("hiring switched off")
    else:
        helpful = [o for o in p.options if o.coef.get(w, 0.0) > TOL and (pid, o.week) in x_of]
        if not helpful:
            if p.hire_from_week is None or w < p.hire_from_week:
                why.append(p.hire_why_late)
            elif p.blackout_weeks:
                why.append("blackout weeks")
            else:
                why.append("no feasible class start")
        else:
            reasons = []
            pool = pools.get(p.pool)
            for o in helpful:
                j = x_of[(pid, o.week)]
                if pool is not None:
                    for t in o.train_weeks:
                        if tight_pool_week.get(("trainees", p.pool, t)):
                            reasons.append(pool.trainee_limit_name)
                        if tight_pool_week.get(("classes", p.pool, t)):
                            reasons.append("trainer capacity (concurrent classes)")
                if p.min_gap_weeks and any(tight_gap.get((pid, v)) for v in _window_keys(p, o.week)):
                    reasons.append("minimum weeks between class starts")
                if p.max_size and float(xv[j]) >= p.max_size * max(float(xv[n_of[(pid, o.week)]]), 1) - 1e-6 and \
                        p.min_gap_weeks:
                    reasons.append("maximum class size")
            if all(_near_existing(p, o.week) for o in helpful):
                reasons = ["minimum weeks between class starts"]
            if reasons:
                seen: list[str] = []
                for r_ in reasons:
                    if r_ not in seen:
                        seen.append(r_)
                why.extend(seen[:2])
            elif unmet_penalty is not None:
                why.append("hiring costs more than the unmet penalty")
            else:
                why.append("hiring limits")
    # Overtime.
    if not levers.overtime:
        why.append("overtime switched off")
    elif p.ot_cost_fte.get(w) is None:
        why.append("no overtime rate")
    elif (pid, w) not in o_of:
        why.append(p.ot_why.get(w) or "overtime cap (max overtime % already used by planned overtime)")
    elif float(xv[o_of[(pid, w)]]) >= p.ot_cap_fte.get(w, 0.0) - 1e-6:
        why.append("overtime cap (max overtime %)")
    elif unmet_penalty is not None:
        why.append("overtime costs more than the unmet penalty")
    # Agency.
    if not levers.agency_offered:
        pass
    elif not levers.agency:
        why.append("agency switched off")
    elif (pid, w) not in g_of:
        why.append(p.agency_why.get(w) or "agency not available")
    elif unmet_penalty is not None:
        why.append("agency costs more than the unmet penalty")
    # Lending.
    if levers.lending:
        donors = [d for d in by_id.values() if _compatible(d, p) and d.spare.get(w, 0.0) > TOL]
        if not donors:
            why.append("no compatible team with spare FTE")
        elif all(tight_lend.get((d.plan_id, w)) or d.spare.get(w, 0.0) * d.max_lend <= TOL for d in donors):
            why.append("Max Lend % of compatible teams used")
    return why


def _near_existing(p: PlanModel, week: str) -> bool:
    """Whether a class starting in ``week`` is closer than the minimum gap to one already planned."""
    d = dt.date.fromisoformat(week)
    return any(abs((d - dt.date.fromisoformat(e)).days) < p.min_gap_weeks * 7 for e in p.existing_starts)


def _window_keys(p: PlanModel, week: str) -> list[str]:
    d = dt.date.fromisoformat(week)
    out = []
    for k in range(-p.min_gap_weeks + 1, 1):
        out.append((d + dt.timedelta(weeks=k)).isoformat())
    return out


def check_feasible(plans: list[PlanModel], pools: dict[str, Pool], result: dict) -> list[str]:
    """Independent check that a result respects every constraint (used by tests).
    Returns a list of violations (empty = feasible)."""
    bad: list[str] = []
    by_id = {p.plan_id: p for p in plans}
    out = {p["plan_id"]: p for p in result["plans"]}
    trainees: dict[tuple[str, str], float] = {}
    nclasses: dict[tuple[str, str], int] = {}
    lent: dict[tuple[int, str], float] = {}
    for m in result["loans"]:
        d, q = by_id[m["from_plan_id"]], by_id[m["to_plan_id"]]
        if not _compatible(d, q):
            bad.append(f"loan between incompatible teams {d.name} -> {q.name}")
        for wk in m["weeks"]:
            lent[(d.plan_id, wk["week"])] = lent.get((d.plan_id, wk["week"]), 0.0) + wk["fte"]
    for (pid, w), v in lent.items():
        d = by_id[pid]
        if v > d.spare.get(w, 0.0) * d.max_lend + 0.02:
            bad.append(f"{d.name} lends {v} in {w}, above Max Lend % of its spare FTE")
    for pid, po in out.items():
        p = by_id[pid]
        opts = {o.week: o for o in p.options}
        starts = [dt.date.fromisoformat(e) for e in p.existing_starts]
        for c in po["classes"]:
            o = opts.get(c["start_week"])
            if o is None:
                bad.append(f"{p.name}: class in {c['start_week']} is not an allowed start")
                continue
            for size in c["class_sizes"]:
                if p.max_size and size > p.max_size:
                    bad.append(f"{p.name}: class of {size} above the maximum size")
                if p.min_size and size < p.min_size:
                    bad.append(f"{p.name}: class of {size} below the minimum size")
            d0 = dt.date.fromisoformat(c["start_week"])
            if p.min_gap_weeks:
                if c["classes"] > 1:
                    bad.append(f"{p.name}: {c['classes']} classes start in {c['start_week']} despite the minimum gap")
                if any(abs((d0 - s).days) < p.min_gap_weeks * 7 for s in starts):
                    bad.append(f"{p.name}: class in {c['start_week']} within the minimum gap of another start")
            starts.append(d0)
            for t in o.train_weeks:
                trainees[(p.pool, t)] = trainees.get((p.pool, t), 0.0) + c["starters"]
                nclasses[(p.pool, t)] = nclasses.get((p.pool, t), 0) + c["classes"]
        for wk in po["weeks"]:
            w = wk["week"]
            if wk["overtime_fte"] > p.ot_cap_fte.get(w, 0.0) + 1e-4:
                bad.append(f"{p.name}: overtime above the cap in {w}")
            if wk["agency_fte"] > 1e-6 and p.agency_cost_fte.get(w) is None:
                bad.append(f"{p.name}: agency used in {w} where it is not available")
            got = wk["hires_fte"] + wk["overtime_fte"] + wk["agency_fte"] + wk["borrowed_fte"] + wk["unmet_fte"]
            if got < wk["gap_fte"] - 0.02:
                bad.append(f"{p.name}: week {w} not accounted for ({got} < {wk['gap_fte']})")
    for (key, t), v in trainees.items():
        pool = pools.get(key)
        if pool and pool.max_trainees is not None and v + pool.existing_trainees.get(t, 0.0) > pool.max_trainees + 1e-6:
            bad.append(f"site {key}: {v} trainees in {t} above the limit")
        if pool and pool.max_classes is not None and nclasses[(key, t)] + pool.existing_classes.get(t, 0) > pool.max_classes:
            bad.append(f"site {key}: too many classes in training in {t}")
    return bad


def as_dict(p: PlanModel) -> dict[str, Any]:
    """Compact description of a plan's levers for the response."""
    return {"min_class_size": p.min_size, "max_class_size": p.max_size, "min_weeks_between_starts": p.min_gap_weeks,
            "first_production_week": p.hire_from_week, "group": p.group, "locked": p.locked,
            "max_lend_pct": round(p.max_lend * 100, 1), "cross_skill_efficiency_pct": round(p.efficiency * 100, 1),
            "site_pool": p.pool}
