"""Regression tests for review RB5-1: a count typed for a month at Month grain reads back
as typed in the month view, and the neighbouring month does not move."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine, grain_edit
from app.calc.engine import PlanInputs, compute

PLAN = {"plan_type": "Volume Based", "start_week": "2027-03-01", "end_week": "2027-04-05", "channel": "Voice",
        "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "R"}
ROSTER = [{"Employee ID": str(i), "Role": "Agent", "Production Start": "2026-01-05"} for i in range(10)]
MAR, APR = dt.date(2027, 3, 1), dt.date(2027, 4, 1)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2026, 1, 1))


def _inputs(ov=None):
    return PlanInputs(plan=PLAN, settings_for=lambda d: {"shrinkage_pct": 0.3}, overrides=ov or {}, roster=ROSTER)


def _type_month(table, metric, typed, start_ov=None):
    inp = _inputs(start_ov)
    ctx = engine.Ctx(inp, None)
    cal = grain_edit.Calendar(weeks=list(ctx.span.weeks), workdays=ctx.workdays(), closed=set(ctx.closed))
    row = next(r for r in compute(inp)["tables"][table] if r["metric"] == metric)
    cur = {w: engine.to_float(row.get(w.isoformat())) for w in cal.weeks}
    res = grain_edit.month_to_weeks(grain_edit.kind_of(table, metric), cal, typed, cur,
                                    book_on_monday=(table, metric) in grain_edit.BOOK_ON_MONDAY)
    ov = {k: dict(v) for k, v in (start_ov or {}).items()}
    ov.setdefault(table, {}).setdefault(metric, {}).update({w.isoformat(): v for w, v in res.items()})
    month = compute(_inputs(ov), grain="month")
    return next(r for r in month["tables"][table] if r["metric"] == metric)


@pytest.mark.parametrize("table, metric, value", [("fw", "Overtime Hours (#)", 230.0),
                                                  ("attr", "Planned Attrition HC (#)", 4.6),
                                                  ("attr", "Planned Attrition %", 4.6)])
def test_month_typed_alone_reads_back_and_april_does_not_move(table, metric, value):
    m = _type_month(table, metric, {MAR: value})
    assert m["2027-03-01"] == pytest.approx(value, abs=0.01)       # was 218.0 / 4.26
    assert m["2027-04-01"] == pytest.approx(0.0, abs=0.01)         # was 12.0 / 0.34


def test_overtime_in_april_typed_alone_keeps_march():
    first = _type_month("fw", "Overtime Hours (#)", {MAR: 230.0})
    assert first["2027-03-01"] == pytest.approx(230.0, abs=0.01)
    ov = {"fw": {"Overtime Hours (#)": {}}}
    # Type March, store it, then type April on top: March stays 230.
    inp = _inputs()
    ctx = engine.Ctx(inp, None)
    cal = grain_edit.Calendar(weeks=list(ctx.span.weeks), workdays=ctx.workdays(), closed=set(ctx.closed))
    mar = grain_edit.month_to_weeks(grain_edit.COUNT, cal, {MAR: 230.0}, {w: 0.0 for w in cal.weeks})
    ov["fw"]["Overtime Hours (#)"] = {w.isoformat(): v for w, v in mar.items()}
    both = _type_month("fw", "Overtime Hours (#)", {APR: 50.0}, ov)
    assert both["2027-03-01"] == pytest.approx(230.0, abs=0.01)
    assert both["2027-04-01"] == pytest.approx(50.0, abs=0.01)
