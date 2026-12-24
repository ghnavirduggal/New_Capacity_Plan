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

def _drive(app, path: str, ctype: str, prefix: bytes, total_mb: int, token: str | None = None) -> tuple[int, int]:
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
             "headers": [(b"host", b"testserver"), (b"content-type", ctype.encode()), (b"transfer-encoding", b"chunked")]
             + ([(b"authorization", f"Bearer {token}".encode())] if token else [])}
    asyncio.run(app(scope, receive, send))
    return out.get("status", 0), pulled[0]


@pytest.mark.parametrize("path,ctype,prefix", [
    ("/api/planning/plan/table", "application/json", b'{"plan_id":1,"rows":['),
    ("/api/forecast/ingest/original", "multipart/form-data; boundary=XX",
     b'--XX\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\nContent-Type: text/csv\r\n\r\n'),
])
def test_chunked_body_over_limit_is_refused_before_auth(path, ctype, prefix):
    app = _secured(max_body_bytes=1 * MB, max_upload_bytes=512 * 1024).app
    # Signed in: the body cap stops the read one chunk after the limit (red: 600 MB read).
    code, pulled = _drive(app, path, ctype, prefix, 8, token=make_token())
    assert code == 413
    assert pulled <= 1 * MB + 2 * 256 * 1024        # stopped one chunk after the limit (8 MB offered)
    # Not signed in: refused before a single byte is read (RA7-5).
    code, pulled = _drive(app, path, ctype, prefix, 8)
    assert code == 401 and pulled == 0


def test_declared_length_over_limit_and_upload_cap():
    c = _secured(max_body_bytes=1 * MB, max_upload_bytes=100 * 1024)
    h = auth(make_token())
    assert c.post("/api/planning/plan/table", content=b"x" * (2 * MB), headers={"Content-Type": "application/json", **h}).status_code == 413
    # Multipart gets the tighter upload cap (100 KB + envelope) even under the 1 MB body limit.
    r = c.post("/api/forecast/ingest/original", files={"file": ("a.csv", b"a" * (400 * 1024), "text/csv")}, headers=h)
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


# ---------------------------------------------------------------------------- RA-7 / RA-10: slow work stays off the event loop

def _health_while(app, slow_request) -> tuple[float, int]:
    """Start ``slow_request`` and, while it runs, time GET /api/health. Returns (health seconds, slow status).
    The clock starts before the 0.3 s pause: slow work on the event loop holds up the pause itself,
    and the health call after it is then fast again."""
    import asyncio
    import time as _t

    import httpx

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            slow = asyncio.create_task(slow_request(client))
            t0 = _t.perf_counter()
            await asyncio.sleep(0.3)                          # the slow request is in progress
            h = await client.get("/api/health")
            took = _t.perf_counter() - t0
            assert h.status_code == 200
            return took, (await slow).status_code

    return asyncio.run(run())


