"""Spec 0010: opening and closing times per weekday, and desks shared between shifts. Expected
values are worked out by hand."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.cost import CostConfig, make_resolver
from app.calc.engine import PlanInputs, compute, validate_general_settings
from app.calc.hours import open_days, open_hours, opens_at
from tests.test_api_db import DAVE, client  # noqa: F401

MON = dt.date(2030, 1, 7)
B = "Back Office"
LONG = ["08:00", "22:00"]
# 14 hours Monday to Friday, 9 on Saturday, closed on Sunday: 79 hours a week
SHORT_SATURDAY = {**{d: LONG for d in ("mon", "tue", "wed", "thu", "fri")}, "sat": ["08:00", "17:00"]}
SUNDAY_TO_THURSDAY = {d: ["09:00", "17:00"] for d in ("sun", "mon", "tue", "wed", "thu")}


def day(k: int) -> str:
    return (MON + dt.timedelta(days=k)).isoformat()


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: MON)


def _plan(grain, channel=B, rows=None, interval_date=None, **settings):
    plan = {"plan_type": "Volume Based", "start_week": day(0), "end_week": day(7), "channel": channel,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Area", "sub_business_area": "Team"}
    s = {"bo_capacity_model": "erlang", "util_bo": 0.8, "bo_shrinkage_pct": 0.3, "tl_agent_ratio": 10, **settings}
    cost = CostConfig(make_resolver({"global": [{"effective_date": "2029-01-01", "settings": {
        "annual_cost_per_fte": 52000, "reporting_currency": "GBP"}}]}, ["global"]), as_of=MON)
    roster = [{"brid": f"A{i}", "role": "Agent"} for i in range(10)]
    kind = "bo_forecast" if channel == B else "voice_forecast"
    rows = rows or [{"week": day(7 * k), "items": 2528, "sut_sec": 378} for k in range(2)]
    res = compute(PlanInputs(plan=plan, settings_for=lambda d: s, roster=roster, cost=cost, timeseries={kind: rows}),
                  grain, interval_date=interval_date)
    out = {r["metric"]: r for t in res["tables"].values() if isinstance(t, list) for r in t}
    return {**out, **{r["metric"]: r for r in (*res["upper"], *(res.get("cost") or {}).get("rows", []))}}


def _week(row):
    return [row[day(k)] for k in range(7)]


def test_a_shorter_saturday():
    """2,528 items a week / 79 open hours = 32 an hour, every hour. 32 x 378 s / 3,600 = 3.36 busy
    / 80 % = 4.2, so 5 people whenever it is open: 5 x 79 h / 70 % / 40 h = 14.11 FTE."""
    w = _plan("week", opening_hours=SHORT_SATURDAY)
    assert w["FTE Required @ Forecast Volume"][day(0)] == pytest.approx(5 * 79 / 0.7 / 40, abs=0.0051)
    d = _plan("day", opening_hours=SHORT_SATURDAY)
    assert _week(d["Forecast"]) == pytest.approx([448] * 5 + [288, 0])
    # a person's day is 40 h / 6 days: 5 x 14 / 70 % / 6.67 = 15 on a weekday, 5 x 9 / 70 % / 6.67 on Saturday
    assert _week(d["FTE Required @ Forecast Volume"]) == pytest.approx([15] * 5 + [9.643, 0], abs=0.0051)
    assert _week(d["Supply Cost"]) == pytest.approx([10000 / 6] * 6 + [0], abs=0.01)


def test_a_sunday_to_thursday_team():
    d = _plan("day", opening_hours=SUNDAY_TO_THURSDAY)
    assert _week(d["Forecast"]) == pytest.approx([505.6] * 4 + [0, 0, 505.6])
    assert _week(d["Supply Cost"]) == pytest.approx([2000] * 4 + [0, 0, 2000])


def test_a_level_typed_for_the_week_stays_level():
    """Overtime hours are people's hours, not contacts: the same on every working day."""
    from app.calc.engine import Ctx, spread
    ctx = Ctx(PlanInputs(plan={"plan_type": "Volume Based", "start_week": day(0), "end_week": day(0), "channel": B},
                         settings_for=lambda d: {"opening_hours": SHORT_SATURDAY}), None)
    assert list(spread(ctx, MON, "week", 60, ctx.workdays()).values()) == [10] * 6
    assert list(spread(ctx, MON, "week", 79, ctx.workdays(), by_hours=True).values()) == [14] * 5 + [9]


