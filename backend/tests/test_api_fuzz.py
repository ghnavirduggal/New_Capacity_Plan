"""Every API endpoint answers malformed input with a 4xx, never a 500.

Walks the app's OpenAPI description, so a new endpoint is fuzzed without anyone adding
it here. Each write endpoint gets bodies of the wrong JSON type, empty and null fields,
wrong-typed values for every field it documents or that the app commonly reads, oversized
and control-character strings, and junk path and query parameters; read endpoints get
junk path and query parameters. Run as a tenant admin (who can reach every endpoint) and
as a viewer. Review RC6-8 found one 500 in ~31,000 hand-made requests: this keeps it at 0.
"""

from __future__ import annotations

import inspect
import itertools
import os
import random
import re

import pytest

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import create_pool
from app.main import create_app
from tests.pg import create_database
from tests.test_api_db import BOB, DAVE, ISSUER, KEY


@pytest.fixture(scope="module")
def client(admin_dsn):
    """Own app and database, with the rate limits lifted: thousands of requests a minute
    from one user would otherwise be answered 429 and never reach the code."""
    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"})
    settings = Settings(env="production", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=10**7, rate_limit_per_user_per_minute=10**7, notification_tests_per_minute=10**7, tenant_claim="tid")
    pool = create_pool(dsns["app"], 4)
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    pool.close()

SKIP = {
    # Long-running or streaming work that the dedicated tests cover with real data.
    ("POST", "/api/rollup/optimise"), ("POST", "/api/rollup/optimise/apply"),
}
COMMON_FIELDS = ["plan_id", "id", "name", "rows", "row", "cells", "grain", "scope", "settings", "effective_date",
                 "business_area", "ba", "metric", "period", "value", "status", "payload", "plan", "level", "whatif",
                 "events", "prefs", "kinds", "business_areas", "keys", "columns", "url", "format", "mapping", "mode",
                 "start_date", "end_date", "filters", "policy", "text", "note", "email", "role", "roles", "persist"]
# Fields the app reads as objects: their own fields are fuzzed one level down.
OBJECT_FIELDS = {"prefs", "scope", "policy", "settings", "filters", "levers", "payload", "plan", "whatif", "cost",
                 "mapping", "options", "data", "row", "levels", "path", "quiet_hours", "events", "sources", "dims"}
NESTED_FIELDS = ["events", "rows", "business_area", "channel", "site", "settings", "mode", "value", "metric", "date",
                 "week", "levels", "levers", "filters", "quiet_hours", "digest_hour", "email", "teams"]
BAD_VALUES = [None, "", "x" * 5000, "\x00\x01\x0b", -1, 1e308, 1e-308, True, [], {}, [1, "a", None],
              {"a": {"b": {"c": [1]}}}, "2030-02-30", "../../etc/passwd", "' OR 1=1 --", "=HYPERLINK(1)"]
BAD_BODIES = [None, [], "x", 1, True, {}, {"plan_id": "abc"}, {"plan_id": -1}, {"plan_id": 10 ** 20}]
PATH_VALUES = ["x", "0", "-1", "999999999", "%00", "a" * 300]
QUERY_VALUES = {"plan_id": "abc", "ba": "\x00", "status": "nope", "grain": "year", "effective_date": "2030-13-45",
                "limit": "-5", "kind": "../x", "scope_type": "zzz", "date": "x"}


def _routes(routes):
    """API routes, also inside included routers (FastAPI 0.168 wraps them)."""
    for r in routes:
        if hasattr(r, "endpoint") and hasattr(r, "methods"):
            yield r
        inner = getattr(getattr(r, "original_router", None), "routes", None)
        if inner:
            yield from _routes(inner)


def _operations(app):
    spec = app.openapi()
    endpoints = {(m, r.path): r.endpoint for r in _routes(app.routes) for m in r.methods}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            m = method.upper()
            if m in ("GET", "POST", "PUT", "PATCH", "DELETE") and (m, path) not in SKIP:
                yield m, path, op, spec, endpoints.get((m, path))


