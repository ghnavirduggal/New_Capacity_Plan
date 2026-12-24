"""Deflection initiatives through the API and the database (RLS as the runtime role).

Initiatives are business-area data: viewers (and recruiters) of the business area read
them, planners there write them, nobody else sees them. The plan of record uses them; a
personal what-if dial tests other targets; costs saved only for planners/admins.
"""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

psycopg = pytest.importorskip("psycopg")

TID = "org-b"
ADMIN = as_("defl-admin", ["capacity.admin"], tid=TID)
PLANNER = as_("defl-planner", ["capacity.planner@DeflBA"], tid=TID)
OTHER_PLANNER = as_("defl-other", ["capacity.planner@ElseBA"], tid=TID)
VIEWER = as_("defl-viewer", ["capacity.viewer@DeflBA"], tid=TID)
RECRUITER = as_("defl-hr", ["capacity.recruiter@DeflBA"], tid=TID)
OUTSIDER = as_("defl-outsider", ["capacity.viewer@ElseBA"], tid=TID)
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday()) + dt.timedelta(weeks=1)
END = MON + dt.timedelta(weeks=7)
WEEKS = [(MON + dt.timedelta(weeks=k)).isoformat() for k in range(8)]
BOT = {"name": "Chatbot phase 1", "business_area": "DeflBA", "sub_business_area": "Cards", "channel": "Voice",
       "start_date": MON.isoformat(), "target_pct": 20, "ramp_weeks": 0, "ramp_shape": "linear",
       "shift_channel": "Chat", "shift_pct": 30, "note": "Balance enquiries"}


