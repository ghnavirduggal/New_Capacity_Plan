"""Round 11 security fixes: RA11-9 (whole shift schedule sent to any viewer), RA11-4
(business-area isolation depended on the exact header "Business Area"), RA11-5 / RA11-2
(one caller held every thread, connection and calculation slot)."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.calc import cache, engine
from app.security import InFlight
from tests.test_api_db import DAVE, MON, PII_PLANNER, PII_VIEWER, as_, client  # noqa: F401

ADMIN_OF_PII = as_("ada", ["capacity.admin@PiiBA"])


def _roster(ba_header="Business area"):
    return [{"BRID": "P1", "Name": "Pat Doe", "Team Manager": "Max Roe", ba_header: "PiiBA", "LOB": "Voice", MON: "09:00-17:00"},
            {"BRID": "O1", "Name": "Oli Doe", "Team Manager": "Max Roe", ba_header: "OtherBA", "LOB": "Voice", MON: "09:00-17:00"},
            {"BRID": "S1", "Name": "Sam Doe", "Team Manager": "Max Roe", ba_header: "SecretBA", "LOB": "Voice", MON: "09:00-17:00"}]


@pytest.mark.parametrize("header", ["Business area", "BUSINESS AREA", "business_area", " Business  Area "])
def test_any_spelling_of_the_business_area_header_isolates_rows(client, header):  # noqa: F811
    assert client.post("/api/forecast/roster", headers=DAVE, json={"wide": _roster(header)}).status_code == 200
    r = client.get("/api/forecast/roster", headers=PII_VIEWER).json()
    assert [x["Business Area"] for x in r["wide"]] == ["PiiBA"] and r["wide"][0]["Name"] == ""
    r = client.get("/api/forecast/roster", headers=PII_PLANNER).json()
    names = {x["Business Area"]: x["Name"] for x in r["wide"]}
    assert names == {"PiiBA": "Pat Doe", "OtherBA": ""}            # SecretBA never; OtherBA masked
    hc = [{"BRID": "P1", "Full Name": "Pat Doe", "journey": "PiiBA"},       # headcount: "Journey", any case
          {"BRID": "S1", "Full Name": "Sam Doe", "JOURNEY": "SecretBA"}]
    assert client.post("/api/forecast/headcount", headers=DAVE, json={"rows": hc}).status_code == 200
    r = client.get("/api/forecast/headcount", headers=PII_PLANNER).json()
    assert [x["Full Name"] for x in r["rows"]] == ["Pat Doe"]
    assert r["total"] == 1                                         # counts only the rows this person may see (B13-10)


def test_a_blank_spelling_does_not_hide_a_filled_one():
    """Review on #121: the first spelling won even when blank, so the row was untagged."""
    from app.access import row_ba
    assert row_ba({"Business Area": "", "business_area": "Retail"}, ("Business Area", "business_area")) == "Retail"
    assert row_ba({"business area": " ", "BUSINESS AREA": "Cards"}, ("Business Area",)) == "Cards"


def test_the_long_form_is_built_whatever_the_header_spelling(client):  # noqa: F811
    from app import domain
    long = domain.roster_wide_to_long(_roster("BUSINESS AREA"))
    assert {x["Business Area"] for x in long} == {"PiiBA", "OtherBA", "SecretBA"}


def test_roster_get_sends_a_page_of_the_wide_form_only(client):  # noqa: F811
    wide = [{"BRID": f"P{i}", "Name": f"N{i}", "Business Area": "PiiBA", MON: "09:00-17:00"} for i in range(120)]
    assert client.post("/api/forecast/roster", headers=DAVE, json={"wide": wide}).status_code == 200
    r = client.get("/api/forecast/roster", headers=PII_VIEWER).json()
    assert "long" not in r and len(r["wide"]) == 50 and r["total"] == 120
    assert len(client.get("/api/forecast/roster?rows=500", headers=PII_VIEWER).json()["wide"]) == 120


def test_untagged_personal_rows_are_for_tenant_admins_only(client):  # noqa: F811
    """Since the business-area rule (after round 11) such a row is refused at upload, so it is
    never stored; the read-side rule (tenant admins only) still covers rows stored before."""
    wide = [{"BRID": "U1", "Name": "Una Doe", "Business Area": "", MON: "09:00-17:00"}]
    r = client.post("/api/forecast/roster", headers=DAVE, json={"wide": wide})
    assert r.status_code == 422, r.text[:300]
    assert "Una" not in r.text                                        # the refusal names rows, not people


