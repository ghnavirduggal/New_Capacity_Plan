"""The smaller faults noted in the file-by-file review, one test each."""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi import HTTPException

from app import dq, fileparse
from app.cron import Cron
from app.staffing import ForecastParseError, parse_forecast_csv
from tests.test_api_db import ALICE, DAVE, MON, client, new_plan  # noqa: F401

UTC = dt.timezone.utc


@pytest.mark.parametrize("dom", ["*", "*/1", "1-31"])
def test_a_cron_day_field_covering_every_day_does_not_widen_the_weekday(dom):
    nxt = Cron(f"0 6 {dom} * 1").next_after(dt.datetime(2026, 12, 22, 12, tzinfo=UTC))      # a Tuesday
    assert nxt == dt.datetime(2026, 12, 28, 6, tzinfo=UTC)


def test_a_repeated_heading_is_refused_by_name():
    with pytest.raises(HTTPException) as e:
        fileparse.parse_table(b"date,volume,volume\n2026-01-05,10,\n", "csv")
    assert e.value.status_code == 422 and "'volume'" in e.value.detail
    assert fileparse.parse_table(b"date,volume,,\n2026-01-05,10,,\n", "csv")[0]["volume"] == "10"     # blank headings


def test_a_month_total_and_its_first_day_are_two_rows():
    spec = dq._ts_spec("forecast")
    rows = [{"date": "2027-01-01", "grain": "month", "volume": 3100}, {"date": "2027-01-01", "volume": 100}]
    cfg = {"dq_max_years_back": 5, "dq_max_years_ahead": 5}
    today = dt.date(2027, 1, 4)
    assert not [i for i in dq.check_raw(spec, rows, cfg, today) if i["check"] == "duplicates"]
    assert [i for i in dq.check_raw(spec, [rows[1], rows[1]], cfg, today) if i["check"] == "duplicates"]


def test_the_calculator_reads_dates_in_the_order_of_the_file_or_the_setting():
    csv = "date,time,calls\n07/04/2026,08:00,3\n"
    assert parse_forecast_csv(csv)[0].start == dt.datetime(2026, 4, 7, 8)
    assert parse_forecast_csv(csv, "mdy")[0].start == dt.datetime(2026, 7, 4, 8)
    assert parse_forecast_csv(csv + "07/14/2026,08:00,3\n")[0].start == dt.datetime(2026, 7, 4, 8)
    with pytest.raises(ForecastParseError):
        parse_forecast_csv(csv + "07/14/2026,08:00,3\n14/07/2026,08:00,3\n")


def test_alert_wording_names_the_problem():
    from app.routers.alerts import _DQ_NOUNS, _dq_count
    assert _dq_count({"check": "aht_unit", "count": 2}) == "2 handle times in the wrong unit"
    assert _dq_count({"check": "reconcile", "count": 2}) == "2 totals that do not reconcile"
    assert _dq_count({"check": "huge", "count": 1}) == "1 very large volume"
    assert {"huge", "clock_change", "covered", "business_area", "date_order", "number_format"} <= set(_DQ_NOUNS)


def test_a_profile_change_leaves_out_what_was_not_sent(client):  # noqa: F811
    photo = "data:image/png;base64,iVBORw0KGgo="
    assert client.patch("/api/user", headers=ALICE, json={"name": "Alice R", "photo_url": photo}).status_code == 200
    assert client.patch("/api/user", headers=ALICE, json={"name": "Alice"}).json()["photo_url"] == photo
    out = client.patch("/api/user", headers=ALICE, json={"photo_url": ""}).json()
    assert out["name"] == "Alice" and not out["photo_url"]


def test_class_references_are_unique_and_a_cancelled_class_stays_cancelled(client):  # noqa: F811
    pid = new_plan(client, DAVE, ba="MinorClasses").json()["id"]
    url = "/api/planning/plan/new-hire/"

    def add(ref, **kw):
        return client.post(url + "class", headers=DAVE, json={"plan_id": pid, "data": {
            "class_reference": ref, "training_start": MON, "grads_needed": 5, **kw}})
    assert add("A1", status="cancelled").status_code == 200
    r = add(" a1 ")
    assert r.status_code == 409 and "a1" in r.json()["detail"]
    rows = client.post(url + "confirm", headers=DAVE, json={"plan_id": pid, "class_refs": ["A1"]}).json()["rows"]
    assert [c["status"] for c in rows] == ["cancelled"]


def test_history_plans_are_compared_and_rolled_up_on_their_frozen_figures(client):  # noqa: F811
    ba = "MinorFrozen"
    scope = {"business_area": ba, "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"}

    def demand(fte):
        r = client.post("/api/demand", headers=DAVE, json={"scope": scope, "rows": [{"week": MON, "productive_fte": fte}],
                                                           "default_shrinkage_pct": 30})
        assert r.status_code == 200, r.text

    def post(url, **body):
        return client.post(f"/api/planning/{url}", headers=DAVE, json=body)

    def required(rows):
        return next(r for r in rows if r["metric"].startswith("FTE Required"))[MON]
    old = new_plan(client, DAVE, ba=ba, name="Old").json()["id"]
    demand(35)
    frozen = required(post("plan/detail/compute", plan_id=old, grain="week").json()["data"]["upper"])
    new = new_plan(client, DAVE, ba=ba, name="New").json()["id"]
    demand(70)
    d = post("plan/compare", plan_id=new, compare_id=old, grain="week").json()
    assert required(d["compare"]) == frozen and required(d["current"]) == pytest.approx(2 * frozen, abs=0.02)
    assert "cost" not in d
    roll = post("rollup", business_area=ba, status_filter="history").json()["data"]
    assert roll["plans"] == 1 and required(roll["upper"]) == frozen
    # No figures were saved by month: said, never worked out from today's data.
    r = post("plan/compare", plan_id=new, compare_id=old, grain="month")
    assert r.status_code == 409 and "Old" in r.json()["detail"]
    left = post("rollup", business_area=ba, status_filter="history", grain="month").json()["data"]
    assert left["plans"] == 0 and [x["plan_id"] for x in left["excluded"]] == [old]


