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
