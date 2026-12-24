"""Feeds & notifications end to end against PostgreSQL with RLS, with a local
fake SMTP server and a local HTTP server standing in for feed sources and
Microsoft Teams. Roles: tenant admin, BA admin, planners, viewer."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import threading
import time
import os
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
from tests.feed_helpers import run_now

FEED_TOKEN = os.urandom(8).hex()
SECRET_KEY = base64.b64encode(os.urandom(32)).decode()   # generated per run, never committed
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday())

TADMIN = as_("int-tadmin", ["capacity.admin"], tid="org-a")
RETAIL_ADMIN = as_("int-radmin", ["capacity.admin@Retail"], tid="org-a")
MORT_ADMIN = as_("int-madmin", ["capacity.admin@Mortgages"], tid="org-a")
PLANNER = as_("int-planner", ["capacity.planner@Retail"], tid="org-a")
VIEWER = as_("int-viewer", ["capacity.viewer@Retail"], tid="org-a")
MORT_VIEWER = as_("int-mviewer", ["capacity.viewer@Mortgages"], tid="org-a")
OTHER_TENANT = as_("int-other", ["capacity.admin"], tid="org-b")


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
    with TestClient(app) as c:
        yield SimpleNamespace(c=c, pool=pool, settings=settings, smtp=smtp, web=web, su=dsns["su"], app=dsns["app"])
    pool.close()
    smtp.close()
    web.close()


def su(env, sql, params=()):
    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else None


def prefs(env, who, events, mode="immediate", **extra):
    body = {"prefs": {"events": {e: {"email": True, "teams": False} for e in events}, "mode": mode, "timezone": "UTC", **extra}}
    r = env.c.post("/api/notifications/prefs", headers=who, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def outbox(env, sub):
    return su(env, "SELECT o.* FROM app.notification_outbox o JOIN app.users u ON u.id = o.user_id WHERE u.idp_subject = %s"
                   " ORDER BY o.id", (sub,))


def clear_test_limit(env):
    """Forget the test messages this process counted, as another API process would."""
    limiter = getattr(env.c.app.state, "notification_test_limiter", None)
    if limiter:
        limiter._hits.clear()


def queue_test_mail(env, tenant, user, minutes_ago):
    su(env, "INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body, link, status, next_attempt_at)"
            " VALUES (%s, %s, 'test', 'email', 's', 'b', '', 'pending', now() - make_interval(mins => %s))", (tenant, user, minutes_ago))


def reset_feeds(env):
    su(env, "UPDATE app.data_feeds SET next_run_at = NULL, run_requested_at = NULL, last_status = NULL")


def demand_rows(n=4, value=10.0):
    return [{"week": (MON + dt.timedelta(weeks=i + 1)).isoformat(), "total_fte": value} for i in range(n)]


SCOPE = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice"}


# ---------------------------------------------------------------------------- API keys

def make_key(env, kinds, bas, who=TADMIN, name="WFM export"):
    return env.c.post("/api/integrations/keys", headers=who, json={"name": name, "kinds": kinds, "business_areas": bas})


def test_only_tenant_admins_manage_keys(env):
    assert make_key(env, ["fte_demand"], ["Retail"], who=RETAIL_ADMIN).status_code == 403
    assert make_key(env, ["fte_demand"], ["Retail"], who=PLANNER).status_code == 403
    assert env.c.get("/api/integrations/keys", headers=PLANNER).status_code == 403
    assert env.c.get("/api/integrations/feeds", headers=RETAIL_ADMIN).status_code == 403
    # Organisation-wide kinds need a key for every business area.
    r = make_key(env, ["headcount"], ["Retail"])
    assert r.status_code == 422 and "all business areas" in r.text
    assert make_key(env, ["nope"], ["Retail"]).status_code == 422


def test_push_with_scoped_key(env):
    r = make_key(env, ["fte_demand", "volume_actual"], ["Retail"])
    assert r.status_code == 200, r.text
    secret, kid = r.json()["secret"], r.json()["key"]["id"]
    # Shown once: never in the list, and the hash column is not readable by the app role.
    listed = env.c.get("/api/integrations/keys", headers=TADMIN).json()["keys"]
    assert secret not in str(listed) and "secret_hash" not in str(listed)
    h = {"X-API-Key": secret}
    ok = env.c.post("/api/feeds/push/fte_demand", headers=h, json={"scope": SCOPE, "rows": demand_rows()})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "ok" and ok.json()["rows_loaded"] == 4
    # Same BA rules as a manual upload: a Retail key cannot write Mortgages.
    no = env.c.post("/api/feeds/push/fte_demand", headers=h, json={"scope": {**SCOPE, "business_area": "Mortgages"}, "rows": demand_rows()})
    assert no.status_code == 403
    assert env.c.post("/api/feeds/push/budget", headers=h, json={"scope": SCOPE, "rows": [{"week": MON.isoformat(), "budget_headcount": 4}]}).status_code == 403
    # CSV body with the scope in the query string, and a column mapping.
    csv = "Week Start,Net FTE\n" + "\n".join(f"{(MON + dt.timedelta(weeks=i + 1)).isoformat()},{8 + i}" for i in range(3))
    r = env.c.post("/api/feeds/push/fte_demand?business_area=Retail&sub_business_area=Cards&channel=Voice&format=csv",
                   headers={**h, "Content-Type": "text/csv"}, content=csv)
    assert r.status_code == 200, r.text
    # The data is visible to Retail people and loaded as the key (audit + activity).
    rows = env.c.get("/api/demand/rows", headers=VIEWER, params={"ba": "Retail", "sba": "Cards", "channel": "Voice"}).json()["rows"]
    assert [x["productive_fte"] for x in rows[:3]] == [8, 9, 10]
    who = su(env, "SELECT u.display_name, u.idp_issuer FROM app.audit_log a JOIN app.users u ON u.id = a.user_id"
                  " WHERE a.table_name = 'datasets' AND a.row_id = 'fte_demand:Retail|Cards|Voice' ORDER BY a.id DESC LIMIT 1")[0]
    assert who == {"display_name": "API key: WFM export", "idp_issuer": "urn:cap-connect:api-key"}
    key = su(env, "SELECT last_used_at, secret_hash FROM app.api_keys WHERE id = %s", (kid,))[0]
    # The key is cck_<id>_<secret>, and the secret itself may contain "_": only its hash is stored.
    raw = secret.split("_", 2)[2]
    assert key["last_used_at"] is not None and key["secret_hash"] == hashlib.sha256(raw.encode()).hexdigest()
    assert raw not in key["secret_hash"]
    runs = env.c.get("/api/integrations/runs", headers=TADMIN, params={"key_id": kid}).json()["runs"]
    assert [(x["status"], x["source"], x["rows_loaded"]) for x in runs] == [("ok", "push", 3), ("ok", "push", 4)]
    # Revoked keys stop working at once.
    assert env.c.post("/api/integrations/keys/revoke", headers=TADMIN, json={"id": kid}).status_code == 200
    assert env.c.post("/api/feeds/push/fte_demand", headers=h, json={"scope": SCOPE, "rows": demand_rows()}).status_code == 401
    assert env.c.post("/api/feeds/push/fte_demand", headers={"X-API-Key": "cck_" + "0" * 32 + "_" + "x" * 43},
                      json={"rows": demand_rows()}).status_code == 401


def test_app_role_cannot_read_key_hashes(env):
    # The runtime role's own DSN (its password differs from the superuser's in CI).
    with psycopg.connect(env.app) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT secret_hash FROM app.api_keys").fetchall()


def test_push_blocked_by_data_quality_is_recorded(env):
    secret = make_key(env, ["fte_demand"], ["Retail"], name="bad source").json()["secret"]
    bad = demand_rows(2) + [{"week": "not a week", "total_fte": 3}, {"week": MON.isoformat(), "total_fte": -2}]
    r = env.c.post("/api/feeds/push/fte_demand", headers={"X-API-Key": secret}, json={"scope": {**SCOPE, "sub_business_area": "Loans"},
                                                                                     "rows": bad})
    assert r.status_code == 422
    body = r.json()
    assert body["status"] == "blocked"
    details = " ".join(d for e in body["errors"] for d in e["details"])
    assert "row 4: week 'not a week' is not a date" in details and "row 5: total_fte is -2" in details
    # Nothing saved, the rejection is on record and visible to Retail people only.
    assert env.c.get("/api/demand/rows", headers=VIEWER, params={"ba": "Retail", "sba": "Loans", "channel": "Voice"}).json()["rows"] == []
    st = {d["scope_key"]: d for d in env.c.get("/api/dq/status", headers=VIEWER).json()["datasets"]}
    assert st["Retail|Loans|Voice"]["status"] == "blocked" and st["Retail|Loans|Voice"]["source"] == "push"
    assert "Retail|Loans|Voice" not in {d["scope_key"] for d in env.c.get("/api/dq/status", headers=MORT_VIEWER).json()["datasets"]}
    # ... and raises a red data-quality alert for Retail viewers.
    alerts = env.c.post("/api/alerts", headers=VIEWER, json={}).json()["alerts"]
    assert any(a["kind"] == "data_quality" and a["level"] == "red" and a["scope_key"] == "Retail|Loans|Voice" for a in alerts)


def test_manual_upload_gets_the_same_checks(env):
    r = env.c.post("/api/demand", headers=PLANNER, json={"scope": {**SCOPE, "sub_business_area": "Savings"},
                                                        "rows": demand_rows(2) + demand_rows(1)})   # duplicate week
    assert r.status_code == 422 and "duplicate" in r.json()["detail"]["message"]
    gap = [x for i, x in enumerate(demand_rows(5)) if i != 2]
    r = env.c.post("/api/demand", headers=PLANNER, json={"scope": {**SCOPE, "sub_business_area": "Savings"}, "rows": gap})
    assert r.status_code == 200
    q = r.json()["data_quality"]
    assert q["status"] == "warning" and q["issues"][0]["check"] == "gaps" and q["source"] == "upload"
    # The numbers saved are exactly the file's: warnings never change data.
    assert [x["total_fte"] for x in r.json()["rows"]] == [10, 10, 10, 10]
    # Preview check: nothing recorded.
    n = su(env, "SELECT count(*) AS n FROM app.dq_results")[0]["n"]
    pv = env.c.post("/api/dq/check", headers=VIEWER, json={"kind": "fte_demand", "scope": SCOPE, "rows": gap})
    assert pv.json()["status"] == "warning" and su(env, "SELECT count(*) AS n FROM app.dq_results")[0]["n"] == n


def test_dq_thresholds_are_settings(env):
    r = env.c.post("/api/forecast/settings", headers=TADMIN, json={"scope": {}, "settings": {"dq_reconcile_tolerance_pct": 2}})
    assert r.status_code == 200
    assert env.c.post("/api/forecast/settings", headers=TADMIN, json={"scope": {}, "settings": {"dq_bogus": 2}}).status_code == 422


# ---------------------------------------------------------------------------- pull feeds

def feed_body(url, **kw):
    return {"name": "Nightly demand", "url": url, "format": "csv", "kind": "fte_demand", "scope": {**SCOPE, "sub_business_area": "Pulled"},
            "mapping": {"Week Start": "week", "Gross FTE": "total_fte"}, "auth_type": "bearer", "credentials": {"token": FEED_TOKEN},
            "every_hours": 6, "enabled": False, **kw}


def test_pull_feed_run_now_with_encrypted_credentials(env):
    csv = "Week Start,Gross FTE\n" + "\n".join(f"{(MON + dt.timedelta(weeks=i + 1)).isoformat()},{20 + i}" for i in range(4))
    env.web.files["/demand.csv?sig=abc"] = (200, csv.encode())
    r = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(env.web.base + "/demand.csv?sig=abc"))
    assert r.status_code == 200, r.text
    f = r.json()["feed"]
    assert f["credentials_set"] and FEED_TOKEN not in r.text and "abc" not in f["url"]
    stored = su(env, "SELECT credentials_enc FROM app.data_feeds WHERE id = %s", (f["id"],))[0]["credentials_enc"]
    assert stored.startswith("v1:") and FEED_TOKEN not in stored
    assert FEED_TOKEN not in str(su(env, "SELECT new_data FROM app.audit_log WHERE table_name = 'data_feeds'"))
    run = run_now(env.c, TADMIN, f["id"])
    assert run["status"] == "ok" and run["rows_loaded"] == 4
    assert env.web.requests[-1]["headers"]["Authorization"] == f"Bearer {FEED_TOKEN}"
    rows = env.c.get("/api/demand/rows", headers=VIEWER, params={"ba": "Retail", "sba": "Pulled", "channel": "Voice"}).json()["rows"]
    assert [x["total_fte"] for x in rows] == [20, 21, 22, 23]
    # Saving again without credentials keeps them; the redacted URL keeps the real one.
    again = env.c.post("/api/integrations/feeds", headers=TADMIN, json={**feed_body(f["url"]), "id": f["id"], "credentials": None})
    assert again.status_code == 200 and run_now(env.c, TADMIN, f["id"])["status"] == "ok"
    hist = env.c.get("/api/integrations/runs", headers=TADMIN, params={"feed_id": f["id"]}).json()["runs"]
    assert [h["trigger"] for h in hist] == ["manual", "manual"]
    assert env.c.post("/api/integrations/feeds/run", headers=RETAIL_ADMIN, json={"id": f["id"]}).status_code == 403


def test_feed_validation(env):
    bad = [feed_body("ftp://x/y"), feed_body("https://user:pw@x/y"), feed_body("https://x/y", kind="volume_forecast", scope={}),
           feed_body("https://x/y", schedule_cron="61 * * * *", every_hours=None), feed_body("https://x/y", enabled=True, every_hours=None),
           feed_body("https://x/y", auth_type="basic", credentials={"username": "u"})]
    for b in bad:
        assert env.c.post("/api/integrations/feeds", headers=TADMIN, json=b).status_code == 422, b


def post_raw(env, path, body):
    """JSON as text: 1e999 (read as infinity) cannot be sent with json=."""
    return env.c.post(path, headers={**TADMIN, "content-type": "application/json"}, content=body.encode())


@pytest.mark.parametrize("path", ["feeds", "feeds/delete", "feeds/run"])
def test_a_feed_id_must_be_a_whole_number(env, path):
    fid = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body("https://x/y", name=f"id {path}")).json()["feed"]["id"]
    # {fid}.7 used to act on feed {fid} (delete included); 1e999 and "\u00b2" were a 500.
    for bad in (f"{fid}.7", "1e999", "true", '"\u00b2"', "[1]"):
        r = post_raw(env, f"/api/integrations/{path}", '{"id": %s}' % bad)
        assert r.status_code == 422 and "feed id" in r.json()["detail"], (bad, r.text)
    assert fid in [f["id"] for f in env.c.get("/api/integrations/feeds", headers=TADMIN).json()["feeds"]]
    assert env.c.post("/api/integrations/feeds/delete", headers=TADMIN, json={"id": str(fid)}).status_code == 200


def test_whole_number_fields_refuse_fractions_and_infinity(env):
    for bad in ("1e999", "2.9", "true"):
        r = post_raw(env, "/api/integrations/feeds", '{"name": "f", "url": "https://x/y", "kind": "headcount", "every_hours": %s}' % bad)
        assert r.status_code == 422 and "schedule" in r.json()["detail"], (bad, r.text)
        r = post_raw(env, "/api/integrations/keys",
                     '{"name": "k", "kinds": ["fte_demand"], "business_areas": ["Retail"], "expires_days": %s}' % bad)
        assert r.status_code == 422 and "whole number" in r.json()["detail"], (bad, r.text)


def test_feed_default_shrinkage_is_checked_on_save(env):
    # Out of range used to save, then fail at every scheduled run. 1 is read as 100%.
    for bad in (5000, 100, 1, -5, "nan", "inf"):
        r = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body("https://x/y", options={"default_shrinkage_pct": bad}))
        assert r.status_code == 422 and "default_shrinkage_pct" in r.json()["detail"], (bad, r.text)
    for good in (0, 0.3, 30, "30"):
        r = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body("https://x/y", options={"default_shrinkage_pct": good}))
        assert r.status_code == 200 and r.json()["feed"]["options"]["default_shrinkage_pct"] == float(good), r.text
        assert env.c.post("/api/integrations/feeds/delete", headers=TADMIN, json={"id": r.json()["feed"]["id"]}).status_code == 200


def test_scheduled_feed_failure_notifies_tenant_admins(env):
    prefs(env, TADMIN, ["feed_failure"])
    prefs(env, RETAIL_ADMIN, ["feed_failure"])   # not a tenant admin: switched off on save
    env.web.files["/missing.csv"] = (404, b"")
    f = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(env.web.base + "/missing.csv", name="Broken feed",
                                                                            enabled=True)).json()["feed"]
    su(env, "UPDATE app.data_feeds SET next_run_at = now() - interval '1 minute' WHERE id = %s", (f["id"],))
    res = feeds.run_due_feeds(env.pool, env.settings)
    mine = [x for x in res if x["status"] == "failed"]
    assert mine and "HTTP 404" in mine[0]["errors"][0]["message"]
    after = env.c.get("/api/integrations/feeds", headers=TADMIN).json()["feeds"]
    row = next(x for x in after if x["id"] == f["id"])
    assert row["last_status"] == "failed" and row["next_run_at"]       # rescheduled
    assert [m["subject"] for m in outbox(env, "int-tadmin") if m["event_type"] == "feed_failure"] == ["Data feed 'Broken feed' failed"]
    assert not [m for m in outbox(env, "int-radmin") if m["event_type"] == "feed_failure"]
    su(env, "UPDATE app.data_feeds SET enabled = false WHERE id = %s", (f["id"],))


def test_feed_urls_to_private_hosts_are_refused_in_production(env):
    strict = Settings(**{**env.settings.__dict__, "feeds_allow_private": False, "feeds_allow_http": False})
    for url in ("http://127.0.0.1/x", "https://127.0.0.1/x", "https://10.1.2.3/x", "https://169.254.169.254/latest"):
        with pytest.raises(feeds.FetchError):
            feeds.resolve_checked(url, strict)


# ---------------------------------------------------------------------------- notifications

def submit_plan(env, name="Notify plan", ba="Retail"):
    body = {"business_area": ba, "sub_business_area": "Notify", "channels": ["Back Office"], "plan_name": name,
            "plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": (MON + dt.timedelta(weeks=6)).isoformat(),
            "location": "UK", "site": name, "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    r = env.c.post("/api/planning/plan", json=body, headers=PLANNER if ba == "Retail" else TADMIN)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert env.c.post("/api/planning/plan/approval", headers=PLANNER if ba == "Retail" else TADMIN,
                      json={"plan_id": pid, "action": "submit"}).status_code == 200
    return pid


def test_plan_workflow_notifications_and_delivery(env):
    prefs(env, RETAIL_ADMIN, ["plan_submitted"])
    prefs(env, MORT_ADMIN, ["plan_submitted"])
    prefs(env, PLANNER, ["plan_decision"])
    pid = submit_plan(env)
    sub = [m for m in outbox(env, "int-radmin") if m["event_type"] == "plan_submitted"]
    assert len(sub) == 1 and sub[0]["subject"] == "Plan awaiting your approval: Notify plan"
    assert "Int-Planner submitted the plan 'Notify plan' (Retail › Notify › Back Office)" in sub[0]["body"]
    assert sub[0]["link"] == f"https://cap.example.test/plan/{pid}"
    assert not outbox(env, "int-madmin")                       # another business area's admin hears nothing
    assert env.c.post("/api/planning/plan/approval", headers=RETAIL_ADMIN, json={"plan_id": pid, "action": "approve"}).status_code == 200
    dec = [m for m in outbox(env, "int-planner") if m["event_type"] == "plan_decision"]
    assert [m["subject"] for m in dec] == ["Plan approved: Notify plan"]
    # An edit after approval sends the plan back to Draft and tells the owner.
    r = env.c.post("/api/planning/plan/table", headers=RETAIL_ADMIN, json={"plan_id": pid, "name": "emp", "rows": [{"brid": "A1"}]})
    assert r.status_code == 200, r.text
    dec = [m["subject"] for m in outbox(env, "int-planner") if m["event_type"] == "plan_decision"]
    assert dec[-1] == "Plan back in Draft after an edit: Notify plan"
    # The worker delivers e-mail through SMTP.
    before = len(env.smtp.messages)
    counts = notify.deliver_pending(env.pool, env.settings)
    assert counts["sent"] >= 3
    got = [m for m in env.smtp.messages[before:] if "int-planner@example.test" in m[1]]
    assert got and "Subject: Plan approved: Notify plan" in got[0][2] and f"https://cap.example.test/plan/{pid}" in got[0][2]
    assert {m["status"] for m in outbox(env, "int-planner")} == {"sent"}


def test_colleague_names_hidden_from_viewers(env):
    prefs(env, VIEWER, ["plan_decision"])
    viewer_id = su(env, "SELECT id::text FROM app.users WHERE idp_subject = 'int-viewer'")[0]["id"]
    from app.db import session
    from app.security import Principal

    p = Principal(subject="int-planner", roles=frozenset({"capacity.planner@Retail"}), issuer=ISSUER, name="Int-Planner",
                  email="int-planner@example.test", tenant_key="org-a")
    with session(env.pool, p) as db:
        assert notify.enqueue(db, "plan_decision", "Retail", "capacity.viewer", [viewer_id], "Int-Planner", "s",
                              "{actor} changed it", "", None) == 1
        # Explicit recipients must still be able to read the business area.
        assert notify.enqueue(db, "plan_decision", "Mortgages", "capacity.viewer", [viewer_id], "x", "s", "b", "", None) == 0
    assert outbox(env, "int-viewer")[-1]["body"] == "A colleague changed it"


def test_notification_failure_never_breaks_the_action(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("mail system down")
    monkeypatch.setattr(notify, "enqueue", boom)
    submit_plan(env, name="Still submits")


def test_teams_delivery_retries_then_fails(env):
    hook = env.web.base + "/teams/hook"
    r = env.c.post("/api/notifications/prefs", headers=MORT_ADMIN, json={
        "prefs": {"events": {"plan_submitted": {"email": False, "teams": True}}, "timezone": "UTC"}, "teams_webhook_url": hook})
    assert r.status_code == 200 and r.json()["teams_webhook_set"] and hook not in r.text
    enc = su(env, "SELECT teams_webhook_enc FROM app.notification_prefs np JOIN app.users u ON u.id = np.user_id"
                  " WHERE u.idp_subject = 'int-madmin'")[0]["teams_webhook_enc"]
    assert "teams/hook" not in enc
    assert env.c.post("/api/notifications/prefs", headers=MORT_ADMIN, json={"prefs": {}, "teams_webhook_url": "https://evil.example/x"}).status_code == 422
    submit_plan(env, name="Mortgage plan", ba="Mortgages")
    env.web.post_status = 500
    notify.deliver_pending(env.pool, env.settings)
    m = [x for x in outbox(env, "int-madmin") if x["channel"] == "teams"][-1]
    assert m["status"] == "pending" and m["attempts"] == 1 and "HTTP 500" in m["last_error"]
    for _ in range(notify.MAX_ATTEMPTS):
        su(env, "UPDATE app.notification_outbox SET next_attempt_at = now() WHERE id = %s AND status = 'pending'", (m["id"],))
        notify.deliver_pending(env.pool, env.settings)
    assert [x for x in outbox(env, "int-madmin") if x["id"] == m["id"]][0]["status"] == "failed"
    # Working webhook: an Adaptive Card arrives.
    env.web.post_status = 200
    submit_plan(env, name="Mortgage plan 2", ba="Mortgages")
    notify.deliver_pending(env.pool, env.settings)
    card = env.web.posts["/teams/hook"][-1]["attachments"][0]["content"]
    assert card["body"][0]["text"] == "Plan awaiting your approval: Mortgage plan 2"


def test_quiet_hours_and_digest(env):
    now = dt.datetime.now(dt.timezone.utc)
    start = (now - dt.timedelta(hours=1)).strftime("%H:%M")
    end = (now + dt.timedelta(hours=2)).strftime("%H:%M")
    prefs(env, TADMIN, ["plan_submitted", "feed_failure"], quiet_hours={"enabled": True, "start": start, "end": end})
    submit_plan(env, name="Quiet plan")
    notify.deliver_pending(env.pool, env.settings)
    held = [m for m in outbox(env, "int-tadmin") if m["subject"].endswith("Quiet plan")][0]
    assert held["status"] == "pending" and held["next_attempt_at"] > now + dt.timedelta(minutes=50)
    assert held["attempts"] == 0         # not tried, so no attempt used up
    # Digest mode: messages wait, then one summary per channel.
    prefs(env, TADMIN, ["plan_submitted"], mode="digest", digest_hour=0)
    submit_plan(env, name="Digest A")
    submit_plan(env, name="Digest B")
    assert {m["status"] for m in outbox(env, "int-tadmin") if "Digest" in m["subject"]} == {"digest"}
    assert notify.run_digests(env.pool, env.settings) == 1
    d = [m for m in outbox(env, "int-tadmin") if m["event_type"] == "digest"]
    assert d[-1]["subject"] == "2 plans awaiting your approval" and "Digest B" in d[-1]["body"]
    assert notify.run_digests(env.pool, env.settings) == 0       # once a day
    prefs(env, TADMIN, [])


def test_alert_notifications_follow_row_level_security(env, monkeypatch):
    monkeypatch.setattr(notify, "ALERT_SUMMARY_OVER", 10_000)     # alert by alert (the summary: RC11-12 test)
    prefs(env, VIEWER, ["alert"])
    prefs(env, MORT_VIEWER, ["alert"])
    res = run_once(env.pool, env.settings)
    assert res["alerts"] != "error"
    mine = [m for m in outbox(env, "int-viewer") if m["event_type"] == "alert"]
    assert any("Retail › Loans › Voice" in m["subject"] for m in mine)      # the blocked push earlier
    assert not any("Retail" in m["subject"] for m in outbox(env, "int-mviewer"))
    # Sent once per alert signature: a second scan (forced) queues nothing new.
    su(env, "UPDATE app.notification_prefs SET last_alert_scan_at = NULL")
    n = len(outbox(env, "int-viewer"))
    notify.scan_alerts(env.pool, env.settings)
    assert len(outbox(env, "int-viewer")) == n


def test_preferences_are_private_and_validated(env):
    assert env.c.post("/api/notifications/prefs", headers=VIEWER, json={"prefs": {"timezone": "Mars/Base"}}).status_code == 422
    assert env.c.post("/api/notifications/prefs", headers=VIEWER, json={"prefs": {"quiet_hours": {"start": "25:00"}}}).status_code == 422
    mine = env.c.get("/api/notifications/outbox", headers=VIEWER).json()["messages"]
    assert mine and all(m["recipient"] == "Int-Viewer" for m in mine)
    assert env.c.get("/api/notifications/outbox?all=true", headers=VIEWER).status_code == 403
    assert env.c.get("/api/notifications/outbox?all=true", headers=OTHER_TENANT).json()["messages"] == []
    clear_test_limit(env)
    r = env.c.post("/api/notifications/test", headers=VIEWER)
    assert r.json()["queued"] == 2


def test_opting_in_with_many_open_alerts_sends_one_summary(env, monkeypatch):
    """RC11-12: opting into alert e-mails queued one e-mail per open alert (159)."""
    monkeypatch.setattr(notify, "ALERT_SUMMARY_OVER", 0)
    prefs(env, TADMIN, ["alert"])
    su(env, "UPDATE app.notification_prefs SET last_alert_scan_at = NULL")
    notify.scan_alerts(env.pool, env.settings)
    sent = [m for m in outbox(env, "int-tadmin") if m["event_type"] == "alert" and m["status"] != "skipped"]
    assert len(sent) == 1 and sent[0]["subject"].endswith("open alerts in CAP-CONNECT"), [m["subject"] for m in sent]
    assert any(m["status"] == "skipped" for m in outbox(env, "int-tadmin"))
    # The marks are bookkeeping: "My recent messages" lists the summary, not them (RC12-7).
    listed = env.c.get("/api/notifications/outbox?limit=10", headers=TADMIN).json()["messages"]
    assert not any(m["subject"] == "Included in an alert summary" for m in listed)
    assert [m for m in listed if m["event_type"] == "alert"][0]["subject"].endswith("open alerts in CAP-CONNECT")
    su(env, "UPDATE app.notification_prefs SET last_alert_scan_at = NULL")
    notify.scan_alerts(env.pool, env.settings)                    # the alerts in the summary are not sent again
    assert len([m for m in outbox(env, "int-tadmin") if m["event_type"] == "alert" and m["status"] != "skipped"]) == 1
    prefs(env, TADMIN, [])


def test_a_refused_test_message_does_not_use_the_minute(env, monkeypatch):
    """Review on #124: a test refused for having no channel locked the user out for a minute."""
    from app.routers import integrations as I
    real = I._prefs_out
    clear_test_limit(env)
    monkeypatch.setattr(I, "_prefs_out", lambda db, s: {**real(db, s), "email_configured": False, "teams_webhook_set": False})
    assert env.c.post("/api/notifications/test", headers=VIEWER).json()["queued"] == 0
    monkeypatch.setattr(I, "_prefs_out", real)
    assert env.c.post("/api/notifications/test", headers=VIEWER).status_code == 200


