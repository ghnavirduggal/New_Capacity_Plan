"""Regression tests for review RB5-8 (a typed week shown as the whole month) and RB5-9
(overtime / agency hours in a closed-holiday week priced at full paid hours)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.cost import CostConfig, close_gap
from app.calc.engine import PlanInputs, compute
from app.calc.optimiser import Levers, PlanModel, optimise


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return {k: v for k, v in next(r for r in rows if r["metric"] == metric).items() if k != "metric"}


# ------------------------------------------------------------------ RB5-8

MARCH = [dt.date(2030, 3, 4) + dt.timedelta(weeks=i) for i in range(4)]       # 4 weeks, all in March


def _march(overrides):
    plan = {"plan_type": "FTE Demand Based", "start_week": MARCH[0].isoformat(), "end_week": MARCH[-1].isoformat(),
            "channel": "Back Office", "ft_weekly_hours": 40, "business_area": "R"}
    budget = [{"week": w.isoformat(), "budget_headcount": 100} for w in MARCH]
    return PlanInputs(plan=plan, settings_for=lambda d: {}, budget_rows=budget, overrides=overrides)


def test_one_typed_week_counts_for_its_own_days_in_the_month():
    typed = MARCH[1].isoformat()
    ov = {"hc": {"Budgeted HC (#)": {typed: 120}}, "ratio": {"Planned TL/Agent Ratio": {typed: 10}},
          "seat": {"Seats Available (#)": {typed: 80}}}
    week = compute(_march(ov), grain="week")
    month = compute(_march(ov), grain="month")
    assert _row(week, "hc", "Budgeted HC (#)")[typed] == 120                    # week view unchanged
    assert _row(month, "hc", "Budgeted HC (#)")["2030-03-01"] == pytest.approx(105.0)   # (100*3 + 120) / 4, was 120
    assert _row(month, "bva", "Budgeted FTE (#)")["2030-03-01"] == pytest.approx(105.0)
    assert _row(month, "ratio", "Planned TL/Agent Ratio")["2030-03-01"] == pytest.approx(13.75)  # was 10
    # Seats have no base value: the typed week's figure (untyped days are not zeros).
    assert _row(month, "seat", "Seats Available (#)")["2030-03-01"] == pytest.approx(80.0)


def test_budgeted_fte_typed_on_top_of_a_typed_headcount():
    a, b = MARCH[0].isoformat(), MARCH[1].isoformat()
    ov = {"hc": {"Budgeted HC (#)": {a: 120, b: 120}}, "bva": {"Budgeted FTE (#)": {b: 90}}}
    month = compute(_march(ov), grain="month")
    # Days: week a 120 (HC typed), week b 90 (FTE typed wins), two weeks of upload 100.
    assert _row(month, "bva", "Budgeted FTE (#)")["2030-03-01"] == pytest.approx((120 + 90 + 100 + 100) / 4)
    assert _row(month, "hc", "Budgeted HC (#)")["2030-03-01"] == pytest.approx((120 + 120 + 100 + 100) / 4)


def test_no_typed_weeks_gives_the_same_month_as_before():
    month = compute(_march({}), grain="month")
    assert _row(month, "hc", "Budgeted HC (#)")["2030-03-01"] == pytest.approx(100.0)
    assert _row(month, "ratio", "Planned TL/Agent Ratio")["2030-03-01"] == pytest.approx(15.0)
    assert _row(month, "seat", "Seats Available (#)").get("2030-03-01") in (None, "")


# ------------------------------------------------------------------ RB5-9

HOLIDAY_WEEK = dt.date(2030, 1, 7)


def _holiday_inputs(overrides=None):
    w = HOLIDAY_WEEK.isoformat()
    plan = {"plan_type": "FTE Demand Based", "start_week": w, "end_week": w, "channel": "Back Office",
            "ft_weekly_hours": 40, "business_area": "R"}
    roster = [{"Employee ID": str(i), "Role": "Agent", "production_start": "2029-01-01"} for i in range(100)]
    return PlanInputs(plan=plan, settings_for=lambda d: {"bo_shrinkage_pct": 0}, roster=roster,
                      demand_rows=[{"week": w, "total_fte": 110, "productive_fte": 110}],
                      holidays={HOLIDAY_WEEK + dt.timedelta(days=2)}, overrides=overrides or {})


def test_close_the_gap_overtime_in_a_closed_holiday_week_uses_worked_hours():
    w = HOLIDAY_WEEK.isoformat()
    inputs = _holiday_inputs()
    up = {r["metric"]: r[w] for r in compute(inputs)["upper"]}
    assert up["FTE Over/Under (#)"] == pytest.approx(-37.5)
    avail = engine.Ctx(inputs, None).avail_hours(w, "week")
    assert avail == pytest.approx(32.0)                                         # 4 working days of 8 h
    cfg = CostConfig(lambda d: {"annual_cost_per_fte": 52000, "max_overtime_pct": 50, "overtime_cost_per_hour": 37.5},
                     as_of=dt.date(2030, 1, 1))
    out = close_gap(cfg, [w], {w: up["FTE Required (#)"]}, {w: up["Projected Supply HC"]}, 40.0, dt.date(2030, 1, 1),
                    {"added": [0.0], "classes": [], "too_soon": []}, 4, 2, avail_hours={w: avail})
    ot = next(o for o in out["options"] if o["key"] == "overtime")
    assert ot["detail"]["hours"] == pytest.approx(1200.0)                      # was 1,500
    assert ot["cost"] == pytest.approx(45000.0)                                 # was 56,250
    # Typing those hours closes the gap exactly (it used to over-cover by 9.38 FTE).
    after = {r["metric"]: r[w] for r in compute(_holiday_inputs({"fw": {"Overtime Hours (#)": {w: 1200.0}}}))["upper"]}
    assert after["FTE Over/Under (#)"] == pytest.approx(0.0, abs=0.01)


def test_optimiser_overtime_hours_use_worked_hours():
    w = HOLIDAY_WEEK.isoformat()
    p = PlanModel(plan_id=1, name="P", weeks=[w], gap={w: 10.0}, spare={w: 0.0}, ft_hours=40.0, group="g",
                  avail_hours={w: 32.0}, ot_cap_fte={w: 50.0}, ot_cost_fte={w: 32.0 * 37.5},
                  agency_cost_fte={w: None})
    res = optimise([p], {}, Levers(hiring=False, lending=False))
    wk = res["plans"][0]["weeks"][0]
    assert wk["overtime_fte"] == pytest.approx(10.0) and wk["overtime_hours"] == pytest.approx(320.0)   # was 400


def test_month_budgeted_cost_is_the_sum_of_its_weeks():
    from app.calc.cost import CostConfig as Cfg

    ov = {"hc": {"Budgeted HC (#)": {MARCH[1].isoformat(): 120}}}
    cfg = Cfg(lambda d: {"annual_cost_per_fte": 52000}, as_of=dt.date(2030, 1, 1))

    def budgeted(grain):
        inputs = _march(ov)
        inputs.cost = cfg
        rows = compute(inputs, grain=grain)["cost"]["rows"]
        return {k: v for k, v in next(r for r in rows if r["metric"] == "Budgeted Cost").items() if k != "metric"}

    weeks = budgeted("week")
    assert sum(weeks.values()) == pytest.approx(420000.0)
    assert budgeted("month")["2030-03-01"] == pytest.approx(sum(weeks.values()))   # was 504,000
