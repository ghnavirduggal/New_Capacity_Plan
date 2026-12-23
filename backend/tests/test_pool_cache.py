"""Regression tests for review RC5-2 (slow calculations starved the DB pool) and RC5-3
(calculation cache thrashed and repeated identical work)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import db as db_mod
from app.calc import cache, engine
from app.config import Settings
from app.db import create_pool
from app.main import create_app
from tests.pg import create_database
from tests.test_api_db import ISSUER, KEY
from tests.test_review3_ux import SECRET_KEY, make_plan, tok

ADMIN = tok("pool-admin", ["capacity.admin"])
PLANNER = tok("pool-alice", ["capacity.planner@Retail"])


# ------------------------------------------------------------------ cache (unit)

@pytest.fixture
def fresh_cache(monkeypatch):
    cache.clear()
    monkeypatch.setattr(cache, "fingerprint", lambda inputs: f"fp-{inputs}")
    yield
    cache.clear()


def test_single_flight_computes_once_for_concurrent_identical_requests(fresh_cache, monkeypatch):
    calls = {"n": 0}

    def slow(inputs, grain="week", whatif=None, interval_date=None):
        calls["n"] += 1
        time.sleep(0.4)
        return {"upper": [inputs]}

    monkeypatch.setattr(engine, "compute", slow)
    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(lambda _: cache.cached_compute("A"), range(6)))
    assert calls["n"] == 1
    assert all(r == {"upper": ["A"]} for r in results)
    results[0]["upper"].append("mutated")            # callers still get their own copies
    assert cache.cached_compute("A") == {"upper": ["A"]}


def test_cache_is_sized_in_bytes_and_evicts_oldest(fresh_cache, monkeypatch):
    monkeypatch.setattr(engine, "compute", lambda inputs, **k: {"blob": "x" * 1000, "id": inputs})
    one = cache._size({"blob": "x" * 1000, "id": "A"})
    monkeypatch.setattr(cache, "MAX_BYTES", one * 2 + 10)
    for name in "ABC":
        cache.cached_compute(name)
    assert cache.stats["misses"] == 3
    cache.cached_compute("C")
    cache.cached_compute("B")
    assert cache.stats["hits"] == 2
    cache.cached_compute("A")                         # evicted: computed again
    assert cache.stats["misses"] == 4


def test_no_free_calculation_slot_raises_busy(fresh_cache, monkeypatch):
    monkeypatch.setattr(engine, "compute", lambda inputs, **k: {})
    slots = cache._FairSlots(1)
    slots._take("held", "held|x")                      # the only slot is taken
    monkeypatch.setattr(cache, "_fair", slots)
    monkeypatch.setattr(cache, "WAIT_SECONDS", 0.05)
    with pytest.raises(cache.Busy):
        cache.cached_compute("A")
    slots.release("held|x")
    assert cache.cached_compute("A") == {}


@pytest.mark.parametrize("sql, read_only", [
    ("SELECT * FROM app.plans WHERE id = %s", True),
    ("  with x AS (SELECT 1) SELECT * FROM x", True),
    ("SELECT app.can_access_plan(%s)", True),
    ("SELECT app.is_tenant_admin()", True),
    ("INSERT INTO app.activity (a) VALUES (%s)", False),
    ("UPDATE app.plans SET x = 1", False),
    ("WITH d AS (DELETE FROM app.t RETURNING *) SELECT * FROM d", False),
    ("SELECT id FROM app.plans WHERE id = ANY(%s) FOR UPDATE", False),
    ("SELECT pg_advisory_xact_lock(%s)", False),
    ("SELECT app.soft_delete_plan(%s)", False),
    ("SELECT user_id FROM app.worker_alert_users(%s)", False),
])
def test_only_plain_reads_let_a_request_give_its_connection_back(sql, read_only):
    assert db_mod._read_only(sql) is read_only


# ------------------------------------------------------------------ end to end

@pytest.fixture(scope="module")
def env(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A"})
    settings = Settings(env="development", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=100000, tenant_claim="tid", secrets_key=SECRET_KEY)
    pool = create_pool(dsns["app"], 2)                # tiny pool: the old code starved it at once
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app, raise_server_exceptions=False) as c:
        for who in (ADMIN, PLANNER):
            assert c.get("/api/user", headers=who).status_code == 200
        pid = make_plan(c, PLANNER, name="Pool plan")
        d = c.post("/api/demand", headers=PLANNER, json={
            "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
            "rows": [{"week": "2027-01-04", "productive_fte": 35}], "default_shrinkage_pct": 30})
        assert d.status_code == 200, d.text
        yield SimpleNamespace(c=c, pool=pool, pid=pid)
    pool.close()


def test_tenant_wide_burst_does_not_starve_the_pool(env, monkeypatch):
    real = engine.compute
    calls = {"n": 0}

    def slow(*a, **k):
        calls["n"] += 1
        time.sleep(2.0)
        return real(*a, **k)

    monkeypatch.setattr(engine, "compute", slow)
    monkeypatch.setattr(cache, "WAIT_SECONDS", 120)
    cache.clear()
    with ThreadPoolExecutor(5) as ex:
        # Two people, two requests each (one caller may have 2 calculations at a time, RA6-3).
        burst = [ex.submit(env.c.post, "/api/planning/plan/detail/compute", headers=who,
                           json={"plan_id": env.pid, "grain": "week"}) for who in (PLANNER, ADMIN, PLANNER, ADMIN)]
        time.sleep(0.8)                                # the burst is now calculating
        started = time.perf_counter()
        other = env.c.get("/api/planning/plan", headers=PLANNER)
        waited = time.perf_counter() - started
        statuses = [f.result().status_code for f in burst]
    assert other.status_code == 200 and waited < 1.0, (other.status_code, waited)
    assert statuses == [200] * 4, statuses
    # Single-flight: the four identical requests shared one calculation.
    assert calls["n"] == 1, calls
    assert all(f.result().json() == burst[0].result().json() for f in burst)


def test_busy_calculations_answer_503_with_retry_after(env, monkeypatch):
    cache.clear()
    slots = cache._FairSlots(1)
    slots._take("held", "held|x")                      # the only slot is taken
    monkeypatch.setattr(cache, "_fair", slots)
    monkeypatch.setattr(cache, "WAIT_SECONDS", 0.05)
    r = env.c.post("/api/planning/plan/detail/compute", headers=PLANNER, json={"plan_id": env.pid, "grain": "month"})
    assert r.status_code == 503 and r.headers.get("Retry-After") == "5", r.text
    slots.release("held|x")
    assert env.c.get("/api/planning/plan", headers=PLANNER).status_code == 200   # pool not leaked


def test_writes_stay_atomic_when_a_calculation_follows(env):
    """A request that wrote keeps its connection through the calculation, so an error
    afterwards still rolls the write back (the connection is never released early)."""
    d = db_mod.Db.open(env.pool, _principal())
    try:
        d.all("SELECT 1 AS x")
        assert d.release() is True                     # read only: handed back
        assert d.one("SELECT 2 AS x")["x"] == 2        # and taken again on demand
        d.run("SELECT 1")
        assert d.release() is False                    # after a write: kept
    finally:
        d.close()


def _principal():
    from app.security import Principal

    return Principal(subject="pool-alice", issuer=ISSUER, tenant_key="org-a", name="Pool-Alice",
                     email="pool-alice@example.test", roles=frozenset({"capacity.planner@Retail"}))