def test_a_summary_already_sent_never_falls_back_to_one_by_one(env, monkeypatch):
    """Review on #124: when the summary queued nothing, every alert went out on its own."""
    monkeypatch.setattr(notify, "ALERT_SUMMARY_OVER", 0)
    monkeypatch.setattr(notify, "enqueue", lambda *a, **k: 0)
    calls = []
    monkeypatch.setattr(notify, "safe_enqueue", lambda db, *a, **k: calls.append(list(a[3] or [])) or 0)
    from app.routers import alerts as A
    fake = [{"id": f"rc11-12-{i}", "sig": "s", "kind": "gap", "plan_id": 1, "business_area": "Retail", "text": "t"}
            for i in range(3)]
    monkeypatch.setattr(A, "compute_alerts", lambda db, q: fake)
    monkeypatch.setattr(A, "split_snoozed", lambda db, a: (a, []))
    fresh = as_("int-fresh", ["capacity.viewer@Retail"], tid="org-a")      # no alert sent to them yet
    prefs(env, fresh, ["alert"])
    fid = str(su(env, "SELECT id FROM app.users WHERE idp_subject = 'int-fresh'")[0]["id"])
    su(env, "UPDATE app.notification_prefs SET last_alert_scan_at = NULL")
    notify.scan_alerts(env.pool, env.settings)
    assert not [c for c in calls if fid in [str(x) for x in c]], calls
    prefs(env, fresh, [])


