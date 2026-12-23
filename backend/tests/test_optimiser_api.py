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
    # Nesting weeks for new classes come from Settings (RB12-8: 0 is honoured); 2 here, so
    # classes the optimiser places start producing after this plan's 12 weeks.
    nest = client.post("/api/forecast/settings", headers=ADMIN, json={
        "scope": {"scope_type": "global"}, "effective_date": "2020-01-06", "settings": {"nesting_weeks": 2}})
    assert nest.status_code == 200, nest.text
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
    ({"business_area": "OptBA", "coverage_pct": "abc"}, "coverage_pct"),       # used to run at 100%
    ({"business_area": "OptBA", "time_limit_s": "abc"}, "time_limit_s"),       # used to run for 5 s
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


def _versions(c, **kw):
    out = run(c, PLANNER, **kw).json()
    return out["run_id"], {p["plan_id"]: p["version"] for p in out["plans"]}


def test_apply_writes_tentative_classes_and_overtime(client, plans):  # noqa: F811
    a = plans["a"]
    st = client.get("/api/planning/plan/approval", headers=PLANNER, params={"plan_id": a}).json()
    if st["status"] != "submitted":
        assert client.post("/api/planning/plan/approval", headers=ADMIN, json={"plan_id": a, "action": "submit"}).status_code == 200
    run_id, ver = _versions(client)
    week = (MON + dt.timedelta(weeks=2)).isoformat()
    body = {"business_area": "OptBA", "apply_overtime": True, "run_id": run_id,
            "plans": [{"plan_id": a, "version": ver[a],
                       "classes": [{"start_date": MON.isoformat(), "starters": 7}],
                       "overtime": [{"week": week, "hours": 12.5}]}]}
    # Viewers fail the planner gate; a planner elsewhere fails the per-plan check.
    assert client.post("/api/planning/optimiser/apply", headers=VIEWER, json=body).status_code == 403
    assert client.post("/api/planning/optimiser/apply", headers=OTHER_PLANNER, json=body).status_code == 403
    bad = {**body, "plans": [{"plan_id": a, "version": ver[a], "classes": [{"start_date": "2001-01-01", "starters": 0}]}]}
    assert client.post("/api/planning/optimiser/apply", headers=PLANNER, json=bad).status_code == 422
    assert client.post("/api/planning/optimiser/apply", headers=PLANNER,
                       json={**body, "business_area": "ElseBA"}).status_code == 422
    # R4-6: no version (a request not built from a run) is refused.
    nover = {**body, "plans": [{k: v for k, v in body["plans"][0].items() if k != "version"}]}
    r = client.post("/api/planning/optimiser/apply", headers=PLANNER, json=nover)
    assert r.status_code == 422 and "version" in r.json()["detail"]
    r = client.post("/api/planning/optimiser/apply", headers=PLANNER, json=body)
    assert r.status_code == 200, r.text
    (rep,) = r.json()["plans"]
    assert rep["status_before"] == "submitted" and rep["status_after"] == "draft"
    assert len(rep["classes_added"]) == 1 and rep["overtime_weeks_changed"] == [week]
    classes = client.get("/api/planning/plan/new-hire/classes", headers=PLANNER, params={"plan_id": a}).json()["rows"]
    added = [c for c in classes if c.get("source_system_id") == "ba-optimiser"]
    assert added and added[0]["status"] == "tentative" and added[0]["grads_needed"] == 7
    # R4-6 / RB12-8: training / nesting weeks come from the plan's settings (4 + Settings nesting
    # 2 here), not the request.
    assert added[0]["training_weeks"] == 4 and added[0]["nesting_weeks"] == 2
    assert overtime(client, a, week) == pytest.approx(12.5)
    # R4-5: the same run cannot be applied twice (the first Apply changed the plan) -> 409,
    # and nothing more is written.
    r = client.post("/api/planning/optimiser/apply", headers=PLANNER, json=body)
    assert r.status_code == 409 and "Run the optimiser again" in r.json()["detail"]
    classes2 = client.get("/api/planning/plan/new-hire/classes", headers=PLANNER, params={"plan_id": a}).json()["rows"]
    assert len(classes2) == len(classes)
    assert overtime(client, a, week) == pytest.approx(12.5)
    # A fresh run can be applied: applying again adds on top of the planned overtime.
    run_id, ver = _versions(client)
    body2 = {**body, "run_id": run_id, "plans": [{**body["plans"][0], "version": ver[a], "classes": []}]}
    assert client.post("/api/planning/optimiser/apply", headers=PLANNER, json=body2).status_code == 200
    assert overtime(client, a, week) == pytest.approx(25)
    # B4-1: nothing to write (no classes, overtime not selected) -> 422, not a "success".
    run_id, ver = _versions(client)
    body3 = {**body2, "apply_overtime": False, "plans": [{**body2["plans"][0], "version": ver[a]}]}
    r = client.post("/api/planning/optimiser/apply", headers=PLANNER, json=body3)
    assert r.status_code == 422 and "Nothing to apply" in r.json()["detail"]
    # Tidy up for the other tests: remove the optimiser's classes and the overtime.
    rest = [c for c in classes2 if c.get("source_system_id") != "ba-optimiser"]
    assert client.post("/api/planning/plan/table", headers=PLANNER,
                json={"plan_id": a, "name": "nh_classes", "rows": rest, "allow_empty": True}).status_code == 200
    r = client.post("/api/planning/plan/table", headers=PLANNER, json={
        "plan_id": a, "name": "fw", "cells": [{"metric": "Overtime Hours (#)", "period": week, "value": None}]})
    assert r.status_code == 200, r.text
    assert overtime(client, a, week) == pytest.approx(0)


