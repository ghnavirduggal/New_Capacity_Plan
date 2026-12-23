"""Cost view of a plan: hand-checked cost rows and the "close the gap" comparison."""

import datetime as dt

import pytest

from app.calc import engine, supply_model
from app.calc.cost import CostConfig, close_gap, cost_scope_keys, make_resolver, validate_settings
from app.calc.engine import PlanInputs, compute

MON = dt.date(2030, 1, 7)
W0, W1 = MON, MON + dt.timedelta(weeks=1)
iso = lambda d: d.isoformat()  # noqa: E731


def _solve(weeks, req, sup, this_w, train_weeks=4, nest_weeks=2):
    """The hiring solve close-the-gap uses (supply_model.solve_hiring, as in the
    close-gap endpoint): no buffer, no hiring limits, no attrition."""
    shortfall = [max(req[w] - sup.get(w, 0.0), 0.0) for w in weeks]
    out = supply_model.solve_hiring(weeks, shortfall, this_w, train_weeks, nest_weeks, supply_model.HiringLimits(),
                                    lambda start, prod, week: 1.0)
    return {"shortfall": shortfall, "added": out["added"], "residual": out["residual"], "classes": out["classes"],
            "too_soon": out["too_soon"]}


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def cfg(**scoped):
    """Global: GBP reporting, INR worth 0.01 GBP. Pune site: INR and the plan's rates."""
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {"reporting_currency": "GBP", "fx_rates": {"INR": 0.01}}}],
                "site|Pune": [{"effective_date": "2029-01-01", "settings": {"currency": "INR", **scoped}}]}
    plan = {"business_area": "Retail", "site": "Pune"}
    return CostConfig(make_resolver(versions, cost_scope_keys(plan)), as_of=dt.date(2030, 1, 1))


# Loaded annual cost 36,400 -> 100 a day (/364), 700 a week (/52), 17.50 an hour (/52/40 h).
# Overtime = 17.50 x premium 1.5 = 26.25 an hour. Cost per hire 1,000.
RATES = {"annual_cost_per_fte": 36400, "overtime_premium": 1.5, "cost_per_hire": 1000}


