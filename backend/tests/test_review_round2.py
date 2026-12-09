"""Regression tests for the round-2 review of the feature batch (findings R2-1,
R2-3, R2-4, R2-5, R2-8, R2-11), end to end against PostgreSQL with RLS, a fake
SMTP server and a local HTTP server. Converted from the review's repro scripts."""

from __future__ import annotations

import base64
import datetime as dt
import ipaddress
import json
import os
import socket
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app import feeds, notify
from app.config import Settings
from app.db import create_pool
from app.main import create_app
from app.worker import run_once
from tests.fakes import FakeHTTP, FakeSMTP
from tests.pg import create_database
from tests.test_api_db import ISSUER, KEY, as_

SECRET_KEY = base64.b64encode(os.urandom(32)).decode()   # generated per run, never committed
SAS = os.urandom(12).hex()                               # stands in for a pre-signed URL signature
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday())

TADMIN = as_("r2-tadmin", ["capacity.admin"], tid="org-a")
PLANNER = as_("r2-planner", ["capacity.planner@Retail"], tid="org-a")
VIEWER = as_("r2-viewer", ["capacity.viewer@Retail"], tid="org-a")
MORT_VIEWER = as_("r2-mviewer", ["capacity.viewer@Mortgages"], tid="org-a")
RECRUITER = as_("r2-hr", ["capacity.recruiter@Mortgages"], tid="org-a")
LEAVER = as_("r2-leaver", ["capacity.admin@Retail"], tid="org-a")
SCOPE = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice"}


@pytest.fixture(scope="module")
def env(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"})
    smtp, web = FakeSMTP(), FakeHTTP()
    settings = Settings(env="development", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=100000, tenant_claim="tid", secrets_key=SECRET_KEY,
                        app_base_url="https://cap.example.test", smtp_host="127.0.0.1", smtp_port=smtp.port,
                        smtp_from="cap@example.test", smtp_tls="none", smtp_timeout=5,
                        teams_allowed_hosts=["127.0.0.1"], feeds_allow_http=True, feeds_allow_private=True,
                        feeds_timeout=5)
    pool = create_pool(dsns["app"], 6)
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app, raise_server_exceptions=False) as c:
        for who in (TADMIN, PLANNER, VIEWER, MORT_VIEWER, RECRUITER, LEAVER):
            assert c.get("/api/user", headers=who).status_code == 200      # first sign-in
        yield SimpleNamespace(c=c, pool=pool, settings=settings, smtp=smtp, web=web, su=dsns["su"])
    pool.close()
    smtp.close()
    web.close()


def su(env, sql, params=()):
    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else None


def su_as(env, sub, sql, params=()):
    """As superuser, with the request context of ``sub`` set (stamp triggers need it)."""
    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.tenant_id', tenant_id::text, false), set_config('app.user_id', id::text, false)"
                     " FROM app.users WHERE idp_subject = %s", (sub,))
        conn.execute(sql, params)


def uid(env, sub):
    return su(env, "SELECT id::text FROM app.users WHERE idp_subject = %s", (sub,))[0]["id"]


def alert_prefs(env, who):
    r = env.c.post("/api/notifications/prefs", headers=who,
                   json={"prefs": {"events": {"alert": {"email": True, "teams": False}}, "mode": "immediate", "timezone": "UTC"}})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------- R2-1: DQ never leaks employee ids

