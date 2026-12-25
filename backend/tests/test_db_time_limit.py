"""The time limit on one database statement (spec 0014)."""

from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import psycopg
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from app import worker
from app.config import Settings, integration_settings
from app.db import Db, create_pool, get_db
from app.main import create_app
from tests.pg import create_database
from tests.test_api_db import ISSUER, KEY
from tests.test_review3_ux import tok

ADMIN = tok("limit-admin", ["capacity.admin"])
LOCK = 987654


@pytest.fixture(scope="module")
def env(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A"})
    pool = create_pool(dsns["app"], 1, query_seconds=1)          # one connection: a stuck one would block all
    pool.wait()
    app = create_app(Settings(env="development", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                              oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"], tenant_claim="tid"),
                     pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))

    @app.get("/api/slow")
    def slow(db: Db = Depends(get_db, scope="function")) -> dict:
        return {"rows": len(db.all("SELECT pg_sleep(20), 'secret-value'"))}

    @app.post("/api/slow")
    def slow_save(db: Db = Depends(get_db, scope="function")) -> dict:
        db.activity("half a save")
        db.all("SELECT pg_sleep(20)")
        return {}

    @app.post("/api/steps")
    def steps(db: Db = Depends(get_db, scope="function")) -> dict:
        db.activity("first step")
        db.commit_and_release()
        db.activity("second step")
        db.all("SELECT pg_sleep(20)")
        return {}

    @app.get("/api/waits")
    def waits(db: Db = Depends(get_db, scope="function")) -> dict:
        db.all("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        return {}

    with TestClient(app, raise_server_exceptions=False) as c:
        yield SimpleNamespace(c=c, pool=pool, dsns=dsns)
    pool.close()


def stopped(res, started: float) -> str:
    assert time.monotonic() - started < 10
    assert res.status_code == 504, res.text
    assert "retry-after" not in res.headers              # the browser repeats answers that have it
    return res.json()["detail"]


def test_a_slow_read_is_stopped_and_the_connection_works_again(env, caplog):
    with caplog.at_level(logging.WARNING, logger="capacity"):
        detail = stopped(env.c.get("/api/slow", headers=ADMIN), time.monotonic())
    assert "took too long" in detail and "saved" not in detail
    line = next(r.getMessage() for r in caplog.records if "time limit" in r.getMessage())
    assert "path=/api/slow" in line and "secret" not in line and "pg_sleep" not in line
    assert env.c.get("/api/user", headers=ADMIN).status_code == 200


def test_a_slow_save_leaves_nothing_behind(env):
    assert "Nothing was saved." in stopped(env.c.post("/api/slow", headers=ADMIN, json={}), time.monotonic())
    with psycopg.connect(env.dsns["su"]) as conn:
        assert conn.execute("SELECT count(*) FROM app.activity WHERE action = 'half a save'").fetchone()[0] == 0


def test_finished_steps_stay_and_the_message_does_not_deny_it(env):
    """A Workspace refresh commits plan by plan (review on #159)."""
    detail = stopped(env.c.post("/api/steps", headers=ADMIN, json={}), time.monotonic())
    assert "took too long" in detail and "saved" not in detail
    with psycopg.connect(env.dsns["su"]) as conn:
        kept = conn.execute("SELECT action FROM app.activity WHERE action LIKE '% step'").fetchall()
    assert kept == [("first step",)]


def test_waiting_for_a_lock_counts(env):
    with psycopg.connect(env.dsns["su"]) as other:
        other.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        stopped(env.c.get("/api/waits", headers=ADMIN), time.monotonic())
    assert env.c.get("/api/waits", headers=ADMIN).status_code == 200


def test_the_clean_up_may_take_longer(env, caplog):
    with psycopg.connect(env.dsns["su"]) as conn:
        conn.execute("CREATE OR REPLACE FUNCTION app.worker_delete_old_records()"
                     " RETURNS TABLE (messages bigint, feed_runs bigint, dq_results bigint) LANGUAGE sql"
                     " AS 'SELECT 7::bigint, 0::bigint, 0::bigint FROM pg_sleep(1.5)'")
    with caplog.at_level(logging.INFO, logger="capacity.worker"):
        worker.clean_up(env.pool)
    assert "'messages': 7" in caplog.text and "failed" not in caplog.text
    with env.pool.connection() as conn:
        assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "1s"


@pytest.mark.parametrize("given, seconds", [(None, 30), ("", 30), ("45", 45), ("0", 0), ("-5", 0), ("99999", 3600)])
def test_the_setting_is_read_and_kept_in_range(monkeypatch, given, seconds):
    monkeypatch.delenv("DB_QUERY_SECONDS", raising=False)
    if given is not None:
        monkeypatch.setenv("DB_QUERY_SECONDS", given)
    assert integration_settings("development")["db_query_seconds"] == seconds