def plan_inputs(cost=None, budget=None):
    plan = {"plan_type": "FTE Demand Based", "start_week": iso(W0), "end_week": iso(W1), "channel": "Back Office",
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail", "site": "Pune"}
    s = {"bo_shrinkage_pct": 0.3, "shrinkage_pct": 0.3}
    return PlanInputs(
        plan=plan, settings_for=lambda d: s,
        demand_rows=[{"week": iso(w), "productive_fte": 14} for w in (W0, W1)],          # total = 14 / 0.7 = 20 FTE
        roster=[{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(10)],  # 10 FTE in production
        classes=[{"class_reference": "C1", "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 0, "grads_needed": 2}],
        overrides={"fw": {"Overtime Hours (#)": {iso(W0): 80}}},                          # 80 h = 2 FTE in W0
        budget_rows=budget or [], cost=cost)


def crow(res, metric):
    return next(r for r in res["cost"]["rows"] if r["metric"] == metric)


def test_cost_rows_week_grain_hand_checked():
    res = compute(plan_inputs(cfg(**RATES), budget=[{"week": iso(W0), "budget_fte": 15}]), "week")
    w0, w1 = iso(W0), iso(W1)
    # Supply: W0 10 FTE x 7 days x 100 = 7,000; W1 the class has graduated: 12 x 700 = 8,400.
    assert crow(res, "Supply Cost")[w0] == pytest.approx(7000)
    assert crow(res, "Supply Cost")[w1] == pytest.approx(8400)
    # Overtime: 80 h x 26.25 = 2,100.
    assert crow(res, "Overtime Cost")[w0] == pytest.approx(2100)
    assert crow(res, "Overtime Cost")[w1] == pytest.approx(0)
    # Hiring: 2 hires x 1,000 + 2 trainees x 7 days x 100 = 3,400.
    assert crow(res, "Hiring Cost")[w0] == pytest.approx(3400)
    assert crow(res, "Total Cost")[w0] == pytest.approx(7000 + 2100 + 3400)
    assert crow(res, "Total Cost")[w1] == pytest.approx(8400)
    # Gap: required 20 - supply 12 (10 + 2 OT in W0; 12 graduates in W1) = 8 FTE x 700 = 5,600.
    assert crow(res, "Cost of FTE Gap")[w0] == pytest.approx(5600)
    assert crow(res, "Cost of FTE Gap")[w1] == pytest.approx(5600)
    # Budget 15 FTE x 700 = 10,500 in W0; no budget in W1; no actuals in the future.
    assert crow(res, "Budgeted Cost")[w0] == pytest.approx(10500)
    assert crow(res, "Budgeted Cost")[w1] is None
    assert crow(res, "Actual Cost")[w0] is None
    c = res["cost"]
    assert c["currency"] == "INR" and c["reporting_currency"] == "GBP" and c["fx_to_reporting"] == 0.01
    assert c["totals"]["Total Cost"] == pytest.approx(12500 + 8400)


def test_day_and_month_add_up_to_the_week():
    week = compute(plan_inputs(cfg(**RATES)), "week")
    day = compute(plan_inputs(cfg(**RATES)), "day")
    month = compute(plan_inputs(cfg(**RATES)), "month")
    # Monday: supply 10 x 100 = 1,000; overtime 80 h over 5 days = 16 h x 26.25 = 420;
    # hiring 2 x 1,000 + 2 x 100 = 2,200.
    assert crow(day, "Supply Cost")[iso(W0)] == pytest.approx(1000)
    assert crow(day, "Overtime Cost")[iso(W0)] == pytest.approx(420)
    assert crow(day, "Hiring Cost")[iso(W0)] == pytest.approx(2200)
    for m in ("Supply Cost", "Overtime Cost", "Hiring Cost", "Total Cost"):
        days = sum(crow(day, m)[iso(W0 + dt.timedelta(days=i))] for i in range(7))
        assert days == pytest.approx(crow(week, m)[iso(W0)])
        # January 2030 holds both plan weeks.
        assert crow(month, m)["2030-01-01"] == pytest.approx(crow(week, m)[iso(W0)] + crow(week, m)[iso(W1)])


def test_part_timer_costs_pro_rata_and_overtime_rate_override():
    # A 20-hour part-timer is 0.5 FTE: 0.5 x 700 = 350 a week. An explicit overtime
    # rate (30) replaces base x premium: 80 h x 30 = 2,400.
    inp = plan_inputs(cfg(**{**RATES, "overtime_hourly_rate": 30}))
    inp.roster = [{"brid": "P1", "role": "Agent", "ftpt_status": "PT"}]
    inp.classes = []
    res = compute(inp, "week")
    assert crow(res, "Supply Cost")[iso(W0)] == pytest.approx(350)
    assert crow(res, "Overtime Cost")[iso(W0)] == pytest.approx(2400)


def test_no_cost_settings_leaves_rows_empty_and_plan_numbers_unchanged():
    plain = compute(plan_inputs(), "week")
    assert "cost" not in plain
    empty = compute(plan_inputs(cfg()), "week")   # currency only, no loaded cost
    assert empty["cost"]["configured"] is False
    assert all(v is None for r in empty["cost"]["rows"] for k, v in r.items() if k != "metric")
    priced = compute(plan_inputs(cfg(**RATES)), "week")
    assert priced["upper"] == plain["upper"] and priced["tables"] == plain["tables"]


def test_effective_dated_cost_applies_from_its_date():
    # From W1 the loaded cost rises to 72,800 (200 a day): W1 supply = 12 x 1,400 = 16,800.
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {"reporting_currency": "GBP"}}],
                "Retail": [{"effective_date": "2029-01-01", "settings": RATES},
                           {"effective_date": iso(W1), "settings": {**RATES, "annual_cost_per_fte": 72800}}]}
    c = CostConfig(make_resolver(versions, cost_scope_keys({"business_area": "Retail", "site": "Pune"})), as_of=dt.date(2030, 1, 1))
    res = compute(plan_inputs(c), "week")
    assert crow(res, "Supply Cost")[iso(W0)] == pytest.approx(7000)
    assert crow(res, "Supply Cost")[iso(W1)] == pytest.approx(16800)
    assert res["cost"]["currency"] == "GBP"   # no site currency in this config: the reporting currency


def test_validation_reasons():
    ok, errs = validate_settings({"annual_cost_per_fte": "30000", "currency": "gbp"}, tenant_wide=False)
    assert ok == {"annual_cost_per_fte": 30000.0, "currency": "GBP"} and not errs
    _, errs = validate_settings({"annual_cost_per_fte": -1, "currency": "pounds", "fx_rates": {"INR": 0.01}, "bogus": 1},
                                tenant_wide=False)
    assert any("annual_cost_per_fte" in e for e in errs)
    assert any("3-letter" in e for e in errs)
    assert any("fx_rates can only be set" in e for e in errs)
    assert any("unknown setting 'bogus'" in e for e in errs)
    _, errs = validate_settings({"fx_rates": {"INR": 0}, "overtime_premium": 9}, tenant_wide=True)
    assert len(errs) == 2


# ---- Close the gap: the Help page's worked example ----------------------------------

def test_close_the_gap_worked_example():
    """12 FTE short for 8 weeks (weeks 9-16 of a 16-week plan), 100 FTE supply.

    Rates (GBP): loaded cost 30,000 a year -> 576.92 a week; FT 37.5 h -> base 15.38 an hour;
    overtime x1.5 = 23.08 an hour, capped at 10 % of supply hours; agency 24.00 an hour;
    cost per hire 2,500; training 4 + nesting 2 weeks.

    (a) Hire 12 (class starts in week 3):  12 x 2,500                 = 30,000.00
        training + nesting salary          12 x 576.92 x 6 weeks      = 41,538.46
        salary in production               12 x 576.92 x 8 weeks      = 55,384.62
                                                                total = 126,923.08 for 96 FTE-weeks
    (b) Overtime: need 12 x 37.5 = 450 h a week, cap 10 % x 100 x 37.5 = 375 h
        375 h x 8 weeks x 23.08 = 69,230.77 for 80 FTE-weeks; 2 FTE short in all 8 weeks
    (c) Agency: 12 x 37.5 h x 8 weeks = 3,600 h x 24 = 86,400.00 for 96 FTE-weeks
    (d) Blend: hiring costs 1,322.12 per FTE-week, more than overtime (37.5 x 23.08 = 865.38),
        so no hiring: overtime to its cap (69,230.77) + agency for 2 FTE x 37.5 h x 8 x 24 = 14,400
        = 83,630.77 for all 96 FTE-weeks.
    """
    this_w = dt.date(2029, 12, 31)   # the Monday of "today" (2030-01-01)
    weeks = [iso(this_w + dt.timedelta(weeks=k)) for k in range(1, 17)]
    req = {w: (112.0 if k >= 8 else 100.0) for k, w in enumerate(weeks)}
    sup = {w: 100.0 for w in weeks}
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {
        "reporting_currency": "GBP", "currency": "GBP", "annual_cost_per_fte": 30000, "overtime_premium": 1.5,
        "max_overtime_pct": 10, "agency_cost_per_hour": 24, "cost_per_hire": 2500}}]}
    c = CostConfig(make_resolver(versions, ["global"]), as_of=dt.date(2030, 1, 1))
    solved = _solve(weeks, req, sup, this_w)
    out = close_gap(c, weeks, req, sup, 37.5, dt.date(2030, 1, 1), solved, 4, 2)
    assert out["status"] == "ok" and out["gap_fte_weeks"] == 96 and out["weeks_short"] == 8
    opt = {o["key"]: o for o in out["options"]}
    assert opt["hiring"]["cost"] == pytest.approx(126923.08, abs=0.01)
    assert opt["hiring"]["fte_weeks_covered"] == 96 and opt["hiring"]["weeks_not_covered_count"] == 0
    assert opt["hiring"]["detail"]["classes"][0]["start_week"] == weeks[2]
    assert opt["overtime"]["cost"] == pytest.approx(69230.77, abs=0.01)
    assert opt["overtime"]["fte_weeks_covered"] == 80 and opt["overtime"]["weeks_not_covered_count"] == 8
    assert opt["agency"]["cost"] == pytest.approx(86400.00, abs=0.01)
    assert opt["blend"]["cost"] == pytest.approx(83630.77, abs=0.01)
    assert opt["blend"]["fte_weeks_covered"] == 96 and opt["blend"]["detail"]["uses_hiring"] is False
    assert out["cheapest_per_fte_week"] == "overtime" and out["agency_offered"] is True


