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


# ---------------------------------------------------------------------------- RA-13: allow-list masking for viewers/recruiters

HR_COLUMNS = ["Employee Number", "Emp No", "Staff Number", "Payroll ID", "Personnel Number", "Worker ID", "HR ID", "Login ID",
              "Agent Login", "Avaya ID", "Employee Code", "National ID", "Gender", "Salary", "Mail", "Age", "Team"]
SAFE = {"Language": "French", "Site": "Glasgow", "Hire Date": "2026-01-05", "FTE": 1, "Role": "Agent"}


def _hr_row(i=0):
    row = {"Business Area": "Retail", "BRID": f"B10{i}", "Name": "Jo Doe", **{c: f"secret-{c}-{i}" for c in HR_COLUMNS}, **SAFE,
           MON: "09:00-17:00"}
    return row


def _hidden_ok(row: dict, extra=()):
    for c in HR_COLUMNS + ["BRID", "Name"]:
        assert row.get(c) in ("", None) or c in extra, (c, row.get(c))
    for k, v in SAFE.items():
        assert row[k] == v
    assert row[MON] == "09:00-17:00"


def test_viewers_and_recruiters_only_see_allow_listed_columns(env):
    c = env.c
    assert c.post("/api/forecast/roster", headers=DAVE, json={"wide": [_hr_row()]}).status_code == 200
    pid = new_plan(c, ALICE, name="RA-13 plan").json()["id"]
    assert c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": [_hr_row()]}).status_code == 200
    for who in (BOB, RON):
        body = c.get("/api/forecast/roster", headers=who).json()
        assert body["pii_hidden"] is True
        _hidden_ok(body["wide"][0])
        t = c.get(f"/api/planning/plan/table?plan_id={pid}&name=emp", headers=who).json()
        assert t["pii_hidden"] is True
        _hidden_ok(t["rows"][0])
        assert "secret-" not in json.dumps(t) and "secret-" not in json.dumps(body)
    # Planners and admins see everything.
    assert c.get(f"/api/planning/plan/table?plan_id={pid}&name=emp", headers=ALICE).json()["rows"][0]["Payroll ID"] == "secret-Payroll ID-0"
    assert c.get("/api/forecast/roster", headers=DAVE).json()["wide"][0]["National ID"] == "secret-National ID-0"

    # Excel export as a viewer has the same blanks.
    from openpyxl import load_workbook

    r = c.post("/api/planning/plan/export", headers=BOB, json={"plan_id": pid})
    assert r.status_code == 200, r.text
    wb = load_workbook(io.BytesIO(r.content))
    emp = wb["EMP"] if "EMP" in wb.sheetnames else next(ws for ws in wb.worksheets if "emp" in ws.title.lower())
    cells = [str(c_.value) for row in emp.iter_rows() for c_ in row if c_.value is not None]
    assert not [v for v in cells if "secret-" in v]
    assert "Glasgow" in cells

    # Change history: a roster edit shows only allow-listed fields to the viewer.
    edited = dict(_hr_row(), **{"Payroll ID": "secret-new", "Site": "Leeds"})
    assert c.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": [edited]}).status_code == 200
    h = c.get(f"/api/planning/plan/history?plan_id={pid}", headers=BOB).json()
    assert "secret-" not in json.dumps(h) and "Leeds" in json.dumps(h) and h["pii_hidden"] is True


def test_tenant_admin_can_add_visible_columns(env):
    c = env.c
    assert c.get("/api/settings/viewer-columns", headers=BOB).json()["can_edit"] is False
    assert c.post("/api/settings/viewer-columns", headers=BOB, json={"columns": ["Team"]}).status_code == 403
    assert c.post("/api/settings/viewer-columns", headers=ALICE, json={"columns": ["Team"]}).status_code == 403
    # Personal-detail columns cannot be made visible.
    r = c.post("/api/settings/viewer-columns", headers=DAVE, json={"columns": ["Team", "Team Manager", "Employee Name"]})
    assert r.status_code == 422 and "Team Manager" in r.text
    r = c.post("/api/settings/viewer-columns", headers=DAVE, json={"columns": ["Team", " team ", "Gender"]})
    assert r.status_code == 200 and r.json()["columns"] == ["Team", "Gender"]
    got = c.get("/api/settings/viewer-columns", headers=DAVE).json()
    assert got["columns"] == ["Team", "Gender"] and got["can_edit"] is True and got["built_in"]
    try:
        row = c.get("/api/forecast/roster", headers=BOB).json()["wide"][0]
        assert row["Team"] == "secret-Team-0" and row["Gender"] == "secret-Gender-0"
        _hidden_ok(row, extra=("Team", "Gender"))
    finally:
        assert c.post("/api/settings/viewer-columns", headers=DAVE, json={"columns": []}).status_code == 200
    assert c.get("/api/forecast/roster", headers=BOB).json()["wide"][0]["Team"] == ""