def test_dq_results_hide_employee_ids_and_follow_business_areas(env):
    rows = [{"brid": "E1001", "first_name": "Alice", "business area": "Mortgages", "manager": "Bob"},
            {"brid": "E2002", "first_name": "Carol", "business area": "Mortgages", "manager": "Bob"},
            {"brid": "E1001", "first_name": "Alice", "business area": "Mortgages", "manager": "Bob"}]
    alert_prefs(env, MORT_VIEWER)
    r = env.c.post("/api/forecast/headcount", headers=TADMIN, json={"rows": rows})
    assert r.status_code == 422 and "row 3 repeats row 1" in r.text
    assert "e1001" not in r.text.lower()                      # not even to the uploader's 422
    stored = su(env, "SELECT issues, business_areas FROM app.dq_results WHERE kind = 'headcount'")
    assert stored[0]["business_areas"] == ["Mortgages"] and "e1001" not in json.dumps(stored[0]["issues"]).lower()

    # A Retail viewer cannot see a result about Mortgages rows at all.
    st = env.c.get("/api/dq/status", headers=VIEWER).json()["datasets"]
    assert not [d for d in st if d["kind"] == "headcount"]
    assert not [a for a in env.c.post("/api/alerts", headers=VIEWER, json={}).json()["alerts"] if a["kind"] == "data_quality"
                and "Headcount" in a["text"]]
    # Readers of Mortgages see the result, without the id; the alert carries counts only.
    for who in (MORT_VIEWER, RECRUITER):
        body = env.c.get("/api/dq/status", headers=who).text
        assert "Headcount" in body and "e1001" not in body.lower()
    al = [a["text"] for a in env.c.post("/api/alerts", headers=MORT_VIEWER, json={}).json()["alerts"] if a["kind"] == "data_quality"]
    assert al == ["Headcount (organisation): last load was rejected. 1 duplicate row."]
    # ... and so does the e-mail the worker sends.
    before = len(env.smtp.messages)
    run_once(env.pool, env.settings)
    mails = [m for m in env.smtp.messages[before:] if "r2-mviewer@example.test" in m[1]]
    assert mails and all("e1001" not in m[2].lower() for m in mails)


def test_personal_file_without_business_area_is_for_tenant_admins_only(env):
    rows = [{"brid": "X1", "first_name": "A"}, {"brid": "X1", "first_name": "A"}]
    assert env.c.post("/api/forecast/roster", headers=TADMIN, json={"wide": rows}).status_code == 422
    assert [d for d in env.c.get("/api/dq/status", headers=TADMIN).json()["datasets"] if d["kind"] == "roster_wide"]
    for who in (VIEWER, MORT_VIEWER, PLANNER):
        assert not [d for d in env.c.get("/api/dq/status", headers=who).json()["datasets"] if d["kind"] == "roster_wide"]


# ---------------------------------------------------------------------------- R2-11: multi-site shrinkage loads again

def test_multi_site_shrinkage_and_repeated_attrition_load(env):
    wk = (MON - dt.timedelta(weeks=1)).isoformat()
    base = {"week": wk, "program": "Retail", "sub_business_area": "Cards", "channel": "Voice"}
    rows = [{**base, "site": "Leeds", "ooo_hours": 40, "ino_hours": 20, "base_hours": 400},
            {**base, "site": "Glasgow", "ooo_hours": 30, "ino_hours": 10, "base_hours": 300}]
    r = env.c.post("/api/forecast/shrinkage", headers=TADMIN, json={"rows": rows})
    assert r.status_code == 200, r.text
    assert r.json()["data_quality"]["status"] != "blocked"
    att = [{"week": wk, "program": "Retail", "site": "Leeds", "attrition_pct": 1.0},
           {"week": wk, "program": "Retail", "attrition_pct": 2.0},
           {"week": wk, "program": "Retail", "attrition_pct": 3.0}]
    r = env.c.post("/api/forecast/attrition", headers=PLANNER, json={"rows": att, "scope": {"business_area": "Retail"}})
    assert r.status_code == 200, r.text
    assert r.json()["data_quality"]["status"] == "warning"
    assert [i["check"] for i in r.json()["data_quality"]["issues"] if i["severity"] == "warning"].count("duplicates") == 1


# ---------------------------------------------------------------------------- R2-3: feed URL query strings

def _feed(url, **kw):
    return {"name": "SAS feed", "url": url, "format": "csv", "kind": "fte_demand", "scope": {**SCOPE, "sub_business_area": "SAS"},
            "mapping": {"Week Start": "week", "Gross FTE": "total_fte"}, "auth_type": "none", "enabled": False, **kw}


