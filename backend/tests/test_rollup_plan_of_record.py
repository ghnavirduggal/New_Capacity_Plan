"""Regression tests for review RB6-10: shared outputs use the plan of record. A Save-As
alternative (status 'draft', not current) is listed in the workspace "Active" tab but never
adds into roll-ups or the Ops dashboard (the site trainer load: tests/test_optimiser_site.py)."""

from __future__ import annotations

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

    # Viewing the alternative itself still shows it in context (it is the plan being viewed).
    own = _view(client, alt_id)
    assert alt_id in [p["id"] for p in own["plans"]]

    # Workspace "Active" lists both; "current" (the plan of record) only the original.
    active = {p["id"] for p in client.get("/api/planning/plan?ba=Retail&status=active", headers=ALICE).json()["plans"]}
    current = {p["id"] for p in client.get("/api/planning/plan?ba=Retail&status=current", headers=ALICE).json()["plans"]}
    assert {pid, alt_id} <= active
    assert pid in current and alt_id not in current
    assert str(alt_id) in client.get("/api/planning/workspace-summary?status=active", headers=ALICE).json()["plans"]