def test_close_the_gap_hiring_too_late_and_not_configured():
    # A gap starting next week cannot be closed by a 6-week hiring pipeline.
    this_w = dt.date(2029, 12, 31)
    weeks = [iso(this_w + dt.timedelta(weeks=k)) for k in range(1, 5)]
    req = {w: 110.0 for w in weeks}
    sup = {w: 100.0 for w in weeks}
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {"annual_cost_per_fte": 30000, "agency_cost_per_hour": 24}}]}
    c = CostConfig(make_resolver(versions, ["global"]), as_of=dt.date(2030, 1, 1))
    solved = _solve(weeks, req, sup, this_w)
    out = close_gap(c, weeks, req, sup, 40, dt.date(2030, 1, 1), solved, 4, 2)
    opt = {o["key"]: o for o in out["options"]}
    assert opt["hiring"]["fte_weeks_covered"] == 0 and opt["hiring"]["weeks_not_covered_count"] == 4
    assert opt["agency"]["fte_weeks_covered"] == 40          # 10 FTE x 4 weeks, available at once
    none = CostConfig(make_resolver({}, ["global"]), as_of=dt.date(2030, 1, 1))
    assert close_gap(none, weeks, req, sup, 40, dt.date(2030, 1, 1), solved, 4, 2)["status"] == "not_configured"