def test_test_message_names_channels_that_cannot_deliver(env, monkeypatch):
    """RC11-12: "it arrives within a minute" with no e-mail server and no webhook."""
    from app.routers import integrations as I
    real = I._prefs_out
    monkeypatch.setattr(I, "_prefs_out", lambda db, s: {**real(db, s), "email_configured": False, "teams_webhook_set": False})
    clear_test_limit(env)
    r = env.c.post("/api/notifications/test", headers=VIEWER).json()
    assert r["queued"] == 0 and {x["channel"] for x in r["skipped"]} == {"email", "teams"}


def test_test_message_is_limited_to_one_a_minute(env):
    """RA11-11: one viewer could queue 1,200 test messages a minute."""
    clear_test_limit(env)
    assert env.c.post("/api/notifications/test", headers=VIEWER).status_code == 200
    r = env.c.post("/api/notifications/test", headers=VIEWER)
    assert r.status_code == 429 and r.headers.get("Retry-After") == "60"
    clear_test_limit(env)                           # another process: the outbox keeps one per minute
    assert env.c.post("/api/notifications/test", headers=VIEWER).status_code == 200
    # Read from the table: "queued" is 2 again when the minute turned between the two posts.
    assert su(env, "SELECT 1 FROM app.notification_outbox WHERE subject = 'CAP-CONNECT test message'"
                   " GROUP BY user_id, channel, dedupe_key HAVING count(*) > 1") == []


