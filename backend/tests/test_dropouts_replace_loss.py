"""RB7-7: recorded early drop-outs are the class's training losses so far. They replace the
expected training loss (joined x (1 - training throughput)) instead of being taken off on top
of it: 20 joined, 5 dropped, 80 % / 90 % throughput -> 15 x 0.9 = 13.5 in production (was
10.8, less than the 14.4 planned with no drop-outs at all)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, _recorded_training_pass, compute

iso = dt.date.isoformat
MON = dt.date(2030, 1, 7)
ST = {"bo_shrinkage_pct": 0.3, "throughput_train_pct": 80, "throughput_nest_pct": 90}
CLASS = {"class_reference": "C1", "grads_needed": 20, "training_start": iso(MON), "training_weeks": 2,
         "nesting_weeks": 1, "emp_type": "full-time"}


def _supply(cls, today=dt.date(2030, 1, 1), monkeypatch=None):
    monkeypatch.setattr(engine, "TODAY", lambda: today)
    plan = {"plan_type": "FTE Demand Based", "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=9)),
            "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    res = compute(PlanInputs(plan=plan, settings_for=lambda d: ST, classes=[cls],
                             demand_rows=[{"week": iso(MON), "total_fte": 1}]))
    return next(r for r in res["upper"] if r["metric"] == "Projected Supply HC")[iso(MON + dt.timedelta(weeks=4))]


@pytest.mark.parametrize("dropped, expected", [(None, 14.4), (5, 13.5), (2, 14.4), (0, 14.4), (10, 9.0)])
def test_dropouts_replace_the_expected_training_loss(monkeypatch, dropped, expected):
    cls = CLASS if dropped is None else {**CLASS, "_joined": 20, "_early_dropouts": dropped, "_join_date": iso(MON)}
    assert _supply(cls, monkeypatch=monkeypatch) == pytest.approx(expected, abs=0.01)


def test_after_training_the_people_who_stayed_graduate(monkeypatch):
    # Training ended (two weeks from 7 Jan): 20 joined, 2 left -> 18 graduates x 0.9 nesting.
    cls = {**CLASS, "_joined": 20, "_early_dropouts": 2, "_join_date": iso(MON)}
    assert _supply(cls, today=dt.date(2030, 1, 30), monkeypatch=monkeypatch) == pytest.approx(16.2, abs=0.01)


def test_pass_rate_rule():
    assert _recorded_training_pass(20, 5, 0.8, False) == pytest.approx(1.0)
    assert _recorded_training_pass(20, 2, 0.8, False) == pytest.approx(16 / 18)
    assert _recorded_training_pass(20, 0, 0.8, False) == pytest.approx(0.8)
