"""Spec 0005 (docs/specs/0005): the smaller rules decided on 24 December 2026."""

from __future__ import annotations

import datetime as dt

import pytest

from app import baselines, domain, dq
from app.calc import roles
from app.calc.cost import CostConfig, close_gap, make_resolver
from app.calc.util import demand_runs_out, detect_grain
from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

MON = dt.date(2028, 1, 3)
BOSS = as_("spec5-admin", ["capacity.admin"], tid="org-b")
wk = lambda k: (MON + dt.timedelta(weeks=k)).isoformat()  # noqa: E731


# --------------------------------------------------------------- how a file is read

@pytest.mark.parametrize("value,hours", [(0.5, 0.5), ("0.5", 0.5), (0.25, 0.25), (1, 1), (7.5, 7.5), ("00:30:00", 0.5), ("1:15", 1.25), ("", 0), (0, 0)])
def test_a_plain_number_is_hours_and_a_time_is_a_time(value, hours):
    assert domain._hhmm_hours(value) == pytest.approx(hours)


@pytest.mark.parametrize("column,grain", [("date", "day"), ("day", "day"), ("week", "week"), ("month", "month")])
def test_one_monday_is_what_its_column_says(column, grain):
    assert domain.normalize_demand([{column: "2027-02-01", "total_fte": 5}], "Voice", 0.3)[1] == grain
    assert domain.normalize_timeseries("voice_forecast", [{column: "2027-02-01", "volume": 5}])[0]["_grain"] == grain


def test_several_mondays_in_a_date_column_are_still_weeks():
    assert detect_grain([MON, MON + dt.timedelta(weeks=1)], False) == "week"
    assert detect_grain([MON], False) == "day" and detect_grain([], False) == "day"


def test_sub_area_is_level_3_everywhere():
    row = domain.headcount_template(1)[0]
    (h,) = domain.hierarchy_from_headcount([row])
    assert (h["ba"], h["sba"]) == ("Retail", "Cards") == (row["Journey"], row["Level 3"])


def test_drift_matches_a_week_and_its_monday_separately():
    vol = [{"week": wk(0), "volume": 700, "aht_sec": 300, "_grain": "week"}, {"date": wk(0), "volume": 100, "aht_sec": 310, "_grain": "day"}]
    aht = [{"date": wk(0), "volume": 90, "aht_sec": 400, "_grain": "day"}]
    week, day = baselines.mix_volume_aht(vol, aht)
    assert (week["aht_sec"], day["aht_sec"], day["volume"]) == (300, 400, 100)


# --------------------------------------------------------------- costs

def test_an_unpriced_week_takes_the_nearest_priced_week():
    # Priced from the third week on at 52,000 a year (1,000 a week): the first two weeks use it too.
    versions = {"global": [{"effective_date": "2028-01-01", "settings": {"currency": "GBP"}},
                           {"effective_date": wk(2), "settings": {"currency": "GBP", "annual_cost_per_fte": 52000}}]}
    cfg = CostConfig(make_resolver(versions, ["global"]), as_of=MON)
    weeks = [wk(k) for k in range(4)]
    hiring = {"classes": [{"start_week": wk(0), "grads_needed": 2, "trainee_fte_weeks": 2}], "added": [0, 2, 2, 2]}
    out = close_gap(cfg, weeks, dict.fromkeys(weeks, 10.0), dict.fromkeys(weeks, 8.0), 40, MON, hiring, 1, 0)
    hire = next(o for o in out["options"] if o["key"] == "hiring")
    assert hire["detail"]["training_and_nesting_salary"] == 2000 and hire["detail"]["salary_in_production"] == 6000
    assert out["salary_filled_weeks"] == weeks[:2]
    none = CostConfig(make_resolver({}, ["global"]), as_of=MON)
    assert close_gap(none, weeks, dict.fromkeys(weeks, 10.0), {}, 40, MON, hiring, 1, 0)["status"] == "not_configured"


# --------------------------------------------------------------- alerts and roles

@pytest.mark.parametrize("covered,end,alert", [(6, 0, False), (0, 0, False), (6, 1, True), (28, 10, False), (27, 10, True), (-1, 0, True)])
def test_demand_that_covers_the_plan_to_its_end_never_runs_out(covered, end, alert):
    assert demand_runs_out(MON + dt.timedelta(days=covered), MON + dt.timedelta(weeks=end), MON) is alert
    assert demand_runs_out(None, MON, MON) is False


def test_role_names_are_english_and_a_stored_one_never_blocks():
    assert roles.validate_role_mapping({"Agent – Voice (2)": "agent"}) == []
    other = {"Агент": "agent"}
    assert "English letters" in roles.validate_role_mapping(other)[0]
    assert roles.validate_role_mapping({**other, "Coach": "support"}, other) == []


def test_a_role_with_a_space_in_its_business_area_works():
    from app.security import _role_base
    assert _role_base("capacity.planner@Cards Ops") == "capacity.planner"