def test_outbox_claim_takes_tenants_in_turn(env):
    """RA11-11: the worker claimed oldest-first for every tenant together, so one tenant's backlog
    held up the others."""
    env.c.get("/api/user", headers=VIEWER)
    env.c.get("/api/user", headers=OTHER_TENANT)         # users in two tenants
    rows = su(env, "SELECT id, tenant_id FROM app.users ORDER BY tenant_id LIMIT 50")
    tenants = {}
    for r in rows:
        tenants.setdefault(r["tenant_id"], r["id"])
    assert len(tenants) >= 2
    (ta, ua), (tb, ub) = list(tenants.items())[:2]
    su(env, "UPDATE app.notification_outbox SET status = 'sent' WHERE status IN ('pending', 'sending')")
    for i in range(30):
        queue_test_mail(env, ta, ua, 60 - i)
    queue_test_mail(env, tb, ub, 0)
    su(env, "UPDATE app.users SET is_active = true, last_seen_at = now() WHERE id IN (%s, %s)", (ua, ub))
    claimed = su(env, "SELECT tenant_id FROM app.worker_claim_outbox(2, 60)")
    assert {c["tenant_id"] for c in claimed} == {ta, tb}, claimed


def test_push_accepts_large_csv(env):
    """RA9-2: the push route was left in the 2 MB tier by #93 (a 2.25 MB CSV got a plain-text
    413); it takes the same 25 MB as the upload page now, and any route-tier 413 is JSON."""
    secret = make_key(env, ["fte_demand"], ["Retail"]).json()["secret"]
    pad = "\n".join(f"{(MON + dt.timedelta(weeks=i % 3)).isoformat()},{8 + i % 3},{'x' * 20}" for i in range(100_000))
    csv = "Week Start,Net FTE,Comment\n" + pad
    assert len(csv) > 3 * 1024 * 1024
    r = env.c.post("/api/feeds/push/fte_demand?business_area=Retail&sub_business_area=Cards&channel=Voice&format=csv",
                   headers={"X-API-Key": secret, "Content-Type": "text/csv"}, content=csv)
    # The push handler read every row (its run report), so the body was not refused for size;
    # the padding rows repeat, so data quality then blocks them (422), as for any upload.
    assert r.status_code in (200, 422), r.text[:300]
    body = r.json()
    assert body.get("rows_in") == 100_000 and body.get("run_id"), r.text[:300]


