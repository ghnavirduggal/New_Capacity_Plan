"""A save is reported only once it is stored (RC8-6).

get_db commits in its teardown. With FastAPI's default request scope that teardown ran after
the response was sent, so a commit that failed still answered 200 "created" for a plan that
never existed. A deferred constraint trigger makes the commit itself fail here.
"""

from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("psycopg")
from app.config import Settings  # noqa: E402
from app.db import create_pool  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.pg import create_database  # noqa: E402
from tests.test_api_db import ALICE, ISSUER, KEY, new_plan  # noqa: E402


@pytest.fixture()
def env(admin_dsn):
    from types import SimpleNamespace
    dsns = create_database(admin_dsn, {"org-a": "Org A"})
    settings = Settings(env="production", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=100000, tenant_claim="tid")
    pool = create_pool(dsns["app"], 2)
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c, dsns["su"]
    pool.close()


def test_a_failed_commit_is_not_reported_as_saved(env):
    client, su = env
    pid = new_plan(client, ALICE, name="commit check").json()["id"]
    with psycopg.connect(su, autocommit=True) as con:
        con.execute("""
            CREATE FUNCTION app.fail_at_commit() RETURNS trigger LANGUAGE plpgsql AS
            $$ BEGIN RAISE EXCEPTION 'commit failed (test)'; END $$;
            CREATE CONSTRAINT TRIGGER fail_at_commit AFTER INSERT ON app.plans
              DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION app.fail_at_commit();
        """)
    res = client.post("/api/planning/plan/save-as", headers=ALICE, json={"plan_id": pid, "name": "never stored"})
    assert res.status_code >= 500, res.text
    with psycopg.connect(su) as con:
        n = con.execute("SELECT count(*) FROM app.plans WHERE plan_name = 'never stored'").fetchone()[0]
    assert n == 0
