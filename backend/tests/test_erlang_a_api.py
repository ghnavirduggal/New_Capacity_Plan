"""Erlang A settings through the API (real PostgreSQL + RLS): validation, roles, and the
plan picking them up (effective-dated, channel-scoped) with the new rows."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import ALICE, BOB, DAVE, MON, client, new_plan, upper  # noqa: F401  (client is a fixture)

CARDS_VOICE = {"scope_type": "hier", "business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice",
               "site": "Glasgow"}
BASE = {"shrinkage_pct": 0.3, "interval_minutes": 30, "target_sl": 0.8, "sl_seconds": 20, "occupancy_cap_voice": 0.85}


def save(c, headers, settings, scope=CARDS_VOICE, eff="2020-01-06"):
    return c.post("/api/forecast/settings", headers=headers, json={"scope": scope, "settings": settings, "effective_date": eff})


@pytest.mark.parametrize("bad,reason", [
    ({"queue_model_voice": "erlang_b"}, "queue model"),
    ({"queue_model_voice": "erlang_a"}, "set the mean customer patience"),
    ({"queue_model_voice": "erlang_a", "patience_sec_voice": 0}, "patience"),
    ({"queue_model_chat": "erlang_a", "patience_sec_chat": -30}, "Chat mean customer patience"),
    ({"patience_sec_voice": "soon"}, "patience"),
    ({"queue_model_voice": "erlang_a", "patience_sec_voice": 120, "max_abandon_rate_voice": 5}, "max abandon rate"),
    ({"max_abandon_rate_chat": 0}, "max abandon rate"),
])
def test_invalid_queue_settings_are_refused_with_reasons(client, bad, reason):  # noqa: F811
    r = save(client, ALICE, {**BASE, **bad})
    assert r.status_code == 422 and reason in r.text
    r = client.post("/api/forecast/settings/supply-preview", headers=ALICE, json={"settings": bad})
    assert r.status_code == 200 and any(reason in e for e in r.json()["errors"])


def test_roles_viewer_cannot_save_tenant_wide_needs_admin(client):  # noqa: F811
    good = {**BASE, "queue_model_voice": "erlang_a", "patience_sec_voice": 120}
    assert save(client, BOB, good).status_code == 403                       # viewer
    # Global (tenant-wide) settings: tenant admins only, not a BA planner.
    assert save(client, ALICE, good, scope={"scope_type": "global"}).status_code == 403
    assert save(client, ALICE, good, scope={**CARDS_VOICE, "business_area": "Cards"}).status_code == 403  # not her BA
    assert save(client, DAVE, {"queue_model_voice": "erlang_c"}, scope={"scope_type": "global"}).status_code == 200


def test_plan_switches_to_erlang_a_from_its_effective_week(client):  # noqa: F811
    mon = dt.date.fromisoformat(MON)
    weeks = [(mon + dt.timedelta(weeks=i)).isoformat() for i in range(2)]
    pid = new_plan(client, ALICE, name="erlang a", ptype="Volume Based", channel="Voice").json()["id"]
    rows = [{"date": (mon + dt.timedelta(days=d)).isoformat(), "interval": f"{9 + k:02d}:00", "volume": 120, "aht_sec": 300}
            for d in range(12) for k in range(8)]
    r = client.post("/api/uploads/timeseries", headers=ALICE, json={
        "kind": "voice_forecast", "scope_key": "Retail|Cards|Voice|Glasgow", "rows": rows})
    assert r.status_code == 200, r.text
    assert save(client, ALICE, BASE).status_code == 200
    run = lambda: client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json()  # noqa: E731
    before = run()
    names = [x["metric"] for x in before["data"]["upper"]]
    assert "Projected Abandon %" not in names and "queue_model" not in before["data"]["meta"]
    req_c = upper(before, "FTE Required @ Forecast Volume")
    # Erlang A from the second week (effective date snaps to its Monday).
    r = save(client, ALICE, {**BASE, "queue_model_voice": "erlang_a", "patience_sec_voice": 120,
                             "max_abandon_rate_voice": 0.05}, eff=weeks[1])
    assert r.status_code == 200, r.text
    after = run()
    req_a = upper(after, "FTE Required @ Forecast Volume")
    assert req_a[weeks[0]] == pytest.approx(req_c[weeks[0]])
    assert 0 < req_a[weeks[1]] < req_c[weeks[1]]
    ab = upper(after, "Abandon % at Required")
    assert ab[weeks[0]] is None and 0 < ab[weeks[1]] <= 5.0
    assert after["data"]["meta"]["queue_model"][0]["from_week"] == weeks[1]
    # A viewer of the BA reads the same plan (read only), rows included.
    v = client.post("/api/planning/plan/detail/compute", headers=BOB, json={"plan_id": pid})
    assert v.status_code == 200 and "Abandon % at Required" in [x["metric"] for x in v.json()["data"]["upper"]]