def test_a_listed_role_keeps_its_spaces(client):  # noqa: F811
    who = as_("spec5-spaces", ["capacity.planner@Spec Five"], tid="org-b")
    assert _plan(client, "Spec Five", "spaces", who=who).status_code == 200
    assert _plan(client, "Spec", "spaces", who=who).status_code == 403


# --------------------------------------------------------------- saving

def _plan(c, ba, name, who=BOSS, sba="Cards", **more):
    return c.post("/api/planning/plan", headers=who, json={
        "business_area": ba, "sub_business_area": sba, "channels": ["Back Office"], "plan_name": name, "plan_type": "FTE Demand Based",
        "start_week": wk(0), "end_week": wk(9), "location": "UK", "site": "Leeds", "is_current": False,
        "ft_weekly_hours": 40, "pt_weekly_hours": 20, **more})


def test_an_old_value_out_of_range_never_blocks_another_setting(client, monkeypatch):  # noqa: F811
    from app.routers import data
    def save(**settings):
        return client.post("/api/forecast/settings", headers=BOSS, json={
            "scope": {"scope_type": "hier", "ba": "OldSet", "sba": "Cards", "channel": "Voice"}, "effective_date": wk(0), "settings": settings})
    with monkeypatch.context() as m:       # saved before the checks existed
        m.setattr(data, "validate_general_settings", lambda s: [])
        m.setattr(data, "validate_queue_settings", lambda s: [])
        assert save(shrinkage_pct=1.5, max_abandon_rate_voice=5).status_code == 200
    assert save(shrinkage_pct=1.5, occupancy_cap_voice=0.8).status_code == 200      # sent along unchanged
    r = save(shrinkage_pct=1.6)
    assert r.status_code == 422 and "shrinkage_pct" in r.text
    r = save(max_abandon_rate_voice=6)
    assert r.status_code == 422 and "abandon" in r.text
    assert save(shrinkage_pct=0.3).status_code == 200


def test_plan_names_are_unique_in_a_business_area(client):  # noqa: F811
    a = _plan(client, "NameBA", "Plan A").json()["id"]
    r = _plan(client, "NameBA", " plan a ", sba="Loans")
    assert r.status_code == 409 and "'plan a (2)'" in r.json()["detail"]
    assert _plan(client, "NameBA", "Plan A (2)", sba="Loans").status_code == 200
    r = client.post("/api/planning/plan/save-as", headers=BOSS, json={"plan_id": a, "name": "Plan A (2)"})
    assert r.status_code == 409 and "'Plan A (3)'" in r.json()["detail"]
    assert _plan(client, "OtherNameBA", "Plan A").status_code == 200
    assert _plan(client, "NameBA", "Plan A", id=a).status_code == 200              # saving the plan itself
    assert _plan(client, "NameBA", "Plan A (2)", id=a).status_code == 409          # renaming onto another


def _classes(client, name):  # noqa: F811
    pid = _plan(client, "HireNew", name, sba=name, is_current=True).json()["id"]
    for ref in ("C1", "C2"):
        assert client.post("/api/planning/plan/new-hire/class", headers=BOSS, json={"plan_id": pid, "data": {
            "class_reference": ref, "training_start": wk(1), "training_weeks": 1, "nesting_weeks": 0, "grads_needed": 5,
            "status": "confirmed"}}).status_code == 200
    return pid


def _results(client, pid):  # noqa: F811
    d = client.post("/api/hiring/cadence", headers=BOSS, json={"ba": "HireNew", "start_date": wk(-1), "end_date": wk(9)}).json()
    return {c["class_reference"]: (c["offers"], c["joined"]) for c in d["classes"] if c["plan_id"] == pid}


def test_hiring_results_are_copied_added_or_replaced(client):  # noqa: F811
    pid, other = _classes(client, "hire a"), _classes(client, "hire b")

    def save(rows, **more):
        return client.post("/api/hiring/actuals", headers=BOSS, json={"rows": rows, **more})
    assert save([{"plan_id": p, "class_reference": r, "offers": 9, "joined": 4} for p in (pid, other) for r in ("C1", "C2")]).status_code == 200
    copy = client.post("/api/planning/plan/save-as", headers=BOSS, json={"plan_id": pid, "name": "hire copy"}).json()["id"]
    assert save([{"plan_id": pid, "class_reference": "C1", "joined": 5}], mode="append").status_code == 200
    assert _results(client, pid) == {"C1": (9, 5), "C2": (9, 4)}
    bad = [{"plan_id": pid, "class_reference": "C1", "joined": 5}, {"plan_id": pid, "class_reference": "nope"}]
    assert save(bad, mode="replace").status_code == 422 and _results(client, pid)["C2"] == (9, 4)    # nothing lost
    assert save([{"plan_id": pid, "class_reference": "C1", "joined": 6}], mode="replace").status_code == 200
    assert _results(client, pid) == {"C1": (None, 6), "C2": (None, None)}
    assert _results(client, other) == {"C1": (9, 4), "C2": (9, 4)}
    # The copy took the results of its day; made the current plan, it shows them.
    assert _plan(client, "HireNew", "hire copy", sba="hire a", id=copy, is_current=True, confirm_demote=True).status_code == 200
    assert _results(client, copy) == {"C1": (9, 4), "C2": (9, 4)}