def _body_fields(op, spec) -> list[str]:
    schema = (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema") or {}
    ref = schema.get("$ref")
    if ref:
        schema = spec["components"]["schemas"].get(ref.rsplit("/", 1)[-1], {})
    return list((schema.get("properties") or {}).keys())


def _fill(path: str, value: str) -> str:
    return re.sub(r"\{[^}]+\}", value, path)


_KEY_READ = re.compile(r"""(?:\.get\(|\[)\s*["']([A-Za-z_][A-Za-z0-9_]{1,40})["']""")
TYPE_BREAKERS = ["x", [1], 1, None]


def _keys_read(endpoint) -> list[str]:
    """Field names the endpoint's own code reads (x.get("k") / x["k"]): the fields worth
    sending the wrong type of, at the top level and one level down."""
    try:
        src = inspect.getsource(endpoint)
    except (OSError, TypeError):
        return []
    return sorted(set(_KEY_READ.findall(src)))[:25]


def _bodies(fields, keys, rnd, deep=True):
    """Bodies for one endpoint: wrong JSON types; each field it reads (or documents) with
    each type-breaking value; each such field holding an object whose fields are the
    wrong type ({"prefs": {"events": "x"}}, RC6-8); plus a fixed-seed random sample.
    FUZZ_BODIES raises the random sample."""
    yield from BAD_BODIES
    # The fields this endpoint documents or reads; else a small sample of common ones.
    names = sorted(set(fields) | set(keys)) or sorted(rnd.sample(COMMON_FIELDS, 8))
    for f in names:
        for v in TYPE_BREAKERS:
            yield {f: v}
    if deep:
        inner = sorted(set(keys) | set(NESTED_FIELDS))
        for f in names:
            if f in OBJECT_FIELDS:
                for g in inner:
                    yield {f: {g: rnd.choice(TYPE_BREAKERS[:2])}}
    for _ in range(int(os.environ.get("FUZZ_BODIES", "10"))):
        yield {f: rnd.choice(BAD_VALUES) for f in rnd.sample(names, min(len(names), rnd.randint(1, 4)))}
    yield {f: rnd.choice(BAD_VALUES) for f in names}


@pytest.mark.parametrize("who", ["admin", "viewer"])
def test_no_endpoint_answers_malformed_input_with_500(client, who):
    headers = DAVE if who == "admin" else BOB
    failures = []
    sent = limited = 0
    for method, path, op, spec, endpoint in _operations(client.app):
        paths = [_fill(path, v) for v in PATH_VALUES] if "{" in path else [path]
        if method == "GET":
            for p, (k, v) in itertools.product(paths, QUERY_VALUES.items()):
                r = client.get(p, headers=headers, params={k: v})
                sent += 1
                limited += r.status_code == 429
                if r.status_code >= 500:
                    failures.append(f"GET {p}?{k}={v!r} -> {r.status_code}")
            continue
        fields = _body_fields(op, spec)
        rnd = random.Random(f"{method} {path}")         # same sample on every run
        for p in paths:
            for body in _bodies(fields, _keys_read(endpoint), rnd, deep=who == "admin"):
                kw = {"content": body} if isinstance(body, str) else {"json": body}
                r = client.request(method, p, headers=headers, **kw)
                sent += 1
                limited += r.status_code == 429
                if r.status_code >= 500:
                    failures.append(f"{method} {p} {str(body)[:80]!r} -> {r.status_code}")
            r = client.request(method, p, headers={**headers, "Content-Type": "application/json"}, content=b"{not json")
            sent += 1
            if r.status_code >= 500:
                failures.append(f"{method} {p} <invalid JSON> -> {r.status_code}")
    assert sent > 2000
    assert client.get("/api/user", headers=headers).status_code == 200, "the token stopped working: the fuzz was not reaching the code"
    assert limited < sent * 0.01, f"{limited} of {sent} requests were rate-limited: the fuzz is not reaching the code"
    assert not failures, f"{len(failures)} of {sent} requests got a 5xx:\n" + "\n".join(failures[:40])
