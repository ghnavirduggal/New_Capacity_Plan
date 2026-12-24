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
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    before = _upper(client, pid)
    _demand(client, 70)                              # data changes; nobody opens the plan
    after = _upper(client, pid)
    assert after == _live(client, pid) and after != before
    assert _upper(client, pid, BOB) == after          # a viewer reads the same current numbers


def test_workspace_marks_stale_cards_and_refreshes_them(client):  # noqa: F811
    pid = new_plan(client, ALICE, name="rc9-11 workspace").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    card = lambda: client.get("/api/planning/workspace-summary", headers=ALICE).json()["plans"][str(pid)]  # noqa: E731
    assert card()["stale"] is False and card()["computed_at"]
    _demand(client, 42)
    assert card()["stale"] is True
    assert client.post("/api/planning/workspace-refresh", headers=ALICE, json={"plan_ids": [pid]}).json()["refreshed"] == 1
    assert card()["stale"] is False
    # Opening a month view (a calculated snapshot, not an input) does not make the card stale.
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "month"}).status_code == 200
    assert card()["stale"] is False


def test_engine_version_bump_marks_cards_stale(client, monkeypatch):  # noqa: F811
    """Review on #111: the Workspace compared only the date in the snapshot key."""
    from app.routers import planning
    pid = new_plan(client, ALICE, name="rc9-11 engine").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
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
        assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    assert len(calls) == 2                                 # before the run, and the re-check after it
    card = client.get("/api/planning/workspace-summary", headers=ALICE).json()["plans"][str(pid)]
    # Saved unstamped: without the re-check it would carry the run's start time.
    assert card["stale"] is True and card["computed_at"] is None


def _card(c, pid, headers=ALICE, status=None):
    q = f"?status={status}" if status else ""
    return c.get(f"/api/planning/workspace-summary{q}", headers=headers).json()["plans"][str(pid)]


def test_a_note_does_not_make_the_card_stale(client):  # noqa: F811
    """RC10-1: the calculation never reads notes, saved scenarios or the bulk-upload log."""
    pid = new_plan(client, ALICE, name="rc10-1 note").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    r = client.post("/api/planning/plan/table/append", headers=ALICE, json={"plan_id": pid, "name": "notes", "row": {"note": "call HR"}})
    assert r.status_code == 200, r.text
    assert _card(client, pid)["stale"] is False


def test_refresh_clears_a_card_whose_inputs_did_not_change(client):  # noqa: F811
    """RC10-1 / RA10-4: another business area's upload marks every card stale; refresh used to
    report success without clearing it, because the plan's own key still matched."""
    from tests.test_api_db import DAVE, ERIN       # ERIN plans in every business area
    pid = new_plan(client, ALICE, name="rc10-1 restamp").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    before = _upper(client, pid)
    r = client.post("/api/demand", headers=DAVE, json={
        "scope": {"business_area": "Elsewhere", "sub_business_area": "X", "channel": "Back Office"},
        "rows": [{"week": MON, "productive_fte": 9}], "default_shrinkage_pct": 30, "mode": "replace"})
    assert r.status_code == 200, r.text
    assert _card(client, pid, ERIN)["stale"] is True
    out = client.post("/api/planning/workspace-refresh", headers=ERIN, json={"plan_ids": [pid]}).json()
    assert out["refreshed_ids"] == [pid] and out["skipped"] == []
    assert _card(client, pid, ERIN)["stale"] is False
    assert _upper(client, pid) == before                 # re-stamped, not changed


def test_history_cards_are_never_updating_and_refresh_skips_them(client):  # noqa: F811
    pid = new_plan(client, ALICE, name="rc10-1 history").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    new_plan(client, ALICE, name="rc10-1 history successor")        # takes the scope: pid goes to history
    _demand(client, 51)
    card = _card(client, pid, status="history")
    assert card["stale"] is False and card["refreshable"] is False
    out = client.post("/api/planning/workspace-refresh", headers=ALICE, json={"plan_ids": [pid]}).json()
    assert out == {"refreshed": 0, "refreshed_ids": [], "skipped": [pid]}


def test_refresh_commits_each_plan(client, monkeypatch):  # noqa: F811
    """RA10-6: one short transaction per plan, so a colleague never waits for the whole batch."""
    from app.db import Db
    calls = []
    real = Db.commit_and_release
    monkeypatch.setattr(Db, "commit_and_release", lambda self: (calls.append(1), real(self))[1])
    a = new_plan(client, ALICE, name="rc10-6 a").json()["id"]
    b = new_plan(client, ALICE, name="rc10-6 b", channel="Chat").json()["id"]
    _demand(client, 44)
    out = client.post("/api/planning/workspace-refresh", headers=ALICE, json={"plan_ids": [a, b]}).json()
    assert out["refreshed"] == 2 and len(calls) == 2


