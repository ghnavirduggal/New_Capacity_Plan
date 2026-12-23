import base64
import io
import json
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from app.config import Settings, load_settings
from app.main import create_app

ISSUER = "https://idp.example.test/"
AUDIENCE = "capacity-api"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(roles=("capacity.planner",), key=KEY, **overrides):
    now = int(time.time())
    claims = {"sub": "user-1", "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 300, "roles": list(roles)}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture
def secured():
    settings = Settings(
        env="production",
        oidc_issuer=ISSUER,
        oidc_audience=AUDIENCE,
        oidc_jwks_url="https://idp.example.test/jwks",
        allowed_hosts=["testserver"],
        rate_limit_per_minute=1000,
    )
    app = create_app(settings)
    app.state.verifier._jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key())
    )
    return TestClient(app)


@pytest.fixture
def dev():
    return TestClient(create_app(Settings(env="development", auth_disabled=True, cors_origins=["http://localhost:5173"])))


def auth(token):
    return {"Authorization": f"Bearer {token}"}


SINGLE = {"calls": 100, "aht_seconds": 180, "interval_minutes": 30}


# ---- authentication -------------------------------------------------------

def test_health_is_public(secured):
    assert secured.get("/api/health").json() == {"status": "ok"}


def test_missing_token_401(secured):
    r = secured.post("/api/staffing/interval", json=SINGLE)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")