def test_levers_must_be_booleans(client, plans):  # noqa: F811
    # R4-6: "false" (text) used to switch every lever ON.
    r = run(client, PLANNER, levers={"hiring": "false"})
    assert r.status_code == 422 and "true or false" in r.json()["detail"]
    for bad in ({"allow_cross_site_lending": "yes"}, {"loan_cost_per_fte_week": -5}, {"loan_cost_per_fte_week": True}):
        assert run(client, PLANNER, **bad).status_code == 422


def test_business_area_list_for_costs(client, plans):  # noqa: F811
    # R4-11: the Optimise page lists only business areas whose costs the user may see.
    get = lambda h, **kw: client.get("/api/planning/business-areas", headers=h, params=kw).json()["business_areas"]  # noqa: E731
    assert "OptBA" in get(VIEWER) and "OptBA" not in get(VIEWER, **{"for": "costs"})
    assert "OptBA" in get(PLANNER, **{"for": "costs"})


def test_priced_saving_is_like_for_like(client, plans):  # noqa: F811
    # R4-2. Penalty 1,100 per unmet FTE-week, hiring off. A is 10 short x 12 weeks.
    # Optimiser: B lends 6 x 85% = 5.1 (free); agency 1,200 and overtime 1,500 cost more than
    # 1,100, so 4.9 x 12 = 58.8 FTE-weeks are left unmet: 58.8 x 1,100 = 64,680.
    # Plan by plan (no lending) may also leave weeks short at the same penalty: 120 x 1,100 =
    # 132,000 (cheaper than agency's 144,000). Saving = 132,000 - 64,680 = 67,320.
    out = run(client, PLANNER, levers={"hiring": False}, unmet={"mode": "priced", "penalty_per_fte_week": 1100}).json()
    cmp_ = out["comparison"]
    assert out["summary"]["unmet_fte_weeks"] == pytest.approx(58.8, abs=0.05)
    assert out["summary"]["unmet_cost"] == pytest.approx(64680, abs=1)
    assert cmp_["optimiser_cost_incl_unmet"] == pytest.approx(64680, abs=1)
    assert cmp_["plan_by_plan_uncovered_fte_weeks"] == pytest.approx(120, abs=0.05)
    assert cmp_["plan_by_plan_cost_incl_unmet"] == pytest.approx(132000, abs=1)
    assert cmp_["saving"] == pytest.approx(67320, abs=1) and cmp_["like_for_like"] is True
    # Penalty 0: unmet weeks are free on both sides, so neither spends anything: saving 0
    # (it used to show the whole 144,000 plan-by-plan bill as a saving).
    out = run(client, PLANNER, levers={"hiring": False}, unmet={"mode": "priced", "penalty_per_fte_week": 0}).json()
    assert out["comparison"]["saving"] == pytest.approx(0, abs=1)
    assert out["comparison"]["plan_by_plan_cost_incl_unmet"] == pytest.approx(0, abs=1)


