"""Round-7 review: what a request costs before and after sign-in (RA7-5) and who the
per-address limit applies to (RA7-6). No database needed."""

from __future__ import annotations

import json as _json
import threading

import pytest
from fastapi.routing import APIRoute

from app import api_route
from app.api_route import JSON_NODE_BUDGET, SMALL_BODY_PATHS, GuardedRoute
from tests.test_api import auth, make_token
from tests.test_security_round3 import MB, _drive, _secured

BOMB = b"[" + b"{}," * (JSON_NODE_BUDGET + 10) + b"{}]"     # ~1.5 MB of empty objects


# ---------------------------------------------------------------------------- RA7-5: sign in before the body

@pytest.mark.parametrize("token", [None, "not.a.token"])
def test_json_body_is_not_read_before_sign_in(token):
    """No token, or a bad one: 401 before a single byte of the body is pulled (the parse used
    to run first: three 25 MB bodies took the API past 2 GB)."""
    app = _secured(max_body_bytes=30 * MB).app
    code, pulled = _drive(app, "/api/forecast/dataset", "application/json", b"[" + b"{}," * 1000, 8, token=token)
    assert code == 401 and pulled == 0


def test_routes_without_sign_in_stay_open():
    c = _secured()
    assert c.get("/api/health").status_code == 200
    # The API-key push route checks its own key (before reading the body), not a bearer token.
    r = c.post("/api/feeds/push/volume_actual", content=b"[]", headers={"Content-Type": "application/json"})
    assert r.status_code in (401, 403) and r.json()["detail"] != "Authentication required"


def test_json_node_budget_refuses_before_parsing(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("a body over the node budget must not be parsed")
    monkeypatch.setattr(api_route, "parse_json", boom)
    c = _secured(max_body_bytes=30 * MB)
    r = c.post("/api/forecast/dataset", content=BOMB, headers={"Content-Type": "application/json", **auth(make_token())})
    assert r.status_code == 413 and "too many items" in r.json()["detail"]


def test_json_is_parsed_off_the_event_loop(monkeypatch):
    threads: list[str] = []
    real = _json.loads

    def spy(body, *a, **k):
        threads.append(threading.current_thread().name)
        return real(body, *a, **k)
    monkeypatch.setattr(api_route, "parse_json", spy)
    c = _secured()
    r = c.post("/api/staffing/interval", json={"calls": 100, "aht_seconds": 180, "interval_minutes": 30},
               headers=auth(make_token()))
    assert r.status_code == 200, r.text
    assert threads and all(t != "MainThread" and "asyncio" not in t.lower() for t in threads), threads


def test_invalid_json_is_a_plain_422():
    c = _secured()
    r = c.post("/api/staffing/interval", content=b'{"calls": 1,', headers={"Content-Type": "application/json", **auth(make_token())})
    assert r.status_code == 422


def test_small_routes_take_at_most_1_mb():
    c = _secured(max_body_bytes=30 * MB)
    h = {"Content-Type": "application/json", **auth(make_token(roles=("capacity.admin",)))}
    big = b'{"key": "' + b"x" * (2 * MB) + b'"}'
    assert c.post("/api/alerts/snooze", content=big, headers=h).status_code == 413
    # An upload route still takes a large body (it fails later for other reasons, not size).
    assert c.post("/api/forecast/dataset", content=big, headers=h).status_code != 413


def test_every_route_reads_json_through_the_guard():
    app = _secured().app

    def routes(rs):
        for r in rs:
            orig = getattr(r, "original_router", None)
            yield from (routes(orig.routes) if orig is not None else [r])
    body_routes = [r for r in routes(app.routes) if isinstance(r, APIRoute) and r.body_field is not None]
    assert body_routes and all(isinstance(r, GuardedRoute) for r in body_routes), \
        [r.path for r in body_routes if not isinstance(r, GuardedRoute)]
    paths = {r.path for r in body_routes}
    assert SMALL_BODY_PATHS <= paths, sorted(SMALL_BODY_PATHS - paths)   # no stale entries


# ---------------------------------------------------------------------------- RA7-6: per-address limit

def test_address_limit_does_not_block_signed_in_users():
    """Behind a load balancer or NAT everyone shares one address: signed-in users have their
    own limit; the per-address one is for requests that fail to sign in."""
    c = _secured(rate_limit_per_minute=5, rate_limit_per_user_per_minute=1000)
    codes = [c.get("/api/me", headers=auth(make_token(sub=f"user-{i}"))).status_code for i in range(20)]
    assert codes == [200] * 20
    unsigned = [c.get("/api/me").status_code for _ in range(7)]
    assert unsigned[:5] == [401] * 5 and set(unsigned[5:]) == {429}
    # Signed-in users are still served after the unsigned flood used up the address's budget.
    assert c.get("/api/me", headers=auth(make_token(sub="late"))).status_code == 200


def test_signed_in_traffic_from_one_address_has_a_backstop():
    c = _secured(rate_limit_per_minute=2, rate_limit_per_user_per_minute=1000)
    codes = [c.get("/api/me", headers=auth(make_token(sub=f"u{i}"))).status_code for i in range(22)]
    assert codes[:20] == [200] * 20 and set(codes[20:]) == {429}      # 10 x the per-address limit
