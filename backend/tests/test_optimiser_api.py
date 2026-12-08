"""Business-area optimiser through the API and the database: who may run it, that it is
analysis only, how it compares with plan-by-plan close-the-gap, and Apply.

Two Back Office plans at Leeds in OptBA, 12 weeks from next Monday, 20 FTE required
(14 productive / 0.7):
    Opt A: 10 on the roster -> 10 FTE short every week
    Opt B: 30 on the roster -> 10 FTE spare every week
Costs (GBP): 52,000 a year = 1,000 per FTE-week; overtime 25/h x 1.5 = 37.5/h = 1,500 per
FTE-week (cap 10% of 400 contracted hours = 40 h = 1 FTE); agency 30/h = 1,200 per FTE-week.
"""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

psycopg = pytest.importorskip("psycopg")

ADMIN = as_("opt-admin", ["capacity.admin"])
PLANNER = as_("opt-planner", ["capacity.planner@OptBA"])
OTHER_PLANNER = as_("opt-other", ["capacity.planner@ElseBA", "capacity.viewer@OptBA"])
VIEWER = as_("opt-viewer", ["capacity.viewer@OptBA"])
RECRUITER = as_("opt-hr", ["capacity.recruiter@OptBA"])
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday()) + dt.timedelta(weeks=1)
END = MON + dt.timedelta(weeks=11)
COSTS = {"reporting_currency": "GBP", "annual_cost_per_fte": 52000, "cost_per_hire": 1000, "agency_cost_per_hour": 30,
         "overtime_premium": 1.5, "max_overtime_pct": 10}


