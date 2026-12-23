"""Regression tests for review RB6-10: shared outputs use the plan of record. A Save-As
alternative (status 'draft', not current) is listed in the workspace "Active" tab but never
adds into roll-ups or the Ops dashboard (the site trainer load: tests/test_optimiser_site.py)."""

from __future__ import annotations

import pytest

from tests.test_api_db import ALICE, MON, client, new_plan, upper  # noqa: F401


def _rollup(client):
    return client.post("/api/planning/rollup", headers=ALICE, json={"business_area": "Retail", "grain": "week"}).json()["data"]


def _view(client, pid):
    return client.post("/api/planning/plan/rollup-view", headers=ALICE,
                       json={"plan_id": pid, "level": "ba", "grain": "week"}).json()["data"]


def _ops(client):
    return client.post("/api/forecast/ops/summary", headers=ALICE, json={
        "ba": ["Retail"], "grain": "W", "start_date": MON, "end_date": MON}).json()["data"]["kpis"]


def _hier(client):
    r = client.post("/api/planning/rollup/hierarchy", headers=ALICE, json={"dimension": "business", "path": {"ba": "Retail"}})
    assert r.status_code == 200, r.text
    return r.json()["summary"]


def test_save_as_alternative_is_listed_but_never_added_up(client):
    made = new_plan(client, ALICE, ba="Retail", name="Cards BO plan of record")
    assert made.status_code == 200, made.text
    pid = made.json()["id"]
    d = client.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": MON, "productive_fte": 35}], "default_shrinkage_pct": 30})
    assert d.status_code == 200
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(40)]
    assert client.post("/api/planning/plan/table", headers=ALICE,
                       json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200

    before, view_before, ops_before, hier_before = _rollup(client), _view(client, pid), _ops(client), _hier(client)
    alt = client.post("/api/planning/plan/save-as", headers=ALICE, json={"plan_id": pid, "name": "Cards BO alternative"})
    assert alt.status_code == 200, alt.text
    alt_id = alt.json()["id"]
    after, view_after, ops_after, hier_after = _rollup(client), _view(client, pid), _ops(client), _hier(client)

    # BA roll-up: same plans and totals; the alternative is reported as left out.
    assert after["plans"] == before["plans"]
    assert after["alternatives_excluded"] == before["alternatives_excluded"] + 1
    for metric in ("FTE Required (#)", "Projected Supply HC"):
        assert upper({"data": after}, metric).get(MON) == upper({"data": before}, metric).get(MON), metric
    # The plan header's roll-up view and the hierarchy roll-up page.
    assert alt_id not in [p["id"] for p in view_after["plans"]]
    assert view_after["alternatives_excluded"] == view_before["alternatives_excluded"] + 1
    assert upper({"data": view_after}, "FTE Required (#)").get(MON) == upper({"data": view_before}, "FTE Required (#)").get(MON)
    assert hier_after["plans"] == hier_before["plans"]
    assert hier_after["alternatives_excluded"] == hier_before["alternatives_excluded"] + 1
    # Ops dashboard KPIs.
    assert ops_after == ops_before

    # Viewing the alternative itself: it takes the place of the plan of record (RB7-4), so the
    # scope is counted once. Its copy has the same inputs, so the totals equal the original view's
    # (they used to be doubled: 100 / 80 instead of 50 / 40).
    own = _view(client, alt_id)
    own_ids = [p["id"] for p in own["plans"]]
    assert alt_id in own_ids and pid not in own_ids
    assert own["replaces_plan"]["id"] == pid
    for metric in ("FTE Required (#)", "Projected Supply HC"):
        assert upper({"data": own}, metric).get(MON) == upper({"data": view_after}, metric).get(MON), metric
    assert view_after["replaces_plan"] is None          # the plan of record's own view replaces nothing

    # Workspace "Active" lists both; "current" (the plan of record) only the original.
    active = {p["id"] for p in client.get("/api/planning/plan?ba=Retail&status=active", headers=ALICE).json()["plans"]}
    current = {p["id"] for p in client.get("/api/planning/plan?ba=Retail&status=current", headers=ALICE).json()["plans"]}
    assert {pid, alt_id} <= active
    assert pid in current and alt_id not in current
    assert str(alt_id) in client.get("/api/planning/workspace-summary?status=active", headers=ALICE).json()["plans"]


def test_history_plan_view_takes_the_place_of_the_new_plan_of_record(client):
    """RB7-4: viewing a history plan rolled up added it on top of the scope's new current plan."""
    old = new_plan(client, ALICE, ba="Retail", name="Mortgages BO old").json()["id"]
    body = {"business_area": "Retail", "sub_business_area": "Cards", "channels": ["Back Office"], "plan_name": "Cards BO new",
            "plan_type": "FTE Demand Based", "start_week": MON, "end_week": MON, "ft_weekly_hours": 40, "pt_weekly_hours": 20,
            "is_current": True, "location": "UK", "site": "Glasgow", "confirm_demote": True}
    new = client.post("/api/planning/plan", headers=ALICE, json=body)
    assert new.status_code == 200, new.text
    new_id = new.json()["id"]
    current = {p["id"] for p in client.get("/api/planning/plan?ba=Retail&status=current", headers=ALICE).json()["plans"]}
    assert new_id in current and old not in current          # the old plan is history now
    hist = _view(client, old)
    ids = [p["id"] for p in hist["plans"]]
    assert old in ids and new_id not in ids and hist["replaces_plan"]["id"] == new_id
    assert len(ids) == len(_view(client, new_id)["plans"])   # one plan per scope either way


@pytest.mark.parametrize("status", ["active", "all", "typo", True])
def test_rollup_refuses_a_status_that_would_add_alternatives(client, status):
    """Any status_filter but "current" added the Save-As alternatives into the totals."""
    r = client.post("/api/planning/rollup", headers=ALICE, json={"business_area": "Retail", "status_filter": status})
    assert r.status_code == 422 and "status_filter" in r.json()["detail"]


@pytest.mark.parametrize("status", ["current", "history", None])
def test_rollup_accepts_current_and_history(client, status):
    r = client.post("/api/planning/rollup", headers=ALICE, json={"business_area": "Retail", "status_filter": status})
    assert r.status_code == 200, r.text
