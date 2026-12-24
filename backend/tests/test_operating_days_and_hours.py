"""Spec 0009: operations that are not open 5 days, or 7 days round the clock. Expected values are
worked out by hand from the operation's own working days per week and open hours per day."""

from __future__ import annotations

import datetime as dt

import pytest

from app import dq
from app.calc import engine
from app.calc.cost import CostConfig, make_resolver
from app.calc.engine import PlanInputs, compute
from app.routers.planning import _day_weights, combine_plan_results
from app.schemas import PlanRequest, PlanSettings
from app.staffing import build_plan
from tests.test_api_db import DAVE, client  # noqa: F401

MON = dt.date(2030, 1, 7)
B = "Back Office"


def day(k: int) -> str:
    return (MON + dt.timedelta(days=k)).isoformat()


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: MON)


def _area(days, hours, grain="week", weeks=3, holidays=()):
    """480 items of 378 s a working day; 10 agents, one of whom leaves on Wednesday of week 2."""
    plan = {"plan_type": "Volume Based", "start_week": day(0), "end_week": day(7 * (weeks - 1)), "channel": B,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Area", "sub_business_area": "Team"}
    s = {"bo_capacity_model": "erlang", "bo_workdays_per_week": days, "bo_hours_per_day": hours, "util_bo": 0.8,
         "bo_shrinkage_pct": 0.3}
    cost = CostConfig(make_resolver({"global": [{"effective_date": "2029-01-01", "settings": {
        "annual_cost_per_fte": 52000, "reporting_currency": "GBP"}}]}, ["global"]), as_of=MON)
    roster = [{"brid": f"A{i}", "role": "Agent"} for i in range(9)] + [{"brid": "L", "role": "Agent", "terminate_date": day(9)}]
    res = compute(PlanInputs(plan=plan, settings_for=lambda d: s, roster=roster, cost=cost, holidays=set(holidays),
                             timeseries={"bo_forecast": [{"week": day(7 * k), "items": 480 * days, "sut_sec": 378}
                                                         for k in range(weeks)]}), grain)
    return res, {r["metric"]: r for r in (*res["upper"], *res["cost"]["rows"])}


def _values(row):
    return [v for k, v in row.items() if k != "metric"]


@pytest.mark.parametrize("days, hours, required, supply", [
    # 50.4 h of work a day / 14 open h = 3.6 agents busy / 80 % = 4.5, so 5 agents x 14 h x 6 days
    # = 420 h / 70 % / 40 h = 15 FTE. The leaver works Monday and Tuesday, 2 of 6 days.
    (6, 14, 15.0, [10, 9 + 2 / 6, 9]),
    # 50.4 / 12 = 4.2 / 80 % = 5.25, so 6 agents x 12 h x 5 days = 360 h / 70 % / 40 h. 2 of 5 days.
    (5, 12, 12.857, [10, 9.4, 9]),
    # 50.4 / 24 = 2.1 / 80 % = 2.625, so 3 agents x 24 h x 7 days = 504 h / 70 % / 40 h. 2 of 7 days.
    (7, 24, 18.0, [10, 9 + 2 / 7, 9]),
])
def test_each_operation_uses_its_own_days_and_hours(days, hours, required, supply):
    _res, w = _area(days, hours)
    assert _values(w["FTE Required @ Forecast Volume"]) == pytest.approx([required] * 3, abs=0.0051)
    assert _values(w["Projected Supply HC"]) == pytest.approx(supply, abs=0.0051)
    # 1,000 a week per FTE: cost is FTE x 1,000, whatever the days
    assert _values(w["Supply Cost"]) == pytest.approx([v * 1000 for v in supply], abs=0.01)
    assert _values(w["Cost of FTE Gap"]) == pytest.approx([max(required - v, 0) * 1000 for v in supply], abs=5.2)

    _res, d = _area(days, hours, "day")
    each = 10 * 1000 / days
    assert _values(d["Supply Cost"])[:7] == pytest.approx([each] * days + [0] * (7 - days), abs=0.01)
    assert _values(d["FTE Required @ Forecast Volume"])[:7] == pytest.approx([required] * days + [0] * (7 - days), abs=0.0051)
    assert sum(_values(d["Supply Cost"])[7:14]) == pytest.approx(supply[1] * 1000, abs=0.05)


def test_a_month_costs_its_own_working_days():
    """January 2030 from the 7th, 6 days: 22 working days / 6 x 1,000; the 5 weeks end on 10 February."""
    _res, m = _area(6, 14, "month", weeks=5)
    # nine agents stay; the leaver works 8 days (7 to 15 January)
    assert _values(m["Supply Cost"]) == pytest.approx([(9 * 22 + 8) * 1000 / 6, 9 * 8 * 1000 / 6], abs=0.01)


def test_a_closed_holiday_is_paid():
    _res, w = _area(5, 12, holidays=[MON + dt.timedelta(days=2)])
    assert _values(w["Supply Cost"])[0] == pytest.approx(10000)


def test_a_past_day_off_costs_nothing_rather_than_being_blank(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: MON + dt.timedelta(days=10))
    _res, d = _area(5, 12, "day")
    actual = d["Actual Cost"]
    assert actual[day(4)] == pytest.approx(2000) and actual[day(5)] == 0 and actual[day(12)] is None


def test_a_roll_up_counts_each_plan_over_its_own_days():
    """A 5-day and a 6-day team over the same weeks both count in full; one that covers the last 4
    days of January counts 4 of the 22 days it works from the 7th on."""
    five, six = _area(5, 12, "month", weeks=5)[0], _area(6, 14, "month", weeks=5)[0]
    both = {r["metric"]: r for r in combine_plan_results([five, six])["upper"]}
    assert both["FTE Required @ Forecast Volume"]["2030-01-01"] == pytest.approx(27.86, abs=0.02)
    late = [{"covered": ["2030-01-07", "2030-01-31"], "workdays": [0, 1, 2, 3, 4]}, {"covered": ["2030-01-28", "2030-01-31"], "workdays": [0, 1, 2, 3, 4, 5]}]
    assert _day_weights(late) == pytest.approx([1, 4 / 22])
    # A weekend has no working day of a 5-day team: its own days decide.
    assert _day_weights([{"covered": ["2030-01-12", "2030-01-12"], "workdays": [0, 1, 2, 3, 4]}]) == [1]


def _gaps(days):
    rows = [{"date": day(k), "total_fte": 5, "_grain": "day"} for k in days]
    found = dq.check_loaded(dq.spec_for("fte_demand"), rows, rows, dict(dq.DEFAULTS), MON)
    return [g for i in found if i["check"] == "gaps" for g in i["details"]]


def test_an_upload_of_a_six_day_team_has_no_gap_on_sunday():
    six = [k for k in range(21) if k % 7 != 6]
    assert _gaps(six) == []
    assert _gaps([k for k in six if k != 12]) == [day(12)]      # one Saturday left out is a gap
    assert _gaps([k for k in range(21) if k % 7 < 4]) == []     # a 4-day team


def test_a_short_forecast_is_scaled_to_the_days_the_operation_opens():
    rows = [{"start": f"{day(k)}T{h:02d}:00", "calls": 20} for k in range(3) for h in range(8, 20)]

    def fte(**s):
        return build_plan(PlanRequest(settings=PlanSettings(**s), intervals=rows)).summary.required_fte
    assert fte(open_days_per_week=5) == pytest.approx(fte() * 5 / 7)
    assert fte(open_days_per_week=2) == pytest.approx(fte() * 3 / 7)    # never below the days uploaded


def test_the_deflection_preview_uses_the_teams_working_days(client):
    scope = {"scope_type": "hier", "ba": "Shifts", "sba": "Claims", "channel": B}
    assert client.post("/api/forecast/settings", headers=DAVE, json={
        "scope": scope, "effective_date": "2029-01-01", "settings": {"bo_workdays_per_week": 6}}).status_code == 200
    init = {"name": "Bot", "business_area": "Shifts", "sub_business_area": "Claims", "channel": B,
            "start_date": day(5), "target_pct": 30, "ramp_weeks": 0}
    r = client.post("/api/deflection/preview", headers=DAVE, json={"initiative": init})
    assert r.status_code == 200, r.text
    pct = {p["week"]: p["pct"] for p in r.json()["points"]}
    assert pct[day(0)] == pytest.approx(5)       # starts on the Saturday: 1 of 6 working days at 30 %