def test_loan_cost_is_priced(client, plans):  # noqa: F811
    # Loan cost 100 per FTE-week lent: B still lends (100 / 85% = 117.6 per effective FTE-week,
    # well below agency's 1,200): 6 FTE x 12 weeks = 72 FTE-weeks lent x 100 = 7,200 on top of
    # the 70,560 of agency -> 77,760; the lending line of the cost breakdown shows 7,200.
    out = run(client, PLANNER, levers={"hiring": False}, loan_cost_per_fte_week=100).json()
    s = out["summary"]
    assert s["cost_by_lever"]["lending"] == pytest.approx(7200, abs=1)
    assert s["total_cost"] == pytest.approx(77760, abs=1) and s["loan_cost_per_fte_week"] == 100
    a = next(p for p in out["plans"] if p["plan_id"] == plans["a"])
    assert a["cost"]["lending"] == pytest.approx(7200, abs=1)
    assert out["comparison"]["saving"] == pytest.approx(144000 - 77760, abs=1)


def test_run_releases_the_connection_before_solving(client, plans, monkeypatch):  # noqa: F811
    # R4-4: the solve holds no database connection.
    from app.routers import optimiser as opt_router

    pool = client.app.state.pool
    seen = {}
    real = opt_router.optimise

    def spy(*a, **kw):
        st = pool.get_stats()
        seen["in_use"] = st.get("pool_size", 0) - st.get("pool_available", 0)
        seen["deadline"] = kw.get("deadline")
        return real(*a, **kw)

    monkeypatch.setattr(opt_router, "optimise", spy)
    assert run(client, PLANNER, levers={"hiring": False}).status_code == 200
    assert seen["in_use"] == 0 and seen["deadline"] is not None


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


def test_apply_names_the_plan_and_the_class_limit(client, plans):  # noqa: F811
    # RC7-3: an oversized class is refused with the plan, the week and the limit, not array indexes.
    a = plans["a"]
    run_id, ver = _versions(client)
    body = {"business_area": "OptBA", "run_id": run_id,
            "plans": [{"plan_id": a, "version": ver[a], "classes": [{"start_date": MON.isoformat(), "starters": 1500}]}]}
    r = client.post("/api/planning/optimiser/apply", headers=PLANNER, json=body)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert "Opt A" in detail and MON.isoformat() in detail and "1,000" in detail and "classes[" not in detail


def test_run_sizes_classes_within_the_shared_limit(client, plans):  # noqa: F811
    # RC7-3: with no Hiring limits configured the optimiser still caps a class at the size Apply
    # accepts, and splits a bigger need into several classes.
    from app.calc.supply_model import MAX_CLASS_SIZE

    r = run(client, PLANNER)
    assert r.status_code == 200, r.text
    for p in r.json()["plans"]:
        assert p["levers"]["max_class_size"] == MAX_CLASS_SIZE
        for c in p.get("classes") or []:
            assert max(c["class_sizes"]) <= MAX_CLASS_SIZE


def test_apply_refuses_malformed_lists_and_repeated_weeks(client, plans):  # noqa: F811
    a, week = plans["a"], MON.isoformat()
    _run_id, ver = _versions(client)

    def refused(**item):
        r = client.post("/api/planning/optimiser/apply", headers=PLANNER, json={
            "business_area": "OptBA", "apply_overtime": True, "plans": [{"plan_id": a, "version": ver[a], **item}]})
        assert r.status_code == 422, r.text
        return r.json()["detail"]

    for bad in (5, True, "x", {"week": week}):          # 5 and true were a 500
        assert "classes must be a list" in refused(classes=bad)
        assert "overtime must be a list" in refused(overtime=bad)
    # The same week twice: only the last value used to be written (7 of 17 hours).
    assert f"{week} is listed twice" in refused(overtime=[{"week": week, "hours": 10}, {"week": week, "hours": 7}])
    assert overtime(client, a, week) == pytest.approx(0)


def test_no_agency_rate_leaves_agency_out(client, plans):  # noqa: F811
    # RD9-5: a captive operation sets no agency rate. Every run was a 500; now agency is not a
    # lever and no unmet reason mentions it. With hiring off some weeks stay unmet.
    def save(costs):
        r = client.post("/api/cost/settings", headers=ADMIN, json={
            "scope": {"scope_type": "global"}, "effective_date": "2020-01-06", "settings": costs, "replace": True})
        assert r.status_code == 200, r.text

    save({k: v for k, v in COSTS.items() if k != "agency_cost_per_hour"})
    try:
        r = run(client, PLANNER, levers={"hiring": False})
    finally:
        save(COSTS)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "ok" and out["agency_offered"] is False and out["levers"]["agency"] is False
    assert out["summary"]["unmet_fte_weeks"] > 0 and out["unmet"]
    for u in out["unmet"]:
        assert "hiring switched off" in u["binding"] and "agency" not in str(u["binding"]).lower()
    assert run(client, PLANNER, levers={"hiring": False}).json()["agency_offered"] is True
