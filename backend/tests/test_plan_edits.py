"""Regression tests for plan edits that stored, named or reported the wrong thing: class
references, interval snapshots, scenarios, History lines and the scope's current plan."""

from __future__ import annotations

import datetime as dt
import json

import psycopg

from tests.test_review3_ux import ALICE, env, make_plan, tok  # noqa: F401

PLAN = "/api/planning/plan"
START = "2027-01-04"
VIEWER = tok("edits-viewer", ["capacity.viewer@Retail"])
ADMIN = tok("edits-admin", ["capacity.admin"])
READER = tok("edits-reader", ["capacity.planner@Cards", "capacity.viewer@Retail"])


def _post(env, path, who=ALICE, **body):  # noqa: F811
    return env.c.post(path if path.startswith("/api") else PLAN + path, headers=who, json=body)


def _table(env, pid, name, who=ALICE):  # noqa: F811
    return env.c.get(f"{PLAN}/table?plan_id={pid}&name={name}", headers=who).json()["rows"]


def _direct(env, sql, *params):  # noqa: F811
    """A row as an older version stored it (no triggers)."""
    with psycopg.connect(env.su) as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute(sql, params)


def test_new_class_does_not_take_a_removed_classs_hiring_results(env):  # noqa: F811
    pid = make_plan(env.c, name="Class refs")

    def add(n):
        r = _post(env, "/new-hire/class", plan_id=pid, data={"grads_needed": n, "training_start": START})
        assert r.status_code == 200, r.text
        return r.json()["rows"]

    add(1)
    rows = add(5)
    gone = rows[-1]["class_reference"]
    r = _post(env, "/api/hiring/actuals", rows=[{"plan_id": pid, "class_reference": gone.lower(), "joined": 5}])
    assert r.status_code == 200, r.text
    assert _post(env, "/new-hire/classes", plan_id=pid, rows=rows[:1]).status_code == 200
    assert add(20)[-1]["class_reference"] != gone


def test_interval_snapshot_is_stored_under_the_day_shown(env):  # noqa: F811
    pid = make_plan(env.c, name="Interval day")
    r = _post(env, "/detail/compute", plan_id=pid, grain="interval")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["meta"]["interval_date"] == START
    assert _table(env, pid, f"upper_interval_{START}")
    assert not _table(env, pid, f"upper_interval_{dt.date.today().isoformat()}")


def test_scenario_reply_lists_what_was_kept(env):  # noqa: F811
    pid = make_plan(env.c, name="Many scenarios")
    _direct(env, "INSERT INTO app.plan_tables (tenant_id, plan_id, name, rows) SELECT tenant_id, id, 'scenarios', %s::jsonb"
                 " FROM app.plans WHERE id = %s",
            json.dumps([{"scenario_id": f"s{i}", "name": f"s{i}", "overrides": {}} for i in range(50)]), pid)
    reply = _post(env, "/scenarios", plan_id=pid, name="one more", overrides={}).json()["scenarios"]
    stored = env.c.get(f"{PLAN}/scenarios?plan_id={pid}", headers=ALICE).json()["scenarios"]
    assert [s["name"] for s in reply] == [s["name"] for s in stored] == [f"s{i}" for i in range(1, 50)] + ["one more"]


def test_old_scenario_authors_email_is_never_sent(env):  # noqa: F811
    pid = make_plan(env.c, name="Old scenario")
    _direct(env, "INSERT INTO app.plan_tables (tenant_id, plan_id, name, rows) SELECT tenant_id, id, 'scenarios', %s::jsonb"
                 " FROM app.plans WHERE id = %s",
            json.dumps([{"scenario_id": "L", "name": "old", "overrides": {}, "created_by": "carol@example.test"}]), pid)
    replies = {
        "list": env.c.get(f"{PLAN}/scenarios?plan_id={pid}", headers=VIEWER),
        "table": env.c.get(f"{PLAN}/table?plan_id={pid}&name=scenarios", headers=VIEWER),
        "compare": _post(env, "/scenarios/compare", VIEWER, plan_id=pid),
        "save": _post(env, "/scenarios", plan_id=pid, name="new", overrides={}),
        "delete": _post(env, "/scenarios/delete", plan_id=pid, scenario_id="none"),
    }
    assert {k: r.status_code for k, r in replies.items()} == dict.fromkeys(replies, 200)
    assert all('"old"' in r.text for r in replies.values())
    assert [k for k, r in replies.items() if "carol@" in r.text] == []


def test_confirm_or_apply_that_changes_nothing_leaves_no_history(env):  # noqa: F811
    pid = make_plan(env.c, name="Nothing changed")

    def actions():
        return [a["action"] for a in env.c.get(f"/api/planning/activity?plan_id={pid}", headers=ALICE).json()["rows"]]

    before = actions()
    assert _post(env, "/new-hire/confirm", plan_id=pid, class_refs=["nope"]).status_code == 200
    assert _post(env, "/hiring-plan/apply", plan_id=pid, classes=[]).status_code == 200
    assert actions() == before
    # Someone who can only read the plan is refused, not told "saved".
    assert _post(env, "/new-hire/confirm", READER, plan_id=pid, class_refs=["nope"]).status_code == 403
    assert _post(env, "/hiring-plan/apply", READER, plan_id=pid, classes=[]).status_code == 403


def test_current_plan_with_old_spacing_is_not_demoted_without_asking(env):  # noqa: F811
    scope = {"sub_business_area": "Spacing", "is_current": True}
    old = make_plan(env.c, name="Old spacing", **scope)
    _direct(env, "UPDATE app.plans SET channel = 'Back  Office' WHERE id = %s", old)
    body = {"business_area": "Retail", "channels": ["Back Office"], "plan_name": "New", "plan_type": "FTE Demand Based",
            "start_week": START, "location": "UK", "site": "Glasgow", **scope}
    r = env.c.post(PLAN, headers=ALICE, json=body)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "current_plan_exists", r.text
    assert env.c.post(PLAN, headers=ALICE, json={**body, "confirm_demote": True}).status_code == 200
    assert env.c.get(f"{PLAN}?plan_id={old}", headers=ALICE).json()["plan"]["status"] == "history"


def test_submitter_is_told_why_they_cannot_approve(env):  # noqa: F811
    pid = make_plan(env.c, name="Own plan")
    assert _post(env, "/approval", ADMIN, plan_id=pid, action="submit").status_code == 200
    for action in ("approve", "reject"):
        r = _post(env, "/approval", ADMIN, plan_id=pid, action=action)
        assert r.status_code == 403 and "separation of duties" in r.json()["detail"]