def test_feed_query_string_is_encrypted_and_survives_edits(env):
    csv = "Week Start,Gross FTE\n" + "\n".join(f"{(MON + dt.timedelta(weeks=i + 1)).isoformat()},{10 + i}" for i in range(3))
    env.web.files[f"/export.csv?sig={SAS}&x=2"] = (200, csv.encode())
    r = env.c.post("/api/integrations/feeds", headers=TADMIN, json=_feed(f"{env.web.base}/export.csv?sig={SAS}&x=1"))
    assert r.status_code == 200, r.text
    f = r.json()["feed"]
    assert f["url"].endswith("/export.csv?sig=…&x=…") and f["query_set"] and SAS not in r.text
    # Not in the table, the audit log or the activity feed.
    assert SAS not in json.dumps(su(env, "SELECT url, url_query_enc FROM app.data_feeds"), default=str)
    assert SAS not in json.dumps(su(env, "SELECT old_data, new_data FROM app.audit_log"), default=str)
    assert SAS not in json.dumps(su(env, "SELECT payload, action FROM app.activity"), default=str)
    # The admin edits another parameter of the redacted URL: the token is kept.
    r2 = env.c.post("/api/integrations/feeds", headers=TADMIN, json={**_feed(f["url"].replace("x=…", "x=2")), "id": f["id"]})
    assert r2.status_code == 200, r2.text
    run = env.c.post("/api/integrations/feeds/run", headers=TADMIN, json={"id": f["id"]}).json()
    assert run["status"] == "ok", run
    assert env.web.requests[-1]["path"] == f"/export.csv?sig={SAS}&x=2"
    # Saving without touching the URL keeps it too.
    r3 = env.c.post("/api/integrations/feeds", headers=TADMIN, json={**_feed(r2.json()["feed"]["url"]), "id": f["id"]})
    assert r3.status_code == 200
    assert env.c.post("/api/integrations/feeds/run", headers=TADMIN, json={"id": f["id"]}).json()["status"] == "ok"
    # A placeholder with nothing stored behind it is refused (new feed, or a new parameter name).
    assert env.c.post("/api/integrations/feeds", headers=TADMIN, json=_feed(f"{env.web.base}/a.csv?sig=…")).status_code == 422
    bad = env.c.post("/api/integrations/feeds", headers=TADMIN, json={**_feed(f["url"] + "&token=…"), "id": f["id"]})
    assert bad.status_code == 422 and "token" in bad.json()["detail"]


def test_feed_saved_before_encryption_is_moved_on_list(env):
    su_as(env, "r2-tadmin", "INSERT INTO app.data_feeds (tenant_id, name, url, format, kind, scope, created_by)"
            " SELECT tenant_id, 'Legacy', %s, 'csv', 'fte_demand', %s, id FROM app.users WHERE idp_subject = 'r2-tadmin'",
       (f"{env.web.base}/legacy.csv?sig={SAS}", json.dumps({**SCOPE, "sub_business_area": "Legacy"})))
    feeds_out = env.c.get("/api/integrations/feeds", headers=TADMIN).json()["feeds"]
    legacy = next(x for x in feeds_out if x["name"] == "Legacy")
    assert legacy["url"].endswith("legacy.csv?sig=…") and legacy["query_set"]
    row = su(env, "SELECT url, url_query_enc FROM app.data_feeds WHERE name = 'Legacy'")[0]
    assert SAS not in row["url"] and row["url_query_enc"].startswith("v1:")


# ---------------------------------------------------------------------------- R2-4: malformed input -> 422, never 500

@pytest.mark.parametrize("method,url,who,body", [
    ("POST", "/api/integrations/feeds", "tadmin", {"id": "abc", "name": "x"}),
    ("POST", "/api/integrations/feeds", "tadmin", {"id": {"a": 1}, "name": "x"}),
    ("POST", "/api/integrations/feeds", "tadmin", {"id": True, "name": "x"}),
    ("POST", "/api/integrations/feeds", "tadmin", {"name": "x", "url": ["https://x/"], "kind": "fte_demand", "scope": SCOPE}),
    ("POST", "/api/integrations/feeds", "tadmin", {"name": "x", "url": "https://example.com:99999/a", "kind": "fte_demand", "scope": SCOPE}),
    ("POST", "/api/integrations/keys", "tadmin", {"name": "k", "kinds": [["x"]], "business_areas": ["Retail"]}),
    ("POST", "/api/integrations/keys", "tadmin", {"name": "k", "kinds": ["fte_demand"], "business_areas": [{"a": 1}]}),
    ("POST", "/api/forecast/settings/supply-preview", "viewer", {"settings": {"leave_allowance_days": 25}, "date": "9999-12-31"}),
    ("POST", "/api/forecast/settings/supply-preview", "viewer", {"settings": {"leave_allowance_days": 25}, "date": "0001-01-01"}),
    ("POST", "/api/notifications/prefs", "viewer", {"prefs": {"digest_hour": True}}),
    ("POST", "/api/forecast/settings", "planner", {"scope": {"scope_type": "hier", **SCOPE}, "settings": {"hiring_start_weekdays": [1.5]}}),
    ("POST", "/api/forecast/settings", "planner", {"scope": {"scope_type": "hier", **SCOPE}, "settings": {"hiring_start_weekdays": [True]}}),
    ("POST", "/api/admin/users/deactivate", "tadmin", {"id": "not-a-uuid"}),
])
def test_malformed_inputs_are_422(env, method, url, who, body):
    hdr = {"tadmin": TADMIN, "viewer": VIEWER, "planner": PLANNER}[who]
    r = env.c.request(method, url, headers=hdr, json=body)
    assert r.status_code == 422, (r.status_code, r.text)


