"""Business-area cost optimiser (app/calc/optimiser.py): hand-solved cases, feasibility
checks of every constraint, and optimality against brute force on tiny portfolios.

All money below is in the reporting currency. Weeks are the Mondays W0..W5 of 2027.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
import random
import time

import pytest

from app.calc.optimiser import ClassOption, Levers, PlanModel, Pool, optimise
from tests.optimiser_checks import check_feasible

W = [(dt.date(2027, 1, 4) + dt.timedelta(weeks=k)).isoformat() for k in range(6)]


def plan(pid, gap, spare=None, weeks=W, **kw) -> PlanModel:
    base = dict(plan_id=pid, name=f"P{pid}", weeks=list(weeks), gap={w: g for w, g in zip(weeks, gap)},
                spare={w: s for w, s in zip(weeks, spare or [0.0] * len(weeks))}, ft_hours=40.0, group="voice")
    base.update(kw)
    return PlanModel(**base)


def option(week_idx, prod_idx, per_hire=0.0, weekly=0.0, trainee_pay=0.0, weeks=W, train=None, keep=1.0):
    coef = {w: keep for w in weeks[prod_idx:]}
    return ClassOption(week=weeks[week_idx], start_date=weeks[week_idx], production_week=weeks[min(prod_idx, len(weeks) - 1)],
                       coef=coef, train_weeks=train if train is not None else weeks[week_idx:prod_idx],
                       per_hire=per_hire, trainee_pay=trainee_pay, production_pay=weekly * keep * len(coef))


def flat(v, weeks=W):
    return {w: v for w in weeks}


def solve(plans, pools=None, levers=None, **kw):
    pools = pools or {}
    res = optimise(plans, pools, levers or Levers(), **kw)
    assert res["status"] == "ok", res
    assert check_feasible(plans, pools, res) == []
    return res


# ---------------------------------------------------------------------------
# Hand-solved cases
# ---------------------------------------------------------------------------

def test_lending_is_cheaper_than_overtime():
    # A is 2 FTE short every week; B has 5 spare. Max Lend 60% -> B may lend 3; at 80%
    # efficiency A needs 2 / 0.8 = 2.5 lent FTE a week. Lending costs nothing extra (B's
    # people are paid anyway), overtime 100 per FTE-week, so all 6 weeks are lent:
    # 2.5 x 6 = 15 FTE-weeks lent, 12 effective, cost 0.
    a = plan(1, [2] * 6, ot_cost_fte=flat(100.0), ot_cap_fte=flat(10.0), efficiency=0.8)
    b = plan(2, [0] * 6, spare=[5] * 6, max_lend=0.6)
    res = solve([a, b])
    s = res["summary"]
    assert s["total_cost"] == 0 and s["unmet_fte_weeks"] == 0
    assert s["fte_weeks_by_lever"]["lending"] == pytest.approx(12.0)
    assert res["loans"][0]["fte_weeks_lent"] == pytest.approx(15.0)
    assert res["loans"][0]["from"] == "P2" and res["loans"][0]["to"] == "P1"
    # Max Lend 30%: B lends 1.5 -> 1.2 effective; overtime fills 0.8 x 100 = 80 a week -> 480.
    b.max_lend = 0.3
    res = solve([a, b])
    assert res["summary"]["total_cost"] == pytest.approx(480.0)
    assert res["summary"]["cost_by_lever"]["overtime"] == pytest.approx(480.0)
    assert res["plans"][0]["overtime_hours"] == pytest.approx(0.8 * 40 * 6)
    # A locked critical team never lends: 2 x 100 x 6 = 1,200 of overtime.
    b.max_lend, b.locked = 0.6, True
    assert solve([a, b])["summary"]["total_cost"] == pytest.approx(1200.0)
    # Nor do teams in different cross-skill groups.
    b.locked, b.group = False, "back office"
    assert solve([a, b])["summary"]["total_cost"] == pytest.approx(1200.0)
    # Lending switched off.
    b.group = "voice"
    assert solve([a, b], levers=Levers(lending=False))["summary"]["total_cost"] == pytest.approx(1200.0)


def test_hiring_pays_off_only_over_a_long_horizon():
    # 1 FTE short every week; agency 1,000 per FTE-week; a hire costs 2,000 up front and
    # 500 a week from the first week (no lead time in this toy case).
    #   3-week horizon: hire 2,000 + 3 x 500 = 3,500  > agency 3 x 1,000 = 3,000 -> agency
    #   6-week horizon: hire 2,000 + 6 x 500 = 5,000  < agency 6 x 1,000 = 6,000 -> hire
    for n_weeks, expect_cost, expect_starters in ((3, 3000.0, 0), (6, 5000.0, 1)):
        weeks = W[:n_weeks]
        p = plan(1, [1] * n_weeks, weeks=weeks, agency_cost_fte=flat(1000.0, weeks),
                 options=[option(0, 0, per_hire=2000, weekly=500, weeks=weeks)])
        res = solve([p])
        assert res["summary"]["total_cost"] == pytest.approx(expect_cost)
        assert res["summary"]["starters"] == expect_starters
        assert res["summary"]["unmet_fte_weeks"] == 0


def test_lead_time_forces_agency_first():
    # The earliest class reaches production in W3 (training + nesting lead time). Gap 1 FTE
    # every week. Agency 1,000 per FTE-week; a hire 500 + 3 x 500 = 2,000 for W3-W5.
    #   W0-W2 agency 3 x 1,000 = 3,000; W3-W5 one hire 2,000; total 5,000.
    p = plan(1, [1] * 6, agency_cost_fte=flat(1000.0), options=[option(0, 3, per_hire=500, weekly=500)],
             hire_from_week=W[3])
    res = solve([p])
    s = res["summary"]
    assert s["total_cost"] == pytest.approx(5000.0)
    assert s["cost_by_lever"] == {"hiring": 2000.0, "overtime": 0.0, "agency": 3000.0, "lending": 0.0}
    weeks = {w["week"]: w for w in res["plans"][0]["weeks"]}
    assert [weeks[w]["agency_fte"] for w in W] == [1, 1, 1, 0, 0, 0]
    assert [weeks[w]["hires_fte"] for w in W] == [0, 0, 0, 1, 1, 1]
    # Agency lead time of 2 weeks and an overtime cap of 0.5 FTE: W0-W1 get 0.5 overtime
    # and stay 0.5 short; the report names every binding constraint.
    p.agency_cost_fte = {w: (1000.0 if i >= 2 else None) for i, w in enumerate(W)}
    p.agency_why = {w: "agency lead time" for w in W[:2]}
    p.ot_cost_fte, p.ot_cap_fte = flat(600.0), flat(0.5)
    res = solve([p], levers=Levers(lending=False))
    # W0-W1: 0.5 x 600 x 2 = 600 overtime; W2: 0.5 overtime (300) + 0.5 agency (500); W3-W5
    # the hire (2,000 < half overtime, half agency: 3 x (300 + 500) = 2,400).
    assert res["summary"]["total_cost"] == pytest.approx(600 + 300 + 500 + 2000)
    assert res["summary"]["unmet_fte_weeks"] == pytest.approx(1.0)
    (grp,) = res["unmet"]
    assert grp["weeks"] == W[:2] and grp["peak_fte"] == pytest.approx(0.5)
    assert "training and nesting lead time" in grp["binding"]
    assert "overtime cap (max overtime %)" in grp["binding"] and "agency lead time" in grp["binding"]


def test_site_trainer_capacity_binds_across_plans():
    # Two plans at one site, each 2 FTE short from W2 on. Classes start in W0 and train in
    # W0-W1; the site has trainers for 3 trainees at once (1 already in a planned class), so
    # only 2 new starters fit in total. The rest (2 FTE x 4 weeks) is agency at 1,000.
    opt = lambda: [option(0, 2, per_hire=100, weekly=100)]  # noqa: E731
    a = plan(1, [0, 0, 2, 2, 2, 2], options=opt(), pool="Leeds", agency_cost_fte=flat(1000.0), hire_from_week=W[2])
    b = plan(2, [0, 0, 2, 2, 2, 2], options=opt(), pool="Leeds", agency_cost_fte=flat(1000.0), hire_from_week=W[2])
    pools = {"Leeds": Pool("Leeds", max_trainees=3, existing_trainees={W[0]: 1, W[1]: 1})}
    res = solve([a, b], pools)
    s = res["summary"]
    assert s["starters"] == 2
    # 2 starters x (100 + 4 x 100) = 1,000; agency 2 x 4 x 1,000 = 8,000.
    assert s["total_cost"] == pytest.approx(9000.0)
    # Without the limit every gap is hired: 4 x 500 = 2,000.
    assert solve([a, b], {"Leeds": Pool("Leeds")})["summary"]["total_cost"] == pytest.approx(2000.0)
    # Cover-all mode with no agency: the unmet weeks name the trainer capacity.
    res = solve([a, b], pools, Levers(agency=False, lending=False))
    assert res["summary"]["unmet_fte_weeks"] == pytest.approx(8.0)
    assert all("trainer capacity" in g["binding"] for g in res["unmet"])


def test_class_size_and_gap_limits():
    # Gap 3 FTE from W2; min class size 5, max 6: one class of 5 (5 x 1,000 = 5,000)
    # beats agency for 3 x 4 x 2,000 = 24,000 even though 2 starters are surplus.
    p = plan(1, [0, 0, 3, 3, 3, 3], options=[option(0, 2, per_hire=1000), option(1, 3, per_hire=1000)],
             min_size=5, max_size=6, agency_cost_fte=flat(2000.0))
    res = solve([p])
    assert res["plans"][0]["classes"][0]["starters"] == 5 and res["summary"]["total_cost"] == pytest.approx(5000.0)
    # Need 8 from W2 and classes at most 6 with 2 weeks between starts: W0 and W1 are
    # too close, so only one class of 6 can start; the other 2 FTE x 4 weeks go to agency.
    p.gap = {w: g for w, g in zip(W, [0, 0, 8, 8, 8, 8])}
    p.min_gap_weeks = 2
    res = solve([p])
    assert res["summary"]["classes"] == 1 and res["summary"]["starters"] == 6
    assert res["summary"]["total_cost"] == pytest.approx(6000 + 2 * 4 * 2000)
    # An existing class starting in W0 blocks W0 too (and W1 is within 2 weeks of it).
    p.existing_starts = [W[0]]
    res = solve([p])
    assert res["summary"]["starters"] == 0
    # Without the gap rule two classes may start in one week (6 + 2... rounded up to 5).
    p.existing_starts, p.min_gap_weeks = [], 0
    res = solve([p])
    assert res["summary"]["starters"] >= 8 and all(5 <= s <= 6 for c in res["plans"][0]["classes"] for s in c["class_sizes"])


def test_priced_unmet_penalty_leaves_dear_weeks_short():
    # Overtime costs 300 per FTE-week. With unmet FTE-weeks priced at 200 it is cheaper to
    # stay short; at 400 overtime is used.
    p = plan(1, [1] * 6, ot_cost_fte=flat(300.0), ot_cap_fte=flat(5.0))
    res = solve([p], unmet_penalty=200)
    assert res["summary"]["total_cost"] == 0 and res["summary"]["unmet_fte_weeks"] == pytest.approx(6)
    assert "overtime costs more than the unmet penalty" in res["unmet"][0]["binding"]
    assert solve([p], unmet_penalty=400)["summary"]["total_cost"] == pytest.approx(1800)


def test_coverage_never_double_counts_and_hires_persist():
    # One hire covers every later week (it persists, eroding 10% a week from W3): coefs
    # 1, 0.9, 0.81. Gap 1 in W2 only... the class must still be priced for all its weeks.
    weeks = W[:4]
    o = ClassOption(week=W[0], start_date=W[0], production_week=W[1], coef={W[1]: 1.0, W[2]: 0.9, W[3]: 0.81},
                    train_weeks=[W[0]], per_hire=100, trainee_pay=50, production_pay=(1 + 0.9 + 0.81) * 100)
    p = plan(1, [0, 0, 1.8, 0], weeks=weeks, options=[o], agency_cost_fte=flat(10000.0, weeks))
    res = solve([p])
    # 1.8 / 0.9 = 2 starters: 2 x (100 + 50 + 271) = 842.
    assert res["summary"]["starters"] == 2 and res["summary"]["total_cost"] == pytest.approx(842.0)
    assert res["summary"]["hiring_cost_parts"] == {"one_off": 200.0, "trainee_pay": 100.0, "production_pay": 542.0}


# ---------------------------------------------------------------------------
# Optimality against brute force on tiny portfolios
# ---------------------------------------------------------------------------

def _brute(plans: list[PlanModel], pools: dict[str, Pool], penalty: float, max_starters: int = 6) -> float:
    """Enumerate integer starters per class option; given the hires, each week's
    remainder is covered greedily by the cheapest of overtime (capped), agency and the
    unmet penalty (exact for one week with box bounds). No lending here."""
    opts = [(p, o) for p in plans for o in p.options]
    best = float("inf")
    for sizes in itertools.product(range(max_starters + 1), repeat=len(opts)):
        ok = True
        trainees: dict[tuple[str, str], float] = {}
        for (p, o), x in zip(opts, sizes):
            if x and ((p.min_size and x < p.min_size) or (p.max_size and x > p.max_size)):
                ok = False
            for t in o.train_weeks:
                trainees[(p.pool, t)] = trainees.get((p.pool, t), 0) + x
        for (key, t), v in trainees.items():
            cap = pools.get(key).max_trainees if pools.get(key) else None
            if cap is not None and v > cap:
                ok = False
        if not ok:
            continue
        total = sum(x * o.cost for (p, o), x in zip(opts, sizes))
        for p in plans:
            for w in p.weeks:
                left = p.gap.get(w, 0.0) - sum(x * o.coef.get(w, 0.0) for (pp, o), x in zip(opts, sizes) if pp is p)
                if left <= 1e-9:
                    continue
                levers = [(penalty, float("inf"))]
                if p.ot_cost_fte.get(w) is not None:
                    levers.append((p.ot_cost_fte[w], p.ot_cap_fte.get(w, 0.0)))
                if p.agency_cost_fte.get(w) is not None:
                    levers.append((p.agency_cost_fte[w], float("inf")))
                for unit, cap in sorted(levers):
                    take = min(left, cap)
                    total += take * unit
                    left -= take
                    if left <= 1e-9:
                        break
        best = min(best, total)
    return best


@pytest.mark.parametrize("seed", range(12))
def test_matches_brute_force(seed):
    rnd = random.Random(seed)
    weeks = W[:5]
    plans = []
    for pid in (1, 2):
        opts = []
        for s in rnd.sample(range(3), 2):
            prod = s + rnd.randint(1, 2)
            keep = rnd.choice([1.0, 0.9])
            opts.append(option(s, prod, per_hire=rnd.choice([100, 400, 900]), weekly=rnd.choice([50, 150]),
                               weeks=weeks, keep=keep))
        plans.append(plan(pid, [round(rnd.uniform(0, 3), 1) for _ in weeks], weeks=weeks, options=opts, pool="S",
                          ot_cost_fte=flat(rnd.choice([120.0, 250.0]), weeks), ot_cap_fte=flat(rnd.choice([0.3, 1.0]), weeks),
                          agency_cost_fte={w: (rnd.choice([300.0, 600.0]) if i >= 1 else None) for i, w in enumerate(weeks)},
                          min_size=rnd.choice([None, 2]), max_size=rnd.choice([None, 4])))
    pools = {"S": Pool("S", max_trainees=rnd.choice([None, 3, 5]))}
    penalty = 2000.0
    res = solve(plans, pools, Levers(lending=False), unmet_penalty=penalty)
    got = res["summary"]["total_cost"] + penalty * res["summary"]["unmet_fte_weeks"]
    assert got == pytest.approx(_brute(plans, pools, penalty), rel=1e-4, abs=0.5)


def test_solves_a_business_area_of_ten_plans_quickly():
    # 10 plans x 52 weeks with every lever and limit on: well inside the 5 s budget.
    rnd = random.Random(7)
    weeks = [(dt.date(2027, 1, 4) + dt.timedelta(weeks=k)).isoformat() for k in range(52)]
    plans = []
    for pid in range(10):
        opts = []
        for s in range(0, 46):
            coef = {w: 0.9 * (0.99 ** (k - s - 6)) for k, w in enumerate(weeks) if k >= s + 6}
            opts.append(ClassOption(week=weeks[s], start_date=weeks[s], production_week=weeks[s + 6], coef=coef,
                                    train_weeks=weeks[s:s + 4], per_hire=1500, trainee_pay=3000,
                                    production_pay=sum(coef.values()) * 600))
        gap = [max(rnd.gauss(3, 3), 0) for _ in weeks]
        spare = [max(rnd.gauss(1, 2), 0) if g == 0 else 0 for g in gap]
        plans.append(plan(pid, gap, spare=spare, weeks=weeks, options=opts, pool=f"site{pid % 3}", group=f"g{pid % 2}",
                          ot_cost_fte=flat(900.0, weeks), ot_cap_fte=flat(0.8, weeks), min_size=4, max_size=15,
                          min_gap_weeks=3, agency_cost_fte={w: (1100.0 if k >= 2 else None) for k, w in enumerate(weeks)}))
    pools = {f"site{k}": Pool(f"site{k}", max_trainees=40, max_classes=3) for k in range(3)}
    res = optimise(plans, pools, Levers(), time_limit=5.0)
    assert res["status"] == "ok" and res["solver"]["time_s"] < 8
    assert check_feasible(plans, pools, res) == []
    assert res["solver"]["mip_gap"] is None or res["solver"]["mip_gap"] < 0.05


# ---------------------------------------------------------------------------
# The optimiser's fast coefficients equal the hiring solver's keep()
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("extra", [
    {},
    {"planned_attrition_annual_pct": 26, "throughput_train_pct": 80, "throughput_nest_pct": 90},
    {"tenure_attrition_bands": [{"from_months": 0, "to_months": 3, "rate_pct": 2},
                                {"from_months": 3, "to_months": None, "rate_pct": 0.5}]},
    {"hiring_start_weekdays": [2], "sda_weeks": 2, "sda_productivity_pct": [50, 75]},
])
def test_coefficients_match_the_hiring_solver(extra):
    from app.calc.engine import PlanInputs
    from app.routers.planning import _hiring_context

    weeks = [dt.date(2030, 1, 7) + dt.timedelta(weeks=i) for i in range(20)]
    p = {"id": 1, "plan_type": "FTE Demand Based", "start_week": weeks[0].isoformat(), "end_week": weeks[-1].isoformat(),
         "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"bo_shrinkage_pct": 0.3, "nesting_weeks": 2, **extra}
    inp = PlanInputs(plan=p, settings_for=lambda d: s,
                     demand_rows=[{"week": w.isoformat(), "productive_fte": 14} for w in weeks],
                     roster=[{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(5)])
    hc = _hiring_context(inp, {"training_weeks": 4, "nesting_weeks": 2})
    for start in weeks[:8]:
        prod = start + dt.timedelta(weeks=hc["lead"])
        fast = hc["coefs"](start)
        for w in weeks:
            assert fast.get(w.isoformat(), 0.0) == pytest.approx(hc["keep"](start, prod, w), abs=1e-12), (start, w)


# ---------------------------------------------------------------------------
# New hires in post never pass the largest gap (spec 0013)
# ---------------------------------------------------------------------------

def test_starters_never_pass_the_largest_gap_to_offset_later_leavers():
    # One class option whose starters erode 1.0, 0.8, 0.6, 0.5 while the gap grows 1, 2, 5, 10.
    # The largest gap is 10, so 10 start: they give 10, 8, 6, 5 and week 4 stays 5 short. Covering
    # week 4 from this one class would take 20 people, 19 more than week 1 needs.
    weeks = W[:4]
    opt = ClassOption(week="2026-11-02", start_date="2026-11-02", production_week=weeks[0],
                      coef=dict(zip(weeks, [1.0, 0.8, 0.6, 0.5])), train_weeks=["2026-11-02"],
                      per_hire=100, trainee_pay=0, production_pay=0)
    p = plan(1, [1, 2, 5, 10], weeks=weeks, options=[opt])
    res = solve([p], levers=Levers(hiring=True, overtime=False, agency=False, lending=False))
    assert res["plans"][0]["starters"] == 10
    assert res["summary"]["unmet_fte_weeks"] == pytest.approx(5)
    assert "new hires limited to the largest gap" in res["unmet"][0]["binding"]
    # A later class replaces the leavers: 10 + 5 people, never more than 10 in post, nothing short.
    p.options = [opt, option(2, 3, per_hire=100, weeks=weeks)]
    res = solve([p], levers=Levers(overtime=False, agency=False, lending=False))
    assert [c["starters"] for c in res["plans"][0]["classes"]] == [10, 5]
    assert res["summary"]["unmet_fte_weeks"] == 0


def test_nobody_is_hired_only_to_fill_nesting_weeks():
    # 4 FTE short from W1; a starter gives 0.6 while nesting (W1) and 1.0 from W2 on. Filling W1
    # took 4 / 0.6 = 7 starters, 3 more than the team needs from W2 on. Now 4 start: W1 has
    # 4 x 0.6 = 2.4 and stays 1.6 short.
    o = option(0, 1, per_hire=100)
    o.coef[W[1]] = 0.6
    p = plan(1, [0, 4, 4, 4, 4, 4], options=[o])
    for penalty in (None, 1e6):        # whether or not an unmet FTE-week has a price
        res = solve([p], unmet_penalty=penalty)
        assert res["plans"][0]["starters"] == 4
        assert res["summary"]["unmet_fte_weeks"] == pytest.approx(1.6)
        assert [g["weeks"] for g in res["unmet"]] == [[W[1]]]
        assert "new hires limited to the largest gap" in res["unmet"][0]["binding"]
    # Part of a person rounds up: 3.2 FTE short is 4 people; a 90 % pass rate makes 4 / 0.9 = 5.
    p.gap = {w: g * 0.8 for w, g in p.gap.items()}
    assert solve([p])["plans"][0]["starters"] == 4
    assert solve([plan(1, [0, 4, 4, 4, 4, 4], options=[option(0, 1, keep=0.9)])])["plans"][0]["starters"] == 5
    # A class cannot be smaller than the minimum size, so one class of 6 is still allowed.
    p.min_size, p.max_size = 6, 12
    assert solve([p])["plans"][0]["starters"] == 6


def test_a_gap_no_class_can_reach_does_not_raise_the_limit():
    # 10 short in W0, before any class can help, and 4 short from W1: 4 people, not 7.
    o = option(0, 1, per_hire=100)
    o.coef[W[1]] = 0.6
    res = solve([plan(1, [10, 4, 4, 4, 4, 4], options=[o])])
    assert res["plans"][0]["starters"] == 4


@pytest.mark.parametrize("seed", range(15))
def test_single_class_option_matches_brute_force(seed):
    # Random decaying coefficients and random gaps (hiring only, unmet priced far above hiring):
    # the starters cover the largest gap when they reach production, whatever leaves later.
    rnd = random.Random(100 + seed)
    weeks = W[:5]
    a, coef = rnd.uniform(0.4, 1.0), {}
    for w in weeks:
        coef[w] = round(a, 3)
        a *= rnd.uniform(0.5, 1.0)
    gaps = [round(rnd.uniform(0, 12), 1) for _ in weeks]
    opt = ClassOption(week="2026-11-02", start_date="2026-11-02", production_week=weeks[0], coef=coef,
                      train_weeks=["2026-11-02"], per_hire=50, trainee_pay=0, production_pay=0)
    p = plan(1, gaps, weeks=weeks, options=[opt])
    res = solve([p], levers=Levers(hiring=True, overtime=False, agency=False, lending=False), unmet_penalty=1e6)
    want = math.ceil(max(gaps) / coef[weeks[0]] - 1e-9)
    assert res["plans"][0]["starters"] == want
    left = sum(max(g - want * coef[w], 0) for w, g in zip(weeks, gaps))
    assert res["summary"]["unmet_fte_weeks"] == pytest.approx(left, abs=0.01)


# ---------------------------------------------------------------------------
# R4-4: the build is fast and the whole call honours its deadline
# ---------------------------------------------------------------------------

def _big(n_plans, n_weeks):
    weeks = [(dt.date(2027, 1, 4) + dt.timedelta(weeks=i)).isoformat() for i in range(n_weeks)]
    out = []
    for i in range(n_plans):
        # Every plan is short and spare in alternate weeks, all in one group: the worst case
        # for lending (each team can lend to every other).
        out.append(PlanModel(plan_id=i + 1, name=f"p{i}", weeks=weeks, ft_hours=40, group="g",
                             gap={w: (3.0 if (k + i) % 2 else 0.0) for k, w in enumerate(weeks)},
                             spare={w: (0.0 if (k + i) % 2 else 5.0) for k, w in enumerate(weeks)},
                             ot_cap_fte=flat(1, weeks), ot_cost_fte=flat(1500, weeks), agency_cost_fte=flat(1200, weeks)))
    return out


def test_api_maximum_portfolio_solves_within_the_time_limit():
    # 40 plans x 156 weeks (the API's limits) used to take ~18 s for a 5 s limit.
    t = time.perf_counter()
    res = optimise(_big(40, 156), {}, Levers(hiring=False), time_limit=5.0)
    wall = time.perf_counter() - t
    assert res["status"] == "ok" and wall < 5.0, wall
    assert res["summary"]["unmet_fte_weeks"] == 0


def test_deadline_already_passed_still_returns_a_plan():
    res = optimise(_big(6, 20), {}, Levers(hiring=False), time_limit=5.0, deadline=time.perf_counter() - 30)
    assert res["status"] == "ok" and res["solver"]["solve_budget_s"] == 0.5


def test_loan_cost_enters_the_objective_and_the_breakdown():
    # A is 2 short for 6 weeks, B has 5 spare. Loans at 100 per FTE-week lent: 2 / 0.8 = 2.5 lent
    # a week -> 15 FTE-weeks x 100 = 1,500, cheaper than overtime (2 x 6 x 300 = 3,600).
    a = plan(1, [2] * 6, ot_cost_fte=flat(300.0), ot_cap_fte=flat(10.0), efficiency=0.8)
    b = plan(2, [0] * 6, spare=[5] * 6, max_lend=0.6)
    res = solve([a, b], loan_cost=100.0)
    assert res["summary"]["cost_by_lever"]["lending"] == pytest.approx(1500.0)
    assert res["summary"]["total_cost"] == pytest.approx(1500.0)
    assert res["plans"][0]["cost"]["lending"] == pytest.approx(1500.0)
    # At 300 per FTE-week lent a loan costs 300 / 0.8 = 375 per effective FTE-week: overtime wins.
    res = solve([a, b], loan_cost=300.0)
    assert res["loans"] == [] and res["summary"]["total_cost"] == pytest.approx(3600.0)


def test_comparison_is_like_for_like():
    from app.routers.optimiser import _comparison

    q = {"penalty": None}
    assert _comparison(q, {"total_cost": 100.0, "unmet_fte_weeks": 0.0}, 150.0, 0.0, True)["saving"] == 50.0
    # Cover-all mode, the optimiser leaves more unmet: no saving, a note instead.
    c = _comparison(q, {"total_cost": 0.0, "unmet_fte_weeks": 12.0}, 150.0, 0.0, True)
    assert c["saving"] is None and "12.0 more FTE-weeks unmet" in c["saving_note"]
    c = _comparison(q, {"total_cost": 200.0, "unmet_fte_weeks": 0.0}, 150.0, 4.0, True)
    assert c["saving"] is None and "covers 4.0 more FTE-weeks" in c["saving_note"]
    # Priced mode: penalty-inclusive totals on both sides.
    c = _comparison({"penalty": 1100.0}, {"total_cost": 0.0, "unmet_fte_weeks": 58.8}, 0.0, 120.0, True)
    assert c["saving"] == pytest.approx(67320.0) and c["like_for_like"]


def test_unmet_cost_uses_unrounded_fte_weeks():
    """Review RB6-12: the unmet cost used per-plan FTE-weeks rounded to 0.01 (off by up to
    ~30 in the currency); it is now penalty x the exact uncovered FTE-weeks."""
    gaps = [0.004, 1.236, 0.333, 2.006, 0.004, 0.777]
    plans = [plan(1, gaps), plan(2, [g / 3 for g in gaps])]
    res = solve(plans, unmet_penalty=1000.0, levers=Levers(hiring=False, overtime=False, agency=False, lending=False))
    exact = sum(gaps) * (1 + 1 / 3)
    assert res["summary"]["unmet_cost"] == pytest.approx(1000.0 * exact, abs=0.01)
    assert res["summary"]["unmet_fte_weeks"] == pytest.approx(exact, abs=0.005)


def test_a_large_need_is_split_into_classes_apply_accepts():
    # RC7-3: with no Hiring limits the optimiser proposed one class of 5,000, which its own
    # Apply refused (at most 1,000 per class). The router now passes the shared cap.
    from app.calc.supply_model import MAX_CLASS_SIZE

    p = plan(1, [0, 0, 2400, 2400, 2400, 2400], options=[option(0, 2, per_hire=100)], max_size=MAX_CLASS_SIZE,
             agency_cost_fte=flat(1e7))
    res = solve([p], levers=Levers(overtime=False, agency=False, lending=False))
    (cls,) = res["plans"][0]["classes"]
    assert cls["starters"] == 2400 and cls["classes"] == 3
    assert max(cls["class_sizes"]) <= MAX_CLASS_SIZE and sum(cls["class_sizes"]) == 2400


def test_captive_run_never_mentions_agency():
    """RD9-5: with no agency rate on any plan, unmet weeks said "no agency rate (Settings › Cost)"
    or "agency switched off". Agency is not a lever there at all."""
    p = plan(1, [1] * 6, options=[option(0, 3, per_hire=500, weekly=500)], hire_from_week=W[3])
    p.agency_why = {w: "no agency rate (Settings › Cost)" for w in W}
    res = solve([p], levers=Levers(agency=False, agency_offered=False, lending=False))
    assert res["unmet"], "W0-W2 stay short before the first class"
    assert all("agency" not in b for g in res["unmet"] for b in g["binding"])


@pytest.mark.parametrize("penalty", [None, 1_000_000.0])
def test_starts_blocked_by_an_existing_class_say_so(penalty):
    # A class already starts in W1 and starts must be 8 weeks apart, so none of W0-W4 can start:
    # the reason was "hiring limits", or "hiring costs more than the unmet penalty" (B03-1).
    p = plan(1, [0, 0, 0, 0, 0, 5], options=[option(k, k + 1, per_hire=300) for k in range(5)],
             min_gap_weeks=8, max_size=1000, existing_starts=[W[1]])
    res = solve([p], unmet_penalty=penalty)
    (u,) = res["unmet"]
    assert "minimum weeks between class starts" in str(u)
    assert "hiring limits" not in str(u) and "hiring costs more" not in str(u)


def test_a_free_start_that_is_too_dear_still_says_so():
    # W0 is within 2 weeks of the class in W1, W3 is free but costs 300 against a penalty of 10.
    p = plan(1, [0, 0, 0, 0, 1, 1], options=[option(0, 2, per_hire=300), option(3, 4, per_hire=300)],
             min_gap_weeks=2, max_size=1000, existing_starts=[W[1]])
    (u,) = solve([p], unmet_penalty=10.0)["unmet"]
    assert "hiring costs more than the unmet penalty" in str(u)
    assert "minimum weeks" not in str(u)


def test_loan_cost_is_reported_when_there_is_nothing_to_solve():
    assert solve([], loan_cost=5)["summary"]["loan_cost_per_fte_week"] == 5