def test_body_limit_413_is_json(env):
    r = env.c.post("/api/planning/plan/whatif", headers={**TADMIN, "Content-Type": "application/json"},
                   content=b"{" + b" " * (3 * 1024 * 1024) + b"}")
    assert r.status_code == 413
    assert r.headers["content-type"].startswith("application/json") and "too large" in r.json()["detail"]


def test_two_workers_claiming_at_once_both_get_rows(env):
    """Review on #124: rows were chosen before locking, so a second worker skipped every row the
    first had locked and claimed nothing."""
    env.c.get("/api/user", headers=VIEWER)
    u = su(env, "SELECT id, tenant_id FROM app.users LIMIT 1")[0]
    su(env, "UPDATE app.notification_outbox SET status = 'sent' WHERE status IN ('pending', 'sending')")
    su(env, "UPDATE app.users SET is_active = true, last_seen_at = now() WHERE id = %s", (u["id"],))
    for i in range(3):
        queue_test_mail(env, u["tenant_id"], u["id"], 10 - i)
    with psycopg.connect(env.su, row_factory=dict_row) as first, psycopg.connect(env.su, row_factory=dict_row) as second:
        a = first.execute("SELECT id FROM app.worker_claim_outbox(1, 60)").fetchall()      # transaction left open
        b = second.execute("SELECT id FROM app.worker_claim_outbox(1, 60)").fetchall()
        assert len(a) == 1 and len(b) == 1 and a[0]["id"] != b[0]["id"], (a, b)
        second.rollback()
        # Only the rows claimed are locked: the other two are free for another worker.
        c = second.execute("SELECT id FROM app.worker_claim_outbox(5, 60)").fetchall()
        assert len(c) == 2 and a[0]["id"] not in {r["id"] for r in c}, (a, c)
        second.rollback()
        first.rollback()
        # A fair window held by other workers: the claim takes the next free row past it.
        for i in range(6):
            queue_test_mail(env, u["tenant_id"], u["id"], 20 - i)
        held = first.execute("SELECT id FROM app.notification_outbox WHERE status = 'pending' AND next_attempt_at <= now()"
                             " ORDER BY next_attempt_at, id LIMIT 8 FOR UPDATE").fetchall()
        d = second.execute("SELECT id FROM app.worker_claim_outbox(1, 60)").fetchall()
        assert len(d) == 1 and d[0]["id"] not in {r["id"] for r in held}, (held, d)
        first.rollback()
        second.rollback()