def test_untagged_rows_stored_before_the_rule_stay_hidden(client, monkeypatch):  # noqa: F811
    """Review on #131: the read-side rule (tenant admins only) for rows stored before uploads
    refused them."""
    from app.routers import data
    stored = [{"BRID": "U1", "Name": "Una Doe", "Business Area": "", MON: "09:00-17:00"}]
    monkeypatch.setattr(data, "ds_get", lambda db, kind, scope="global": stored if kind == "roster_wide" else [])
    for who in (PII_PLANNER, ADMIN_OF_PII):                       # planners, and admins of one area
        row = client.get("/api/forecast/roster", headers=who).json()["wide"][0]
        assert row["Name"] == "" and "Una" not in json.dumps(row)
    assert client.get("/api/forecast/roster", headers=DAVE).json()["wide"][0]["Name"] == "Una Doe"


# ---------------------------------------------------------------------------- RA11-5 / RA11-2

def test_in_flight_limits_per_user_and_tenant():
    f = InFlight(per_user=2, per_tenant=3)
    assert f.enter("t", "t|a") and f.enter("t", "t|a")
    assert not f.enter("t", "t|a")                                  # a's own limit
    assert f.enter("t", "t|b")
    assert not f.enter("t", "t|c")                                  # the tenant's limit
    assert f.enter("u", "u|z")                                      # another tenant is not affected
    f.leave("t", "t|a")
    assert f.enter("t", "t|c")
    for t, u in (("t", "t|a"), ("t", "t|b"), ("t", "t|c"), ("u", "u|z")):
        f.leave(t, u)
    assert not f.users and not f.tenants


def test_in_flight_limit_refuses_before_the_route_runs(client, monkeypatch):  # noqa: F811
    from app.security import AuthGateMiddleware
    client.get("/api/health")                         # builds the middleware stack
    gate = client.app.middleware_stack
    while gate is not None and not isinstance(gate, AuthGateMiddleware):
        gate = getattr(gate, "app", None)
    assert gate is not None
    monkeypatch.setattr(gate, "inflight", InFlight(per_user=1, per_tenant=0))
    gate.inflight.enter("org-a", f"org-a|{_user_key(PII_VIEWER)}")    # one request already in progress
    r = client.get("/api/forecast/roster", headers=PII_VIEWER)
    assert r.status_code == 429 and r.headers.get("Retry-After")
    assert client.get("/api/forecast/roster", headers=PII_PLANNER).status_code == 200   # another user


def _user_key(headers):
    import jwt as _jwt
    from app.security import user_key
    claims = _jwt.decode(headers["Authorization"].split()[1], options={"verify_signature": False})

    class P:
        issuer, subject, tenant_key = claims["iss"], claims["sub"], claims["tid"]
    return user_key(P)


def test_a_freed_slot_goes_to_the_tenant_with_fewest_running(monkeypatch):
    cache.clear()
    monkeypatch.setattr(cache, "_fair", cache._FairSlots(1))
    monkeypatch.setattr(cache, "_active", cache.Counter())
    monkeypatch.setattr(cache, "fingerprint", lambda inputs: None)
    monkeypatch.setattr(cache, "WAIT_SECONDS", 5)
    order: list[str] = []
    gate = threading.Event()
    callers = threading.local()

    def compute(inputs, **k):
        order.append(inputs)
        if inputs == "A1":
            gate.wait(5)
        return {}
    monkeypatch.setattr(engine, "compute", compute)
    monkeypatch.setattr(cache, "_caller", lambda: getattr(callers, "who", None))

    def run(name, who):
        callers.who = who
        return cache.cached_compute(name)
    with ThreadPoolExecutor(3) as ex:
        a1 = ex.submit(run, "A1", "ta|i|alice")
        time.sleep(0.2)
        a2 = ex.submit(run, "A2", "ta|i|alice")                     # waits first
        time.sleep(0.2)
        b1 = ex.submit(run, "B1", "tb|i|bob")                       # another tenant, waits second
        time.sleep(0.2)
        gate.set()
        for f in (a1, a2, b1):
            f.result()
    assert order == ["A1", "B1", "A2"], order                      # tenant B is not queued behind A
    assert not cache._fair.waiters and cache._fair.free == 1
