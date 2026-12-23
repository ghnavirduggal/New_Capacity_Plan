"""Regression tests for review RC5-5: a Save made from an older copy of the roster no
longer deletes a colleague's changes, and notes added at the same time are all kept."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import create_pool
from app.main import create_app
from tests.pg import create_database
from tests.test_api_db import ISSUER, KEY
from tests.test_review3_ux import SECRET_KEY, make_plan, tok

ANN = tok("stale-ann", ["capacity.planner@Retail"])
BEN = tok("stale-ben", ["capacity.planner@Retail"])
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
        for who in (ANN, BEN, VIC):
            assert c.get("/api/user", headers=who).status_code == 200
        yield SimpleNamespace(c=c)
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