def test_budget_is_added_or_replaced(client):  # noqa: F811
    scope = {"business_area": "BudNew", "sub_business_area": "Cards", "channel": "Voice"}

    def save(rows, **more):
        r = client.post("/api/forecast/budget", headers=BOSS, json={"scope": scope, "rows": rows, **more})
        q = {"ba": "BudNew", "subba": "Cards", "channel": "Voice"}
        return r.status_code, {b["week"]: b["budget_headcount"] for b in client.get("/api/forecast/budget", headers=BOSS, params=q).json()["rows"]}
    row = lambda k, n: {"week": wk(k), "budget_headcount": n}  # noqa: E731
    assert save([row(0, 10), row(1, 10)]) == (200, {wk(0): 10, wk(1): 10})
    assert save([row(1, 12), row(2, 12)], mode="append") == (200, {wk(0): 10, wk(1): 12, wk(2): 12})
    assert save([row(3, 9)], mode="replace") == (200, {wk(3): 9})
    assert save([], mode="replace")[1] == {wk(3): 9}                # an empty file never clears it


def test_shift_schedule_is_added_to_by_brid():
    old = [{"BRID": "A1", "Name": "Ann", "Site": "Leeds", "2030-01-07": "09:00-17:00", "2030-01-08": "09:00-17:00"},
           {"BRID": "B2", "Name": "Bo", "2030-01-07": "Leave"}]
    out = domain.merge_roster(old, [{"brid": "a1 ", "Name": "", "2030-01-08": "", "2030-01-09": "10:00-18:00"}, {"BRID": "C3", "2030-01-09": "Leave"}])
    ann, bo, new = out
    assert (ann["Name"], ann["Site"], ann["2030-01-07"], ann["2030-01-08"], ann["2030-01-09"]) == ("Ann", "Leeds", "09:00-17:00", "", "10:00-18:00")
    assert bo == old[1] and new["BRID"] == "C3"
    assert domain.merge_roster([], old) == old


def test_shift_schedule_save_keeps_or_replaces(client):  # noqa: F811
    who = as_("spec5-roster", ["capacity.admin"], tid="org-b")
    row = lambda b, day: {"BRID": b, "Name": b, "Business Area": "Retail", day: "09:00-17:00"}  # noqa: E731
    before = client.get("/api/forecast/roster", headers=who, params={"rows": 200}).json()["total"]
    r = client.post("/api/forecast/roster", headers=who, json={"wide": [row("S5-1", wk(0))], "mode": "append"})
    assert r.status_code == 200 and r.json()["counts"]["wide"] == before + 1
    r = client.post("/api/forecast/roster", headers=who, json={"wide": [row("S5-2", wk(0))]})
    assert r.json()["counts"]["wide"] == 1


# --------------------------------------------------------------- very large volumes

def _huge(rows):
    return [d for i in dq._huge(rows, "week") for d in i["details"]]


def test_mistyped_volumes_are_listed():
    weeks = [{"date": wk(k), "volume": v, "aht_sec": 300} for k, v in enumerate([1000, 1100, 11500, 950, 1050])]
    (line,) = _huge(weeks)
    assert line.startswith(wk(2)) and "11,500" in line and "1,050" in line
    (line,) = _huge([{"date": wk(0), "volume": 6e6, "aht_sec": 300}])                  # 500,000 hours: 12,500 agents
    assert "12,500 agents" in line
    assert _huge([]) == _huge(weeks[:2]) == []
    # An ordinary day curve, small numbers and a low outlier are not mistypes.
    assert _huge([{"date": wk(0), "interval": f"{h:02}:00", "volume": v, "_grain": "interval"} for h, v in enumerate([1, 4, 30, 90, 110, 60, 9])]) == []
    assert _huge([{"date": wk(k), "items": v} for k, v in enumerate([1000, 10, 1000, 1000])]) == []


def test_the_upload_check_lists_them_and_the_save_still_works(client):  # noqa: F811
    scope = {"business_area": "HugeBA", "sub_business_area": "Cards", "channel": "Voice"}
    rows = [{"week": wk(k), "volume": v, "aht_sec": 300} for k, v in enumerate([1000, 1100, 110000, 950])]
    out = client.post("/api/dq/check", headers=BOSS, json={"kind": "volume_forecast", "scope": scope, "rows": rows}).json()
    assert out["status"] == "warning" and any(i["check"] == "huge" and "110,000" in i["details"][0] for i in out["issues"])
    r = client.post("/api/uploads/timeseries", headers=BOSS, json={"kind": "voice_forecast", "scope_key": "HugeBA|Cards|Voice", "rows": rows})
    assert r.status_code == 200, r.text
