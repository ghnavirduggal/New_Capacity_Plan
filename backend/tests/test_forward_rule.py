"""Round-7 review: forward-looking numbers count the current period and later only
(calc.periods.forward_start; RB7-10, RB7-11, RB7-5)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc.periods import forward_start
from tests.test_api_db import DAVE, MON, client  # noqa: F401

TODAY = dt.date.today()
START = TODAY - dt.timedelta(days=TODAY.weekday()) - dt.timedelta(weeks=4)   # 4 past weeks, then 4 from this week


def _plan(c, ba, sba, ch, site, weekly_fte, agents, name, start=START, weeks=8):
    body = {"business_area": ba, "sub_business_area": sba, "channels": [ch], "plan_name": name, "plan_type": "FTE Demand Based",
            "start_week": start.isoformat(), "end_week": (start + dt.timedelta(weeks=weeks - 1)).isoformat(),
            "ft_weekly_hours": 40, "is_current": True, "location": "X", "site": site, "confirm_demote": True}
    r = c.post("/api/planning/plan", headers=DAVE, json=body)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    rows = [{"week": (start + dt.timedelta(weeks=i)).isoformat(), "total_fte": weekly_fte(i)} for i in range(weeks)]
    r = c.post("/api/demand", headers=DAVE, json={"scope": {"business_area": ba, "sub_business_area": sba, "channel": ch, "site": site},
                                                  "rows": rows, "default_shrinkage_pct": 30})
    assert r.status_code == 200, r.text
    roster = [{"brid": f"{name}{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(agents)]
    assert c.post("/api/planning/plan/table", headers=DAVE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    return pid


@pytest.fixture(scope="module")
def alloc(client):
    """Three back-office teams with 50 agents each. PastShort was short in the 4 past weeks only,
    PastOnly likewise, FutureShort is short from this week on."""
    past_short = _plan(client, "Alloc", "PastShort", "Back Office", "S", lambda i: 60 if i < 4 else 50, 50, "A")
    _plan(client, "Alloc", "PastOnly", "Back Office", "S", lambda i: 60 if i < 4 else 50, 50, "C")
    future_short = _plan(client, "Alloc", "FutureShort", "Back Office", "S", lambda i: 40 if i < 4 else 55, 50, "B")
    return {"a": past_short, "b": future_short}


def test_forward_start_per_grain():
    d = dt.date(2027, 3, 17)                                  # a Wednesday
    assert forward_start("week", d) == dt.date(2027, 3, 15)
    assert forward_start("month", d) == dt.date(2027, 3, 1)
    assert forward_start("day", d) == d
    assert forward_start("week", d, requested=dt.date(2027, 4, 5)) == dt.date(2027, 4, 5)   # a later start is kept
    assert forward_start("week", d, requested=dt.date(2027, 1, 4)) == dt.date(2027, 3, 15)  # an earlier one is not


def test_allocation_goes_to_teams_short_from_now_on(client, alloc):
    """RB7-10: 7 of 10 hires went to a team that was short only in weeks already gone."""
    r = client.post("/api/planning/plan/allocate", headers=DAVE,
                    json={"plan_id": alloc["a"], "target": 10, "basis": "shortfall", "integer": True}).json()
    got = {a["scope"].split("|")[1]: a["allocation"] for a in r["allocations"]}
    assert got == {"PastShort": 0, "PastOnly": 0, "FutureShort": 10}, got


def test_scope_balance_by_dimension_counts_current_and_future_weeks(client, alloc):
    r = client.post("/api/planning/plan/scope-balance-by-dimension", headers=DAVE,
                    json={"plan_id": alloc["a"], "dimension": "region"}).json()
    (group,) = r["groups"]                                   # every plan is "(unassigned)"
    rb = client.post("/api/planning/plan/rebalancing", headers=DAVE, json={"plan_id": alloc["a"], "policy": {}}).json()
    # Only FutureShort's 5 FTE from this week on (the old figure, 12.5, averaged the past weeks in),
    # the same total as Preview Rebalance, which already counted current and future weeks only.
    assert group["shortfall_fte"] == pytest.approx(5.0, abs=0.05)
    assert group["shortfall_fte"] == pytest.approx(rb["workforce"]["org_hiring"]["estimated_shortfall_fte"], abs=0.05)


def test_hiring_tab_further_need_counts_current_and_future_weeks(client, alloc):
    """RB7-11: 25 FTE (10 + 10 + 5) for teams whose only shortfall from this week on is 5."""
    d = client.post("/api/ops/hub", headers=DAVE, json={"tab": "hiring", "filters": {"ba": ["Alloc"]}}).json()["data"]
    assert d["kpis"]["further_hiring_need"] == pytest.approx(5.0, abs=0.01)
    # The weekly chart still shows the past weeks' gaps.
    assert any(w["hiring_need"] > 0 and w["week"] < forward_start("week").isoformat() for w in d["weekly"])


def test_ops_lending_insight_follows_the_lending_rule(client):
    """RB7-5: the Ops insight lent Collections Back Office in Manila to Retail Voice in Glasgow,
    while Preview Rebalance (same lending rule as the optimiser) said 0."""
    mon = dt.date.fromisoformat(MON)
    a = _plan(client, "Retail", "Lend", "Voice", "Glasgow", lambda i: 60, 50, "V", start=mon, weeks=4)          # 10 short
    _plan(client, "Collections", "Lend", "Back Office", "Manila", lambda i: 30, 50, "L", start=mon, weeks=4)   # 20 spare
    end = (mon + dt.timedelta(weeks=3)).isoformat()
    ops = client.post("/api/forecast/ops/summary", headers=DAVE,
                      json={"grain": "W", "start_date": mon.isoformat(), "end_date": end, "ba": ["Retail", "Collections"]}).json()["data"]
    org = ops["workforce"]["org_hiring"]
    rb = client.post("/api/planning/plan/rebalancing", headers=DAVE, json={"plan_id": a, "policy": {}}).json()["workforce"]
    assert org["lending_rule"] == "optimiser groups"
    assert org["potential_hiring_saved_fte"] == 0 == rb["org_hiring"]["potential_hiring_saved_fte"]
    assert not ops["workforce"]["rebalancing"]


# ---- Round 8 (RB8-4, RB8-5, RB8-7, RB8-9, BB8-1): the screens #75 missed ----------------------
# One plan, short by 10 FTE in the 4 past weeks only, exactly staffed from this week on: every
# forward-looking headline below is 0 / none (hand calc: required 50 = supply 50 from this week).

@pytest.fixture(scope="module")
def past_only(client):
    return _plan(client, "Fwd8", "PastOnly", "Back Office", "S", lambda i: 60 if i < 4 else 50, 50, "F8")


def test_pdf_pack_counts_shortfalls_from_this_week(client, past_only, monkeypatch):
    """RB8-4: the leadership pack listed the 4 past weeks as risks (Weeks short 4, peak 10)."""
    from app import pdf_pack
    seen = {}
    monkeypatch.setattr(pdf_pack, "build_pack", lambda pack: seen.update(pack) or b"%PDF-1.4 test")
    assert client.post("/api/planning/plan/pdf", headers=DAVE, json={"plan_id": past_only}).status_code == 200
    assert seen["kpis"]["weeks_short"] == 0 and seen["kpis"]["peak_shortfall"] == 0
    assert seen["kpis"]["short_from"] == forward_start("week").isoformat()
    assert seen["risks"] == []


def test_rollup_peak_need_and_periods_short_start_this_week(client, past_only):
    """RB8-5: the roll-up tiles said peak hiring need 10, periods short 4; the series keeps history."""
    r = client.post("/api/planning/rollup/hierarchy", headers=DAVE,
                    json={"dimension": "business", "path": {"ba": "Fwd8"}}).json()
    assert r["summary"]["peak_hiring_need"] == 0 and r["summary"]["periods_short"] == 0
    assert max(r["series"]["hiring_need"]) == pytest.approx(10.0, abs=0.05)     # the past is still charted
    assert all(c["peak_hiring_need"] == 0 and c["weeks_short"] == 0 for c in r["children"])


def test_scenario_compare_need_starts_this_week(client, past_only):
    """BB8-1: the compare columns said peak hiring need 10, weeks short 4."""
    r = client.post("/api/planning/plan/scenarios/compare", headers=DAVE, json={"plan_id": past_only}).json()
    base = r["columns"][0]["summary"]
    assert base["peak_hiring_need"] == 0 and base["weeks_short"] == 0


def test_hiring_solver_ignores_weeks_already_over(client, past_only):
    """RB8-7: the solver said 4 weeks short and warned "too soon" about weeks already gone."""
    r = client.post("/api/planning/plan/hiring-plan", headers=DAVE, json={"plan_id": past_only}).json()
    assert r["summary"]["weeks_short_before"] == 0 and r["too_soon_weeks"] == []
    assert r["summary"]["first_uncoverable_week"] is None


def test_ops_worst_shortfall_is_ahead(client, past_only):
    """RB8-9: "Worst shortfall: <a past week> ... a targeted fix there" for a shortfall that is over."""
    d = client.post("/api/ops/hub", headers=DAVE, json={"tab": "capacity", "filters": {
        "ba": ["Fwd8"], "start_date": START.isoformat(), "end_date": (START + dt.timedelta(weeks=7)).isoformat(),
        "grain": "W"}}).json()["data"]
    ins = d["insights"]
    assert ins["top_shortfalls"] == [] and ins["worst_gap"] == {}
    wf = d["waterfall"]["values"]
    assert wf[0] + wf[1] + wf[2] == pytest.approx(wf[3], abs=0.02)      # Supply + Shortfall - Surplus = Required


def test_risk_band_past_plan_no_data(client):
    """RB9-10: a plan wholly in the past showed demand uplifts beside FTE equal to the baseline
    (the demand dial applies from this week on). It now says there is nothing to staff."""
    pid = _plan(client, "Fwd9", "AllPast", "Back Office", "S", lambda i: 60, 50, "F9",
                start=START - dt.timedelta(weeks=20), weeks=4)
    r = client.post("/api/planning/plan/risk-band", headers=DAVE, json={"plan_id": pid, "cv": 0.1}).json()
    assert r["status"] == "no_data" and r["percentiles"] == [] and r["past_plan"] is True
