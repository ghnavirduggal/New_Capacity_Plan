"""Cost view of a plan: hand-checked cost rows and the "close the gap" comparison."""

import datetime as dt

import pytest

from app.calc import engine, hiring_solver
from app.calc.cost import CostConfig, close_gap, cost_scope_keys, make_resolver, validate_settings
from app.calc.engine import PlanInputs, compute

MON = dt.date(2030, 1, 7)
W0, W1 = MON, MON + dt.timedelta(weeks=1)
iso = lambda d: d.isoformat()  # noqa: E731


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
    solved = hiring_solver.solve(weeks, req, sup, {w: 0.0 for w in weeks}, 6, 0.0, this_w)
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
    assert out["cheapest_per_fte_week"] == "overtime"


def test_close_the_gap_hiring_too_late_and_not_configured():
    # A gap starting next week cannot be closed by a 6-week hiring pipeline.
    this_w = dt.date(2029, 12, 31)
    weeks = [iso(this_w + dt.timedelta(weeks=k)) for k in range(1, 5)]
    req = {w: 110.0 for w in weeks}
    sup = {w: 100.0 for w in weeks}
    versions = {"global": [{"effective_date": "2029-01-01", "settings": {"annual_cost_per_fte": 30000, "agency_cost_per_hour": 24}}]}
    c = CostConfig(make_resolver(versions, ["global"]), as_of=dt.date(2030, 1, 1))
    solved = hiring_solver.solve(weeks, req, sup, {w: 0.0 for w in weeks}, 6, 0.0, this_w)
    out = close_gap(c, weeks, req, sup, 40, dt.date(2030, 1, 1), solved, 4, 2)
    opt = {o["key"]: o for o in out["options"]}
    assert opt["hiring"]["fte_weeks_covered"] == 0 and opt["hiring"]["weeks_not_covered_count"] == 4
    assert opt["agency"]["fte_weeks_covered"] == 40          # 10 FTE x 4 weeks, available at once
    none = CostConfig(make_resolver({}, ["global"]), as_of=dt.date(2030, 1, 1))
    assert close_gap(none, weeks, req, sup, 40, dt.date(2030, 1, 1), solved, 4, 2)["status"] == "not_configured"