def _plan(c, channel, name):
    body = {"business_area": "DeflBA", "sub_business_area": "Cards", "channels": [channel], "plan_name": name,
            "plan_type": "Volume Based", "start_week": MON.isoformat(), "end_week": END.isoformat(), "location": "UK",
            "site": "Leeds", "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "confirm_demote": True}
    r = c.post("/api/planning/plan", json=body, headers=ADMIN)
    assert r.status_code == 200, r.text
    return r.json()["id"]


@pytest.fixture(scope="module")
def plans(client):  # noqa: F811
    for kind, vol, aht in (("voice_forecast", 10000, 300), ("chat_forecast", 2000, 600)):
        ch = "Voice" if kind.startswith("voice") else "Chat"
        r = client.post("/api/uploads/timeseries", headers=PLANNER, json={
            "kind": kind, "scope_key": f"DeflBA|Cards|{ch}", "mode": "replace",
            "rows": [{"week": w, "volume": vol, "aht_sec": aht} for w in WEEKS]})
        assert r.status_code == 200, r.text
    ok = client.post("/api/cost/settings", headers=ADMIN, json={
        "scope": {"scope_type": "global"}, "effective_date": "2020-01-06",
        "settings": {"annual_cost_per_fte": 36400, "reporting_currency": "GBP"}})
    assert ok.status_code == 200, ok.text
    return {"voice": _plan(client, "Voice", "Voice plan"), "chat": _plan(client, "Chat", "Chat plan")}


def compute(c, pid, headers=PLANNER, **kw):
    r = c.post("/api/planning/plan/detail/compute", headers=headers, json={"plan_id": pid, "grain": "week", **kw})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def row(data, metric, table="upper"):
    rows = data["upper"] if table == "upper" else data["tables"][table]
    return next((r for r in rows if r["metric"] == metric), None)


def test_initiatives_permissions_and_plan_numbers(client, plans):  # noqa: F811
    before_voice = compute(client, plans["voice"])
    assert row(before_voice, "FTE Saved by Deflection") is None            # nothing configured: no new rows
    # Who may write: planners of the business area only.
    for who in (VIEWER, RECRUITER, OTHER_PLANNER, OUTSIDER):
        assert client.post("/api/deflection/initiatives", headers=who, json={"initiative": BOT}).status_code == 403
    bad = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**BOT, "target_pct": 140, "channel": "Fax"}})
    assert bad.status_code == 422 and "Target deflection %" in bad.text and "Channel" in bad.text
    r = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": BOT})
    assert r.status_code == 200, r.text
    iid = r.json()["initiative"]["id"]
    # Who may read: the business area's viewers and recruiters; not other business areas.
    for who in (VIEWER, RECRUITER, PLANNER, ADMIN):
        got = client.get("/api/deflection/initiatives", headers=who).json()
        assert [i["id"] for i in got["initiatives"]] == [iid]
        assert got["initiatives"][0]["can_edit"] is (who in (PLANNER, ADMIN))
    for who in (OUTSIDER, OTHER_PLANNER):
        assert client.get("/api/deflection/initiatives", headers=who).json()["initiatives"] == []

    # Plan of record: 20% of 10,000 calls from the first week.
    voice = compute(client, plans["voice"])
    w = WEEKS[2]
    assert row(voice, "Deflected Volume (#)", "fw")[w] == pytest.approx(2000)
    saved = row(voice, "FTE Saved by Deflection")[w]
    # Weekly volume is sized with the queue model per day (RB5-7): removing a fifth of the calls
    # saves a little less than a fifth of the FTE (economies of scale), so below workload ÷ occupancy.
    assert 0 < saved < 2000 * 300 / 3600 / 0.85 / 0.7 / 40
    req0 = row(before_voice, "FTE Required @ Forecast Volume")[w]
    assert row(voice, "FTE Required @ Forecast Volume")[w] == pytest.approx(req0 - saved, abs=0.02)
    # Channel shift into the chat plan: 30% of 2,000 = 600 chats.
    chat = compute(client, plans["chat"])
    assert row(chat, "Channel Shift In (#)", "fw")[w] == pytest.approx(600)
    assert row(chat, "FTE Saved by Deflection")[w] < 0
    # Costs: planners see "Cost Saved by Deflection"; viewers get the FTE rows but no cost.
    assert any(r["metric"] == "Cost Saved by Deflection" for r in voice["cost"]["rows"])
    v = compute(client, plans["voice"], VIEWER, persist=False)
    assert "cost" not in v and row(v, "FTE Saved by Deflection")[w] == pytest.approx(saved)

    # Summary card.
    card = client.get("/api/planning/plan/deflection", headers=PLANNER, params={"plan_id": plans["voice"]}).json()
    assert card["active"] and card["avg_fte_saved"] > 0 and card["cost_saved"] > 0
    assert card["initiatives"][0]["name"] == "Chatbot phase 1"
    vcard = client.get("/api/planning/plan/deflection", headers=VIEWER, params={"plan_id": plans["voice"]}).json()
    assert "cost_saved" not in vcard and vcard["avg_fte_saved"] == card["avg_fte_saved"]
    assert client.get("/api/planning/plan/deflection", headers=OUTSIDER, params={"plan_id": plans["voice"]}).status_code == 404

    # Personal what-if dial: "what if the bot only reaches 10%" (viewers may use it too).
    wf = compute(client, plans["voice"], VIEWER, whatif={"deflection_delta": -10}, persist=False)
    assert row(wf, "Deflected Volume (#)", "fw")[w] == pytest.approx(1000)
    assert row(compute(client, plans["voice"]), "Deflected Volume (#)", "fw")[w] == pytest.approx(2000)  # record unchanged

    # Scenario carrying the dial; compare shows the FTE saved per scenario.
    sc = client.post("/api/planning/plan/scenarios", headers=PLANNER,
                     json={"plan_id": plans["voice"], "name": "Bot at 10%", "overrides": {"deflection_delta": -10}})
    assert sc.status_code == 200 and sc.json()["scenarios"][-1]["overrides"] == {"deflection_delta": -10.0}
    cmp_ = client.post("/api/planning/plan/scenarios/compare", headers=PLANNER, json={"plan_id": plans["voice"]}).json()
    by = {c["name"]: c["summary"] for c in cmp_["columns"]}
    assert by["Bot at 10%"]["avg_fte_saved"] < by["Baseline"]["avg_fte_saved"]

    # Roll-up of the sub business area nets the chat plan's added work against the saving.
    roll = client.post("/api/planning/plan/rollup-view", headers=PLANNER,
                       json={"plan_id": plans["voice"], "level": "sba", "grain": "week"}).json()["data"]
    net = next(r for r in roll["upper"] if r["metric"] == "FTE Saved by Deflection")[w]
    assert net == pytest.approx(saved + row(chat, "FTE Saved by Deflection")[w], abs=0.02)
    hier = client.post("/api/planning/rollup/hierarchy", headers=PLANNER,
                       json={"dimension": "business", "path": {"ba": "DeflBA"}}).json()
    assert "fte_saved_by_deflection" in hier["series"]

    # Delete: planners only.
    assert client.post("/api/deflection/initiatives/delete", headers=VIEWER, json={"id": iid}).status_code in (403, 404)
    assert client.post("/api/deflection/initiatives/delete", headers=PLANNER, json={"id": iid}).status_code == 200
    after = compute(client, plans["voice"])
    assert row(after, "FTE Saved by Deflection") is None
    assert row(after, "FTE Required @ Forecast Volume") == row(before_voice, "FTE Required @ Forecast Volume")


def test_drift_attributes_initiative_and_approval_untouched(client, plans):  # noqa: F811
    pid = plans["voice"]
    b = client.post("/api/planning/plan/baselines", headers=PLANNER, json={"plan_id": pid, "name": "Before bot"})
    assert b.status_code == 200, b.text
    bid = b.json()["baseline"]["id"]
    r = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**BOT, "shift_channel": ""}})
    iid = r.json()["initiative"]["id"]
    d = client.post("/api/planning/plan/drift", headers=VIEWER, json={"plan_id": pid, "baseline_id": bid, "grain": "week"})
    assert d.status_code == 200, d.text
    drivers = {x["key"]: x for x in d.json()["drivers"]}
    assert drivers["deflection"]["label"] == "Deflection"
    assert drivers["deflection"]["avg_d_req"] < -0.5
    assert all(abs(x["avg_d_req"] or 0) < 0.05 for k, x in drivers.items() if k not in ("deflection", "time"))
    # Initiatives are reference data (like Settings): the plan's approval state is untouched.
    st = client.get("/api/planning/plan/approval", headers=PLANNER, params={"plan_id": pid}).json()
    assert client.post("/api/deflection/initiatives", headers=PLANNER,
                       json={"initiative": {**BOT, "id": iid, "target_pct": 25, "shift_channel": ""}}).status_code == 200
    assert client.get("/api/planning/plan/approval", headers=PLANNER, params={"plan_id": pid}).json()["status"] == st["status"]
    assert client.post("/api/deflection/initiatives/delete", headers=PLANNER, json={"id": iid}).status_code == 200


