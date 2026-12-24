"""Regression tests for round-6 calculation findings, batch B: RB6-11 (working days per
week changing inside a plan is reported), RB6-3, RB6-9, RB6-4, RB6-5."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from tests.test_api_db import client  # noqa: F401

iso = dt.date.isoformat


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _plan(start="2030-01-07", weeks=6, channel="Back Office", ptype="FTE Demand Based"):
    s = dt.date.fromisoformat(start)
    return {"plan_type": ptype, "start_week": start, "end_week": iso(s + dt.timedelta(weeks=weeks - 1)), "channel": channel,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def test_workdays_change_mid_plan_warns():
    def settings(d):
        return {"bo_shrinkage_pct": 0.3, "bo_workdays_per_week": 6 if d >= dt.date(2030, 1, 21) else 5}
    res = compute(PlanInputs(plan=_plan(), settings_for=settings))
    warnings = res["meta"]["warnings"]
    assert any("change to 6 from the week of 2030-01-21" in w and "uses 5" in w for w in warnings), warnings


def test_steady_workdays_do_not_warn():
    res = compute(PlanInputs(plan=_plan(), settings_for=lambda d: {"bo_shrinkage_pct": 0.3, "bo_workdays_per_week": 5}))
    assert not any("Working days per week" in w for w in res["meta"]["warnings"])


def test_ops_kpis_at_day_grain_equal_week_grain(client):
    """Review RB6-3: Day-grain averages mixed weekends into the requirement but not the
    supply (an exactly staffed back office showed 140 % coverage)."""
    from tests.test_api_db import ALICE, MON, new_plan

    made = new_plan(client, ALICE, name="Ops day grain plan")
    assert made.status_code == 200, made.text
    pid = made.json()["id"]
    weeks = [iso(dt.date.fromisoformat(MON) + dt.timedelta(weeks=i)) for i in range(2)]
    d = client.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": w, "productive_fte": 35} for w in weeks], "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(50)]
    assert client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    end = iso(dt.date.fromisoformat(weeks[-1]) + dt.timedelta(days=6))

    def kpis(g):
        r = client.post("/api/ops/hub", headers=ALICE, json={"filters": {"ba": ["Retail"], "sba": ["Cards"], "grain": g,
                                                                         "start_date": weeks[0], "end_date": end}})
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        return data["kpis"], data["insights"]["coverage_pct"], len(data["line"]["x"])

    day, week = kpis("D"), kpis("W")
    assert day[0] == week[0] and day[1] == week[1]
    assert day[2] > week[2]                   # the line chart stays daily


def test_billable_training_hours_month_edit_reads_back():
    """Review RB6-9: Training on a Billable Hours plan is hours in the week; a month edit
    used to treat it as a level (typed 100 for March showed ~4x as hours)."""
    from app.calc import grain_edit

    plan = {**_plan("2027-03-01", 6, channel="Back Office", ptype="Billable Hours Based")}
    inp = PlanInputs(plan=plan, settings_for=lambda d: {"bo_shrinkage_pct": 0.3}, overrides={})
    ctx = engine.Ctx(inp, None)
    cal = grain_edit.Calendar(weeks=list(ctx.span.weeks), workdays=ctx.workdays(), closed=set(ctx.closed))
    kind = grain_edit.kind_of("fw", "Training", "Billable Hours Based")
    assert kind == grain_edit.COUNT and grain_edit.kind_of("fw", "Training", "FTE Based") == grain_edit.LEVEL
    res = grain_edit.month_to_weeks(kind, cal, {dt.date(2027, 3, 1): 100.0}, {w: 0.0 for w in cal.weeks})
    ov = {"fw": {"Training": {w.isoformat(): v for w, v in res.items()}}}
    month = compute(PlanInputs(plan=plan, settings_for=lambda d: {"bo_shrinkage_pct": 0.3}, overrides=ov), grain="month")
    row = next(r for r in month["tables"]["fw"] if r["metric"] == "Training")
    assert row["2027-03-01"] == pytest.approx(100.0, abs=0.01)
    assert row.get("2027-04-01", 0.0) == pytest.approx(0.0, abs=0.01)
    week = compute(PlanInputs(plan=plan, settings_for=lambda d: {"bo_shrinkage_pct": 0.3}, overrides=ov), grain="week")
    wrow = next(r for r in week["tables"]["fw"] if r["metric"] == "Training")
    assert sum(v for k, v in wrow.items() if k != "metric") == pytest.approx(100.0, abs=0.01)


def test_month_edit_of_tactical_forecast_reads_back(monkeypatch):
    """Review RB6-4: with 7,000 typed for the week of 29 March (3,000 of it in March as the
    plan shows it, 7 days a week), a Tactical Forecast of 20,000 typed for March read back
    18,800: the kept week's March part was taken by working days (5 of 5 = 5,000)."""
    from app.calc import grain_edit

    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2027, 1, 1))
    plan = _plan("2027-03-01", 8, channel="Voice", ptype="Volume Based")
    days = [dt.date(2027, 3, 1) + dt.timedelta(days=i) for i in range(56)]
    ts = {"voice_forecast": [{"date": iso(d), "volume": 1000, "aht_sec": 300, "_grain": "day"} for d in days]}
    metric = "Tactical Forecast"
    base_ov = {"fw": {metric: {"2027-03-29": 7000.0}}}

    def run(ov, g="week"):
        return compute(PlanInputs(plan=plan, settings_for=lambda d: {"shrinkage_pct": 0.3, "daily_volume_sizing": "linear"},
                                  timeseries=ts, overrides=ov), grain=g)

    def fw(res):
        return next(r for r in res["tables"]["fw"] if r["metric"] == metric)

    ctx = engine.Ctx(PlanInputs(plan=plan, settings_for=lambda d: {"shrinkage_pct": 0.3}, timeseries=ts), None)
    cal = grain_edit.Calendar(weeks=list(ctx.span.weeks), workdays=ctx.workdays(), closed=set(ctx.closed))
    wrow, drow = fw(run(base_ov)), fw(run(base_ov, "day"))
    in_month: dict = {}
    for d in cal.days:   # as planning._grain_cells builds it
        v = engine.to_float(drow.get(iso(d)))
        if v:
            k = (d - dt.timedelta(days=d.weekday()), d.replace(day=1))
            in_month[k] = in_month.get(k, 0.0) + v
    cur = {w: engine.to_float(wrow.get(iso(w))) for w in cal.weeks}
    res = grain_edit.month_to_weeks(grain_edit.COUNT, cal, {dt.date(2027, 3, 1): 20000.0}, cur, in_month=in_month)
    m = fw(run({"fw": {metric: {**base_ov["fw"][metric], **{iso(w): v for w, v in res.items()}}}}, "month"))
    assert m["2027-03-01"] == pytest.approx(20000.0, abs=1.0)        # was 18,800
    assert m["2027-04-01"] == pytest.approx(4000.0, abs=1.0)         # April keeps its part