def test_leave_year_bounds_at_the_calendar_edges():
    from app.calc import supply_model
    assert supply_model.leave_year_bounds(dt.date(9999, 12, 31), 4)[0].year == 9998
    assert supply_model.leave_year_bounds(dt.date(1, 1, 1), 4)[0].year == 2


# ---------------------------------------------------------------------------- R2-5: SSRF hardening

@pytest.mark.parametrize("ip", ["64:ff9b::a9fe:a9fe", "::127.0.0.1", "::ffff:127.0.0.1", "64:ff9b:1::a00:1", "2002:7f00:1::1",
                                "::ffff:0:a9fe:a9fe", "127.0.0.1", "10.1.2.3", "169.254.169.254", "fe80::1", "ff02::1"])
def test_embedded_and_private_addresses_are_blocked(ip):
    assert feeds.blocked_address(ipaddress.ip_address(ip))


def test_public_addresses_are_allowed():
    for ip in ("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"):
        assert not feeds.blocked_address(ipaddress.ip_address(ip))


def test_nat64_and_ipv4_compatible_urls_refused(env):
    strict = Settings(**{**env.settings.__dict__, "feeds_allow_private": False, "feeds_allow_http": False})
    for url in ("https://[64:ff9b::a9fe:a9fe]/latest", "https://[::127.0.0.1]/x", "https://[::ffff:10.0.0.1]/x"):
        with pytest.raises(feeds.FetchError):
            feeds.check_url(url, strict)


