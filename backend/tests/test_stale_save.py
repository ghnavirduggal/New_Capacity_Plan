"""Regression tests for review RC5-5: a Save made from an older copy of the roster no
longer deletes a colleague's changes, and notes added at the same time are all kept.
Every other change that writes a plan's list back whole waits for the plan row's lock
before it reads the list, so two at the same time are both kept as well."""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import create_pool
from app.main import create_app
from app.routers import planning
from tests.pg import create_database
from tests.test_api_db import ISSUER, KEY
from tests.test_review3_ux import SECRET_KEY, make_plan, tok

ANN = tok("stale-ann", ["capacity.planner@Retail"])
BEN = tok("stale-ben", ["capacity.planner@Retail"])
ADA = tok("stale-ada", ["capacity.admin"])
VIC = tok("stale-vic", ["capacity.viewer@Retail"])


@pytest.fixture(scope="module")
def env(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A"})
    settings = Settings(env="development", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=100000, tenant_claim="tid", secrets_key=SECRET_KEY)
    pool = create_pool(dsns["app"], 4)
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app, raise_server_exceptions=False) as c:
        for who in (ANN, BEN, ADA, VIC):
            assert c.get("/api/user", headers=who).status_code == 200
        yield SimpleNamespace(c=c, su=dsns["su"])
    pool.close()


def _get(c, pid, name, who=ANN):
    r = c.get(f"/api/planning/plan/table?plan_id={pid}&name={name}", headers=who)
    assert r.status_code == 200, r.text
    return r.json()


def _save(c, pid, name, rows, version, who):
    return c.post("/api/planning/plan/table", headers=who,
                  json={"plan_id": pid, "name": name, "rows": rows, "base_version": version})


def test_stale_roster_save_is_refused_and_keeps_the_colleagues_rows(env):
    c = env.c
    pid = make_plan(c, ANN, name="Stale roster")
    first = [{"brid": "E1", "role": "Agent", "ftpt_status": "FT"}]
    assert _save(c, pid, "emp", first, "", ANN).status_code == 200
    v1 = _get(c, pid, "emp")["version"]
    assert v1
    # Ann and Ben both open the plan (v1). Ben adds a hire and saves.
    ben_rows = first + [{"brid": "E2", "role": "Agent", "ftpt_status": "FT"}]
    r = _save(c, pid, "emp", ben_rows, v1, BEN)
    assert r.status_code == 200 and r.json()["version"] not in ("", v1)
    # Ann saves her older copy: refused, Ben's hire is still there.
    r = _save(c, pid, "emp", first + [{"brid": "E3", "role": "Agent", "ftpt_status": "PT"}], v1, ANN)
    assert r.status_code == 409, r.text
    assert "roster was changed by Stale-Ben" in r.json()["detail"] and "Reload" in r.json()["detail"]
    assert [x["brid"] for x in _get(c, pid, "emp")["rows"]] == ["E1", "E2"]
    # After reloading she saves on top of Ben's version.
    latest = _get(c, pid, "emp")
    r = _save(c, pid, "emp", latest["rows"] + [{"brid": "E3", "role": "Agent", "ftpt_status": "PT"}], latest["version"], ANN)
    assert r.status_code == 200
    assert [x["brid"] for x in _get(c, pid, "emp")["rows"]] == ["E1", "E2", "E3"]


def test_save_without_a_version_keeps_working(env):
    """Clients that do not send base_version (scripts, older pages) save as before."""
    pid = make_plan(env.c, ANN, name="No version")
    r = env.c.post("/api/planning/plan/table", headers=ANN, json={"plan_id": pid, "name": "emp", "rows": [{"brid": "X"}]})
    assert r.status_code == 200 and r.json()["version"]


def test_notes_added_at_the_same_time_are_all_kept(env):
    c = env.c
    pid = make_plan(c, ANN, name="Notes race")
    for who, text in ((BEN, "from Ben"), (ANN, "from Ann")):   # both pages had an empty list
        r = c.post("/api/planning/plan/table/append", headers=who,
                   json={"plan_id": pid, "name": "notes", "row": {"when": "2027-01-04", "user": "x", "note": text}})
        assert r.status_code == 200, r.text
    assert [n["note"] for n in _get(c, pid, "notes")["rows"]] == ["from Ben", "from Ann"]


