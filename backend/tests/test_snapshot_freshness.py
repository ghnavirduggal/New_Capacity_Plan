"""RC9-11: Home and Workspace cards read the snapshot from the last time a planner opened the
plan, stale after any data or settings change until then. A stored week snapshot is now a cache
of the calculation, valid only while its inputs' fingerprint matches."""

from __future__ import annotations

from tests.test_api_db import ALICE, BOB, MON, client, new_plan  # noqa: F401


def _upper(c, pid, headers=ALICE):
    return c.get(f"/api/planning/plan/table?plan_id={pid}&name=upper", headers=headers).json()["rows"]


def _live(c, pid):
    return c.post("/api/planning/plan/detail/compute", headers=ALICE,
                  json={"plan_id": pid, "grain": "week", "persist": False}).json()["data"]["upper"]


def _demand(c, fte):
    r = c.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office"},
        "rows": [{"week": MON, "productive_fte": fte}], "default_shrinkage_pct": 30, "mode": "replace"})
    assert r.status_code == 200, r.text


def test_home_snapshot_follows_an_upload_without_opening_the_plan(client):  # noqa: F811
    pid = new_plan(client, ALICE, name="rc9-11 fresh").json()["id"]
    _demand(client, 35)
    client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"})
    before = _upper(client, pid)
    _demand(client, 70)                              # data changes; nobody opens the plan
    after = _upper(client, pid)
    assert after == _live(client, pid) and after != before
    assert _upper(client, pid, BOB) == after          # a viewer reads the same current numbers


def test_workspace_marks_stale_cards_and_refreshes_them(client):  # noqa: F811
    pid = new_plan(client, ALICE, name="rc9-11 workspace").json()["id"]
    client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"})
    card = lambda: client.get("/api/planning/workspace-summary", headers=ALICE).json()["plans"][str(pid)]  # noqa: E731
    assert card()["stale"] is False and card()["computed_at"]
    _demand(client, 42)
    assert card()["stale"] is True
    assert client.post("/api/planning/workspace-refresh", headers=ALICE, json={"plan_ids": [pid]}).json()["refreshed"] == 1
    assert card()["stale"] is False
    # Opening a month view (a calculated snapshot, not an input) does not make the card stale.
    client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "month"})
    assert card()["stale"] is False


def test_engine_version_bump_marks_cards_stale(client, monkeypatch):  # noqa: F811
    """Review on #111: the Workspace compared only the date in the snapshot key."""
    from app.routers import planning
    pid = new_plan(client, ALICE, name="rc9-11 engine").json()["id"]
    client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"})
    card = lambda: client.get("/api/planning/workspace-summary", headers=ALICE).json()["plans"][str(pid)]  # noqa: E731
    assert card()["stale"] is False
    monkeypatch.setattr(planning, "ENGINE_VERSION", "next")
    assert card()["stale"] is True


def test_viewer_cards_are_not_refreshable(client):  # noqa: F811
    pid = new_plan(client, ALICE, name="rc9-11 viewer").json()["id"]
    as_viewer = client.get("/api/planning/workspace-summary", headers=BOB).json()["plans"]
    as_planner = client.get("/api/planning/workspace-summary", headers=ALICE).json()["plans"]
    assert as_planner[str(pid)]["refreshable"] is True
    assert as_viewer[str(pid)]["refreshable"] is False                # BOB views Retail, cannot write it


def test_inputs_moving_during_the_run_leave_the_snapshot_stale(client, monkeypatch):  # noqa: F811
    """Review on #111: an edit committed while the calculation ran could be stamped as fresh."""
    from app.routers import planning
    pid = new_plan(client, ALICE, name="rc9-11 race").json()["id"]
    calls = []

    def fake_key(db, plan):
        calls.append(1)
        return "k-before" if len(calls) == 1 else "k-after"
    with monkeypatch.context() as m:
        m.setattr(planning, "_snapshot_key", fake_key)
        client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"})
    assert len(calls) == 2                                 # before the run, and the re-check after it
    card = client.get("/api/planning/workspace-summary", headers=ALICE).json()["plans"][str(pid)]
    # Saved unstamped: without the re-check it would carry the run's start time.
    assert card["stale"] is True and card["computed_at"] is None