def _plan(c, name, roster):
    body = {"business_area": "OptBA", "sub_business_area": "Claims", "channels": ["Back Office"], "plan_name": name,
            "plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": END.isoformat(), "location": "UK",
            "site": "Leeds", "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    r = c.post("/api/planning/plan", json=body, headers=ADMIN)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    rows = [{"brid": f"{name}-{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(roster)]
    assert c.post("/api/planning/plan/table", headers=PLANNER, json={"plan_id": pid, "name": "emp", "rows": rows}).status_code == 200
    return pid


@pytest.fixture(scope="module")
def plans(client):  # noqa: F811
    ok = client.post("/api/cost/settings", headers=ADMIN, json={
        "scope": {"scope_type": "global"}, "effective_date": "2020-01-06", "settings": COSTS})
    assert ok.status_code == 200, ok.text
    # Two plans in one sub business area and channel: one demand upload serves both.
    d = client.post("/api/demand", headers=PLANNER, json={
        "scope": {"business_area": "OptBA", "sub_business_area": "Claims", "channel": "Back Office", "site": "Leeds"},
        "rows": [{"week": (MON + dt.timedelta(weeks=k)).isoformat(), "productive_fte": 14} for k in range(12)],
        "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text
    a = _plan(client, "Opt A", 10)
    # A second current plan for the same scope demotes the first unless they differ: put B in
    # its own sub business area with its own demand.
    d = client.post("/api/demand", headers=PLANNER, json={
        "scope": {"business_area": "OptBA", "sub_business_area": "Motor", "channel": "Back Office", "site": "Leeds"},
        "rows": [{"week": (MON + dt.timedelta(weeks=k)).isoformat(), "productive_fte": 14} for k in range(12)],
        "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text
    body = {"business_area": "OptBA", "sub_business_area": "Motor", "channels": ["Back Office"], "plan_name": "Opt B",
            "plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": END.isoformat(), "location": "UK",
            "site": "Leeds", "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    b = client.post("/api/planning/plan", json=body, headers=ADMIN).json()["id"]
    rows = [{"brid": f"B-{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(30)]
    assert client.post("/api/planning/plan/table", headers=PLANNER, json={"plan_id": b, "name": "emp", "rows": rows}).status_code == 200
    return {"a": a, "b": b}


def run(c, headers, **kw):
    return c.post("/api/planning/optimiser/run", headers=headers, json={"business_area": "OptBA", **kw})


def test_only_planners_and_admins_of_the_ba_may_run_it(client, plans):  # noqa: F811
    for who in (VIEWER, RECRUITER, OTHER_PLANNER):
        assert run(client, who).status_code == 403
    assert run(client, PLANNER).status_code == 200
    assert run(client, ADMIN).status_code == 200


@pytest.mark.parametrize("body,reason", [
    ({"business_area": ""}, "business_area"),
    ({"business_area": "OptBA", "coverage_pct": 30}, "coverage_pct"),
    ({"business_area": "OptBA", "levers": {"magic": True}}, "Unknown levers"),
    ({"business_area": "OptBA", "unmet": {"mode": "priced"}}, "penalty_per_fte_week"),
    ({"business_area": "OptBA", "unmet": {"mode": "ignore"}}, "unmet.mode"),
    ({"business_area": "OptBA", "policy": {"max_lend_pct": 400}}, "max_lend_pct"),
])
def test_validation_gives_reasons(client, plans, body, reason):  # noqa: F811
    r = client.post("/api/planning/optimiser/run", headers=PLANNER, json=body)
    assert r.status_code == 422 and reason in r.json()["detail"], r.text


def test_lending_and_the_cheapest_mix(client, plans):  # noqa: F811
    st = client.post("/api/planning/plan/approval", headers=ADMIN, json={"plan_id": plans["a"], "action": "submit"})
    assert st.json()["status"] == "submitted"
    r = run(client, PLANNER, levers={"hiring": False})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "ok" and out["currency"] == "GBP" and out["read_only"] is True
    s = out["summary"]
    # A is 10 short for 12 weeks. B lends Max Lend 60% x 10 spare = 6 FTE, worth 6 x 85% = 5.1.
    # Overtime (1,500) is dearer than agency (1,200) per FTE-week, so the other 4.9 FTE is agency:
    #   4.9 x 1,200 x 12 = 70,560.
    assert s["gap_fte_weeks"] == pytest.approx(120, abs=0.1)
    assert s["unmet_fte_weeks"] == 0
    assert s["fte_weeks_by_lever"]["lending"] == pytest.approx(5.1 * 12, abs=0.1)
    assert s["cost_by_lever"]["agency"] == pytest.approx(4.9 * 1200 * 12, abs=1)
    assert s["cost_by_lever"]["overtime"] == 0 and s["total_cost"] == pytest.approx(70560, abs=1)
    (loan,) = out["loans"]
    assert loan["from"] == "Opt B" and loan["to"] == "Opt A" and loan["fte_weeks_lent"] == pytest.approx(72, abs=0.1)
    # Plan by plan (no lending): agency for all 10 FTE = 144,000. The optimiser saves 73,440.
    cmp_ = out["comparison"]
    assert cmp_["plan_by_plan_cost"] == pytest.approx(144000, abs=1)
    assert cmp_["saving"] == pytest.approx(144000 - 70560, abs=1)
    by_id = {p["plan_id"]: p for p in out["plans"]}
    assert by_id[plans["a"]]["approval_status"] == "submitted" and by_id[plans["a"]]["can_apply"] is True
    # Analysis only: plan A is still submitted.
    st = client.get("/api/planning/plan/approval", headers=PLANNER, params={"plan_id": plans["a"]}).json()
    assert st["status"] == "submitted"
    # Without lending the optimiser matches plan-by-plan close-the-gap.
    out = run(client, PLANNER, levers={"hiring": False, "lending": False}).json()
    assert out["summary"]["total_cost"] == pytest.approx(144000, abs=1) and out["comparison"]["saving"] == pytest.approx(0, abs=1)
    # Locked critical team: B never lends.
    out = run(client, PLANNER, levers={"hiring": False},
              policy={"lock_critical_teams": ["OptBA|Motor|Back Office"]}).json()
    assert out["loans"] == [] and out["summary"]["total_cost"] == pytest.approx(144000, abs=1)
    # 95% coverage: A needs 0.95 x 20 - 10 = 9 FTE; lending 5.1, agency 3.9 x 1,200 x 12 = 56,160.
    out = run(client, PLANNER, levers={"hiring": False}, coverage_pct=95).json()
    assert out["summary"]["total_cost"] == pytest.approx(3.9 * 1200 * 12, abs=1)
    # Nothing but overtime: 1 FTE a week (the 10% cap) at 1,500; 9 FTE x 12 weeks reported unmet.
    out = run(client, PLANNER, levers={"hiring": False, "agency": False, "lending": False}).json()
    assert out["summary"]["total_cost"] == pytest.approx(1500 * 12, abs=1)
    assert out["summary"]["unmet_fte_weeks"] == pytest.approx(108, abs=0.1)
    assert "overtime cap (max overtime %)" in out["unmet"][0]["binding"]
    assert "agency switched off" in out["unmet"][0]["binding"]


def test_hiring_lever_respects_lead_time(client, plans):  # noqa: F811
    out = run(client, PLANNER).json()
    assert out["status"] == "ok" and out["summary"]["unmet_fte_weeks"] == 0
    for p in out["plans"]:
        for c in p["classes"]:
            # 4 training + 2 nesting weeks: no class can help before its production week.
            assert c["production_week"] >= (MON + dt.timedelta(weeks=5)).isoformat()
    assert out["solver"]["status"] in ("optimal", "time_limit")
    assert out["summary"]["total_cost"] <= out["comparison"]["plan_by_plan_cost"] + 1


def overtime(c, pid, week):
    r = c.post("/api/planning/plan/detail/compute", headers=PLANNER, json={"plan_id": pid, "grain": "week", "persist": False})
    fw = r.json()["data"]["tables"]["fw"]
    return next(row for row in fw if row["metric"] == "Overtime Hours (#)")[week]


def test_apply_writes_tentative_classes_and_overtime(client, plans):  # noqa: F811
    a = plans["a"]
    st = client.get("/api/planning/plan/approval", headers=PLANNER, params={"plan_id": a}).json()
    if st["status"] != "submitted":
        client.post("/api/planning/plan/approval", headers=ADMIN, json={"plan_id": a, "action": "submit"})
    week = (MON + dt.timedelta(weeks=2)).isoformat()
    body = {"business_area": "OptBA", "apply_overtime": True,
            "plans": [{"plan_id": a, "training_weeks": 4, "nesting_weeks": 2,
                       "classes": [{"start_date": MON.isoformat(), "starters": 7}],
                       "overtime": [{"week": week, "hours": 12.5}]}]}
    # Viewers fail the planner gate; a planner elsewhere fails the per-plan check.
    assert client.post("/api/planning/optimiser/apply", headers=VIEWER, json=body).status_code == 403
    assert client.post("/api/planning/optimiser/apply", headers=OTHER_PLANNER, json=body).status_code == 403
    bad = {**body, "plans": [{"plan_id": a, "classes": [{"start_date": "2001-01-01", "starters": 0}]}]}
    assert client.post("/api/planning/optimiser/apply", headers=PLANNER, json=bad).status_code == 422
    assert client.post("/api/planning/optimiser/apply", headers=PLANNER,
                       json={**body, "business_area": "ElseBA"}).status_code == 422
    r = client.post("/api/planning/optimiser/apply", headers=PLANNER, json=body)
    assert r.status_code == 200, r.text
    (rep,) = r.json()["plans"]
    assert rep["status_before"] == "submitted" and rep["status_after"] == "draft"
    assert len(rep["classes_added"]) == 1 and rep["overtime_weeks_changed"] == [week]
    classes = client.get("/api/planning/plan/new-hire/classes", headers=PLANNER, params={"plan_id": a}).json()["rows"]
    added = [c for c in classes if c.get("source_system_id") == "ba-optimiser"]
    assert added and added[0]["status"] == "tentative" and added[0]["grads_needed"] == 7
    assert overtime(client, a, week) == pytest.approx(12.5)
    # Applying again adds on top of the planned overtime.
    body["plans"][0]["classes"] = []
    client.post("/api/planning/optimiser/apply", headers=PLANNER, json=body)
    assert overtime(client, a, week) == pytest.approx(25)


def test_cross_skill_group_setting(client, plans):  # noqa: F811
    bad = client.post("/api/forecast/settings", headers=PLANNER, json={
        "scope": {"scope_type": "hier", "ba": "OptBA", "sba": "Motor", "channel": "Back Office", "location": "UK"},
        "settings": {"cross_skill_group": "x" * 80}})
    assert bad.status_code == 422 and "cross_skill_group" in bad.json()["detail"]
    # Put B in another skill group: no loans any more.
    ok = client.post("/api/forecast/settings", headers=PLANNER, json={
        "scope": {"scope_type": "hier", "ba": "OptBA", "sba": "Motor", "channel": "Back Office", "location": "UK"},
        "effective_date": "2020-01-06", "settings": {"cross_skill_group": "Motor specialists"}})
    assert ok.status_code == 200, ok.text
    out = run(client, PLANNER, levers={"hiring": False}).json()
    assert out["loans"] == []
    b = next(p for p in out["plans"] if p["plan_id"] == plans["b"])
    assert b["group_label"] == "Motor specialists"