def test_captive_operation_without_agency_rate_is_not_offered_agency():
    """No agency rate (a captive operation with no third-party staff): close-the-gap offers
    hiring, overtime and the blend only; the blend fills with overtime alone. Same figures as
    the worked example otherwise (overtime 69,230.77 for 80 FTE-weeks)."""
    this_w = dt.date(2029, 12, 31)
    weeks = [iso(this_w + dt.timedelta(weeks=k)) for k in range(1, 17)]
    req = {w: (112.0 if k >= 8 else 100.0) for k, w in enumerate(weeks)}
    sup = {w: 100.0 for w in weeks}
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {
        "reporting_currency": "GBP", "currency": "GBP", "annual_cost_per_fte": 30000, "overtime_premium": 1.5,
        "max_overtime_pct": 10, "cost_per_hire": 2500}}]}
    c = CostConfig(make_resolver(versions, ["global"]), as_of=dt.date(2030, 1, 1))
    out = close_gap(c, weeks, req, sup, 37.5, dt.date(2030, 1, 1), _solve(weeks, req, sup, this_w), 4, 2)
    assert out["agency_offered"] is False
    opt = {o["key"]: o for o in out["options"]}
    assert set(opt) == {"hiring", "overtime", "blend"}
    assert "agency" not in opt["blend"]["detail"]["parts"] and "agency" not in opt["blend"]["detail"]["note"]
    assert opt["blend"]["cost"] == pytest.approx(69230.77, abs=0.01)     # overtime to its cap; 2 FTE stay short
    assert opt["blend"]["fte_weeks_covered"] == 80


# ---- Review round 2 -----------------------------------------------------------------

