"""Hiring cadence: recruiter permissions (API + RLS), cadence numbers, and
recorded joiners replacing planned graduates in the plan's supply."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

ADMIN = as_("hire-admin", ["capacity.admin"], tid="org-b")
HR = as_("hire-hr", ["capacity.recruiter@HireBA"], tid="org-b")
HR_OTHER = as_("hire-hr2", ["capacity.recruiter@OtherBA"], tid="org-b")
VIEWER = as_("hire-viewer", ["capacity.viewer@HireBA"], tid="org-b")
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday())
PAST = MON - dt.timedelta(weeks=3)     # class already started
FUTURE = MON + dt.timedelta(weeks=3)   # class not started yet


@pytest.fixture(scope="module")
def hire_plan(client):  # noqa: F811
    body = {"business_area": "HireBA", "sub_business_area": "Cards", "channels": ["Back Office"], "plan_name": "Hiring plan",
            "plan_type": "FTE Demand Based", "start_week": (MON - dt.timedelta(weeks=4)).isoformat(),
            "end_week": (MON + dt.timedelta(weeks=10)).isoformat(), "location": "UK", "site": "Leeds", "is_current": True,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    pid = client.post("/api/planning/plan", json=body, headers=ADMIN).json()["id"]
    for start, n, ref in ((PAST, 10, "NH-PAST"), (FUTURE, 20, "NH-FUT")):
        r = client.post("/api/planning/plan/new-hire/class", headers=ADMIN, json={"plan_id": pid, "data": {
            "class_reference": ref, "training_start": start.isoformat(), "training_weeks": 1, "nesting_weeks": 0,
            "grads_needed": n, "status": "confirmed"}})
        assert r.status_code == 200, r.text
    return pid


def cadence(c, headers=HR):
    r = c.post("/api/hiring/cadence", headers=headers, json={"ba": "HireBA",
               "start_date": (MON - dt.timedelta(weeks=6)).isoformat(), "end_date": (MON + dt.timedelta(weeks=10)).isoformat()})
    assert r.status_code == 200, r.text
    return r.json()


def test_recruiter_can_record_results_only_in_own_business_area(client, hire_plan):  # noqa: F811
    rows = [{"plan_id": hire_plan, "class_reference": "nh-past", "offers": 12, "offers_accepted": 9, "joined": 8,
             "early_dropouts": 1, "join_date": PAST.isoformat()},
            {"plan_id": hire_plan, "class_reference": "NH-FUT", "requisitions": 25, "offers": 18, "offers_accepted": 15}]
    assert client.post("/api/hiring/actuals", headers=HR, json={"rows": rows}).status_code == 200
    # Other business area's recruiter cannot see the plan at all; a viewer cannot write.
    assert client.post("/api/hiring/actuals", headers=HR_OTHER, json={"rows": rows[:1]}).status_code in (403, 404)
    assert client.post("/api/hiring/actuals", headers=VIEWER, json={"rows": rows[:1]}).status_code == 403
    # The recruiter has no planner rights: plan tables, settings and uploads stay read-only.
    assert client.post("/api/planning/plan/table", headers=HR, json={"plan_id": hire_plan, "name": "emp", "rows": [{"brid": "x"}]}).status_code == 403
    assert client.post("/api/forecast/settings", headers=HR, json={"scope": {}, "settings": {"shrinkage_pct": 1}}).status_code == 403
    assert client.post("/api/planning/plan/new-hire/class", headers=HR, json={"plan_id": hire_plan, "data": {"training_start": MON.isoformat()}}).status_code == 403
    # ...but reads like a viewer.
    assert client.get("/api/planning/plan", headers=HR, params={"plan_id": hire_plan}).status_code == 200
    # Everything else is view-only: scenarios, uploads and plan details are refused too.
    assert client.post("/api/planning/plan/scenarios", headers=HR, json={"plan_id": hire_plan, "name": "hr", "overrides": {}}).status_code == 403
    assert client.post("/api/uploads/timeseries", headers=HR, json={"kind": "bo_forecast", "scope_key": "HireBA|Cards|Back Office",
                                                                    "rows": [{"week": MON.isoformat(), "items": 1}]}).status_code == 403
    # The recruiter can correct hiring numbers already recorded (an edit, not just a new entry).
    fixed = {**rows[0], "joined": 7, "early_dropouts": 0}
    assert client.post("/api/hiring/actuals", headers=HR, json={"rows": [fixed]}).status_code == 200
    saved = {c["class_reference"]: c for c in cadence(client)["classes"]}
    assert saved["NH-PAST"]["joined"] == 7
    assert client.post("/api/hiring/actuals", headers=HR, json={"rows": [rows[0]]}).status_code == 200   # restore for later tests


def test_validation(client, hire_plan):  # noqa: F811
    bad = [({"class_reference": "NH-UNKNOWN", "joined": 1}, 422), ({"class_reference": "NH-PAST", "offers": 2, "offers_accepted": 5}, 422),
           ({"class_reference": "NH-PAST", "joined": 2, "early_dropouts": 3}, 422), ({"class_reference": "NH-PAST", "joined": -1}, 422),
           ({"class_reference": "NH-PAST", "joined": 1.5}, 422)]
    for row, code in bad:
        r = client.post("/api/hiring/actuals", headers=HR, json={"rows": [{"plan_id": hire_plan, **row}]})
        assert r.status_code == code, (row, r.text)


def test_cadence_numbers(client, hire_plan):  # noqa: F811
    d = cadence(client)
    k = d["kpis"]
    assert k["planned_hires"] == 30
    assert k["joined"] == 8
    assert k["achievement_pct"] == 80.0          # 8 joined / 10 planned, started classes only
    assert k["in_pipeline"] == 15                # 15 accepted for the future class, none joined yet
    rag = {c["class_reference"]: (c["rag"], c["achievement_pct"]) for c in d["classes"]}
    assert rag["NH-PAST"] == ("amber", 80.0)     # >= 80% threshold, < 95%
    assert rag["NH-FUT"] == ("red", 75.0)        # 15 accepted / 20 planned
    assert k["classes_at_risk"] == 1
    funnel = {f["stage"]: f["value"] for f in d["funnel"]}
    assert funnel["Offers"] == 30 and funnel["Retained after early drop-outs"] == 7
    wk = {w["week"]: w for w in d["weekly"]}
    assert wk[PAST.isoformat()]["planned"] == 10 and wk[PAST.isoformat()]["joined"] == 8
    assert cadence(client, VIEWER)["can_edit"] is False and d["can_edit"] is True


def test_joiners_replace_planned_graduates_in_supply(client, hire_plan):  # noqa: F811
    data = client.post("/api/planning/plan/detail/compute", headers=ADMIN, json={"plan_id": hire_plan, "grain": "week"}).json()["data"]
    sup = {k: v for k, v in next(r for r in data["upper"] if r["metric"] == "Projected Supply HC").items() if k != "metric"}
    after_past = (PAST + dt.timedelta(weeks=1)).isoformat()      # NH-PAST in production
    after_fut = (FUTURE + dt.timedelta(weeks=1)).isoformat()     # both classes in production
    assert sup[after_past] == pytest.approx(7, abs=0.01)         # 8 joined - 1 early drop-out (not 10 planned)
    assert sup[after_fut] == pytest.approx(27, abs=0.01)         # + 20 planned for the class not yet joined
    nh = {r["metric"]: r for r in data["tables"]["nh"]}
    assert nh["Planned New Hire HC (#)"][PAST.isoformat()] == pytest.approx(10)
    assert nh["Actual New Hire HC (#)"][PAST.isoformat()] == pytest.approx(8)
    assert nh["Recruitment Achievement"][PAST.isoformat()] == pytest.approx(80)


# ---------------------------------------------------------------------------- round 12: RD12-1, RD12-2, RC12-2, RC12-11
MIXED = as_("hire-mixed", ["capacity.recruiter@HireBA", "capacity.viewer@OtherBA"], tid="org-b")
OTHER_PLANNER_READER = as_("hire-op", ["capacity.planner@OtherBA", "capacity.viewer@HireBA"], tid="org-b")


def _plan_with_class(client, ba, sba, name, ref):  # noqa: F811
    body = {"business_area": ba, "sub_business_area": sba, "channels": ["Back Office"], "plan_name": name,
            "plan_type": "FTE Demand Based", "start_week": (MON - dt.timedelta(weeks=4)).isoformat(),
            "end_week": (MON + dt.timedelta(weeks=10)).isoformat(), "location": "UK", "site": "Leeds", "is_current": True,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "confirm_demote": True}
    pid = client.post("/api/planning/plan", json=body, headers=ADMIN).json()["id"]
    r = client.post("/api/planning/plan/new-hire/class", headers=ADMIN, json={"plan_id": pid, "data": {
        "class_reference": ref, "training_start": FUTURE.isoformat(), "training_weeks": 1, "nesting_weeks": 0,
        "grads_needed": 5, "status": "confirmed"}})
    assert r.status_code == 200, r.text
    return pid


def test_hiring_results_cannot_change_a_history_plan(client):  # noqa: F811
    old = _plan_with_class(client, "HireBA", "Motor", "Old motor plan", "NH-OLD")
    _plan_with_class(client, "HireBA", "Motor", "New motor plan", "NH-NEW")      # the old one goes to History
    assert client.get("/api/planning/plan", headers=ADMIN, params={"plan_id": old}).json()["plan"]["status"] == "history"
    r = client.post("/api/hiring/actuals", headers=HR, json={"rows": [{"plan_id": old, "class_reference": "NH-OLD", "joined": 2}]})
    assert r.status_code == 409 and "locked (history)" in r.json()["detail"] and "Row 1" in r.json()["detail"]
    # The database refuses it too, whatever the route does (migration 023).
    from app.routers import hiring

    real = hiring._editable_plans
    try:
        hiring._editable_plans = lambda db, plans: {int(p["id"]) for p in plans}
        plan_status = hiring.get_plan
        hiring.get_plan = lambda db, pid: {**plan_status(db, pid), "status": "current"}
        r = client.post("/api/hiring/actuals", headers=HR, json={"rows": [{"plan_id": old, "class_reference": "NH-OLD", "joined": 2}]})
        assert r.status_code == 409 and "locked (history)" in r.json()["detail"], r.text
    finally:
        hiring._editable_plans = real
        hiring.get_plan = plan_status
    # A History plan offers nothing to submit or approve.
    st = client.get("/api/planning/plan/approval", headers=ADMIN, params={"plan_id": old}).json()
    assert st["available_actions"] == []


def test_hiring_edit_boxes_and_refusals_are_per_class(client, hire_plan):  # noqa: F811
    other = _plan_with_class(client, "OtherBA", "Cards", "Other area plan", "NH-OTH")
    r = client.post("/api/hiring/cadence", headers=MIXED, json={
        "start_date": (MON - dt.timedelta(weeks=6)).isoformat(), "end_date": (MON + dt.timedelta(weeks=10)).isoformat()})
    assert r.status_code == 200, r.text
    rows = {c["class_reference"]: c for c in r.json()["classes"]}
    assert rows["NH-FUT"]["can_edit"] is True and rows["NH-OTH"]["can_edit"] is False and r.json()["can_edit"] is True
    # A batch with another area's class names the row and writes nothing.
    r = client.post("/api/hiring/actuals", headers=MIXED, json={"rows": [
        {"plan_id": hire_plan, "class_reference": "NH-FUT", "requisitions": 26},
        {"plan_id": other, "class_reference": "NH-OTH", "joined": 1}]})
    assert r.status_code == 403 and "Row 2" in r.json()["detail"] and "Other area plan" in r.json()["detail"]
    assert {c["class_reference"]: c for c in cadence(client)["classes"]}["NH-FUT"]["requisitions"] != 26


def test_roster_save_by_a_reader_of_the_plan_is_403_not_a_stale_copy(client, hire_plan):  # noqa: F811
    """RC12-2: a planner of another area who can read the plan was told the roster was changed by
    someone else (the version check ran first and RLS hid the row it locks)."""
    cur = client.get("/api/planning/plan/table", headers=OTHER_PLANNER_READER, params={"plan_id": hire_plan, "name": "emp"})
    assert cur.status_code == 200
    r = client.post("/api/planning/plan/table", headers=OTHER_PLANNER_READER, json={
        "plan_id": hire_plan, "name": "emp", "rows": [{"brid": "x", "role": "Agent"}], "base_version": cur.json().get("version", "")})
    assert r.status_code == 403 and "read this plan" in r.json()["detail"]
