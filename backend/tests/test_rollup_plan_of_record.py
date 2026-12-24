"""Regression tests for review RB6-10: shared outputs use the plan of record. A Save-As
alternative (status 'draft', not current) is listed in the workspace "Active" tab but never
adds into roll-ups or the Ops dashboard (the site trainer load: tests/test_optimiser_site.py)."""

from __future__ import annotations

import pytest

from tests.pdftext import pdf_text
from tests.test_api_db import ALICE, DAVE, MON, client, new_plan, upper  # noqa: F401


def _rollup(client):
    return client.post("/api/planning/rollup", headers=ALICE, json={"business_area": "Retail", "grain": "week"}).json()["data"]


def _view(client, pid):
    return client.post("/api/planning/plan/rollup-view", headers=ALICE,
                       json={"plan_id": pid, "level": "ba", "grain": "week"}).json()["data"]


def _ops(client):
    return client.post("/api/ops/hub", headers=ALICE, json={"filters": {
        "ba": ["Retail"], "grain": "W", "start_date": MON, "end_date": MON}}).json()["data"]["kpis"]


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
    saved = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": old, "grain": "week"})
    assert saved.status_code == 200          # the figures it keeps as a history plan
    new = new_plan(client, ALICE, name="Cards BO new")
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


def test_a_plan_needing_too_many_agents_says_so_and_is_named_by_the_roll_ups(client):
    """B21-10: a mistyped volume (or AHT) that is too large for any number answered 500 on the plan
    and on every roll-up of its business area."""
    good = new_plan(client, DAVE, ba="TooMany", name="Good BO").json()["id"]
    bad = new_plan(client, DAVE, ba="TooMany", name="Bad Voice", ptype="Volume Based", channel="Voice").json()["id"]
    d = client.post("/api/demand", headers=DAVE, json={
        "scope": {"business_area": "TooMany", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": MON, "productive_fte": 35}], "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text

    def post(url, **body):
        return client.post(f"/api/planning/{url}", headers=DAVE, json=body)

    clean = post("rollup", business_area="TooMany").json()["data"]
    assert clean["plans"] == 2 and clean["excluded"] == []

    def forecast(volume, aht):
        r = client.post("/api/uploads/timeseries", headers=DAVE, json={
            "kind": "voice_forecast", "scope_key": "TooMany|Cards|Voice|Glasgow", "mode": "replace",
            "rows": [{"date": MON, "volume": volume, "aht_sec": aht}]})
        assert r.status_code == 200, r.text

    for volume, aht in ((1_100_000, 300), (100_000, 30_000), (1e200, 1e200)):
        forecast(volume, aht)
        fits = volume < 1e100                     # spec 0005: only a workload that is no number is refused
        for grain in ("week", "month", "day", "interval"):
            r = post("plan/detail/compute", plan_id=bad, grain=grain, interval_date=MON)
            assert r.status_code == (200 if fits else 422), (grain, r.text)
        if fits:
            data = post("rollup", business_area="TooMany").json()["data"]
            assert data["plans"] == 2 and data["excluded"] == []
    assert "volume or the AHT" in r.json()["detail"]
    reason = r.json()["detail"]
    named = [{"plan_id": bad, "plan_name": "Bad Voice", "excluded": reason}]

    roll = post("rollup", business_area="TooMany")
    assert roll.status_code == 200, roll.text
    data = roll.json()["data"]
    assert data["plans"] == 1 and data["excluded"] == named
    alone = post("plan/detail/compute", plan_id=good, grain="week").json()
    assert upper({"data": data}, "FTE Required (#)")[MON] == upper(alone, "FTE Required (#)")[MON] == 50
    for pid in (good, bad):         # also from the page of the plan that is left out
        view = post("plan/rollup-view", plan_id=pid, level="ba").json()["data"]
        assert [p["id"] for p in view["plans"]] == [good] and view["excluded"] == named
    hier = post("rollup/hierarchy", dimension="business", path={"ba": "TooMany"}).json()
    assert hier["summary"]["plans"] == 1 and sum(c["plans"] for c in hier["children"]) == 1
    assert {p["id"] for p in hier["plan_list"]} == {good, bad}      # still listed, so it can be opened and corrected
    assert hier["summary"]["excluded"] == named and max(hier["series"]["required"]) == 50
    assert post("optimiser/run", business_area="TooMany").json()["excluded"][0] == named[0]
    pdf = post("rollup/pdf", business_area="TooMany")
    assert pdf.status_code == 200 and "Bad Voice" in pdf_text(pdf.content)
    assert post("plan/pdf", plan_id=bad).status_code == 422
    # The Workspace refreshes the other cards.
    out = post("workspace-refresh", plan_ids=[bad, good]).json()
    assert out["refreshed_ids"] == [good] and out["skipped"] == [bad]

    # Only the broken plan is left: still an answer, not a crash.
    assert client.post("/api/planning/plan/delete", headers=DAVE, json={"id": good}).status_code == 200
    only = post("rollup", business_area="TooMany").json()["data"]
    assert only["plans"] == 0 and only["excluded"] == named
    assert post("rollup/pdf", business_area="TooMany").status_code == 422