def test_connection_is_pinned_to_the_checked_address(env, monkeypatch):
    """A name that answers differently on a second lookup (DNS rebinding) cannot move
    the connection: the address validated at check time is the one connected to."""
    env.web.files["/pinned.csv"] = (200, b"ok")
    calls = []
    real = socket.getaddrinfo

    def rebinding(host, port, *a, **kw):
        if host == "rebind.example.test":
            calls.append(host)
            if len(calls) > 1:
                raise AssertionError("second DNS lookup")
            return real("127.0.0.1", port, *a, **kw)
        return real(host, port, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", rebinding)
    monkeypatch.setattr(feeds, "_proxy_for", lambda u: None)
    status, data = feeds.http_request(f"http://rebind.example.test:{env.web.port}/pinned.csv", env.settings)
    assert (status, data) == (200, b"ok") and calls == ["rebind.example.test"]
    assert env.web.requests[-1]["headers"]["Host"] == f"rebind.example.test:{env.web.port}"


# ---------------------------------------------------------------------------- R2-8: idle and deactivated people

def test_people_idle_past_the_cutoff_get_no_notifications(env):
    alert_prefs(env, VIEWER)
    vid = uid(env, "r2-viewer")
    su(env, "UPDATE app.users SET last_seen_at = now() - interval '31 days' WHERE id = %s", (vid,))
    su(env, "UPDATE app.notification_prefs SET last_alert_scan_at = NULL")
    with env.pool.connection() as conn:
        due = [str(r["user_id"]) for r in conn.execute("SELECT user_id FROM app.worker_alert_users(5)").fetchall()]
    assert vid not in due
    # A message already queued is skipped at delivery time.
    su_as(env, "r2-tadmin", "INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body)"
            " SELECT tenant_id, id, 'alert', 'email', 'queued before', 'x' FROM app.users WHERE id = %s", (vid,))
    before = len(env.smtp.messages)
    notify.deliver_pending(env.pool, env.settings)
    assert not [m for m in env.smtp.messages[before:] if "r2-viewer@example.test" in m[1]]
    assert su(env, "SELECT status FROM app.notification_outbox WHERE user_id = %s AND subject = 'queued before'", (vid,))[0]["status"] == "skipped"
    # The cutoff is a deployment setting (NOTIFY_MAX_IDLE_DAYS): 60 days lets them through again.
    with env.pool.connection() as conn:
        conn.execute("SELECT set_config('app.notify_max_idle_days', '60', false)")
        assert conn.execute("SELECT app.can_receive_notifications(true, now() - interval '31 days') AS ok").fetchone()["ok"]
        conn.execute("SELECT set_config('app.notify_max_idle_days', '30', false)")
        conn.commit()
    # Signing in again restores notifications.
    env.c.get("/api/user", headers=VIEWER)
    with env.pool.connection() as conn:
        due = [str(r["user_id"]) for r in conn.execute("SELECT user_id FROM app.worker_alert_users(5)").fetchall()]
    assert vid in due


def test_tenant_admin_deactivates_and_reactivates(env):
    alert_prefs(env, LEAVER)
    lid = uid(env, "r2-leaver")
    su_as(env, "r2-tadmin", "INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body)"
            " SELECT tenant_id, id, 'alert', 'email', 'pending for leaver', 'x' FROM app.users WHERE id = %s", (lid,))
    users = env.c.get("/api/admin/users", headers=TADMIN).json()
    row = next(u for u in users["users"] if u["id"] == lid)
    assert row["active"] and row["roles"] == ["capacity.admin@Retail"] and row["last_seen_at"] and users["idle_days"] == 30
    # Only tenant admins, and never yourself.
    assert env.c.get("/api/admin/users", headers=LEAVER).status_code == 403
    assert env.c.post("/api/admin/users/deactivate", headers=PLANNER, json={"id": lid}).status_code == 403
    assert env.c.post("/api/admin/users/deactivate", headers=TADMIN, json={"id": uid(env, "r2-tadmin")}).status_code == 422
    assert env.c.post("/api/admin/users/deactivate", headers=TADMIN,
                      json={"id": "00000000-0000-0000-0000-000000000000"}).status_code == 404

    r = env.c.post("/api/admin/users/deactivate", headers=TADMIN, json={"id": lid})
    assert r.status_code == 200 and r.json()["status"] == "deactivated"
    assert not su(env, "SELECT 1 FROM app.memberships WHERE user_id = %s", (lid,))
    assert not su(env, "SELECT 1 FROM app.notification_prefs WHERE user_id = %s", (lid,))
    assert not su(env, "SELECT 1 FROM app.notification_outbox WHERE user_id = %s", (lid,))
    assert env.c.get("/api/user", headers=LEAVER).status_code == 403          # sign-in refused
    # Round-5 RA5-1: routes that never query the database must refuse them too.
    calc = {"calls": 100, "aht_seconds": 300}
    assert env.c.get("/api/me", headers=LEAVER).status_code == 403
    assert env.c.post("/api/staffing/interval", headers=LEAVER, json=calc).status_code == 403
    with env.pool.connection() as conn:
        assert lid not in [str(x["user_id"]) for x in conn.execute("SELECT user_id FROM app.worker_alert_users(5)").fetchall()]
    # Plan submissions in their old business area no longer reach them.
    audit = su(env, "SELECT action, new_data FROM app.audit_log WHERE table_name = 'users' AND row_id = %s ORDER BY id", (lid,))
    assert audit[-1]["action"] == "DEACTIVATE" and audit[-1]["new_data"]["memberships_removed"] == 1

    r = env.c.post("/api/admin/users/reactivate", headers=TADMIN, json={"id": lid})
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert env.c.get("/api/user", headers=LEAVER).status_code == 200          # roles come back from the token
    assert env.c.get("/api/me", headers=LEAVER).status_code == 200
    assert env.c.post("/api/staffing/interval", headers=LEAVER, json=calc).status_code == 200
    assert su(env, "SELECT role FROM app.memberships WHERE user_id = %s", (lid,))[0]["role"] == "capacity.admin"
    audit = su(env, "SELECT action FROM app.audit_log WHERE table_name = 'users' AND row_id = %s ORDER BY id", (lid,))
    assert [a["action"] for a in audit] == ["DEACTIVATE", "REACTIVATE"]
    # The app role still cannot flip is_active directly.
    with psycopg.connect(env.su) as conn:
        conn.execute("SET ROLE capacity_app")
        with pytest.raises(psycopg.Error):
            conn.execute("UPDATE app.users SET is_active = false WHERE id = %s", (lid,))
