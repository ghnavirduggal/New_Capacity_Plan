"""Regression tests for the round-3 UX / robustness / performance review (RC-*),
end to end against PostgreSQL with RLS."""

from __future__ import annotations

import base64
import datetime as dt
import os
import time
from types import SimpleNamespace

import jwt
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.config import Settings
from app.db import create_pool
from app.main import create_app
from tests.pg import create_database
from tests.test_api_db import ISSUER, KEY

SECRET_KEY = base64.b64encode(os.urandom(32)).decode()   # generated per run, never committed


def tok(sub, roles, tid="org-a"):
    now = int(time.time())
    claims = {"sub": sub, "iss": ISSUER, "aud": "capacity-api", "iat": now, "exp": now + 6 * 3600, "roles": roles,
              "tid": tid, "name": sub.title(), "email": f"{sub}@example.test"}
    return {"Authorization": f"Bearer {jwt.encode(claims, KEY, algorithm='RS256', headers={'kid': 'k'})}"}


DAVE = tok("ux-dave", ["capacity.admin"])
ALICE = tok("ux-alice", ["capacity.planner@Retail"])
BOB = tok("ux-bob", ["capacity.viewer@Retail"])


@pytest.fixture(scope="module")
def env(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A"})
    settings = Settings(env="development", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=100000, tenant_claim="tid", secrets_key=SECRET_KEY)
    pool = create_pool(dsns["app"], 6)
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app, raise_server_exceptions=False) as c:
        for who in (DAVE, ALICE, BOB):
            assert c.get("/api/user", headers=who).status_code == 200      # first sign-in
        yield SimpleNamespace(c=c, pool=pool, su=dsns["su"], app_dsn=dsns["app"])
    pool.close()


def su(env, sql, params=()):
    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else None


def monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def make_plan(c, headers=ALICE, name="UX plan", weeks=8, start="2027-01-04", ptype="FTE Demand Based", **extra):
    s = dt.date.fromisoformat(start)
    body = {"business_area": "Retail", "sub_business_area": "Cards", "channels": ["Back Office"], "plan_name": name,
            "plan_type": ptype, "start_week": start, "end_week": (s + dt.timedelta(weeks=weeks - 1)).isoformat(),
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "is_current": False, "location": "UK", "site": "Glasgow", **extra}
    r = c.post("/api/planning/plan", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------------------------------------------------------------------------- RC-10

@pytest.mark.parametrize("scope", ["x", 1, True, ["a"]])
def test_demand_preview_rejects_a_non_object_scope(env, scope):
    r = env.c.post("/api/demand/preview", headers=ALICE, json={"scope": scope, "rows": []})
    assert r.status_code == 422, r.text
    assert "scope must be an object" in r.text


def test_demand_preview_still_works_with_an_object_scope(env):
    r = env.c.post("/api/demand/preview", headers=ALICE, json={"scope": {"channel": "Voice"},
                                                                   "rows": [{"date": "2027-01-04", "productive_fte": 5}]})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------- RC-11

def test_plans_span_at_most_156_week_columns(env):
    c = env.c
    start = dt.date(2027, 1, 4)
    ok = {"business_area": "Retail", "plan_name": "156 weeks", "plan_type": "FTE Demand Based", "is_current": False,
          "start_week": start.isoformat(), "end_week": (start + dt.timedelta(weeks=155)).isoformat()}
    assert c.post("/api/planning/plan", headers=ALICE, json=ok).status_code == 200
    too_long = {**ok, "plan_name": "157 weeks", "end_week": (start + dt.timedelta(weeks=156)).isoformat()}
    r = c.post("/api/planning/plan", headers=ALICE, json=too_long)
    assert r.status_code == 422 and "156 weeks" in r.text


def test_extend_cannot_go_past_156_weeks(env):
    c = env.c
    pid = make_plan(c, name="extend me", weeks=150)
    r = c.post("/api/planning/plan/extend", headers=ALICE, json={"plan_id": pid, "weeks": 7})   # 157 columns
    assert r.status_code == 422 and "156 weeks" in r.text
    r = c.post("/api/planning/plan/extend", headers=ALICE, json={"plan_id": pid, "weeks": 6})   # exactly 156
    assert r.status_code == 200, r.text
    plan = c.get(f"/api/planning/plan?plan_id={pid}", headers=ALICE).json()["plan"]
    cols = (dt.date.fromisoformat(str(plan["end_week"])[:10]) - dt.date.fromisoformat(str(plan["start_week"])[:10])).days // 7 + 1
    assert cols == 156


# ---------------------------------------------------------------------------- RC-2

def _begin(conn, sub, roles):
    return conn.execute("SELECT * FROM app.begin_request(%s, %s, 'org-a', %s, %s, %s)",
                        (ISSUER, sub, sub.title(), f"{sub}@example.test", roles)).fetchone()


@pytest.mark.parametrize("stale", [False, True])
def test_a_long_request_does_not_block_the_same_persons_other_requests(env, stale):
    """Two connections, one identity. A starts a request (begin_request) and keeps its
    transaction open, as a 60-second PDF does; B's begin_request must not wait for A,
    both when last_seen_at is fresh and when A is the request that refreshed it."""
    sub, roles = "ux-dave", ["capacity.admin"]
    if stale:
        su(env, "UPDATE app.users SET last_seen_at = now() - interval '1 hour' WHERE idp_subject = %s", (sub,))
    a = psycopg.connect(env.app_dsn)
    b = psycopg.connect(env.app_dsn)
    try:
        _begin(a, sub, roles)                       # A: transaction stays open
        if stale:   # A really holds the users row (it refreshed last_seen_at)
            assert su(env, "SELECT last_seen_at > now() - interval '1 minute' AS fresh FROM app.users"
                           " WHERE idp_subject = %s", (sub,)) == [{"fresh": False}]   # not committed yet
        b.execute("SET lock_timeout = '1s'")
        t0 = time.monotonic()
        _begin(b, sub, roles)                       # red: blocked until A commits (lock_timeout)
        assert time.monotonic() - t0 < 1.0
        b.execute("SELECT count(*) FROM app.plans").fetchone()   # and B can do its work
        b.commit()
        a.commit()
    finally:
        a.close()
        b.close()
    seen = su(env, "SELECT last_seen_at > now() - interval '1 minute' AS fresh FROM app.users WHERE idp_subject = %s", (sub,))
    assert seen == [{"fresh": True}]                # the refresh still happened (by A)


def test_role_changes_still_land_and_unchanged_roles_write_nothing(env):
    sub = "ux-roles"
    conn = psycopg.connect(env.app_dsn)
    try:
        _begin(conn, sub, ["capacity.viewer@Retail"])
        conn.commit()
        before = su(env, "SELECT count(*) AS n FROM app.audit_log WHERE table_name = 'memberships'")[0]["n"]
        for _ in range(20):
            _begin(conn, sub, ["capacity.viewer@Retail"])
            conn.commit()
        assert su(env, "SELECT count(*) AS n FROM app.audit_log WHERE table_name = 'memberships'")[0]["n"] == before
        _begin(conn, sub, ["capacity.planner@Retail"])
        conn.commit()
    finally:
        conn.close()
    rows = su(env, "SELECT m.business_area, m.role FROM app.memberships m JOIN app.users u ON u.id = m.user_id"
                   " WHERE u.idp_subject = %s", (sub,))
    assert rows == [{"business_area": "Retail", "role": "capacity.planner"}]


# ---------------------------------------------------------------------------- RC-7

def test_drift_uses_one_driver_threshold_and_sends_it(env):
    from app import baselines

    drivers = [{"key": "roster", "label": "Roster", "avg_d_req": 0.0, "avg_d_sup": 0.03}]
    totals = {"avg_d_req": 0.0, "avg_d_sup": 0.03, "avg_d_over": 0.03, "periods": 4, "periods_short_base": 0, "periods_short_now": 0}
    text = " ".join(baselines.explain(totals, drivers, "week"))
    assert f"by {baselines.DRIVER_THRESHOLD:g} FTE" in text and baselines.DRIVER_THRESHOLD == 0.05
    # The drift payload carries the same threshold for the driver bars on screen.
    c = env.c
    pid = make_plan(c, name="rc7 drift", weeks=4)
    assert c.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    b = c.post("/api/planning/plan/baselines", headers=ALICE, json={"plan_id": pid, "name": "b1"})
    assert b.status_code == 200, b.text
    r = c.post("/api/planning/plan/drift", headers=ALICE, json={"plan_id": pid, "baseline_id": b.json()["baseline"]["id"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["totals"]["threshold"] == baselines.DRIVER_THRESHOLD
    assert all(abs(r["d_req"]) < 1e-9 and abs(r["d_sup"]) < 1e-9 for r in d["rows"])   # nothing moved yet


# ---------------------------------------------------------------------------- RC-3

def _drift_core(c, pid, bid):
    r = c.post("/api/planning/plan/drift", headers=ALICE, json={"plan_id": pid, "baseline_id": bid})
    assert r.status_code == 200, r.text
    d = r.json()
    return {k: d[k] for k in ("rows", "drivers", "totals", "explanation")}


def test_drift_reuses_unchanged_steps_and_gives_the_same_answer(env, monkeypatch):
    """Drift was 11 full calculations (base, 9 driver steps, now). With the content-keyed
    cache a driver whose inputs did not change reuses the previous step; the numbers are
    the same as with no cache at all."""
    from app.calc import cache, engine

    c = env.c
    pid = make_plan(c, name="rc3 drift", weeks=10)
    roster = [{"brid": f"D{i}", "role": "Agent", "ftpt_status": "FT", "production_start": "2026-06-01"} for i in range(30)]
    assert c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    assert c.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    bid = c.post("/api/planning/plan/baselines", headers=ALICE, json={"plan_id": pid, "name": "b"}).json()["baseline"]["id"]
    calls = {"n": 0}
    real = engine.compute

    def counting(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(engine, "compute", counting)
    cache.clear()
    fast = _drift_core(c, pid, bid)
    assert calls["n"] <= 3, calls            # was 11: base, (roster: masked copy), now
    # A roster change: only the roster step (and the plan now) are new.
    roster[0]["terminate_date"] = "2027-01-20"
    assert c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    calls["n"] = 0
    fast2 = _drift_core(c, pid, bid)
    assert calls["n"] <= 3, calls
    # Same answers without the cache.
    monkeypatch.setattr(cache, "MAX_BYTES", 0)
    cache.clear()
    calls["n"] = 0
    slow2 = _drift_core(c, pid, bid)
    assert calls["n"] >= 10
    assert slow2 == fast2 and fast != fast2
    roster[0].pop("terminate_date")
    assert c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    assert _drift_core(c, pid, bid) == fast


# ---------------------------------------------------------------------------- RC-12

def test_dev_user_is_only_honoured_with_sign_in_disabled(monkeypatch):
    from app.config import load_settings

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("AUTH_DISABLED", "true")
    monkeypatch.setenv("DEV_USER", "Second Admin!")
    assert load_settings().dev_user == "secondadmin"
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("OIDC_ISSUER", "https://idp.example.test/")
    monkeypatch.setenv("OIDC_AUDIENCE", "capacity-api")
    assert load_settings().dev_user == "local-dev"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_DISABLED", "true")
    with pytest.raises(RuntimeError):
        load_settings()


def test_a_second_dev_identity_can_approve_locally(env):
    """README 'Trying approvals locally': two API processes with different DEV_USER."""
    apps = []
    for who in ("local-dev", "second-admin"):
        s = Settings(env="development", auth_disabled=True, dev_user=who, tenant_key="org-a", allowed_hosts=["testserver"],
                     rate_limit_per_minute=100000, secrets_key=SECRET_KEY)
        apps.append(TestClient(create_app(s, pool=env.pool), raise_server_exceptions=False))
    first, second = apps
    with first, second:
        pid = make_plan(first, headers={}, name="rc12 approvals")
        assert first.post("/api/planning/plan/approval", json={"plan_id": pid, "action": "submit"}).status_code == 200
        assert first.post("/api/planning/plan/approval", json={"plan_id": pid, "action": "approve"}).status_code == 403
        r = second.post("/api/planning/plan/approval", json={"plan_id": pid, "action": "approve"})
        assert r.status_code == 200 and r.json()["status"] == "approved", r.text
