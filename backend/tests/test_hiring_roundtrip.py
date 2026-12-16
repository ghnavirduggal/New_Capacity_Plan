"""RB7-3: the hiring solver's "residual after" equals the plan's shortfall after Apply.
0 training weeks means production (or nesting) from the class's start day, in the engine,
in Apply's dates and in the solver alike, and the solver counts nesting output as the
engine does (it reported covered weeks as "still short")."""

from __future__ import annotations

import copy
import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.domain import auto_dates, class_dates
from app.routers.planning import _solve_hiring_plan

iso = dt.date.isoformat
MON = dt.date(2030, 1, 7)
BASE = {"bo_shrinkage_pct": 0.3, "planned_attrition_annual_pct": 26}


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _round_trip(settings, params):
    plan = {"plan_type": "FTE Demand Based", "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=29)),
            "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    dem = [{"week": iso(MON + dt.timedelta(weeks=i)), "productive_fte": 70 + (i // 5) * 6} for i in range(30)]
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(100)]
    inp = PlanInputs(plan=plan, settings_for=lambda d: settings, demand_rows=dem, roster=roster)
    h = _solve_hiring_plan(inp, params)
    assert h["classes"], "the scenario needs classes"
    cls = [auto_dates({"class_reference": f"X{i}", "emp_type": "full-time", "status": "tentative",
                       "grads_needed": c["grads_needed"], "training_weeks": h["tw"], "nesting_weeks": h["nw"],
                       "training_start": c.get("start_date") or c["start_week"], "training_end": "",
                       "nesting_start": "", "nesting_end": "", "production_start": ""})
           for i, c in enumerate(h["classes"])]
    inp2 = copy.deepcopy(inp)
    inp2.classes = cls
    res = compute(inp2)
    req = next(r for r in res["upper"] if r["metric"] == "FTE Required (#)")
    sup = next(r for r in res["upper"] if r["metric"] == "Projected Supply HC")
    engine_short = [max(req[w] - sup[w], 0.0) for w in h["weeks"]]
    return h["residual"], engine_short


@pytest.mark.parametrize("params", [{"training_weeks": 0, "nesting_weeks": 0},     # was 0.86-1.16 FTE apart
                                    {"training_weeks": 3, "nesting_weeks": 2},     # was 1.99-2.48 apart
                                    {"training_weeks": 0, "nesting_weeks": 2}])
def test_solver_residual_equals_engine_after_apply(params):
    solver, eng = _round_trip(BASE, params)
    diff = max(abs(a - b) for a, b in zip(solver, eng))
    assert diff < 0.05, list(zip(solver, eng))


def test_zero_training_weeks_means_production_on_the_start_day():
    cd = class_dates({"training_start": "2030-02-11", "training_weeks": 0, "nesting_weeks": 0})
    assert cd[4] == dt.date(2030, 2, 11) and cd[1] < cd[0]
    row = auto_dates({"training_start": "2030-02-11", "training_weeks": 0, "nesting_weeks": 0})
    assert row["production_start"] == "2030-02-11" and row["training_end"] == ""
    # Stored by the old rule (training end = start, 0 weeks): read the same way.
    old = class_dates({"training_start": "2030-02-11", "training_end": "2030-02-11", "training_weeks": 0})
    assert old[4] == dt.date(2030, 2, 11)
    # Training weeks given: unchanged.
    cd = class_dates({"training_start": "2030-02-11", "training_weeks": 2, "nesting_weeks": 1})
    assert cd[1:] == (dt.date(2030, 2, 24), dt.date(2030, 2, 25), dt.date(2030, 3, 3), dt.date(2030, 3, 4))