def test_reading_the_table():
    s = {"opening_hours": {"mon": ["18:00", "02:00"], "tue": ["00:00", "00:00"], "sat": ["08:30", "13:00"]},
         "bo_workdays_per_week": 7, "bo_hours_per_day": 3}
    assert open_days(s, B) == {0, 1, 5}                 # the table decides, not the numbers
    assert [open_hours(s, B, k) for k in (0, 1, 5)] == [8, 24, 4.5]
    assert open_hours(s, B, 6) == pytest.approx(36.5 / 3)   # work uploaded for a closed day: an average day
    assert opens_at(s, 5) == "08:30" and opens_at({}, 5) == "08:00"
    assert open_days({"bo_workdays_per_week": 6}, B) == set(range(6)) and open_hours({"bo_hours_per_day": 14}, B, 0) == 14


def test_daily_calls_are_laid_out_from_the_opening_time():
    rows = [{"date": day(k), "volume": 480, "aht_sec": 300} for k in range(5)]
    v = _plan("interval", "Voice", rows, day(0), interval_minutes=30, opening_hours={"mon": ["07:30", "15:30"], "tue": LONG})
    used = [k for k, x in v["Agents Required (#)"].items() if k != "metric" and x]
    assert used[0] == "07:30" and used[-1] == "15:00"


def test_shifts_share_desks():
    """10 agents + 1 team leader = 11 people; two to a desk is 5.5 desks."""
    assert _plan("week")["Seats Required (#)"][day(0)] == pytest.approx(11)
    assert _plan("week", people_per_desk=2)["Seats Required (#)"][day(0)] == pytest.approx(5.5)


@pytest.mark.parametrize("bad", [{}, [], "mon", {"monday": LONG}, {"mon": ["8", "22:00"]}, {"mon": ["08:00"]}, {"mon": None},
                                 {"mon": ["08:00", "24:30"]}])
def test_an_unreadable_table_is_refused(bad):
    assert validate_general_settings({"opening_hours": bad})
    assert not validate_general_settings({"opening_hours": SHORT_SATURDAY})


def test_settings_store_the_table_and_the_leave_preview_uses_it(client):  # noqa: F811
    scope = {"scope_type": "hier", "ba": "Hours", "sba": "Claims", "channel": B}

    def save(**s):
        return client.post("/api/forecast/settings", headers=DAVE, json={"scope": scope, "effective_date": "2020-01-06", "settings": s})
    assert save(opening_hours={"mon": ["x", "y"]}).status_code == 422 and save(people_per_desk=0.5).status_code == 422
    assert save(opening_hours=SUNDAY_TO_THURSDAY, people_per_desk=1.5).status_code == 200
    got = client.get("/api/forecast/settings", headers=DAVE, params={"scope_type": "hier", "ba": "Hours", "sba": "Claims", "channel": B})
    assert got.json()["settings"]["opening_hours"] == SUNDAY_TO_THURSDAY
    r = client.post("/api/forecast/settings/supply-preview", headers=DAVE, json={
        "settings": {"leave_allowance_days": 26, "opening_hours": SUNDAY_TO_THURSDAY}, "date": "2030-07-01"})
    assert r.status_code == 200 and r.json()["leave"]["placed_days"] == 26
    assert save(opening_hours=None).json()["settings"].get("opening_hours") is None
