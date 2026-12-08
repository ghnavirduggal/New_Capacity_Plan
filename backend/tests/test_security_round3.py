"""Regression tests for the round-3 security review (RA-*) that need no database:
request framing, configuration guards, token verification and the event loop.
Converted from the review's probes (teams3/sec_scripts, blue_sec_scripts)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_api import AUDIENCE, ISSUER, KEY, auth, make_token

MB = 1024 * 1024


def _secured(**overrides) -> TestClient:
    base = dict(env="production", oidc_issuer=ISSUER, oidc_audience=AUDIENCE, oidc_jwks_url="https://idp.example.test/jwks",
                allowed_hosts=["testserver"], rate_limit_per_minute=100000)
    base.update(overrides)
    app = create_app(Settings(**base))
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------- RA-6: body limits whatever the framing

def _drive(app, path: str, ctype: str, prefix: bytes, total_mb: int) -> tuple[int, int]:
    """Send a chunked body (no Content-Length) straight to the ASGI app, one 256 KB
    message at a time, the way uvicorn delivers it. Returns (status, bytes pulled)."""
    import asyncio

    chunk = b" " * (256 * 1024)
    messages = [prefix] + [chunk] * (total_mb * 4)
    pulled, out = [0], {}

    async def receive():
        if messages:
            body = messages.pop(0)
            pulled[0] += len(body)
            return {"type": "http.request", "body": body, "more_body": bool(messages)}
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"", "server": ("testserver", 80),
             "client": ("203.0.113.5", 5000),
             "headers": [(b"host", b"testserver"), (b"content-type", ctype.encode()), (b"transfer-encoding", b"chunked")]}
    asyncio.run(app(scope, receive, send))
    return out.get("status", 0), pulled[0]


@pytest.mark.parametrize("path,ctype,prefix", [
    ("/api/planning/plan/table", "application/json", b'{"plan_id":1,"rows":['),
    ("/api/forecast/ingest/original", "multipart/form-data; boundary=XX",
     b'--XX\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\nContent-Type: text/csv\r\n\r\n'),
])
def test_chunked_body_over_limit_is_refused_before_auth(path, ctype, prefix):
    app = _secured(max_body_bytes=1 * MB, max_upload_bytes=512 * 1024).app
    code, pulled = _drive(app, path, ctype, prefix, 8)
    assert code == 413                              # not 401/422 after reading everything (red: 600 MB read)
    assert pulled <= 1 * MB + 2 * 256 * 1024        # stopped one chunk after the limit (8 MB offered)


def test_declared_length_over_limit_and_upload_cap():
    c = _secured(max_body_bytes=1 * MB, max_upload_bytes=100 * 1024)
    assert c.post("/api/planning/plan/table", content=b"x" * (2 * MB), headers={"Content-Type": "application/json"}).status_code == 413
    # Multipart gets the tighter upload cap (100 KB + envelope) even under the 1 MB body limit.
    r = c.post("/api/forecast/ingest/original", files={"file": ("a.csv", b"a" * (400 * 1024), "text/csv")})
    assert r.status_code == 413


def test_chunked_body_under_limit_still_works():
    c = _secured(max_body_bytes=1 * MB)
    body = b'{"calls": 100, "aht_seconds": 180, "interval_minutes": 30}'
    r = c.post("/api/staffing/interval", content=iter([body[:10], body[10:]]),
               headers={"Content-Type": "application/json", **auth(make_token())})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------- RA-5: audience always required and verified

def _prod_env(monkeypatch, **env):
    for k in ("AUTH_DISABLED", "OIDC_AUDIENCE", "SMTP_TLS", "SMTP_USERNAME", "SMTP_PASSWORD", "FEEDS_ALLOW_HTTP",
              "FEEDS_ALLOW_PRIVATE_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def test_production_refuses_to_start_without_audience(monkeypatch):
    from app.config import load_settings

    _prod_env(monkeypatch)
    with pytest.raises(RuntimeError, match="OIDC_AUDIENCE"):
        load_settings()
    _prod_env(monkeypatch, OIDC_AUDIENCE="  ")
    with pytest.raises(RuntimeError, match="OIDC_AUDIENCE"):
        load_settings()
    _prod_env(monkeypatch, OIDC_AUDIENCE=AUDIENCE)
    assert load_settings().oidc_audience == AUDIENCE
    # The verifier itself refuses to run without one (defence in depth).
    with pytest.raises(RuntimeError):
        create_app(Settings(env="production", oidc_issuer=ISSUER, oidc_jwks_url="https://idp.example.test/jwks"))


@pytest.mark.parametrize("aud", ["some-other-app", None])
def test_tokens_for_other_audiences_are_rejected(aud):
    c = _secured()
    r = c.get("/api/me", headers=auth(make_token(roles=("capacity.viewer@Retail",), aud=aud)))
    assert r.status_code == 401
    assert c.get("/api/me", headers=auth(make_token(roles=("capacity.viewer@Retail",)))).status_code == 200


# ---------------------------------------------------------------------------- RA-12: no SMTP credentials in clear text

def test_smtp_credentials_need_tls_outside_development(monkeypatch):
    from app.config import load_settings

    _prod_env(monkeypatch, OIDC_AUDIENCE=AUDIENCE, SMTP_TLS="none", SMTP_USERNAME="u", SMTP_PASSWORD="p")
    with pytest.raises(RuntimeError, match="SMTP"):
        load_settings()
    _prod_env(monkeypatch, OIDC_AUDIENCE=AUDIENCE, SMTP_TLS="none")          # unauthenticated local relay: fine
    assert load_settings().smtp_tls == "none"
    _prod_env(monkeypatch, OIDC_AUDIENCE=AUDIENCE, SMTP_TLS="starttls", SMTP_USERNAME="u", SMTP_PASSWORD="p")
    assert load_settings().smtp_username == "u"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SMTP_TLS", "none")
    assert load_settings().smtp_tls == "none"                                 # local testing


def test_send_email_never_logs_in_over_plain_smtp(monkeypatch):
    from app import notify

    calls = []

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, **k): calls.append("starttls")
        def login(self, *a): calls.append("login")
        def send_message(self, *a): calls.append("send")

    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    s = SimpleNamespace(env="production", smtp_host="relay", smtp_port=25, smtp_from="a@b.test", smtp_tls="none",
                        smtp_username="u", smtp_password="p", smtp_timeout=5)
    with pytest.raises(notify.DeliveryError):
        notify.send_email(s, "x@y.test", "s", "b", "")
    assert "login" not in calls and "send" not in calls
    s.smtp_username = None
    notify.send_email(s, "x@y.test", "s", "b", "")
    assert calls == ["send"]