def test_preview_curve(client):  # noqa: F811
    r = client.post("/api/deflection/preview", headers=VIEWER, json={"initiative": {
        "channel": "Voice", "start_date": "2030-04-01", "target_pct": 15, "ramp_weeks": 8}, "volume": 10000})
    assert r.status_code == 200, r.text
    pts = {p["week"]: p for p in r.json()["points"]}
    assert pts["2030-03-25"]["pct"] == 0
    assert pts["2030-04-01"]["deflected"] == pytest.approx(300 * 10 / 56, abs=0.01)
    assert pts["2030-05-27"]["pct"] == pytest.approx(15)
    assert len(pts) == 15 and max(pts) == "2030-07-01"      # the week before the start, then ramp + 6 weeks
    assert client.post("/api/deflection/preview", headers=VIEWER, json={"initiative": {"channel": "Voice"}}).status_code == 422



@pytest.mark.parametrize("start", ["9999-12-27", "0001-01-01"])
def test_preview_far_dates_are_a_422_not_a_500(client, start):  # noqa: F811
    # R4-10
    r = client.post("/api/deflection/preview", headers=VIEWER, json={"initiative": {
        "channel": "Voice", "start_date": start, "target_pct": 10, "ramp_weeks": 4}})
    assert r.status_code == 422 and "Start date must be between" in r.json()["detail"]
    r = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**BOT, "start_date": start}})
    assert r.status_code == 422


def test_concurrent_saves_keep_both_and_stale_edits_get_409(client, plans):  # noqa: F811
    # R4-13: two planners save different initiatives at the same moment: both are kept
    # (the list is read and written under a lock), and an edit made on an out-of-date copy
    # is refused with 409.
    import threading

    names = [f"Parallel {k}" for k in range(4)]
    codes = []

    def save(n):
        r = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**BOT, "name": n}})
        codes.append(r.status_code)

    threads = [threading.Thread(target=save, args=(n,)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == [200] * 4
    listed = client.get("/api/deflection/initiatives", headers=PLANNER, params={"business_area": "DeflBA"}).json()["initiatives"]
    mine = {i["name"]: i for i in listed if i["name"] in names}
    assert set(mine) == set(names)
    first = mine[names[0]]
    assert first["version"]
    ok = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**first, "target_pct": 25}})
    assert ok.status_code == 200
    stale = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**first, "target_pct": 30}})
    assert stale.status_code == 409 and "changed by someone else" in stale.json()["detail"]
    r = client.post("/api/deflection/initiatives/delete", headers=PLANNER, json={"id": first["id"], "version": first["version"]})
    assert r.status_code == 409
    for i in mine.values():
        assert client.post("/api/deflection/initiatives/delete", headers=PLANNER, json={"id": i["id"]}).status_code == 200


def test_editing_a_deleted_initiative_does_not_bring_it_back(client, plans):  # noqa: F811
    r = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**BOT, "name": "Gone soon"}})
    assert r.status_code == 200, r.text
    init = r.json()["initiative"]
    assert client.post("/api/deflection/initiatives/delete", headers=PLANNER, json={"id": init["id"]}).status_code == 200
    r = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**init, "target_pct": 30}})
    assert r.status_code == 409 and "deleted or moved" in r.text
    listed = client.get("/api/deflection/initiatives", headers=PLANNER, params={"business_area": "DeflBA"}).json()["initiatives"]
    assert init["id"] not in {i["id"] for i in listed}


def test_initiatives_show_in_the_history_of_the_plans_they_feed(client, plans):  # noqa: F811
    for name, sba in (("History bot", "Cards"), ("Loans bot", "Loans"), ("What-if area bot, no what-if", "")):
        r = client.post("/api/deflection/initiatives", headers=PLANNER, json={"initiative": {**BOT, "name": name, "sub_business_area": sba}})
        assert r.status_code == 200, r.text
        assert client.post("/api/deflection/initiatives/delete", headers=PLANNER, json={"id": r.json()["initiative"]["id"]}).status_code == 200
    h = client.get("/api/planning/plan/history", headers=VIEWER, params={"plan_id": plans["voice"], "type": "data"})
    assert h.status_code == 200, h.text
    seen = {e["summary"]: e["details"] for e in h.json()["entries"]}
    for name in ("History bot", "What-if area bot, no what-if"):
        assert seen[f"added deflection initiative '{name}'"] == seen[f"deleted deflection initiative '{name}'"] == ["Scope: DeflBA"]
    assert not any("Loans bot" in s for s in seen)              # another sub business area: does not feed this plan