def test_gap_cost_agrees_at_day_week_and_month():
    """R2-2: 4 weeks across a month boundary (21 Jan - 17 Feb 2030), 20 FTE required, 10 in
    supply, 36,400 a year (100 a day). The 10-FTE gap is netted within each week and
    costed on all 7 days: 10 x 100 x 28 days = 28,000 at every grain (day grain gave
    20,000 before, because weekend days have no requirement)."""
    weeks = [dt.date(2030, 1, 21) + dt.timedelta(weeks=i) for i in range(4)]
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {"reporting_currency": "GBP", "annual_cost_per_fte": 36400}}]}
    c = CostConfig(make_resolver(versions, ["global"]), as_of=dt.date(2030, 1, 1))
    plan = {"plan_type": "FTE Demand Based", "start_week": iso(weeks[0]), "end_week": iso(weeks[-1]), "channel": "Back Office",
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"bo_shrinkage_pct": 0.3, "shrinkage_pct": 0.3}

    def inp():
        return PlanInputs(plan=plan, settings_for=lambda d: s, demand_rows=[{"week": iso(w), "productive_fte": 14} for w in weeks],
                          roster=[{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(10)], cost=c)
    tot = {}
    for g in ("day", "week", "month"):
        row = crow(compute(inp(), g), "Cost of FTE Gap")
        tot[g] = sum(v for k, v in row.items() if k != "metric" and v is not None)
    assert tot["day"] == pytest.approx(28000) and tot["week"] == pytest.approx(28000) and tot["month"] == pytest.approx(28000)
    # January holds 21 Jan - 3 Feb minus 1-3 Feb: 11 days x 10 x 100 = 11,000; February 17 days = 17,000.
    month = crow(compute(inp(), "month"), "Cost of FTE Gap")
    assert month["2030-01-01"] == pytest.approx(11000) and month["2030-02-01"] == pytest.approx(17000)


def test_gap_cost_month_is_the_sum_of_its_weeks():
    """A surplus week no longer hides a short week of the same month: W0 has 8 FTE short,
    W1 is 8 FTE over. Month = W0's gap only (8 x 700 = 5,600), not max(0, 0) = 0."""
    inp = plan_inputs(cfg(**RATES))
    inp.classes, inp.overrides = [], {}
    inp.demand_rows = [{"week": iso(W0), "productive_fte": 12.6}, {"week": iso(W1), "productive_fte": 1.4}]   # 18 and 2 FTE
    week = crow(compute(inp, "week"), "Cost of FTE Gap")
    assert week[iso(W0)] == pytest.approx(5600) and week[iso(W1)] == pytest.approx(0)
    assert crow(compute(inp, "month"), "Cost of FTE Gap")["2030-01-01"] == pytest.approx(5600)


def test_cost_per_hire_counts_early_dropouts():
    """R2-13: a class with HR results joined 20, early drop-outs 5. Cost per hire is spent on
    all 20 (20 x 1,000 = 20,000 one-off); trainee pay and supply use the 15 who stayed:
    W0 trainee pay = 15 x 7 x 100 = 10,500, so Hiring Cost W0 = 30,500."""
    inp = plan_inputs(cfg(**RATES))
    inp.overrides = {}
    inp.classes = [{"class_reference": "C1", "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 0, "grads_needed": 2,
                    "_joined": 20, "_early_dropouts": 5}]
    res = compute(inp, "week")
    assert crow(res, "Hiring Cost")[iso(W0)] == pytest.approx(20000 + 10500)
    # Everyone dropped out: the recruiting cost is still spent.
    inp.classes[0]["_early_dropouts"] = 20
    assert crow(compute(inp, "week"), "Hiring Cost")[iso(W0)] == pytest.approx(20000)


def _gap_case(planned_ot):
    this_w = dt.date(2029, 12, 31)
    weeks = [iso(this_w + dt.timedelta(weeks=k)) for k in range(1, 3)]
    # 10 FTE contracted + planned overtime (as FTE) in supply; 20 required.
    sup = {w: 10.0 + planned_ot / 40.0 for w in weeks}
    req = {w: 20.0 for w in weeks}
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {**RATES, "max_overtime_pct": 10}}]}
    c = CostConfig(make_resolver(versions, ["global"]), as_of=dt.date(2030, 1, 1))
    solved = _solve(weeks, req, sup, this_w)
    out = close_gap(c, weeks, req, sup, 40, dt.date(2030, 1, 1), solved, 4, 2, {w: planned_ot for w in weeks})
    return {o["key"]: o for o in out["options"]}["overtime"]


def test_overtime_cap_includes_overtime_already_planned():
    """R2-12: 10 FTE contracted = 400 h a week, max 10% = 40 h of overtime in total.
    80 h already planned -> no extra overtime (was 10% x 12 x 40 = 48 h on top);
    20 h planned -> 20 h extra."""
    assert _gap_case(80)["detail"]["hours"] == 0
    assert _gap_case(20)["detail"]["hours"] == pytest.approx(2 * 20)
    assert _gap_case(0)["detail"]["hours"] == pytest.approx(2 * 40)


# ---- R2-9 / R2-10: the solver sizes classes for throughput and production attrition ----

