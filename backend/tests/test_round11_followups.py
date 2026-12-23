"""Follow-ups to round 11 (late reviews on #128 and #123)."""

from __future__ import annotations

from tests.test_api_db import ALICE, MON, client, new_plan  # noqa: F401


def test_moving_a_plan_to_an_area_you_cannot_edit_is_a_clear_403(client):  # noqa: F811
    """Review on #128: RLS refused it, but as a server error after the demote had run."""
    pid = new_plan(client, ALICE, name="follow-up move").json()["id"]
    plan = client.get(f"/api/planning/plan?plan_id={pid}", headers=ALICE).json()["plan"]
    body = {**plan, "id": pid, "plan_id": pid, "business_area": "Cards", "channels": ["Back Office"], "confirm_demote": True}
    r = client.post("/api/planning/plan", json=body, headers=ALICE)
    assert r.status_code == 403, (r.status_code, r.text[:300])
    assert client.get(f"/api/planning/plan?plan_id={pid}", headers=ALICE).json()["plan"]["business_area"] == "Retail"


def test_a_roster_long_form_is_built_from_the_checked_schedule(client, monkeypatch):  # noqa: F811
    """Review on #123: a long form sent by the browser was stored without the date-order check."""
    from app.routers import data
    from tests.test_api_db import DAVE
    stored = {}
    real = data.ds_put
    monkeypatch.setattr(data, "ds_put", lambda db, kind, key, rows, *a, **k: stored.__setitem__(kind, rows) or real(db, kind, key, rows, *a, **k))
    wide = [{"BRID": "A1", "Business Area": "Retail", "01/13/2030": "09:00-17:00"}]          # a month-first file
    long = [{"brid": "A1", "date": "2030-01-01", "shift": "09:00-17:00"}]                    # a wrong long form
    r = client.post("/api/forecast/roster", json={"wide": wide, "long": long}, headers=DAVE)
    assert r.status_code == 200, r.text[:300]
    dates = {str(x.get("date"))[:10] for x in stored["roster_long"]}
    assert dates == {"2030-01-13"}, stored["roster_long"]