@pytest.mark.parametrize("body, code", [
    ({"name": "emp", "row": {"brid": "Z"}}, 422),                 # only notes / bulk upload list
    ({"name": "notes", "row": {"note": "  "}}, 422),
    ({"name": "notes", "row": "text"}, 422),
    ({"name": "notes", "row": {f"k{i}": 1 for i in range(21)}}, 422),
])
def test_append_rejects_bad_input(env, body, code):
    pid = make_plan(env.c, ANN, name=f"Append bad {len(str(body))}")
    assert env.c.post("/api/planning/plan/table/append", headers=ANN, json={"plan_id": pid, **body}).status_code == code


def test_viewer_cannot_append(env):
    pid = make_plan(env.c, ANN, name="Viewer append")
    r = env.c.post("/api/planning/plan/table/append", headers=VIC,
                   json={"plan_id": pid, "name": "notes", "row": {"note": "hi"}})
    assert r.status_code == 403


def test_unchanged_roster_save_writes_no_history_line(env):
    c = env.c
    pid = make_plan(c, ANN, name="Quiet save")
    rows = [{"brid": "Q1", "role": "Agent", "ftpt_status": "FT"}]
    assert c.post("/api/planning/plan/table", headers=ANN, json={"plan_id": pid, "name": "emp", "rows": rows}).status_code == 200

    def roster_lines():
        h = c.get(f"/api/planning/plan/history?plan_id={pid}", headers=ANN)
        assert h.status_code == 200, h.text
        return [e for e in h.json()["entries"] if "roster" in str(e)]

    before = len(roster_lines())
    assert before == 1                                  # the first save is recorded
    assert c.post("/api/planning/plan/table", headers=ANN, json={"plan_id": pid, "name": "emp", "rows": rows}).status_code == 200
    assert len(roster_lines()) == before


# ------------------------------------------------ two changes to one plan at the same moment

PLAN = "/api/planning/plan"
WEEKS = [(dt.date(2027, 1, 4) + dt.timedelta(weeks=i)).isoformat() for i in range(8)]   # make_plan's weeks
HC = "Planned/Tactical HC (#)"


def _class(ref, status="tentative"):
    return {"class_reference": ref, "grads_needed": 2, "training_start": WEEKS[0], "status": status}


def _put(conn, pid, name, rows):
    """A colleague's save, written straight to the table (no triggers in this connection)."""
    conn.execute("INSERT INTO app.plan_tables (tenant_id, plan_id, name, rows) SELECT tenant_id, id, %s, %s::jsonb FROM app.plans"
                 " WHERE id = %s ON CONFLICT (plan_id, name) DO UPDATE SET rows = EXCLUDED.rows, updated_at = clock_timestamp()",
                 (name, json.dumps(rows), pid))


@contextmanager
def _colleague(env, pid, mode="NO KEY UPDATE"):
    """A colleague's transaction that holds the plan row and has not committed yet."""
    with psycopg.connect(env.su) as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("SET idle_in_transaction_session_timeout = '60s'")   # a wrong wait fails, never hangs
        conn.execute(f"SELECT id FROM app.plans WHERE id = %s FOR {mode}", (pid,))
        yield conn


def _during(env, pid, colleague_writes, request, mode="NO KEY UPDATE"):
    """Start ``request`` while a colleague holds the plan, let the colleague write and commit,
    and return the reply. No sleeps decide the result: the colleague writes only once the
    request is seen waiting for the colleague's lock (or has finished, which fails the test)."""
    out = []
    t = threading.Thread(target=lambda: out.append(request()))
    with psycopg.connect(env.su, autocommit=True) as watch, _colleague(env, pid, mode) as conn:
        t.start()
        waiting, give_up = 0, time.monotonic() + 60
        while t.is_alive() and not waiting and time.monotonic() < give_up:
            waiting = watch.execute("SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))",
                                    (conn.info.backend_pid,)).fetchone()[0]
        if waiting:
            # Lock order: plan row first. A request that waits holding a table row could deadlock.
            watch.execute("SELECT 1 FROM app.plan_tables WHERE plan_id = %s FOR UPDATE NOWAIT", (pid,))
            colleague_writes(conn)
        conn.commit()
    t.join(60)
    assert waiting == 1, "the request did not wait for the colleague's change"
    assert not t.is_alive()
    return out[0]


def _post(env, path, who=ANN, **body):
    return env.c.post(path if path.startswith("/api") else PLAN + path, headers=who, json=body)


def _logged(env, pid):
    """The payload of the plan's latest History line."""
    with psycopg.connect(env.su) as conn:
        return conn.execute("SELECT payload FROM app.activity WHERE plan_id = %s ORDER BY id DESC LIMIT 1", (pid,)).fetchone()[0]