def _solver_plan(extra):
    from app.domain import auto_dates
    from app.routers.planning import REQ_METRICS, _series, _solve_hiring_plan

    weeks = [dt.date(2030, 1, 7) + dt.timedelta(weeks=i) for i in range(20)]
    plan = {"id": 1, "plan_type": "FTE Demand Based", "start_week": iso(weeks[0]), "end_week": iso(weeks[-1]),
            "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"bo_shrinkage_pct": 0.3, "nesting_weeks": 2, **extra}

    def mk(classes):
        return PlanInputs(plan=plan, settings_for=lambda d: s,
                          demand_rows=[{"week": iso(w), "productive_fte": (14 if i < 10 else 28)} for i, w in enumerate(weeks)],
                          roster=[{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(20)], classes=classes)
    h = _solve_hiring_plan(mk([]), {"training_weeks": 4, "nesting_weeks": 2}, no_buffer=True)
    cls = [auto_dates({"class_reference": f"C{i}", "status": "tentative", "emp_type": "full-time", "grads_needed": c["grads_needed"],
                       "training_weeks": 4, "nesting_weeks": 2, "training_start": c.get("start_date") or c["start_week"],
                       "training_end": "", "nesting_start": "", "nesting_end": "", "production_start": ""})
           for i, c in enumerate(h["classes"])]
    res = compute(mk(cls), "week")
    req, sup = _series(res["upper"], REQ_METRICS), _series(res["upper"], ("Projected Supply HC",))
    after = [max(req[w] - sup.get(w, 0.0), 0.0) for w in sorted(req)]
    return h, after


@pytest.mark.parametrize("extra,starters", [
    ({}, [20]),                                                            # control: 20 short from week 11, 100% throughput
    ({"throughput_train_pct": 80, "throughput_nest_pct": 90}, [28]),       # 20 / (0.8 x 0.9) = 27.8 -> 28 starters
    ({"throughput_train_pct": 80, "tenure_attrition_bands": [{"from_months": 0, "to_months": 3, "rate_pct": 2},
                                                             {"from_months": 3, "to_months": None, "rate_pct": 0}]}, None),
    # Review RB-8: Wednesday starts put production mid-week (before: W2 of production 1.43 short = 10 x 2/7);
    # the class starts a week earlier, so the week it was sized for is a full production week -> 20 starters.
    ({"hiring_start_weekdays": [2]}, [20]),
    # Review RB-8: an SDA ramp of 2 weeks at 50 % (before: 5 FTE short in both SDA weeks). The class starts
    # 2 weeks earlier so it is at full output by week 11 -> still 20 starters, no residual gap.
    ({"sda_weeks": 2, "sda_productivity_pct": [50, 50]}, [20]),
])
def test_solver_classes_close_the_gap_once_applied(extra, starters):
    """Requirement steps from 20 to 40 FTE in week 11 with 20 on the roster. The solver's
    classes, applied to the plan, leave no gap (red team: 5.6 FTE short every week with
    80%/90% throughput, because the solver ignored throughput)."""
    h, after = _solver_plan(extra)
    if starters is not None:
        assert [c["grads_needed"] for c in h["classes"]][:1] == starters
    assert max(h["residual"]) < 0.01
    assert max(after) < 0.05, after
    for c in h["classes"]:
        tp = (extra.get("throughput_train_pct", 100) / 100) * (extra.get("throughput_nest_pct", 100) / 100)
        assert c["expected_graduates"] == pytest.approx(c["grads_needed"] * tp, abs=0.01)


def test_close_the_gap_prices_the_starters():
    """Close-the-gap prices the solver's starters: 28 x cost per hire, and trainee pay for
    28 x 4 training weeks + 28 x 0.8 x 2 nesting weeks = 156.8 FTE-weeks."""
    h, _ = _solver_plan({"throughput_train_pct": 80, "throughput_nest_pct": 90})
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {**RATES, "agency_cost_per_hour": 24}}]}
    c = CostConfig(make_resolver(versions, ["global"]), as_of=dt.date(2030, 1, 1))
    solved = {"shortfall": h["shortfall"], "added": h["out"]["added"], "residual": h["residual"], "classes": h["classes"],
              "too_soon": h["too_soon"]}
    out = close_gap(c, h["weeks"], h["req"], h["sup"], 40, dt.date(2030, 1, 1), solved, h["tw"], h["nw"], h["ot_hours"])
    hire = next(o for o in out["options"] if o["key"] == "hiring")["detail"]
    assert hire["new_hires"] == 28 and hire["expected_graduates"] == pytest.approx(20.16)
    assert hire["one_off_hiring_cost"] == pytest.approx(28000)
    assert hire["training_and_nesting_salary"] == pytest.approx(156.8 * 700, abs=0.01)