def test_opening_a_current_plan_writes_no_snapshot(client):  # noqa: F811
    """RC10-6: a snapshot whose key still matches is not saved again on every open."""
    pid = new_plan(client, ALICE, name="rc10-6 open").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    at = lambda: _card(client, pid)["computed_at"]  # noqa: E731
    first = at()
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    assert at() == first
    _demand(client, 47)                                   # inputs change: the next open saves again
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    assert at() > first


def test_red_dot_and_gap_tile_count_plans_of_record_only(client):  # noqa: F811
    """RC10-4: a Save-As alternative is another version of the same scope."""
    pid = new_plan(client, ALICE, name="rc10-4 record").json()["id"]
    alt = client.post("/api/planning/plan/save-as", headers=ALICE, json={"plan_id": pid, "name": "rc10-4 alt"}).json()["id"]
    _demand(client, 500)                                   # both far short
    for p in (pid, alt):
        assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": p, "grain": "week"}).status_code == 200
    s = client.get("/api/planning/workspace-summary?status=active", headers=ALICE).json()
    assert s["plans"][str(alt)]["short"] and s["plans"][str(pid)]["short"]
    plans = client.get("/api/planning/plan?status=active", headers=ALICE).json()
    plans = plans if isinstance(plans, list) else plans.get("plans", plans.get("rows", []))
    assert any(p["id"] == alt and p["status"] == "draft" for p in plans)
    assert s["business_areas"]["Retail"]["short"] == sum(
        1 for p in plans if p["business_area"] == "Retail" and p["status"] == "current" and s["plans"][str(p["id"])]["short"])


def test_a_card_refreshed_by_another_tab_meanwhile_is_not_written_again(client, monkeypatch):  # noqa: F811
    """RC11-8: two tabs refreshing the same stale card both recalculated and wrote it."""
    from app.routers import planning as P
    pid = new_plan(client, ALICE, name="rc11-8 two tabs").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    _demand(client, 43)
    calls = []
    real = P.current_snapshot
    monkeypatch.setattr(P, "_now", lambda db: P.dt.datetime(2000, 1, 1, tzinfo=P.dt.timezone.utc))  # stored "at" is later
    monkeypatch.setattr(P, "current_snapshot", lambda *a, **k: calls.append(1) or real(*a, **k))
    out = client.post("/api/planning/workspace-refresh", headers=ALICE, json={"plan_ids": [pid]}).json()
    assert out["refreshed_ids"] == [pid] and calls == []
    assert client.get("/api/planning/workspace-summary", headers=ALICE).json()["plans"][str(pid)]["business_area"]


def test_refresh_compares_stamps_as_times_not_text(client, monkeypatch):  # noqa: F811
    """Review on #129: "2030-01-01T00:00:00Z" sorts after "2030-01-01T00:00:00.5+00:00" as text,
    so a stale card could be skipped. An older stamp in another notation is refreshed."""
    from app.routers import planning as P
    pid = new_plan(client, ALICE, name="rc11-8 stamps").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    _demand(client, 44)
    real_load = P.load_table
    monkeypatch.setattr(P, "_now", lambda db: P.dt.datetime(2030, 1, 1, 0, 0, 0, 500000, tzinfo=P.dt.timezone.utc))
    monkeypatch.setattr(P, "load_table", lambda db, p, name: ({**(real_load(db, p, name) or {}), "at": "2030-01-01T00:00:00Z"}
                                                            if name == "snapshot_meta" else real_load(db, p, name)))
    calls = []
    real = P.current_snapshot
    monkeypatch.setattr(P, "current_snapshot", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert client.post("/api/planning/workspace-refresh", headers=ALICE, json={"plan_ids": [pid]}).status_code == 200
    assert calls == [1]


def test_a_fast_app_clock_does_not_hide_a_change(client, monkeypatch):  # noqa: F811
    """The card's time came from the app server's clock and was compared with the database's: an
    upload made within the difference left the card with old numbers and no "updating"."""
    from types import SimpleNamespace

    from app.routers import planning as P

    class Fast(P.dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + P.dt.timedelta(minutes=30)
    monkeypatch.setattr(P, "dt", SimpleNamespace(**{**vars(P.dt), "datetime": Fast}))
    pid = new_plan(client, ALICE, name="fast clock").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    _demand(client, 45)
    assert _card(client, pid)["stale"] is True