def test_spreadsheet_parsing_does_not_block_other_requests(monkeypatch):
    import time as _t

    from app import fileparse
    from app.db import active_viewer
    from app.security import Principal

    def slow_parse(data, fmt):
        _t.sleep(1.5)                                          # stands in for a 20 s openpyxl parse
        return [{"a": 1}]

    monkeypatch.setattr(fileparse, "parse_table", slow_parse)
    app = _secured().app
    app.dependency_overrides[active_viewer] = lambda: Principal(subject="v", roles=frozenset({"capacity.viewer@Retail"}))
    took, code = _health_while(app, lambda cl: cl.post("/api/forecast/ingest/original", headers=auth(make_token()),
                                                        files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")}))
    assert code == 200
    assert took < 1.0, f"pause and health took {took:.2f}s behind the parse"


def test_jwks_fetch_does_not_block_other_requests():
    import time as _t

    app = _secured().app

    def slow_key(_token):
        _t.sleep(1.5)                                          # a slow identity provider
        return SimpleNamespace(key=KEY.public_key())

    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=slow_key)
    took, code = _health_while(app, lambda cl: cl.get("/api/me", headers=auth(make_token())))
    assert code == 200
    assert took < 1.0, f"pause and health took {took:.2f}s behind the JWKS fetch"


def test_jwks_client_has_short_timeout_and_long_cache():
    c = TestClient(create_app(Settings(env="production", oidc_issuer=ISSUER, oidc_audience=AUDIENCE,
                                       oidc_jwks_url="https://idp.example.test/jwks"))).app.state.verifier._jwks
    assert c.timeout <= 5 and c.jwk_set_cache.lifespan >= 3600


def test_cell_and_column_caps():
    from fastapi import HTTPException

    from app import fileparse

    wide = ",".join(f"c{i}" for i in range(fileparse.MAX_COLUMNS + 1)) + "\n" + ",".join("1" for _ in range(fileparse.MAX_COLUMNS + 1))
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(wide.encode(), "csv")
    assert e.value.status_code == 413
    many = "a,b,c,d\n" + "1,2,3,4\n" * (fileparse.MAX_CELLS // 4 + 2)
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(many.encode(), "csv")
    assert e.value.status_code == 413
    import io as _io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append([f"c{i}" for i in range(fileparse.MAX_COLUMNS + 5)])
    buf = _io.BytesIO()
    wb.save(buf)
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(buf.getvalue(), "xlsx")
    assert e.value.status_code == 413
    assert fileparse.parse_table(b"a,b\n1,2\n", "csv") == [{"a": "1", "b": "2"}]


# ---------------------------------------------------------------------------- RA-4: a second limit per signed-in user

def test_identity_rate_limit_ignores_client_address():
    c = _secured(rate_limit_per_minute=1000, rate_limit_per_user_per_minute=20)
    h = auth(make_token(roles=("capacity.viewer@Retail",)))
    codes = [c.get("/api/me", headers={**h, "X-Forwarded-For": f"203.0.113.{i}"}).status_code for i in range(25)]
    assert codes[:20] == [200] * 20 and set(codes[20:]) == {429}
    # Another user is not affected.
    other = auth(make_token(roles=("capacity.viewer@Retail",), sub="user-2"))
    assert c.get("/api/me", headers=other).status_code == 200


def test_address_limit_uses_the_address_uvicorn_derived():
    # Behind the web proxy uvicorn sets request.client from the single X-Forwarded-For entry
    # the proxy forwards (frontend/lib/proxy-guard.ts); the limiter keys on that address.
    from app.security import FixedWindowLimiter

    lim = FixedWindowLimiter(2)
    assert [lim.hit("a"), lim.hit("a"), lim.hit("a"), lim.hit("b")] == [True, True, False, True]
    assert FixedWindowLimiter(0).hit("x")


def test_limiter_overflow_bucket_is_constant_time(monkeypatch):
    """RA5-8: when the per-window table is full, new keys share one overflow bucket; the
    table is never rebuilt per request, and a new minute starts empty."""
    import time as _time

    from app import security
    from app.security import FixedWindowLimiter

    now = [600.0]
    monkeypatch.setattr(security.time, "time", lambda: now[0])
    lim = FixedWindowLimiter(3, max_keys=100)
    for i in range(100):
        assert lim.hit(f"10.0.0.{i}")
    assert len(lim._hits) == 100
    # New addresses this minute share the overflow bucket (3 allowed between them) ...
    assert [lim.hit(f"10.1.0.{i}") for i in range(5)] == [True, True, True, False, False]
    assert len(lim._hits) == 101
    # ... while keys already in the table keep their own budget.
    assert lim.hit("10.0.0.1") and lim.hit("10.0.0.1") and not lim.hit("10.0.0.1")
    # Cost per request does not grow with the table (no rebuild per hit).
    big = FixedWindowLimiter(10, max_keys=50_000)
    for i in range(50_000):
        big.hit(str(i))
    t0 = _time.perf_counter()
    for i in range(2_000):
        big.hit(f"x{i}")
    assert _time.perf_counter() - t0 < 0.5
    # Next minute: table emptied, everyone has a fresh budget.
    now[0] += 60
    assert lim.hit("10.1.0.4") and len(lim._hits) == 1
