"""Rules the plan engine must always keep, checked on many generated plans (Hypothesis).

Example tests check one hand-computed case; these check a rule over hundreds of random
inputs, which is how most round-6 review findings would have been caught before merging:
views at different grains agree, a roll-up is the sum of its plans, an edit reads back as
typed, supply does not depend on the date a plan starts, and no accepted Settings value
gives a negative or non-finite requirement.

Runs derandomised (the same examples on every run) so CI is reproducible; set
HYPOTHESIS_PROFILE=deep to search more widely locally.
"""

from __future__ import annotations

import datetime as dt
import math
import os

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.calc import engine, grain_edit
from app.calc.engine import PlanInputs, compute, validate_general_settings
from app.erlang import TooManyAgents
from app.routers.planning import combine_plan_results

settings.register_profile("ci", derandomize=True, max_examples=25, deadline=None,
                          suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
settings.register_profile("deep", max_examples=300, deadline=None,
                          suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

iso = dt.date.isoformat
START = dt.date(2030, 3, 4)          # a Monday; "today" is before the plan


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _plan(start=START, weeks=9, channel="Back Office", ptype="FTE Demand Based"):
    return {"plan_type": ptype, "start_week": iso(start), "end_week": iso(start + dt.timedelta(weeks=weeks - 1)),
            "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def _row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)        # a renamed row fails, not {} (B21-9)


def _vals(row):
    return {k: v for k, v in row.items() if k != "metric" and isinstance(v, (int, float))}


weekly_fte = st.lists(st.floats(min_value=0, max_value=500, allow_nan=False), min_size=9, max_size=9)
shrink = st.floats(min_value=0.0, max_value=0.6, allow_nan=False)


def _fte_inputs(demand, shr, roster_n=0, overrides=None, start=START, classes=None):
    rows = [{"week": iso(start + dt.timedelta(weeks=i)), "productive_fte": v} for i, v in enumerate(demand)]
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(roster_n)]
    return PlanInputs(plan=_plan(start=start), settings_for=lambda d: {"bo_shrinkage_pct": shr},
                      demand_rows=rows, roster=roster, overrides=overrides or {}, classes=classes or [])


# --------------------------------------------------------------- grains agree (flows add up)

@given(demand=weekly_fte, shr=shrink)
def test_demand_hours_are_the_same_at_every_grain(demand, shr):
    inp = _fte_inputs(demand, shr)
    cells = {g: _vals(_row(compute(inp, grain=g), "fw", "Total Demand Hours (#)")) for g in ("day", "week", "month")}
    totals = {g: sum(c.values()) for g, c in cells.items()}
    # Cells are shown to 2 decimals: allow half a cent of rounding per cell, no more.
    tol = {g: 0.005 * len(c) + 1e-6 for g, c in cells.items()}
    assert totals["day"] == pytest.approx(totals["week"], abs=tol["day"] + tol["week"])
    assert totals["month"] == pytest.approx(totals["week"], abs=tol["month"] + tol["week"])


@given(hours=st.lists(st.floats(min_value=0, max_value=400, allow_nan=False), min_size=9, max_size=9))
def test_overtime_hours_are_the_same_at_every_grain(hours):
    ov = {"fw": {"Overtime Hours (#)": {iso(START + dt.timedelta(weeks=i)): h for i, h in enumerate(hours)}}}
    inp = _fte_inputs([50.0] * 9, 0.3, overrides=ov)
    cells = {g: _vals(_row(compute(inp, grain=g), "fw", "Overtime Hours (#)")) for g in ("day", "week", "month")}
    totals = {g: sum(c.values()) for g, c in cells.items()}
    tol = {g: 0.005 * len(c) + 1e-6 for g, c in cells.items()}   # 2-decimal display rounding per cell
    assert totals["week"] == pytest.approx(sum(hours), abs=tol["week"])
    assert totals["day"] == pytest.approx(totals["week"], abs=tol["day"] + tol["week"])
    assert totals["month"] == pytest.approx(totals["week"], abs=tol["month"] + tol["week"])


# --------------------------------------------------------------- a roll-up is the sum of its plans

@given(a=weekly_fte, b=weekly_fte, shr_a=shrink, shr_b=shrink, n_a=st.integers(0, 60), n_b=st.integers(0, 60))
def test_rollup_requirement_and_supply_are_sums(a, b, shr_a, shr_b, n_a, n_b):
    ra, rb = compute(_fte_inputs(a, shr_a, n_a)), compute(_fte_inputs(b, shr_b, n_b))
    combined = combine_plan_results([ra, rb])
    for metric in ("FTE Required (#)", "Projected Supply HC"):
        va, vb, vc = (_vals(_row(r, "upper", metric)) for r in (ra, rb, combined))
        for w in va:
            assert vc[w] == pytest.approx(va[w] + vb.get(w, 0.0), rel=1e-6, abs=0.011), (metric, w)


# --------------------------------------------------------------- an edit reads back as typed

@given(total=st.floats(min_value=0, max_value=5000, allow_nan=False),
       existing=st.floats(min_value=0, max_value=300, allow_nan=False))
def test_month_edit_of_a_total_reads_back(total, existing):
    # The week of Mon 29 April 2030 runs into May and already holds hours: typing a total
    # for April reads back as typed and May does not move (review RB5-1).
    shared = "2030-04-29"
    inp0 = _fte_inputs([50.0] * 9, 0.3, overrides={"fw": {"Overtime Hours (#)": {shared: existing}}})
    ctx = engine.Ctx(inp0, None)
    cal = grain_edit.Calendar(weeks=list(ctx.span.weeks), workdays=ctx.workdays(), closed=set(ctx.closed))
    week = _vals(_row(compute(inp0), "fw", "Overtime Hours (#)"))
    cur = {w: week.get(iso(w), 0.0) for w in cal.weeks}
    april = dt.date(2030, 4, 1)
    before = _vals(_row(compute(inp0, grain="month"), "fw", "Overtime Hours (#)"))
    res = grain_edit.month_to_weeks(grain_edit.COUNT, cal, {april: total}, cur)
    ov = {"fw": {"Overtime Hours (#)": {**{shared: existing}, **{iso(w): v for w, v in res.items()}}}}
    after = _vals(_row(compute(_fte_inputs([50.0] * 9, 0.3, overrides=ov), grain="month"), "fw", "Overtime Hours (#)"))
    kept_in_april = before.get("2030-04-01", 0.0) - sum(v for k, v in week.items() if "2030-04-01" <= k < "2030-04-29")
    if total + 1e-9 >= kept_in_april:      # below the kept part it falls back to a working-day split
        assert after["2030-04-01"] == pytest.approx(total, abs=0.02)
        assert after.get("2030-05-01", 0.0) == pytest.approx(before.get("2030-05-01", 0.0), abs=0.02)


# --------------------------------------------------------------- supply does not depend on the start date

@given(start_shift=st.integers(min_value=0, max_value=6), attr=st.floats(min_value=0, max_value=200, allow_nan=False),
       size=st.integers(min_value=1, max_value=200))
def test_class_supply_is_independent_of_the_plan_start(start_shift, attr, size):
    cls = {"class_reference": "C1", "grads_needed": size, "emp_type": "full-time", "status": "confirmed",
           "training_start": "2030-01-07", "training_weeks": 8, "nesting_weeks": 0}     # production 4 Mar
    probe = "2030-04-22"
    start = dt.date(2030, 2, 25) + dt.timedelta(weeks=start_shift)
    s = {"bo_shrinkage_pct": 0.3, "planned_attrition_annual_pct": attr}
    plan = _plan(start=start, weeks=12)
    sup = _vals(_row(compute(PlanInputs(plan=plan, settings_for=lambda d: s, classes=[cls])), "upper", "Projected Supply HC"))
    ref = _vals(_row(compute(PlanInputs(plan=_plan(start=dt.date(2030, 2, 25), weeks=12), settings_for=lambda d: s,
                                         classes=[cls])), "upper", "Projected Supply HC"))
    assert sup[probe] == pytest.approx(ref[probe], rel=1e-6, abs=0.011)


# --------------------------------------------------------------- accepted settings never give nonsense

fraction = st.floats(min_value=0.0, max_value=0.99, allow_nan=False)
accepted = st.fixed_dictionaries({
    "shrinkage_pct": fraction, "bo_shrinkage_pct": fraction,
    "target_sl": st.floats(min_value=0.05, max_value=0.99), "occupancy_cap_voice": st.floats(min_value=0.05, max_value=1.0),
    "interval_minutes": st.sampled_from([5, 10, 15, 30, 60]), "sl_seconds": st.integers(1, 3600),
    "workdays_per_week": st.integers(1, 7), "bo_workdays_per_week": st.integers(1, 7),
    "open_hours_per_day": st.floats(min_value=0.5, max_value=24), "default_aht_sec": st.integers(1, 3600),
    "planned_attrition_annual_pct": st.floats(min_value=0, max_value=500), "daily_volume_sizing": st.sampled_from(["erlang", "linear"]),
})


@given(s=accepted, vol=st.integers(min_value=0, max_value=20000))
def test_accepted_settings_never_give_a_negative_or_infinite_requirement(s, vol):
    assert validate_general_settings(s) == []
    plan = _plan(channel="Voice", ptype="Volume Based", weeks=2)
    days = [START + dt.timedelta(days=i) for i in range(14)]
    ts = {"voice_forecast": [{"date": iso(d), "volume": vol, "aht_sec": 300, "_grain": "day"} for d in days]}
    try:
        res = compute(PlanInputs(plan=plan, settings_for=lambda d: s, timeseries=ts))
    except TooManyAgents:
        return      # over 10,000 agents at once: refused with a reason (B21-10)
    for v in _vals(_row(res, "upper", "FTE Required @ Forecast Volume")).values():
        assert math.isfinite(v) and v >= 0