def test_scope_can_switch_agency_off_under_global_rate():
    """RD9-4: a captive site under an organisation-wide agency rate could not turn agency off (a
    blank inherited the rate; 0 priced agency as free, the "cheapest" option)."""
    this_w = dt.date(2029, 12, 31)
    weeks = [iso(this_w + dt.timedelta(weeks=k)) for k in range(1, 5)]
    req = {w: 110.0 for w in weeks}
    sup = {w: 100.0 for w in weeks}
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {"annual_cost_per_fte": 30000, "agency_cost_per_hour": 24}}],
                "site|Captive": [{"effective_date": "2029-01-01", "settings": {"agency_available": False}}]}
    c = CostConfig(make_resolver(versions, ["global", "site|Captive"]), as_of=dt.date(2030, 1, 1))
    out = close_gap(c, weeks, req, sup, 40, dt.date(2030, 1, 1), _solve(weeks, req, sup, this_w), 4, 2)
    assert out["agency_offered"] is False and "agency" not in {o["key"] for o in out["options"]}


def test_zero_agency_rate_rejected_and_flag_validated():
    from app.calc.cost import validate_settings
    _ok, errs = validate_settings({"agency_cost_per_hour": 0}, tenant_wide=True)
    assert errs and "cannot be 0" in errs[0]
    clean, errs = validate_settings({"agency_available": "false"}, tenant_wide=False)
    assert errs == [] and clean == {"agency_available": False}
    assert validate_settings({"agency_available": "maybe"}, tenant_wide=False)[1]


def test_actual_cost_is_a_flow_to_date(monkeypatch):
    """RB10-2: Actual Cost for the period in progress multiplied the actual FTE by the rate for
    every day of the period, so the same plan read 3,000 at Day grain, 7,000 at Week and 25,000
    at Month. It counts the days up to today, so every grain agrees."""
    monkeypatch.setattr(engine, "TODAY", lambda: W0 + dt.timedelta(days=2))     # Wednesday of W0
    budget = [{"week": iso(w), "budget_headcount": 12} for w in (W0, W1)]
    totals = {}
    for grain in ("day", "week", "month"):
        res = compute(plan_inputs(cost=cfg(**RATES), budget=budget), grain)
        act = crow(res, "Actual Cost")
        var = crow(res, "Actual vs Budget Cost")
        totals[grain] = (sum(v for k, v in act.items() if k != "metric" and v),
                         sum(v for k, v in var.items() if k != "metric" and v))
    # 10 FTE x 100 a day x 3 days (Mon-Wed) = 3,000; budget 12 over the same days = 3,600.
    for grain in totals:
        assert totals[grain][0] == pytest.approx(3000, abs=0.5), (grain, totals)
        assert totals[grain][1] == pytest.approx(3000 - 3600, abs=0.5), (grain, totals)


def test_a_period_after_today_has_no_actual_cost():
    """Review on #118: a period with no day up to today read Actual Cost 0, not blank."""
    from app.calc.cost import CostSeries, plan_cost
    days = [W0 + dt.timedelta(days=i) for i in range(14)]
    ids = [iso(W0), iso(W1)]
    cs = CostSeries(days=days, period_of=lambda d: iso(d - dt.timedelta(days=d.weekday())), ids=ids, ft_hours=40,
                    production={d: 10.0 for d in days}, trainees={}, hires={}, ot_hours={}, gap_week={},
                    budget_fte={p: 12.0 for p in ids}, actual_fte={p: 10.0 for p in ids},
                    today=W0 + dt.timedelta(days=2))
    rows = {r["metric"]: r for r in plan_cost(cfg(**RATES), cs)["rows"]}
    assert rows["Actual Cost"][iso(W0)] == pytest.approx(3000) and rows["Actual Cost"][iso(W1)] is None
    assert rows["Actual vs Budget Cost"][iso(W1)] is None


# ---- Close the gap when rates change, start late or cannot be used -----------------------
# 52,000 a year = 1,000 a week = 25 an hour at 40 h; overtime at 1.5 = 37.50 an hour.