@pytest.mark.parametrize(
    "token",
    [
        make_token(key=OTHER_KEY),                       # wrong signature
        make_token(iss="https://evil.test/"),            # wrong issuer
        make_token(aud="someone-else"),                  # wrong audience
        make_token(exp=int(time.time()) - 3600),         # expired
        make_token(exp=None),                            # no expiry
        jwt.encode({"sub": "x", "iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 60, "iat": int(time.time()), "roles": ["capacity.admin"]}, "secret" * 6, algorithm="HS256"),
        "not-a-jwt",
    ],
)
def test_bad_tokens_rejected(secured, token):
    assert secured.post("/api/staffing/interval", json=SINGLE, headers=auth(token)).status_code == 401


def test_unsigned_alg_none_rejected(secured):
    token = jwt.encode({"sub": "x", "iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 60, "iat": int(time.time()), "roles": ["capacity.admin"]}, None, algorithm="none")
    assert secured.post("/api/staffing/interval", json=SINGLE, headers=auth(token)).status_code == 401


# ---- authorisation (RBAC) -------------------------------------------------

def test_viewer_can_use_staffing_calculator(secured):
    t = make_token(roles=["capacity.viewer"])
    assert secured.post("/api/staffing/interval", json=SINGLE, headers=auth(t)).status_code == 200
    r = secured.post("/api/staffing/sample", json={"start_date": "2026-01-05"}, headers=auth(t))
    assert r.status_code == 200


def test_ba_scoped_role_passes_api_gate(secured):
    t = make_token(roles=["capacity.planner@Retail"])
    assert secured.get("/api/me", headers=auth(t)).status_code == 200


def test_unknown_role_strings_are_ignored(secured):
    t = make_token(roles=["capacity.superuser", "admin"])
    assert secured.get("/api/me", headers=auth(t)).status_code == 403


def test_no_roles_forbidden(secured):
    assert secured.get("/api/me", headers=auth(make_token(roles=[]))).status_code == 403


def test_planner_full_flow(secured):
    h = auth(make_token())
    rows = secured.post("/api/staffing/sample", json={"start_date": "2026-01-05", "weekly_calls": 5000}, headers=h).json()
    plan = secured.post("/api/staffing/plan", json={"intervals": rows, "settings": {"available_fte": 30}}, headers=h)
    assert plan.status_code == 200
    body = plan.json()
    assert body["summary"]["required_fte"] > 0 and len(body["weekly"]) == 1


def test_single_interval_values(secured):
    r = secured.post("/api/staffing/interval", json={**SINGLE, "max_occupancy": 1}, headers=auth(make_token()))
    assert r.json()["agents_required"] == 14


# ---- hardening ------------------------------------------------------------

def test_security_headers(secured):
    r = secured.get("/api/health")
    for h in ("x-content-type-options", "x-frame-options", "content-security-policy", "strict-transport-security", "referrer-policy", "x-request-id"):
        assert h in r.headers
    assert r.headers["cache-control"] == "no-store"


def test_docs_hidden_in_production(secured):
    assert secured.get("/docs").status_code == 404
    assert secured.get("/openapi.json").status_code == 404


def test_untrusted_host_rejected(secured):
    assert secured.get("/api/me", headers={"host": "evil.test"}).status_code == 400
    assert secured.post("/api/health", headers={"host": "evil.test"}).status_code == 400


def test_health_probe_answers_any_host(secured):
    # Container health checks call 127.0.0.1, which is not an allowed host.
    r = secured.get("/api/health", headers={"host": "127.0.0.1:8000"})
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_validation_errors_do_not_echo_input(secured):
    r = secured.post("/api/staffing/interval", json={"calls": "<script>", "aht_seconds": 1}, headers=auth(make_token()))
    assert r.status_code == 422 and "<script>" not in r.text


def test_body_size_limit():
    app = create_app(Settings(env="development", auth_disabled=True, max_body_bytes=100))
    r = TestClient(app).post("/api/staffing/interval", content=b"x" * 500, headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_rate_limit():
    c = TestClient(create_app(Settings(env="development", auth_disabled=True, rate_limit_per_minute=3)))
    codes = [c.get("/api/me").status_code for _ in range(5)]
    assert codes[:3] == [200] * 3 and codes[3:] == [429, 429]


def test_upload_rules():
    c = TestClient(create_app(Settings(env="development", auth_disabled=True, max_upload_bytes=200)))
    ok = c.post("/api/staffing/upload", files={"file": ("f.csv", b"start,calls\n2026-01-05 08:00,4\n", "text/csv")})
    assert ok.status_code == 200 and ok.json()[0]["calls"] == 4
    assert c.post("/api/staffing/upload", files={"file": ("f.exe", b"MZ", "application/octet-stream")}).status_code == 415
    assert c.post("/api/staffing/upload", files={"file": ("f.csv", b"a" * 1000, "text/csv")}).status_code == 413
    assert c.post("/api/staffing/upload", files={"file": ("f.csv", b"\xff\xfe\x00", "text/csv")}).status_code == 422
    short = c.post("/api/staffing/upload", files={"file": ("f.csv", b"calls,date,time\n10,2026-01-05\n", "text/csv")})
    assert short.status_code == 422 and "Line 2" in short.text        # was a 500 (B03-16)


def test_cors_allowlist(dev):
    ok = dev.options("/api/staffing/plan", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
    bad = dev.options("/api/staffing/plan", headers={"Origin": "https://evil.test", "Access-Control-Request-Method": "POST"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert "access-control-allow-origin" not in bad.headers


# ---- configuration guard rails -------------------------------------------

def test_auth_cannot_be_disabled_outside_dev(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_DISABLED", "true")
    with pytest.raises(RuntimeError):
        load_settings()


def test_issuer_required(monkeypatch):
    monkeypatch.delenv("AUTH_DISABLED", raising=False)
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(RuntimeError):
        load_settings()


# ---- refusals stay refusals, and leave a trace (file review B09) ----------

def _raw_token(header, sig="AAAA"):
    """A token whose header the caller chose; the signature is junk."""
    enc = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    now = int(time.time())
    claims = {"sub": "x", "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 300, "roles": ["capacity.admin"]}
    head = header if isinstance(header, bytes) else json.dumps(header).encode()
    return f"{enc(head)}.{enc(json.dumps(claims).encode())}.{sig}"


def _jwks_app(monkeypatch, body, **kw):
    """The app with the real PyJWKClient, whose key download answers ``body``."""
    monkeypatch.setattr("urllib.request.build_opener", lambda *a: SimpleNamespace(open=lambda *_a, **_k: io.BytesIO(body)))
    return TestClient(create_app(Settings(env="production", oidc_issuer=ISSUER, oidc_audience=AUDIENCE,
                                          oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"], **kw)),
                      raise_server_exceptions=False)


JWKS = json.dumps({"keys": [{**json.loads(RSAAlgorithm.to_jwk(KEY.public_key())), "kid": "k1", "use": "sig"}]}).encode()
EC_TOKEN = jwt.encode({"sub": "x", "iss": ISSUER, "aud": AUDIENCE, "iat": int(time.time()), "exp": int(time.time()) + 300,
                       "roles": ["capacity.admin"]}, ec.generate_private_key(ec.SECP256R1()), algorithm="ES256", headers={"kid": "k1"})


@pytest.mark.parametrize("token", [
    EC_TOKEN,                                              # another key type under a published key id (was a 500)
    _raw_token({"alg": "ES256", "kid": "k1"}),
    _raw_token({"alg": "ES384", "kid": "k1"}),
    _raw_token({"alg": "PS256", "kid": "k1"}),
    _raw_token({"alg": "RS256", "kid": "k1"}),
    _raw_token({"alg": "HS256", "kid": "k1"}),
    _raw_token({"alg": "none", "kid": "k1"}, sig=""),
    _raw_token({"alg": "RS256", "kid": "unknown"}),
    _raw_token(b'{"alg":"RS256","kid":"k1","x":' + b"[" * 20000 + b"]" * 20000 + b"}"),
    make_token(key=OTHER_KEY),
    make_token(iss="https://evil.test/"),
    make_token(aud="someone-else"),
    make_token(exp=int(time.time()) - 3600),
])
def test_any_token_that_cannot_be_checked_is_401(monkeypatch, token):
    c = _jwks_app(monkeypatch, JWKS)
    assert c.get("/api/me", headers=auth(make_token())).status_code == 200
    assert c.get("/api/me", headers=auth(token)).status_code == 401


def test_uncheckable_tokens_count_against_the_address_limit(monkeypatch):
    c = _jwks_app(monkeypatch, JWKS, rate_limit_per_minute=3)
    assert [c.get("/api/me", headers=auth(EC_TOKEN)).status_code for _ in range(5)] == [401, 401, 401, 429, 429]


@pytest.mark.parametrize("body", [b"<html>Down for maintenance</html>", b"", b"\xff\xfe", b"[]", b"null"])
def test_unreadable_key_list_refuses_everyone(monkeypatch, body):
    assert _jwks_app(monkeypatch, body).get("/api/me", headers=auth(make_token())).status_code == 401


def test_calls_without_a_role_or_a_token_share_the_address_limit(monkeypatch):
    for headers, code in ((auth(make_token(roles=[])), 403), ({}, 401)):
        c = _jwks_app(monkeypatch, JWKS, rate_limit_per_minute=2)
        assert [c.get("/api/me", headers=headers).status_code for _ in range(4)] == [code, code, 429, 429]


def test_a_failed_request_is_audited_and_keeps_its_headers(monkeypatch, caplog):
    c = _jwks_app(monkeypatch, JWKS)

    @c.app.get("/api/boom")
    def boom():
        raise RuntimeError("secret detail")

    with caplog.at_level("INFO", logger="capacity.audit"):
        r = c.get("/api/boom", headers={**auth(make_token()), "X-Request-ID": "rid-1"})
    assert r.status_code == 500 and r.json() == {"detail": "Internal server error"}
    ok = c.get("/api/health")
    for h in ("x-content-type-options", "x-frame-options", "content-security-policy", "strict-transport-security",
              "referrer-policy", "cache-control"):
        assert r.headers[h] == ok.headers[h]
    assert r.headers["x-request-id"] == "rid-1"
    lines = [x.getMessage() for x in caplog.records if x.name == "capacity.audit"]
    assert len(lines) == 1 and lines[0].startswith("rid=rid-1 method=GET path=/api/boom status=500 ")


def test_a_path_cannot_forge_audit_fields(monkeypatch, caplog):
    c = _jwks_app(monkeypatch, JWKS, rate_limit_per_user_per_minute=1)
    with caplog.at_level("INFO", logger="capacity.audit"):
        for _ in range(2):                                 # the second one is refused by the gate
            c.get("/api/x%0Arid=fake%20sub=admin", headers=auth(make_token()))
    lines = [x.getMessage() for x in caplog.records if x.name == "capacity.audit"]
    assert any(x.startswith("rate limited identity=") for x in lines) and any(x.startswith("rid=") for x in lines)
    for x in lines:
        assert "\n" not in x and " sub=admin" not in x and "path=/api/x%0Arid%3Dfake%20sub%3Dadmin" in x


@pytest.mark.parametrize("body", [{"start_date": "9999-12-30", "days": 91}, {"start_date": "9999-12-31", "days": 1, "close_hour": 24}])
def test_sample_past_the_last_date_is_refused(secured, body):
    r = secured.post("/api/staffing/sample", json=body, headers=auth(make_token()))
    assert r.status_code == 422 and "start_date is too late" in r.text      # was a 500
