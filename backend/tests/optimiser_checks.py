"""An independent check that an optimiser result respects every constraint."""

from __future__ import annotations

import datetime as dt

from app.calc.optimiser import PlanModel, Pool, _compatible


def check_feasible(plans: list[PlanModel], pools: dict[str, Pool], result: dict) -> list[str]:
    """Independent check that a result respects every constraint.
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
        # New hires in post never pass the largest gap by a whole person, unless the smallest
        # classes allowed already do.
        used = [(opts[c["start_week"]], c) for c in po["classes"] if c["start_week"] in opts]
        smallest = bool(p.min_size) and all(s == p.min_size for _, c in used for s in c["class_sizes"])
        for w in p.weeks:
            fte = sum(o.coef.get(w, 0.0) * c["starters"] for o, c in used)
            one = max((o.coef.get(w, 0.0) for o in p.options), default=0.0)
            if not smallest and fte >= max(p.gap.values()) + one + 1e-6:
                bad.append(f"{p.name}: {fte:.2f} FTE of new hires in {w}, above the largest gap")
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