def test_a_plan_that_cannot_be_calculated_is_named_on_the_dashboard(client, monkeypatch):  # noqa: F811
    from app.routers import hub
    pid = new_plan(client, DAVE, ba="MinorBroken", name="Broken").json()["id"]

    def broken(*_a, **_k):
        raise ValueError("bad plan")
    monkeypatch.setattr(hub, "compute", broken)
    for tab in ("budget", "attrition_shrinkage", "cost"):
        d = client.post("/api/ops/hub", headers=DAVE, json={"tab": tab, "filters": {"ba": "MinorBroken", "grain": "W"}}).json()
        d = d.get("data", d)
        assert [x["plan_id"] for x in d["excluded"]] == [pid], tab


def test_lending_follows_each_teams_own_settings():
    from app.routers.planning import workforce_preview
    base = {"date": MON, "ba": "B", "sba": "S", "ch": "Voice", "site": "X"}
    rows = [{**base, "plan_id": 1, "plan_name": "Short", "required_fte": 20, "supply_fte": 10},
            {**base, "plan_id": 2, "plan_name": "Spare", "required_fte": 10, "supply_fte": 20}]
    rule = {"max_lend": 0.5, "efficiency": 0.8, "locked": False}

    def saved(donor, borrower):
        return workforce_preview(rows, {}, rules={2: {**rule, **donor}, 1: {**rule, **borrower}})["org_hiring"]["potential_hiring_saved_fte"]
    assert saved({}, {}) == 4.0                      # 10 spare x 50% x 80%
    assert saved({"max_lend": 0.2}, {}) == 1.6
    assert saved({}, {"efficiency": 0.5}) == 2.5
    assert saved({"locked": True}, {}) == 0


def test_dialling_agents_stay_in_every_slot_of_a_finer_grid():
    from app.calc.engine import _spread_coarse_queues
    q = {"volume": 40, "contacts": 20, "agents": 10, "dial": 4, "fte": 20, "traffic": 5, "minutes": 30}
    slots = {"09:00": {"_queues": {"Outbound": q}, "Agents Required (#)": 14.0, "FTE Required (#)": 20.0, "_dial_agents": 4.0}}
    out = _spread_coarse_queues(slots, 15)
    for key in ("09:00", "09:15"):
        assert [out[key][k] for k in ("Agents Required (#)", "FTE Required (#)", "_dial_agents")] == [14.0, 20.0, 4.0]


def test_the_organisations_uploads_do_not_push_out_a_plans_own_history(client, monkeypatch):  # noqa: F811
    from app.routers import governance
    pid = new_plan(client, DAVE, ba="MinorHistory", name="Mine").json()["id"]
    for i in range(3):
        r = client.post("/api/forecast/settings", headers=DAVE, json={"scope": {"scope_type": "global"}, "settings": {"shrinkage_pct": 0.3 + i / 100}})
        assert r.status_code == 200, r.text
    monkeypatch.setattr(governance, "HISTORY_READ", 2)          # 3 newer lines of the organisation
    d = client.get(f"/api/planning/plan/history?plan_id={pid}&type=plan,data", headers=DAVE).json()
    assert {e["type"] for e in d["entries"]} == {"plan", "data"}


def test_home_is_told_which_planned_figures_a_week_uses(client, monkeypatch):  # noqa: F811
    from app.routers import planning
    pid = new_plan(client, DAVE, ba="MinorHome", name="Home").json()["id"]
    used = {MON: ["volume on some days"]}
    real = planning.compute
    monkeypatch.setattr(planning, "compute", lambda *a, **k: (r := real(*a, **k)) and {**r, "meta": {**r["meta"], "planned_used": used}})
    url = f"/api/planning/plan/table?plan_id={pid}&name="
    assert client.get(url + "upper", headers=DAVE).json()["planned_used"] == used
    assert client.get(url + "upper", headers=DAVE).json()["planned_used"] == used     # from the saved snapshot
    assert "planned_used" not in client.get(url + "fw", headers=DAVE).json()


def test_every_site_can_be_listed_for_site_costs(client):  # noqa: F811
    assert new_plan(client, DAVE, ba="MinorSites", name="Sites").status_code == 200
    url = "/api/forecast/headcount/options"
    every = client.get(url, headers=DAVE, params={"all_sites": True}).json()["sites"]
    own = client.get(url, headers=DAVE, params={"ba": "MinorSites"}).json()["sites"]
    assert set(own) <= set(every) and client.get(url, headers=DAVE).json()["sites"] == []


def test_the_history_says_when_older_changes_are_not_shown(client):  # noqa: F811
    pid = new_plan(client, DAVE, ba="MinorMore", name="More").json()["id"]
    for i in range(3):
        r = client.post("/api/planning/plan/table/append", headers=DAVE, json={"plan_id": pid, "name": "notes", "row": {"note": f"n{i}"}})
        assert r.status_code == 200, r.text
    url = f"/api/planning/plan/history?plan_id={pid}&limit="
    every = client.get(url + "100", headers=DAVE).json()
    cut = client.get(url + "2", headers=DAVE).json()
    assert every["more"] is False and cut["more"] is True and cut["entries"] == every["entries"][:2]
    assert client.get(url + str(len(every["entries"])), headers=DAVE).json()["more"] is False