def _plan(env, **tables):
    _plan.n += 1
    pid = make_plan(env.c, ANN, name=f"Same moment {_plan.n}")
    with psycopg.connect(env.su) as conn:
        conn.execute("SET session_replication_role = replica")
        for name, rows in tables.items():
            _put(conn, pid, name, rows)
    return pid


_plan.n = 0


@pytest.mark.parametrize("mode", ["NO KEY UPDATE", "UPDATE"])   # UPDATE: the optimiser's Apply
def test_first_class_added_at_the_same_moment_keeps_both(env, mode):
    pid = _plan(env)
    theirs = _class(f"NH-{pid}-001")
    r = _during(env, pid, lambda c: _put(c, pid, "nh_classes", [theirs]), mode=mode,
                request=lambda: _post(env, "/new-hire/class", plan_id=pid, data={"grads_needed": 3, "training_start": WEEKS[0]}))
    assert r.status_code == 200, r.text
    assert [c["class_reference"] for c in _get(env.c, pid, "nh_classes")["rows"]] == [f"NH-{pid}-001", f"NH-{pid}-002"]


def test_hiring_plan_applied_at_the_same_moment_keeps_both(env):
    pid = _plan(env)
    r = _during(env, pid, lambda c: _put(c, pid, "nh_classes", [_class("THEIRS")]),
                lambda: _post(env, "/hiring-plan/apply", plan_id=pid, classes=[{"start_date": WEEKS[0], "grads_needed": 4}]))
    assert r.status_code == 200, r.text
    assert [c["class_reference"] for c in _get(env.c, pid, "nh_classes")["rows"]] == ["THEIRS", f"NH-{pid}-002"]


def test_classes_confirmed_at_the_same_moment_are_both_confirmed(env):
    pid = _plan(env, nh_classes=[_class("A"), _class("B")])
    r = _during(env, pid, lambda c: _put(c, pid, "nh_classes", [_class("A", "confirmed"), _class("B")]),
                lambda: _post(env, "/new-hire/confirm", plan_id=pid, class_refs=["B"]))
    assert r.status_code == 200, r.text
    assert [c["status"] for c in _get(env.c, pid, "nh_classes")["rows"]] == ["confirmed", "confirmed"]


def test_replaced_class_list_logs_the_colleagues_class_as_removed(env):
    pid = _plan(env)
    r = _during(env, pid, lambda c: _put(c, pid, "nh_classes", [_class("THEIRS")]),
                lambda: _post(env, "/new-hire/classes", plan_id=pid, rows=[_class("MINE")]))
    assert r.status_code == 200, r.text
    diff = _logged(env, pid)["diff"]
    assert (diff["added"], diff["removed"]) == (1, 1), diff


def test_first_roster_saved_at_the_same_moment_is_refused(env):
    pid = _plan(env)   # never had a roster: there was no table row to lock
    r = _during(env, pid, lambda c: _put(c, pid, "emp", [{"brid": "THEIRS"}]),
                lambda: _save(env.c, pid, "emp", [{"brid": "MINE"}], "", ANN))
    assert r.status_code == 409, r.text
    assert [x["brid"] for x in _get(env.c, pid, "emp")["rows"]] == ["THEIRS"]


@pytest.mark.parametrize("mine", [
    {"cells": [{"metric": HC, "period": WEEKS[1], "value": 12}]},
    {"rows": [{"metric": HC, WEEKS[1]: 12}]},
], ids=["cells", "rows"])
def test_grid_cells_typed_at_the_same_moment_are_all_kept(env, mine):
    pid = _plan(env)
    r = _during(env, pid, lambda c: _put(c, pid, "input_hc", {HC: {WEEKS[0]: 11}}),
                lambda: _post(env, "/table", plan_id=pid, name="hc", grain="week", **mine))
    assert r.status_code == 200, r.text
    with psycopg.connect(env.su) as conn:
        saved = conn.execute("SELECT rows FROM app.plan_tables WHERE plan_id = %s AND name = 'input_hc'", (pid,)).fetchone()[0]
    assert saved == {HC: {WEEKS[0]: 11, WEEKS[1]: 12}}