def test_activity_hides_key_name_from_viewers(env):
    """RA12-3 (decision): a viewer sees "API key" as the actor of a key's upload, not the key's
    name; tenant admins see the name."""
    r = make_key(env, ["fte_demand"], ["Retail"], name="Workday HR export (layoffs Q1)")
    assert r.status_code == 200, r.text
    ok = env.c.post("/api/feeds/push/fte_demand", headers={"X-API-Key": r.json()["secret"]},
                    json={"scope": SCOPE, "rows": demand_rows()})
    assert ok.status_code == 200, ok.text
    seen = env.c.get("/api/planning/activity?limit=200", headers=VIEWER).json()["rows"]
    mine = [x for x in seen if x["actor"] == "API key"]
    assert mine and "layoffs" not in str(seen)
    admin = env.c.get("/api/planning/activity?limit=200", headers=TADMIN).json()["rows"]
    assert any("Workday HR export (layoffs Q1)" in str(x["actor"]) for x in admin)

# ---------------------------------------------------------------------------- RA12-2: feeds run in the worker, fairly
def test_run_now_queues_and_never_fetches_in_the_request(env, monkeypatch):
    f = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(env.web.base + "/q.csv", name="Queued")).json()["feed"]

    def boom(*_a, **_k):
        raise AssertionError("fetched inside the API request")

    monkeypatch.setattr(feeds, "http_request", boom)
    r = env.c.post("/api/integrations/feeds/run", headers=TADMIN, json={"id": f["id"]})
    assert r.status_code == 200 and r.json()["status"] == "queued" and "run history" in r.json()["message"]
    assert su(env, "SELECT run_requested_at IS NOT NULL AS asked FROM app.data_feeds WHERE id = %s", (f["id"],))[0]["asked"]
    assert env.c.post("/api/integrations/feeds/run", headers=RETAIL_ADMIN, json={"id": f["id"]}).status_code == 403
    assert env.c.post("/api/integrations/feeds/run", headers=OTHER_TENANT, json={"id": f["id"]}).status_code == 404
    # The worker picks it up as a manual run, although the feed is disabled.
    claimed = [x for x in feeds.claim_feeds(env.pool, 10) if x["feed_id"] == f["id"]]
    assert [x["trigger"] for x in claimed] == ["manual"] and claimed[0]["claim_token"]
    asked = lambda: su(env, "SELECT run_requested_at IS NOT NULL AS a FROM app.data_feeds WHERE id = %s", (f["id"],))[0]["a"]  # noqa: E731
    assert asked()                       # kept until the run finishes (review on #133)
    assert all(x["feed_id"] != f["id"] for x in feeds.claim_feeds(env.pool, 10))   # not handed out twice
    feeds.run_claimed(env.pool, env.settings, claimed[0])
    assert not asked()


def test_claim_gives_one_feed_per_tenant_and_waits_for_a_running_pull(env):
    reset_feeds(env)
    mine = [env.c.post("/api/integrations/feeds", headers=TADMIN,
                       json=feed_body(env.web.base + f"/a{i}.csv", name=f"A{i}", enabled=True)).json()["feed"]["id"]
            for i in range(3)]
    theirs = env.c.post("/api/integrations/feeds", headers=OTHER_TENANT,
                        json=feed_body(env.web.base + "/b.csv", name="B", enabled=True))
    assert theirs.status_code == 200, theirs.text
    su(env, "UPDATE app.data_feeds SET next_run_at = now() - interval '1 minute' WHERE id = ANY(%s)",
       (mine + [theirs.json()["feed"]["id"]],))
    first = feeds.claim_feeds(env.pool, 10)
    assert sorted(x["tenant_key"] for x in first) == ["org-a", "org-b"]       # not three of org-a's first
    a = next(x["feed_id"] for x in first if x["tenant_key"] == "org-a")
    # org-a's pull is running (claimed, lease active): its other due feeds wait.
    su(env, "UPDATE app.data_feeds SET last_status = 'running' WHERE id = %s", (a,))
    assert feeds.claim_feeds(env.pool, 10) == []
    su(env, "UPDATE app.data_feeds SET last_status = 'ok' WHERE id = %s", (a,))
    nxt = feeds.claim_feeds(env.pool, 10)
    assert [x["tenant_key"] for x in nxt] == ["org-a"] and nxt[0]["feed_id"] in mine and nxt[0]["feed_id"] != a
    su(env, "UPDATE app.data_feeds SET next_run_at = NULL, last_status = NULL WHERE id = ANY(%s)", (mine,))


def test_worker_delivery_does_not_wait_for_a_slow_feed(env, monkeypatch):
    from app.worker import FeedRunner

    reset_feeds(env)
    f = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(env.web.base + "/slow.csv", name="Slow")).json()["feed"]
    release = threading.Event()

    def slow(*_a, **_k):
        release.wait(10)
        raise feeds.FetchError("stop")

    monkeypatch.setattr(feeds, "http_request", slow)
    delivered = []
    monkeypatch.setattr(notify, "deliver_pending", lambda *_a, **_k: delivered.append(1) or {"sent": 0})
    runner = FeedRunner(env.pool, env.settings)
    try:
        assert env.c.post("/api/integrations/feeds/run", headers=TADMIN, json={"id": f["id"]}).status_code == 200
        t0 = time.monotonic()
        res = run_once(env.pool, env.settings, alerts=False, runner=runner)
        assert res["feeds"] == 1 and delivered == [1] and time.monotonic() - t0 < 5
    finally:
        release.set()
        runner.wait()
        runner.close()


def test_stopping_worker_keeps_a_running_claim_and_its_run_now(env, monkeypatch):
    """Review on #133: shutdown waits only briefly; a run still going keeps its claim (no second
    run), and its "Run now" stays recorded until the run has finished."""
    from app.worker import FeedRunner

    reset_feeds(env)
    f = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(env.web.base + "/hang.csv", name="Hangs")).json()["feed"]
    release = threading.Event()

    def hang(*_a, **_k):
        release.wait(10)
        raise feeds.FetchError("stop")

    monkeypatch.setattr(feeds, "http_request", hang)
    runner = FeedRunner(env.pool, env.settings)
    assert env.c.post("/api/integrations/feeds/run", headers=TADMIN, json={"id": f["id"]}).status_code == 200
    assert runner.start_due() == 1
    time.sleep(0.3)
    t0 = time.monotonic()
    runner.close(wait_seconds=0.5)
    assert time.monotonic() - t0 < 2
    row = lambda: su(env, "SELECT run_requested_at IS NOT NULL AS asked, last_status FROM app.data_feeds WHERE id = %s",  # noqa: E731
                     (f["id"],))[0]
    assert row() == {"asked": True, "last_status": "running"}
    assert all(x["feed_id"] != f["id"] for x in feeds.claim_feeds(env.pool, 10))     # no second run meanwhile
    release.set()
    for _ in range(50):
        if not row()["asked"]:
            break
        time.sleep(0.1)
    assert row() == {"asked": False, "last_status": "failed"}


