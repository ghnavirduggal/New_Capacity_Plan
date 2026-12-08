"""Regression tests for the round-3 security review (RA-*), end to end against
PostgreSQL with RLS. Converted from the review's probes (teams3/sec_scripts)."""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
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
from tests.fakes import FakeSMTP
from tests.pg import create_database
from tests.test_api_db import ISSUER, KEY, MON, new_plan

SECRET_KEY = base64.b64encode(os.urandom(32)).decode()   # generated per run, never committed


def tok(sub, roles, tid="org-a", **extra):
    now = int(time.time())
    claims = {"sub": sub, "iss": ISSUER, "aud": "capacity-api", "iat": now, "exp": now + 600, "roles": roles,
              "tid": tid, "name": sub.title(), "email": f"{sub}@example.test"}
    claims.update(extra)
    claims = {k: v for k, v in claims.items() if v is not None}
    return {"Authorization": f"Bearer {jwt.encode(claims, KEY, algorithm='RS256', headers={'kid': 'k'})}"}


DAVE = tok("r3-dave", ["capacity.admin"])
ALICE = tok("r3-alice", ["capacity.planner@Retail"])
BOB = tok("r3-bob", ["capacity.viewer@Retail"])
RON = tok("r3-ron", ["capacity.recruiter@Retail"])
CARDS_ADMIN = tok("r3-cards", ["capacity.admin@Cards"])


@pytest.fixture(scope="module")
def env(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"})
    smtp = FakeSMTP()
    settings = Settings(env="development", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=100000, tenant_claim="tid", secrets_key=SECRET_KEY,
                        app_base_url="https://cap.example.test", smtp_host="127.0.0.1", smtp_port=smtp.port,
                        smtp_from="cap@example.test", smtp_tls="none", smtp_timeout=5,
                        feeds_allow_http=True, feeds_allow_private=True, feeds_timeout=5)
    pool = create_pool(dsns["app"], 6)
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app, raise_server_exceptions=False) as c:
        for who in (DAVE, ALICE, BOB, RON, CARDS_ADMIN):
            assert c.get("/api/user", headers=who).status_code == 200      # first sign-in
        yield SimpleNamespace(c=c, pool=pool, settings=settings, smtp=smtp, su=dsns["su"], app=app)
    pool.close()
    smtp.close()


def su(env, sql, params=()):
    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else None


# ---------------------------------------------------------------------------- RA-8: raw previews follow business areas

def test_raw_previews_only_return_readable_business_areas(env):
    c = env.c
    rows = [{"week": MON, "program": "Retail", "channel": "Voice", "ooo_pct": 10, "ino_pct": 5},
            {"week": MON, "program": "Cards", "channel": "Voice", "ooo_pct": 31, "ino_pct": 17, "base_hours": 4200}]
    assert c.post("/api/forecast/shrinkage", headers=DAVE, json={"rows": rows}).status_code == 200
    roster = [{"BRID": f"C{i}", "Business Area": "Cards", "Name": f"Agent {i}", MON: "09:00-17:00"} for i in range(37)] + \
             [{"BRID": f"R{i}", "Business Area": "Retail", "Name": f"Agent R{i}", MON: "09:00-17:00"} for i in range(5)]
    assert c.post("/api/forecast/roster", headers=DAVE, json={"wide": roster}).status_code == 200

    r = c.post("/api/forecast/shrinkage/raw", headers=BOB, json={"kind": "voice", "rows": []})
    assert r.status_code == 200
    assert {x["program"] for x in r.json()["combined"]} == {"Retail"}          # red: Cards leaked
    # The tenant admin still sees everything.
    r = c.post("/api/forecast/shrinkage/raw", headers=DAVE, json={"kind": "voice", "rows": []})
    assert {x["program"] for x in r.json()["combined"]} == {"Retail", "Cards"}

    leaver = [{"termination date": MON, "fte": 1}]
    r = c.post("/api/forecast/attrition/raw", headers=BOB, json={"scope": {"business_area": "Cards"}, "rows": leaver})
    assert r.status_code == 403                                                # red: Cards weekly headcount
    r = c.post("/api/forecast/attrition/raw", headers=BOB, json={"scope": {"business_area": "Retail"}, "rows": leaver})
    assert r.status_code == 200, r.text
    assert [w["avg_active_fte"] for w in r.json()["weekly"]] == [5]             # Retail agents only
    # No scope: only readable roster rows are counted.
    r = c.post("/api/forecast/attrition/raw", headers=BOB, json={"rows": leaver})
    assert r.status_code == 200 and all((w.get("avg_active_fte") or 0) <= 5 for w in r.json()["weekly"])
