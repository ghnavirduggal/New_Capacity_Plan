"""Bugs found by running the whole app as a planner and checking by hand (December 2026)."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import DAVE, client  # noqa: F401

M = dt.date.today() - dt.timedelta(days=dt.date.today().weekday())
R = "FTE Required @ Forecast Volume"


def W(k):
    return (M + dt.timedelta(weeks=k)).isoformat()


def post(client, url, **body):  # noqa: F811
    r = client.post(url, headers=DAVE, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def plan(client, sba, channels, name):  # noqa: F811
    return post(client, "/api/planning/plan", business_area="Retail", sub_business_area=sba, channels=channels, plan_name=name,
                plan_type="Volume Based", start_week=W(0), end_week=W(5), location="UK", site="Leeds", is_current=True, ft_weekly_hours=40)["id"]


def settings(client, sba, channel, **values):  # noqa: F811
    post(client, "/api/forecast/settings", scope={"scope_type": "hier", "ba": "Retail", "sba": sba, "channel": channel},
         effective_date="2020-01-06", settings=values)


def items(client, sba):  # noqa: F811
    post(client, "/api/uploads/timeseries", kind="bo_forecast", scope_key=f"Retail|{sba}|Back Office|Leeds", mode="replace",
         rows=[{"week": W(k), "items": 2240, "sut_sec": 360} for k in range(6)])


def required(client, pid):  # noqa: F811
    d = post(client, "/api/planning/plan/detail/compute", plan_id=pid, grain="week")["data"]
    return next(r for r in d["upper"] if r["metric"] == R)[W(1)]


@pytest.mark.parametrize("channels", [["Voice", "Back Office"], ["Back Office", "Voice"]])
def test_each_channel_of_a_plan_uses_its_own_settings(client, channels):  # noqa: F811
    """2,240 items x 360 s = 224 h ÷ 80 % ÷ (1 - 20 %) ÷ 40 h = 8.75. It used the default 85 % and 30 %: 9.41.
    Settings both channels read (here the hours) stay the first channel's."""
    sba = "Blend " + channels[0]
    pid = plan(client, sba, channels, sba)
    items(client, sba)
    settings(client, sba, "Voice", util_bo=0.5, shrinkage_pct=0.4)
    settings(client, sba, "Back Office", util_bo=0.8, bo_shrinkage_pct=0.2, bo_capacity_model="linear")
    assert required(client, pid) == 8.75
    settings(client, sba, "Back Office", util_bo=0.7, bo_shrinkage_pct=0.2, bo_capacity_model="linear")
    assert required(client, pid) == 10          # a change to the second channel recalculates the plan


def test_a_shortage_alert_names_the_first_of_equal_weeks(client):  # noqa: F811
    pid = plan(client, "Alert", ["Back Office"], "Short all along")
    items(client, "Alert")
    alert = next(a for a in post(client, "/api/alerts")["alerts"] if a["id"] == f"shortfall:{pid}")
    assert alert["week"] == W(0) and f"in week of {W(0)}" in alert["text"]


def test_demand_by_dimension_reads_scope_tags(client):  # noqa: F811
    """A plan's own tag wins, then its scope's tag with the site, then without."""
    pids = {s: plan(client, s, ["Voice", "Back Office"], s) for s in ("Tag A", "Tag B", "Tag C", "Tag D")}
    tag = lambda key, v: post(client, "/api/planning/scope/dimensions", scope_key=key, dimensions={"region": v})  # noqa: E731
    tag("Retail|Tag A|Back Office", "North")
    tag("Retail|Tag B|Voice", "North")
    tag("retail|tag b|voice|leeds", "South")
    tag("Retail|Tag C|Voice", "North")
    post(client, "/api/planning/plan/dimensions", plan_id=pids["Tag C"], dimensions={"region": "East"})
    got = post(client, "/api/planning/plan/scope-balance-by-dimension", plan_id=pids["Tag A"], dimension="region")
    count = {g["value"]: g["scope_count"] for g in got["groups"]}
    assert [count.get(v) for v in ("North", "South", "East")] == [1, 1, 1] and count["(unassigned)"] >= 1


def test_actual_rows_are_blank_until_there_is_an_actual(client):  # noqa: F811
    """As in an Excel plan: a week still ahead, or with nothing uploaded, has no actual, not 0.
    An uploaded 0 and a past week without leavers stay 0."""
    pid = post(client, "/api/planning/plan", business_area="Retail", sub_business_area="Blank", channels=["Back Office"],
               plan_name="Blank actuals", plan_type="Volume Based", start_week=W(-3), end_week=W(3), location="UK", site="Leeds",
               is_current=True, ft_weekly_hours=40)["id"]
    items(client, "Blank")
    post(client, "/api/uploads/timeseries", kind="bo_actual", scope_key="Retail|Blank|Back Office|Leeds", mode="replace",
         rows=[{"week": W(-3), "items": 2240, "sut_sec": 360}, {"week": W(-2), "items": 0, "sut_sec": 360}])
    post(client, "/api/planning/plan/table", plan_id=pid, name="emp", rows=[
        {"brid": f"B{i}", "name": f"B {i}", "role": "Agent", "ftpt_status": "FT", "biz_area": "Retail", "sub_biz_area": "Blank",
         "lob": "Back Office", "site": "Leeds", "terminate_date": day} for i, day in enumerate(["", W(2)])])
    t = post(client, "/api/planning/plan/detail/compute", plan_id=pid, grain="week")["data"]["tables"]
    row = lambda table, m: [next(r for r in t[table] if r["metric"] == m).get(W(k)) for k in (-3, -2, -1, 0, 1, 2)]  # noqa: E731
    assert row("fw", "Actual Volume") == [2240, 0, None, None, None, None]
    assert row("attr", "Actual Attrition HC (#)") == [0, 0, 0, 0, None, 1]     # the known leaver stays
    assert row("nh", "Actual New Hire HC (#)") == [0, 0, 0, 0, None, None]
    assert row("shr", "OOO Shrink Hours (#)") == [None] * 6


def test_the_workspace_gap_is_rounded_once():
    """The server sent 6.25 as 6.2 (Python rounds halves to even); the plan and Excel show 6.3."""
    from app.routers.planning import _gap_next_weeks
    got = _gap_next_weeks([{"metric": "FTE Over/Under (#)", W(0): 6.25, W(1): 6.25}], dt.date.today())
    assert (got["gap"], got["worst"]) == (6.25, 6.25)
    # 6.2475 is 6.2; rounded to 6.25 on the way it would show 6.3.
    four = {W(k): v for k, v in enumerate([6.25, 6.25, 6.24, 6.25])}
    assert _gap_next_weeks([{"metric": "FTE Over/Under (#)", **four}], dt.date.today())["gap"] == 6.2475