def test_only_the_claims_own_token_releases_it(env):
    reset_feeds(env)
    f = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(env.web.base + "/t.csv", name="Token")).json()["feed"]
    assert env.c.post("/api/integrations/feeds/run", headers=TADMIN, json={"id": f["id"]}).status_code == 200
    (claim,) = [x for x in feeds.claim_feeds(env.pool, 10) if x["feed_id"] == f["id"]]
    feeds.release_claim(env.pool, {**claim, "claim_token": "00000000-0000-0000-0000-000000000000"})   # a stale worker
    state = lambda: su(env, "SELECT last_status, run_requested_at IS NOT NULL AS asked FROM app.data_feeds WHERE id = %s",  # noqa: E731
                       (f["id"],))[0]
    assert state() == {"last_status": "running", "asked": True}
    feeds.release_claim(env.pool, claim)
    assert state() == {"last_status": None, "asked": True}       # due again, still asked for


def test_a_run_that_fails_before_it_starts_hands_its_claim_back(env, monkeypatch):
    """Review on #133: a run that raised before closing its run record was finished, so the feed
    stayed 'running' for the whole lease and its Run now was lost. It is released instead."""
    reset_feeds(env)
    f = env.c.post("/api/integrations/feeds", headers=TADMIN, json=feed_body(env.web.base + "/t.csv", name="Fails")).json()["feed"]
    assert env.c.post("/api/integrations/feeds/run", headers=TADMIN, json={"id": f["id"]}).status_code == 200
    (claim,) = [x for x in feeds.claim_feeds(env.pool, 10) if x["feed_id"] == f["id"]]

    def boom(*a, **kw):
        raise RuntimeError("database went away")

    monkeypatch.setattr(feeds, "run_feed", boom)
    assert feeds.run_claimed(env.pool, env.settings, claim) is None
    state = su(env, "SELECT last_status, run_requested_at IS NOT NULL AS asked, claim_token FROM app.data_feeds "
                    "WHERE id = %s", (f["id"],))[0]
    assert state == {"last_status": None, "asked": True, "claim_token": None}


# ---------------------------------------------------------------------------- "append" pushes, failed pushes

def _push_client(env, kinds):
    h = {"X-API-Key": make_key(env, kinds, ["*"]).json()["secret"]}

    def push(kind, rows, **body):
        r = env.c.post(f"/api/feeds/push/{kind}", headers=h, json={"rows": rows, **body})
        assert r.status_code == 200 and r.json()["status"] in ("ok", "warning"), r.text
        return r.json()
    return push


def _stored(env, kind):
    return su(env, "SELECT d.rows FROM app.datasets d JOIN app.tenants t ON t.id = d.tenant_id"
                   " WHERE d.kind = %s AND d.scope_key = 'global' AND t.tenant_key = 'org-a'", (kind,))[0]["rows"]


def test_shrinkage_push_append_keeps_history_and_never_adds_hours_up(env):
    """A rolling weekly push in append mode replaced the whole history with its one week."""
    push = _push_client(env, ["shrinkage"])

    def wk(i, ooo=10, program="Retail", channel="Voice"):
        return {"week": (MON - dt.timedelta(weeks=i)).isoformat(), "program": program, "channel": channel,
                "base_hours": 100, "ooo_hours": ooo, "ino_hours": 5}
    push("shrinkage", [wk(i) for i in range(2, 10)], mode="replace")
    assert push("shrinkage", [wk(1)], mode="append")["rows_loaded"] == 1
    assert len(_stored(env, "shrinkage_weekly")) == 9
    # The same week again (a retry, or corrected figures) replaces that week: 20 of 100 hours.
    for sent in (wk(1), wk(1, ooo=20), wk(1, ooo=20, program=" retail ")):
        push("shrinkage", [sent], mode="append")
    rows = _stored(env, "shrinkage_weekly")
    last = [r for r in rows if r["week"] == wk(1)["week"]]
    assert len(rows) == 9 and [(r["base_hours"], r["ooo_hours"], r["ooo_pct"]) for r in last] == [(100, 20, 20)]
    # Another channel or business area of that week is another row.
    push("shrinkage", [wk(1, channel="Chat"), wk(1, program="Mortgages")], mode="append")
    assert len(_stored(env, "shrinkage_weekly")) == 11
    # Without a mode, or with "replace", the file is the whole dataset, as before.
    push("shrinkage", [wk(1), wk(2)])
    assert len(_stored(env, "shrinkage_weekly")) == 2


def test_headcount_push_append_adds_and_updates_people(env):
    """An append of one person deleted everyone else, and the hierarchy with them."""
    push = _push_client(env, ["headcount"])

    def hc(i, sba="Cards", **extra):
        return {"BRID": f"B{i}", "Business Area": "Retail", "Sub Business Area": sba, **extra}
    push("headcount", [hc(i) for i in range(5)], mode="replace")
    for _ in range(2):                                         # sent twice: nothing doubles
        push("headcount", [hc(9, "Loans"), {"Business Area": "Retail", "Sub Business Area": "Vacancy", "BRID": ""}], mode="append")
    rows = _stored(env, "headcount")
    assert [r["BRID"] for r in rows] == ["B0", "B1", "B2", "B3", "B4", "B9", ""]
    assert {r["sba"] for r in _stored(env, "hierarchy")} == {"Cards", "Loans", "Vacancy"}
    push("headcount", [{"Employee ID": " b1 ", "Business Area": "Retail", "Sub Business Area": "Savings"}], mode="append")
    rows = _stored(env, "headcount")
    assert len(rows) == 7 and rows[-1]["Sub Business Area"] == "Savings" and "B1" not in [r.get("BRID") for r in rows]
    push("headcount", [hc(7)])
    assert [r["BRID"] for r in _stored(env, "headcount")] == ["B7"]
    assert [r["sba"] for r in _stored(env, "hierarchy")] == ["Cards"]


def test_push_that_fails_unexpectedly_closes_its_run(env, monkeypatch):
    """A busy pool answered 503 but left the run "running" for ever."""
    from psycopg_pool import PoolTimeout

    h = {"X-API-Key": make_key(env, ["fte_demand"], ["Retail"]).json()["secret"]}

    def busy(*_a, **_k):
        raise PoolTimeout("secret detail")
    monkeypatch.setattr(feeds.ingest, "load", busy)
    r = env.c.post("/api/feeds/push/fte_demand", headers=h, json={"scope": SCOPE, "rows": demand_rows()})
    assert r.status_code == 503
    run = su(env, "SELECT status, finished_at, rows_loaded, errors FROM app.feed_runs ORDER BY id DESC LIMIT 1")[0]
    assert run["status"] == "failed" and run["finished_at"] and run["rows_loaded"] == 0
    assert run["errors"] == [{"check": "internal", "message": "Unexpected error while loading."}]


