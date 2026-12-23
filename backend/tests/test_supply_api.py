"""Supply-model settings through the API with RLS: who may save them, validation,
the read-only preview and suggestions, and the plan / hiring solver using them."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

ADMIN = as_("sup-admin", ["capacity.admin"], tid="org-b")
PLANNER = as_("sup-planner", ["capacity.planner@SupplyBA"], tid="org-b")
OTHER_PLANNER = as_("sup-other", ["capacity.planner@OtherBA"], tid="org-b")
TENANT_PLANNER = as_("sup-tp", ["capacity.planner"], tid="org-b")
VIEWER = as_("sup-viewer", ["capacity.viewer@SupplyBA"], tid="org-b")
RECRUITER = as_("sup-hr", ["capacity.recruiter@SupplyBA"], tid="org-b")
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday())
SCOPE = {"scope_type": "hier", "business_area": "SupplyBA", "sub_business_area": "Cards", "channel": "Back Office", "site": "Leeds"}
BANDS = [{"from_months": 0, "to_months": 3, "rate_pct": 3, "basis": "weekly"},
         {"from_months": 3, "to_months": None, "rate_pct": 1, "basis": "weekly"}]


def save(c, headers, settings, scope=SCOPE, eff="2020-01-06"):
    return c.post("/api/forecast/settings", headers=headers, json={"scope": scope, "settings": settings, "effective_date": eff})


@pytest.fixture(scope="module")
def supply_plan(client):  # noqa: F811
    body = {"business_area": "SupplyBA", "sub_business_area": "Cards", "channels": ["Back Office"], "plan_name": "Supply plan",
            "plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": (MON + dt.timedelta(weeks=15)).isoformat(),
            "location": "UK", "site": "Leeds", "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    r = client.post("/api/planning/plan", json=body, headers=PLANNER)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_who_may_save_supply_settings(client):  # noqa: F811
    s = {"tenure_attrition_bands": BANDS, "leave_allowance_days": 25, "hiring_max_trainees": 20}
    assert save(client, PLANNER, s).status_code == 200
    # Viewer, recruiter and a planner of another business area cannot (API gate and RLS).
    assert save(client, VIEWER, s).status_code == 403
    assert save(client, RECRUITER, s).status_code == 403
    assert save(client, OTHER_PLANNER, s).status_code == 403
    # Organisation-wide settings need a tenant admin.
    assert save(client, TENANT_PLANNER, s, scope={"scope_type": "global"}).status_code == 403
    got = client.get("/api/forecast/settings", headers=VIEWER, params={
        "scope_type": "hier", "ba": "SupplyBA", "sba": "Cards", "channel": "Back Office", "site": "Leeds"}).json()["settings"]
    assert got["tenure_attrition_bands"][0]["rate_pct"] == 3 and got["hiring_max_trainees"] == 20


def test_invalid_supply_settings_get_422_with_reasons(client):  # noqa: F811
    r = save(client, PLANNER, {"tenure_attrition_bands": [{"from_months": 2, "to_months": 1, "rate_pct": 3}]})
    assert r.status_code == 422 and "greater than 'from'" in r.json()["detail"]
    r = save(client, PLANNER, {"leave_blackout": [{"start": "not a date"}], "hiring_min_class_size": 30, "hiring_max_trainees": 10})
    assert r.status_code == 422
    assert "start date" in r.json()["detail"] and "no class could ever start" in r.json()["detail"]


def test_preview_is_read_only_for_viewers(client):  # noqa: F811
    s = {"tenure_attrition_bands": BANDS, "leave_allowance_days": 26, "leave_max_daily_pct": 5,
         "training_events": [{"start": "2031-03-03", "end": "2031-03-09", "hours_per_week": 4, "share_pct": 50}]}
    r = client.post("/api/forecast/settings/supply-preview", headers=VIEWER,
                    json={"settings": s, "date": "2031-06-01", "scope": SCOPE, "ft_weekly_hours": 40})
    assert r.status_code == 200, r.text
    out = r.json()
    # 13 weeks at 3%: 0.97^13 = 67.30% left; then 1%/week.
    assert out["tenure"]["curve"][13]["remaining_pct"] == pytest.approx(67.297, abs=0.01)
    assert out["tenure"]["curve"][14]["band"] == "3+ m"
    # 2031 has 261 weekdays; a 5% daily cap places 13.05 of 26 days and warns.
    assert out["leave"]["placed_days"] == pytest.approx(13.05) and "cannot be" in out["warnings"][0]
    week = next(w for w in out["leave"]["weeks"] if w["week"] == "2031-03-03")
    assert week["training_pct"] == pytest.approx(5)  # 4 h × 50% ÷ 40 h
    bad = client.post("/api/forecast/settings/supply-preview", headers=VIEWER, json={"settings": {"leave_allowance_days": -1}})
    assert bad.status_code == 200 and bad.json()["errors"]
    assert client.post("/api/forecast/settings/supply-preview", headers=VIEWER, json={"settings": {"nope": 1}}).status_code == 422


def test_plan_uses_tenure_bands_and_calendar(client, supply_plan):  # noqa: F811
    assert save(client, PLANNER, {"tenure_attrition_bands": BANDS, "leave_allowance_days": 26}).status_code == 200
    cls = client.post("/api/planning/plan/new-hire/class", headers=PLANNER, json={"plan_id": supply_plan, "data": {
        "class_reference": "SUP-1", "training_start": MON.isoformat(), "training_weeks": 1, "nesting_weeks": 0,
        "grads_needed": 20, "status": "confirmed"}})
    assert cls.status_code == 200, cls.text
    res = client.post("/api/planning/plan/detail/compute", headers=VIEWER, json={"plan_id": supply_plan}).json()
    metrics = {r["metric"] for r in res["data"]["tables"]["attr"]}
    assert "Leavers 0–3 m tenure (#)" in metrics and "HC After Tenure Attrition (#)" in metrics
    shr = {r["metric"]: r for r in res["data"]["tables"]["shr"]}
    wk = (MON + dt.timedelta(weeks=3)).isoformat()
    assert shr["Planned Leave %"][wk] > 0
    assert shr["Planned Shrinkage %"][wk] == pytest.approx(shr["Other Shrinkage %"][wk] + shr["Planned Leave %"][wk], abs=0.02)
    # Hire week: nobody has left yet (tenure attrition starts with tenure week 1).
    train = next(r for r in res["data"]["tables"]["train"] if r["metric"] == "In Training (#)")
    assert train[MON.isoformat()] == pytest.approx(20)


def test_hiring_solver_respects_site_limits(client, supply_plan):  # noqa: F811
    # Demand of 80 FTE from week 8 with no other supply; trainer capacity 15, class size 10.
    scope = {k: v for k, v in SCOPE.items() if k != "scope_type"}
    rows = [{"week": (MON + dt.timedelta(weeks=i)).isoformat(), "total_fte": 80 if i >= 8 else 0} for i in range(16)]
    assert client.post("/api/demand", headers=PLANNER, json={"scope": scope, "rows": rows}).status_code == 200
    assert save(client, PLANNER, {"hiring_max_trainees": 15, "hiring_max_class_size": 10, "hiring_min_weeks_between_starts": 1,
                                  "hiring_recruiting_lead_weeks": 2}).status_code == 200
    hp = client.post("/api/planning/plan/hiring-plan", headers=VIEWER, json={
        "plan_id": supply_plan, "params": {"training_weeks": 2, "nesting_weeks": 1, "attrition_weekly_pct": 0}})
    assert hp.status_code == 200, hp.text
    hp = hp.json()
    # Recruiting lead time of 2 weeks counts from the first Monday start not in the past (review RB-8):
    # this week's Monday is already past unless today is Monday.
    first = MON if TODAY == MON else MON + dt.timedelta(weeks=1)
    assert hp["limits"]["max_trainees"] == 15 and hp["earliest_start_week"] == (first + dt.timedelta(weeks=2)).isoformat()
    assert all(c["grads_needed"] <= 10 for c in hp["classes"])
    # Never more than 15 trainees in any week (each class trains 2 weeks).
    load: dict[str, float] = {}
    for c in hp["classes"]:
        s = dt.date.fromisoformat(c["start_week"])
        for k in range(2):
            key = (s + dt.timedelta(weeks=k)).isoformat()
            load[key] = load.get(key, 0) + c["grads_needed"]
    assert max(load.values()) <= 15
    assert all(c["start_week"] >= hp["earliest_start_week"] for c in hp["classes"])
    assert hp["unclosed"] and hp["unclosed"][0]["message"]


def test_tenure_suggestions(client, supply_plan):  # noqa: F811
    """Bands apply from production (review R2-10): leavers before production (training /
    nesting drop-outs, covered by throughput) and agents still ramping up are left out."""
    wk = lambda n: (TODAY - dt.timedelta(weeks=n)).isoformat()  # noqa: E731
    roster = [{"brid": f"S{i}", "role": "Agent", "hire_date": wk(8)} for i in range(8)]
    roster += [{"brid": "L1", "role": "Agent", "hire_date": wk(15), "terminate_date": wk(5)},
               {"brid": "L2", "role": "Agent", "hire_date": wk(60), "terminate_date": wk(2)},
               # left in training (production was to start a week ago): a throughput loss
               {"brid": "L3", "role": "Agent", "hire_date": wk(5), "production_start": wk(1), "terminate_date": wk(3)},
               # still in training: not exposed to production attrition yet
               {"brid": "T1", "role": "Agent", "hire_date": wk(1)}]
    assert client.post("/api/planning/plan/table", headers=PLANNER, json={"plan_id": supply_plan, "name": "emp", "rows": roster}).status_code == 200
    r = client.get("/api/forecast/settings/tenure-suggestions", headers=VIEWER,
                   params={"ba": "SupplyBA", "sba": "Cards", "channel": "Back Office", "site": "Leeds"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["leavers"] == 2 and out["active"] == 8
    # Pre-production = 4 training weeks + Settings nesting (0 here; RB12-8: a 0 became 2).
    assert out["left_before_production"] == 1 and out["still_in_training_or_nesting"] == 1 and out["pre_production_weeks"] == 4
    first = out["bands"][0]
    assert first["leavers"] == 1 and first["active"] == 8 and first["suggested_weekly_pct"] > 0
    # Another business area's planner sees none of this roster (RLS).
    other = client.get("/api/forecast/settings/tenure-suggestions", headers=OTHER_PLANNER,
                       params={"ba": "SupplyBA", "sba": "Cards", "channel": "Back Office", "site": "Leeds"}).json()
    assert other["active"] == 0 and other["leavers"] == 0