def test_scenarios_saved_or_deleted_at_the_same_moment_keep_the_colleagues(env):
    old, theirs = ({"scenario_id": k, "name": k, "overrides": {}} for k in ("old", "theirs"))
    pid = _plan(env, scenarios=[old])

    def write(conn):
        _put(conn, pid, "scenarios", [old, theirs])

    r = _during(env, pid, write, lambda: _post(env, "/scenarios", plan_id=pid, name="mine", overrides={}))
    assert r.status_code == 200 and [s["name"] for s in r.json()["scenarios"]] == ["old", "theirs", "mine"]
    pid = _plan(env, scenarios=[old])
    r = _during(env, pid, write, lambda: _post(env, "/scenarios/delete", plan_id=pid, scenario_id="old"))
    assert r.status_code == 200 and [s["name"] for s in r.json()["scenarios"]] == ["theirs"]


def test_approve_after_a_colleagues_reject_is_refused(env):
    submitted = {"status": "submitted", "submitted_by": "someone", "history": []}
    pid = _plan(env, approval=submitted)
    r = _during(env, pid, lambda c: _put(c, pid, "approval", {**submitted, "status": "rejected"}),
                lambda: _post(env, "/approval", ADA, plan_id=pid, action="approve"))
    assert r.status_code == 403, r.text
    assert env.c.get(f"{PLAN}/approval?plan_id={pid}", headers=ADA).json()["status"] == "rejected"


def _set_meta(conn, pid, meta):
    conn.execute("UPDATE app.plans SET meta = meta || %s::jsonb WHERE id = %s", (json.dumps(meta), pid))


def test_dimensions_and_segment_read_the_colleagues_value_first(env):
    pid = _plan(env)
    r = _during(env, pid, lambda c: _set_meta(c, pid, {"dimensions": {"theirs": "1"}}),
                lambda: _post(env, "/dimensions", plan_id=pid, dimensions={"mine": "2"}))
    assert r.status_code == 200 and r.json()["dimensions"] == {"theirs": "1", "mine": "2"}
    # The History line of a segment change starts from the colleague's segment.
    r = _during(env, pid, lambda c: _set_meta(c, pid, {"segment": "Theirs"}),
                lambda: _post(env, "/segment", plan_id=pid, segment="Mine"))
    assert r.status_code == 200, r.text
    change = _logged(env, pid)["changes"][0]
    assert (change["old"], change["new"]) == ("Theirs", "Mine")


def test_plan_lock_does_not_hold_up_a_note_or_a_reader(env, monkeypatch):
    """The lock is NO KEY UPDATE: inserts that only refer to the plan do not wait for it."""
    c = env.c
    pid = _plan(env)
    locked, go = threading.Event(), threading.Event()
    real = planning.save_table

    def paused(db, plan_id, name, rows):
        if name == "scenarios":
            locked.set()
            go.wait(60)
        real(db, plan_id, name, rows)

    monkeypatch.setattr(planning, "save_table", paused)
    saver = threading.Thread(target=lambda: _post(env, "/scenarios", plan_id=pid, name="slow", overrides={}))
    note = []
    writer = threading.Thread(target=lambda: note.append(_post(env, "/table/append", BEN, plan_id=pid, name="notes",
                                                               row={"note": "meanwhile"}).status_code))
    try:
        saver.start()
        assert locked.wait(60)
        assert c.get(f"{PLAN}?plan_id={pid}", headers=VIC).status_code == 200
        writer.start()
        writer.join(30)
        assert note == [200]   # while the scenario save still holds the plan
    finally:
        go.set()
        saver.join(60)
        writer.join(60)


def test_reader_is_still_refused_not_kept_waiting(env):
    pid = _plan(env, nh_classes=[_class("A", "confirmed")])
    reader = tok("stale-ann", ["capacity.planner@Cards", "capacity.viewer@Retail"])
    with _colleague(env, pid):
        for path, body in (("/new-hire/class", {"data": {"training_start": WEEKS[0]}}),
                           ("/new-hire/confirm", {"class_refs": ["A"]}), ("/hiring-plan/apply", {"classes": []})):
            assert _post(env, path, reader, plan_id=pid, **body).status_code == 403, path


def test_two_extensions_at_the_same_moment_both_count(env):
    """Both read the same end week, so the second save replaced the first."""
    pid = _plan(env)
    with psycopg.connect(env.su) as conn:
        end = conn.execute("SELECT end_week FROM app.plans WHERE id = %s", (pid,)).fetchone()[0]
    r = _during(env, pid, lambda c: c.execute("UPDATE app.plans SET end_week = end_week + 14 WHERE id = %s", (pid,)),
                request=lambda: _post(env, "/extend", plan_id=pid, weeks=1))
    assert r.status_code == 200, r.text
    assert r.json()["end_week"] == (end + dt.timedelta(weeks=3)).isoformat()