def test_a_run_whose_process_died_is_closed_by_the_next_one(env):
    h = {"X-API-Key": make_key(env, ["fte_demand"], ["Retail"]).json()["secret"]}

    def push():
        r = env.c.post("/api/feeds/push/fte_demand", headers=h, json={"scope": SCOPE, "rows": demand_rows()})
        assert r.status_code == 200, r.text
        return su(env, "SELECT id FROM app.feed_runs ORDER BY id DESC LIMIT 1")[0]["id"]
    dead = push()
    su(env, "UPDATE app.feed_runs SET status = 'running', finished_at = NULL, started_at = now() - interval '2 hours' WHERE id = %s", (dead,))
    push()
    run = su(env, "SELECT status, finished_at, errors FROM app.feed_runs WHERE id = %s", (dead,))[0]
    assert run["status"] == "failed" and run["finished_at"] and "stopped" in run["errors"][0]["message"]


def test_push_unreadable_csv_is_a_422(env):
    h = {"X-API-Key": make_key(env, ["fte_demand"], ["Retail"]).json()["secret"], "Content-Type": "text/csv"}
    url = "/api/feeds/push/fte_demand?business_area=Retail&sub_business_area=Cards&channel=Voice&format=csv"
    r = env.c.post(url, headers=h, content=b"week,total_fte\n2030-01-07,5\r6\n")
    assert r.status_code == 422 and "could not be read near line" in r.text


# ---------------------------------------------------------------------------- notifications and plan window

def test_quiet_hours_with_odd_digits_is_a_422(env):
    r = env.c.post("/api/notifications/prefs", headers=VIEWER, json={
        "prefs": {"quiet_hours": {"enabled": True, "start": "1\u00b2:00", "end": "07:00"}}})
    assert r.status_code == 422 and "HH:MM" in r.text


def test_teams_message_is_retried_while_the_worker_lacks_the_key(env):
    """During a key rotation the message was skipped at once: the error text held "not configured"."""
    import dataclasses

    r = env.c.post("/api/notifications/prefs", headers=MORT_ADMIN, json={
        "prefs": {"events": {"plan_submitted": {"email": False, "teams": True}}, "timezone": "UTC"},
        "teams_webhook_url": env.web.base + "/teams/hook"})
    assert r.status_code == 200, r.text
    submit_plan(env, name="Rotated key plan", ba="Mortgages")
    other_key = base64.b64encode(os.urandom(32)).decode()
    notify.deliver_pending(env.pool, dataclasses.replace(env.settings, secrets_key=other_key))
    m = [x for x in outbox(env, "int-madmin") if x["channel"] == "teams"][-1]
    assert m["status"] == "pending" and m["attempts"] == 1 and "not configured" in m["last_error"]
    assert m["next_attempt_at"] > dt.datetime.now(dt.timezone.utc)
    # A person without a webhook is still skipped.
    su(env, "UPDATE app.notification_prefs SET teams_webhook_enc = NULL WHERE user_id = %s", (m["user_id"],))
    su(env, "UPDATE app.notification_outbox SET next_attempt_at = now() WHERE id = %s", (m["id"],))
    assert notify.deliver_pending(env.pool, env.settings)["skipped"] == 1


def test_latest_plan_end_of_one_business_area(env):
    """A key that is only a business area took the last week of every area's plans."""
    from app import dq
    from app.db import session
    from app.security import Principal

    def plan(ba, weeks):
        r = env.c.post("/api/planning/plan", headers=TADMIN, json={
            "business_area": ba, "sub_business_area": "End", "channels": ["Voice"], "plan_name": f"End {ba}",
            "plan_type": "FTE Demand Based", "start_week": MON.isoformat(),
            "end_week": (MON + dt.timedelta(weeks=weeks)).isoformat(), "location": "UK", "site": "End", "is_current": True})
        assert r.status_code == 200, r.text
    plan("Window North", 10)
    plan("Window South", 60)
    p = Principal(subject="int-tadmin", roles=frozenset({"capacity.admin"}), issuer=ISSUER, name="", email="", tenant_key="org-a")
    with session(env.pool, p) as db:
        north = MON + dt.timedelta(weeks=10)
        assert dq._latest_plan_end(db, "Window North") == north
        assert dq._latest_plan_end(db, "window   north|Cards|Voice") == north
        assert dq._latest_plan_end(db, "global") >= MON + dt.timedelta(weeks=60)


def test_old_records_are_deleted(env):
    """Spec 0007: messages after 90 days, runs and data-quality results after 12 months, except
    what is still needed: the newest result of a dataset, and a mark for each sent alert."""
    from app.worker import clean_up

    tenant, user = (su(env, "SELECT tenant_id, id FROM app.users WHERE idp_subject = 'int-tadmin'")[0][k] for k in ("tenant_id", "id"))
    key_id = su(env, "SELECT id FROM app.api_keys WHERE tenant_id = %s LIMIT 1", (tenant,))[0]["id"]

    def message(key, days, status="sent", mark=False):
        su(env, "INSERT INTO app.notification_outbox (tenant_id, user_id, event_type, channel, subject, body, status, dedupe_key, is_mark, created_at)"
                " VALUES (%s, %s, 'alert', 'email', 'Old subject', 'Old text', %s, %s, %s, now() - make_interval(days => %s))",
           (tenant, user, status, key, mark, days))

    message("keep:89", 89)
    message("gone:91", 91)
    message("gone:pending", 91, "pending")
    message("keep:sending", 91, "sending")
    message("alert:old-91", 91)
    message("alert:mark-300", 300, "skipped", True)
    message("alert:mark-400", 400, "skipped", True)
    for days in (360, 370):
        su(env, "INSERT INTO app.feed_runs (tenant_id, api_key_id, source, trigger, kind, status, started_at)"
                " VALUES (%s, %s, 'push', 'push', %s, 'ok', now() - make_interval(days => %s))", (tenant, key_id, f"run{days}", days))
    with psycopg.connect(env.su) as conn:
        conn.execute("SET session_replication_role = replica")      # the stamp trigger sets today's date
        for scope, days in (("two", 500), ("two", 400), ("fresh", 400), ("fresh", 5)):
            conn.execute("INSERT INTO app.dq_results (tenant_id, kind, scope_key, source, status, rows_in, checked_by, checked_at)"
                         " VALUES (%s, 'old_dq', %s, 'upload', 'ok', %s, %s, now() - make_interval(days => %s))",
                         (tenant, scope, days, user, days))
    clean_up(env.pool)
    clean_up(env.pool)          # a second run changes nothing more
    left = {r["dedupe_key"]: r for r in su(env, "SELECT * FROM app.notification_outbox WHERE dedupe_key LIKE 'keep:%%' OR dedupe_key LIKE 'gone:%%'"
                                                " OR dedupe_key LIKE 'alert:old%%' OR dedupe_key LIKE 'alert:mark%%'", ())}
    assert set(left) == {"keep:89", "keep:sending", "alert:old-91", "alert:mark-300"}
    old = left["alert:old-91"]
    assert (old["subject"], old["body"], old["is_mark"]) == ("", "", True) and left["keep:89"]["body"] == "Old text"
    assert [r["kind"] for r in su(env, "SELECT kind FROM app.feed_runs WHERE kind LIKE 'run3%%'", ())] == ["run360"]
    assert [(r["scope_key"], r["rows_in"]) for r in su(env, "SELECT * FROM app.dq_results WHERE kind = 'old_dq' ORDER BY scope_key")] == [
        ("fresh", 5), ("two", 400)]
    su(env, "DELETE FROM app.notification_outbox WHERE dedupe_key = 'keep:sending'")
