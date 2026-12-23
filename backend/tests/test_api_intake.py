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



@pytest.fixture(autouse=True)
def _one_limiter_window(monkeypatch):
    """The limits count fixed one-minute windows: a test whose requests straddle a minute boundary
    saw the count reset (CI on #125: the second of two requests got 200, not 429). The limiter's
    clock is pinned mid-minute; nothing else in app.security reads the wall clock."""
    import time as _time
    from types import SimpleNamespace
    from app import security
    monkeypatch.setattr(security, "time", SimpleNamespace(time=lambda: 1_800_000_030.0, perf_counter=_time.perf_counter))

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


# ---------------------------------------------------------------------------- Round 8: RA8-1, RA8-2, RA8-3, RA8-7

def _no_parse(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("this body must not be parsed")
    monkeypatch.setattr(api_route, "parse_json", boom)


def test_scalar_flood_is_refused_before_parsing(monkeypatch):
    """25 MB of short strings counted as 2 nodes and parsed into ~300 MB (RA8-2): values count now."""
    monkeypatch.setattr(api_route, "JSON_VALUE_BUDGET", 10_000)
    _no_parse(monkeypatch)
    c = _secured(max_body_bytes=30 * MB)
    body = b"[" + b'"ab",' * 20_000 + b'"ab"]'
    r = c.post("/api/forecast/dataset", content=body, headers={"Content-Type": "application/json", **auth(make_token())})
    assert r.status_code == 413


def test_routes_default_to_2_mb():
    """Only data uploads take 25 MB; a report or compute route takes at most 2 MB (RA8-2)."""
    c = _secured(max_body_bytes=30 * MB)
    h = {"Content-Type": "application/json", **auth(make_token(roles=("capacity.admin",)))}
    big = b'{"plan_id": 1, "pad": "' + b"x" * (3 * MB) + b'"}'
    assert c.post("/api/planning/plan/pdf", content=big, headers=h).status_code == 413
    assert c.post("/api/ops/hub", content=big, headers=h).status_code == 413
    assert c.post("/api/forecast/dataset", content=big, headers=h).status_code != 413


def test_every_large_route_exists_and_is_a_data_upload():
    app = _secured().app

    def routes(rs):
        for r in rs:
            orig = getattr(r, "original_router", None)
            yield from (routes(orig.routes) if orig is not None else [r])
    # A route that reads its raw body (the API-key push: CSV, xlsx or JSON) counts as an upload too.
    paths = {r.path for r in routes(app.routes) if isinstance(r, APIRoute)
             and (r.body_field is not None or r.path == "/api/feeds/push/{kind}")}
    assert api_route.LARGE_BODY_PATHS <= paths, sorted(api_route.LARGE_BODY_PATHS - paths)
    assert not (api_route.LARGE_BODY_PATHS & SMALL_BODY_PATHS)


def test_large_bodies_hold_a_slot(monkeypatch):
    """At most LARGE_BODY_SLOTS large bodies at once, one per caller: then 503 / 429 (RA8-2)."""
    slots = api_route._Slots()
    monkeypatch.setattr(api_route, "LARGE_BODY_SLOTS", 2)
    slots.take("a")
    with pytest.raises(Exception) as same:
        slots.take("a")
    assert same.value.status_code == 429
    slots.take("b")
    with pytest.raises(Exception) as full:
        slots.take("c")
    assert full.value.status_code == 503 and full.value.headers["Retry-After"]
    slots.give("a")
    slots.take("c")


def test_a_large_body_releases_its_slot(monkeypatch):
    c = _secured(max_body_bytes=30 * MB)
    h = {"Content-Type": "application/json", **auth(make_token())}
    big = b"[" + b'{"a": 1},' * 150_000 + b'{"a": 1}]'          # ~1.4 MB: over the slot threshold
    for _ in range(api_route.LARGE_BODY_SLOTS + 2):
        r = c.post("/api/forecast/dataset", content=big, headers=h)   # no database here: 503 from the route itself
        assert "large upload" not in r.text, r.text
    assert api_route.large_bodies._count == 0


def test_realistic_upload_is_accepted():
    """A real 200,000-row upload (MAX_ROWS) of 8 fields fits the value budget."""
    row = b'{"date":"2027-01-04","interval":"09:00","volume":12.5,"aht":300,"channel":"Voice","ba":"Retail","sba":"Cards","site":"Leeds"}'
    body = b"[" + b",".join([row] * 200_000) + b"]"
    assert api_route.json_values(body) <= api_route.JSON_VALUE_BUDGET
    assert api_route.json_nodes(body) <= api_route.JSON_NODE_BUDGET


@pytest.mark.parametrize("depth", [1_000, 100_000])
def test_deep_nesting_is_a_422_not_a_500(depth):
    c = _secured()
    r = c.post("/api/staffing/interval", content=b"[" * depth + b"]" * depth,
               headers={"Content-Type": "application/json", **auth(make_token())})
    assert r.status_code == 422, r.status_code


def test_push_json_goes_through_the_intake_guard(monkeypatch):
    """The API-key push route and JSON files meet the same budget and depth rules (RA8-3, RA8-7)."""
    from app import fileparse
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as deep:
        fileparse.parse_table(b"[" * 100_000 + b"]" * 100_000, "json")
    assert deep.value.status_code == 422
    monkeypatch.setattr(api_route, "JSON_VALUE_BUDGET", 100)
    with pytest.raises(HTTPException) as many:
        fileparse.parse_table(b"[" + b"1," * 200 + b"1]", "json")
    assert many.value.status_code == 413
    import asyncio
    with pytest.raises(HTTPException) as pushed:
        asyncio.run(api_route.read_json(b"[" + b"1," * 200 + b"1]"))
    assert pushed.value.status_code == 413


def test_one_user_flooding_does_not_lock_out_the_address():
    """RA8-1: requests the user's own limit refuses no longer count against the shared address."""
    c = _secured(rate_limit_per_minute=2, rate_limit_per_user_per_minute=3)
    flood = [c.get("/api/me", headers=auth(make_token(sub="flooder"))).status_code for _ in range(60)]
    assert flood[:3] == [200] * 3 and set(flood[3:]) == {429}
    assert c.get("/api/me", headers=auth(make_token(sub="colleague"))).status_code == 200


def test_the_address_ceiling_is_per_tenant():
    c = _secured(rate_limit_per_minute=1, rate_limit_per_user_per_minute=1000, tenant_claim="tid")
    a = [c.get("/api/me", headers=auth(make_token(sub=f"a{i}", tid="org-a"))).status_code for i in range(12)]
    assert a[:10] == [200] * 10 and set(a[10:]) == {429}
    # Tenant A filling its ceiling does not lock out tenant B at the same address.
    assert c.get("/api/me", headers=auth(make_token(sub="b0", tid="org-b"))).status_code != 429


def test_token_without_a_role_is_refused_at_the_gate(monkeypatch):
    """A directory user not given this application: 403 before the body, and limited like unsigned."""
    _no_parse(monkeypatch)
    c = _secured(rate_limit_per_minute=3, rate_limit_per_user_per_minute=1000)
    h = {"Content-Type": "application/json", **auth(make_token(roles=()))}
    codes = [c.post("/api/staffing/interval", content=b'{"calls": 1}', headers=h).status_code for _ in range(5)]
    assert codes[:3] == [403] * 3 and set(codes[3:]) == {429}
    assert c.get("/api/me", headers=auth(make_token(sub="real-user"))).status_code == 200


def test_every_gated_route_meets_the_users_own_limit():
    """The rules route had no per-user limit (no require_role): the gate now counts every route."""
    c = _secured(rate_limit_per_user_per_minute=1)
    h = auth(make_token(roles=("capacity.admin",)))
    assert c.get("/api/forecast/settings/rules", headers=h).status_code == 200
    assert c.get("/api/forecast/settings/rules", headers=h).status_code == 429


def test_push_holds_its_slot_while_it_loads_the_rows(monkeypatch):
    """The API-key push route keeps its large-body slot until the rows are loaded (review on #93):
    the slot is still held when feeds.push runs, a second large push by the same key meanwhile
    is refused, and the slot is free again afterwards."""
    from fastapi import HTTPException
    from app import feeds
    from app.routers import integrations
    monkeypatch.setattr(integrations, "_key_auth", lambda _req: (9, {"name": "etl", "kinds": ["volume_actual"],
                                                                      "business_areas": ["*"], "tenant_key": "default"}))
    monkeypatch.setattr(integrations.ingest, "check_allowed", lambda *a, **k: None)
    monkeypatch.setattr(integrations.ingest, "clean_scope", lambda kind, scope: scope)
    seen = {}

    def fake_push(_pool, _principal, _key, _kind, _scope, rows, _options):
        seen["held_while_loading"] = "apikey:9" in api_route.large_bodies._busy
        with pytest.raises(HTTPException) as again:
            api_route.large_bodies.take("apikey:9")
        seen["second_push"] = again.value.status_code
        return {"status": "ok", "errors": [], "rows": len(rows)}
    monkeypatch.setattr(feeds, "push", fake_push)
    c = _secured(max_body_bytes=30 * MB)
    rows = b",".join([b'{"date":"2027-01-04","volume":1}'] * 40_000)
    body = b'{"scope":{"business_area":"Retail"},"rows":[' + rows + b"]}"
    assert len(body) > api_route.LARGE_BODY_THRESHOLD
    r = c.post("/api/feeds/push/volume_actual", content=body, headers={"Content-Type": "application/json", "X-API-Key": "x"})
    assert r.status_code == 200, r.text
    assert seen == {"held_while_loading": True, "second_push": 429}
    assert "apikey:9" not in api_route.large_bodies._busy


@pytest.mark.parametrize("path, body", [
    ("/api/staffing/sample", {"start_date": "2027-01-04", "weekly_calls": 1e8}),
    ("/api/staffing/interval", {"calls": 100, "aht_seconds": "Infinity"}),
    ("/api/staffing/interval", {"calls": 1e300, "aht_seconds": 300}),
    ("/api/staffing/plan", {"intervals": [{"start": "2027-01-04T09:00:00", "calls": "NaN"}]}),
])
def test_staffing_extreme_inputs_are_422(path, body):
    """RC9-7: 1e8 calls a week or an infinite AHT/call count gave a 500 with a traceback."""
    c = _secured()
    r = c.post(path, json=body, headers=auth(make_token()))
    assert r.status_code == 422, (path, r.status_code, r.text[:200])


def test_analysis_never_takes_the_grids_share(monkeypatch):
    """RC9-4: with a Monte Carlo and a Risk Band running for one caller, the grid's calculation
    was refused (429) and waited ~13 s. Analyses have their own lane of one."""
    from app.calc import cache
    monkeypatch.setattr(cache, "_caller", lambda: "alice")
    running = cache._admitted()
    with cache.analysis_lane():
        running.__enter__()                               # an analysis holds its lane...
    try:
        with cache._admitted(), cache._admitted():        # ...and the grid's full share is still free
            pass
        with pytest.raises(cache.TooMany), cache.analysis_lane(), cache._admitted():
            pass                                          # a second analysis waits its turn
    finally:
        running.__exit__(None, None, None)
    assert not cache._active