def _dated_gap(versions, n, short_from=0, hiring=None):
    """Options for ``n`` weeks with 100 FTE of supply, 10 FTE short from week ``short_from``."""
    weeks = [iso(MON + dt.timedelta(weeks=k)) for k in range(n)]
    req = {w: (110.0 if k >= short_from else 100.0) for k, w in enumerate(weeks)}
    c = CostConfig(make_resolver({"global": versions[0], "Retail": versions[1]}, ["global", "Retail"]), as_of=MON)
    out = close_gap(c, weeks, req, {w: 100.0 for w in weeks}, 40, MON,
                    hiring or {"added": [0.0] * n, "classes": []}, 4, 2)
    return out, {o["key"]: o for o in out["options"]}


def _since(week, **settings):
    return {"effective_date": iso(MON + dt.timedelta(weeks=week)), "settings": settings}


def test_blend_takes_the_cheaper_stop_gap_of_each_week():
    """Agency costs 40 an hour, then 20 from week 4: overtime (37.50) for 3 weeks = 45,000,
    agency for 3 weeks = 24,000. The order was fixed by the first week: 90,000, dearer than
    agency alone (72,000)."""
    _, opt = _dated_gap(([_since(-50, annual_cost_per_fte=52000, max_overtime_pct=50, agency_cost_per_hour=40),
                          _since(3, annual_cost_per_fte=52000, max_overtime_pct=50, agency_cost_per_hour=20)], []), 6)
    assert opt["overtime"]["cost"] == 90000 and opt["agency"]["cost"] == 72000
    assert opt["blend"]["cost"] == 69000 and opt["blend"]["fte_weeks_covered"] == 60
    assert opt["blend"]["detail"]["parts"]["overtime"]["cost"] == 45000


def test_overtime_is_not_free_in_weeks_without_a_price():
    """The business area's salary applies from week 4, so the first 3 weeks have no overtime
    price: no overtime there (it was used at a cost of 0, and came out cheapest)."""
    out, opt = _dated_gap(([_since(-50, agency_cost_per_hour=20)],
                           [_since(3, annual_cost_per_fte=52000, max_overtime_pct=50)]), 6)
    assert opt["overtime"]["fte_weeks_covered"] == 30 and opt["overtime"]["cost_per_fte_week"] == 1500
    assert opt["overtime"]["weeks_not_covered_count"] == 3
    assert out["cheapest_per_fte_week"] == "agency"
    assert opt["blend"]["cost"] == 48000 and opt["blend"]["fte_weeks_covered"] == 60     # agency, 800 a week


# 10 people hired in week 1 cover the 6 short weeks (weeks 7-12) for 120,000 (2,000 an FTE-week).
HIRE_10 = {"added": [0.0] * 6 + [10.0] * 6, "classes": [{"start_week": iso(MON), "grads_needed": 10}]}


@pytest.mark.parametrize("agency_from", [-50, 1])
def test_a_stop_gap_without_a_rate_yet_does_not_rule_out_hiring(agency_from):
    """Agency costs 2,400 an FTE-week. With its rate starting in week 2, before any shortfall,
    it was compared with hiring at 0: the blend cost 144,000 instead of 120,000."""
    _, opt = _dated_gap(([_since(-50, annual_cost_per_fte=52000, overtime_hourly_rate=90)],
                         [_since(agency_from, agency_cost_per_hour=60)]), 12, 6, HIRE_10)
    assert opt["blend"]["detail"]["uses_hiring"] is True and opt["blend"]["cost"] == 120000


def test_overtime_that_cannot_be_worked_does_not_rule_out_hiring():
    """Maximum overtime 0%: its 1,500 an FTE-week is not on offer, so hiring (2,000) is compared
    with agency (2,400). The blend used to skip hiring and pay 144,000 for agency."""
    _, opt = _dated_gap(([_since(-50, annual_cost_per_fte=52000, max_overtime_pct=0, agency_cost_per_hour=60)], []),
                        12, 6, HIRE_10)
    assert opt["overtime"]["fte_weeks_covered"] == 0 and opt["agency"]["cost"] == 144000
    assert opt["blend"]["detail"]["uses_hiring"] is True and opt["blend"]["cost"] == 120000


def test_max_overtime_percent_text_is_whole_percent():
    # "10%" was stored as 0.1, a 0.1 % cap; the premium stays a multiplier ("150%" = 1.5).
    ok, errs = validate_settings({"max_overtime_pct": "10%", "overtime_premium": "150%"}, tenant_wide=False)
    assert not errs and ok == {"max_overtime_pct": 10.0, "overtime_premium": 1.5}
