"""Cross-page data-flow tests.

Each test changes an input the way a page does (Settings, FTE Demand, Budget,
Shrinkage, New Hire, Roster) and checks that every page that should reflect
it (Plan Detail, Operational Dashboard, Planner Dataset, Capacity Roll-up,
Business-Area roll-up) shows the hand-computed number. Runs in its own tenant.
"""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

BOSS = as_("flow-admin", ["capacity.admin"], tid="org-b")
TODAY = dt.date.today()
# A Monday at least 3 weeks out, chosen so the 6-week span crosses a month end.
W0 = TODAY - dt.timedelta(days=TODAY.weekday()) + dt.timedelta(weeks=3)
WEEKS = [(W0 + dt.timedelta(weeks=i)).isoformat() for i in range(6)]
LAST_DAY = (W0 + dt.timedelta(weeks=6) - dt.timedelta(days=1)).isoformat()


def plan(c, ba, sba, ch, site, ptype="FTE Demand Based", weeks=6):
    body = {"business_area": ba, "sub_business_area": sba, "channels": [ch], "plan_name": f"{ba}-{sba}-{ch}-{site}-{ptype[:3]}",
            "plan_type": ptype, "start_week": WEEKS[0], "end_week": WEEKS[weeks - 1],
            "location": "UK", "site": site, "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    r = c.post("/api/planning/plan", json=body, headers=BOSS)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def scope(ba, sba, ch, site):
    return {"business_area": ba, "sub_business_area": sba, "channel": ch, "site": site}


def demand(c, ba, sba, ch, site, rows):
    r = c.post("/api/demand", headers=BOSS, json={"scope": scope(ba, sba, ch, site), "rows": rows, "default_shrinkage_pct": 30})
    assert r.status_code == 200, r.text


def agents(c, pid, n):
    r = c.post("/api/planning/plan/table", headers=BOSS, json={"plan_id": pid, "name": "emp",
               "rows": [{"brid": f"{pid}-{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(n)]})
    assert r.status_code == 200, r.text


def compute(c, pid, grain="week"):
    r = c.post("/api/planning/plan/detail/compute", headers=BOSS, json={"plan_id": pid, "grain": grain})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def metric(rows, name):
    found = next((r for r in rows if r["metric"] == name), None)
    assert found is not None, f"{name} not in {[r['metric'] for r in rows]}"
    return found


def periods(row):
    return {k: v for k, v in row.items() if k != "metric"}


# --------------------------------------------------------------------------- FTE Demand -> plan, all grains

def test_flat_weekly_demand_is_the_same_fte_at_every_grain(client):  # noqa: F811
    pid = plan(client, "FlowA", "Cards", "Back Office", "Leeds")
    demand(client, "FlowA", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 50} for w in WEEKS])
    agents(client, pid, 40)
    for grain in ("week", "month"):
        req = periods(metric(compute(client, pid, grain)["upper"], "FTE Required (#)"))
        assert req and all(v == pytest.approx(50, abs=0.01) for v in req.values()), (grain, req)
    day = periods(metric(compute(client, pid, "day")["upper"], "FTE Required (#)"))
    for d, v in day.items():
        assert v == pytest.approx(50 if dt.date.fromisoformat(d).weekday() < 5 else 0, abs=0.01), (d, v)


def test_monthly_demand_round_trips_at_month_grain(client):  # noqa: F811
    pid = plan(client, "FlowM", "Cards", "Back Office", "Leeds")
    months = sorted({(W0 + dt.timedelta(days=i)).replace(day=1).isoformat() for i in range(42)})
    demand(client, "FlowM", "Cards", "Back Office", "Leeds", [{"month": m, "total_fte": 30} for m in months])
    req = periods(metric(compute(client, pid, "month")["upper"], "FTE Required (#)"))
    assert req and all(v == pytest.approx(30, abs=0.01) for v in req.values()), req


# --------------------------------------------------------------------------- Plan -> Ops dashboard / Dataset / Roll-up

def test_ops_dashboard_matches_the_plan(client):  # noqa: F811
    pid = plan(client, "FlowB", "Cards", "Back Office", "Leeds")
    demand(client, "FlowB", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 50} for w in WEEKS])
    agents(client, pid, 40)
    f = {"start_date": WEEKS[0], "end_date": LAST_DAY, "ba": "FlowB"}
    for grain in ("W", "M"):
        data = client.post("/api/forecast/ops/summary", headers=BOSS, json={**f, "grain": grain}).json()["data"]
        assert data["kpis"]["required_fte"] == pytest.approx(50, abs=0.01), (grain, data["kpis"])
        assert data["kpis"]["supply_fte"] == pytest.approx(40, abs=0.01)
        assert data["kpis"]["gap_fte"] == pytest.approx(10, abs=0.01)  # ops convention: required - supply
        assert all(r["required_fte"] == pytest.approx(50, abs=0.01) for r in data["summary"]), data["summary"]
        assert data["bar"]["series"][0]["values"] == [pytest.approx(50, abs=0.01)]
        wf = data["waterfall"]["values"]
        assert wf[0] + wf[1] + wf[2] == pytest.approx(wf[3], abs=0.01)  # supply + shortfall - surplus = required
    ds = client.post("/api/forecast/dataset", headers=BOSS, json=f).json()
    wk = [r for r in ds["chart"] if dt.date.fromisoformat(r["date"]).weekday() < 5]
    assert wk and all(r["total_req_fte"] == pytest.approx(50, abs=0.01) for r in wk)
    roll = client.post("/api/planning/rollup/hierarchy", headers=BOSS,
                       json={"dimension": "business", "path": {"ba": "FlowB"}, "grain": "month"}).json()
    assert roll["summary"]["avg_required"] == pytest.approx(50, abs=0.01)
    assert roll["summary"]["avg_over_under"] == pytest.approx(-10, abs=0.01)


def test_multi_plan_ops_totals_and_channel_split(client):  # noqa: F811
    a = plan(client, "FlowC", "Cards", "Back Office", "Leeds")
    b = plan(client, "FlowC", "Loans", "Voice", "Glasgow")
    demand(client, "FlowC", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 30} for w in WEEKS])
    demand(client, "FlowC", "Loans", "Voice", "Glasgow", [{"week": w, "total_fte": 20} for w in WEEKS])
    agents(client, a, 35)
    agents(client, b, 10)
    data = client.post("/api/forecast/ops/summary", headers=BOSS,
                       json={"start_date": WEEKS[0], "end_date": LAST_DAY, "ba": "FlowC", "grain": "W"}).json()["data"]
    assert data["kpis"]["required_fte"] == pytest.approx(50, abs=0.01)
    assert data["kpis"]["supply_fte"] == pytest.approx(45, abs=0.01)
    pie = dict(zip(data["pie"]["labels"], data["pie"]["values"]))
    assert pie == {"Back Office": pytest.approx(30, abs=0.01), "Voice": pytest.approx(20, abs=0.01)}
    # Net gap 5, but the Voice plan alone is 10 short: hiring need is gross.
    assert data["workforce"]["org_hiring"]["estimated_shortfall_fte"] == pytest.approx(10, abs=0.01)
    assert data["workforce"]["org_hiring"]["estimated_surplus_fte"] == pytest.approx(5, abs=0.01)


# --------------------------------------------------------------------------- Settings -> plan (effective dated)

def test_settings_shrinkage_flows_with_effective_date(client):  # noqa: F811
    pid = plan(client, "FlowD", "Cards", "Back Office", "Leeds")
    demand(client, "FlowD", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 50} for w in WEEKS])
    r = client.post("/api/forecast/settings", headers=BOSS, json={
        "scope": {"scope_type": "hier", "business_area": "FlowD", "sub_business_area": "Cards", "channel": "Back Office"},
        "effective_date": WEEKS[2], "settings": {"bo_shrinkage_pct": 0.20}})
    assert r.status_code == 200, r.text
    prod = periods(metric(compute(client, pid)["upper"], "Productive FTE Required (#)"))
    assert prod[WEEKS[1]] == pytest.approx(35, abs=0.01)   # default 30% before the effective date
    assert prod[WEEKS[3]] == pytest.approx(40, abs=0.01)   # 20% from the effective date


# --------------------------------------------------------------------------- Budget -> plan

def test_budget_flows_to_plan_and_reads_back_without_site(client):  # noqa: F811
    pid = plan(client, "FlowE", "Cards", "Back Office", "")
    rows = [{"week": w, "budget_headcount": 45, "budget_sut_sec": 600} for w in WEEKS]
    r = client.post("/api/forecast/budget", headers=BOSS, json={"scope": scope("FlowE", "Cards", "Back Office", ""), "rows": rows})
    assert r.status_code == 200, r.text
    got = client.get("/api/forecast/budget", headers=BOSS, params={"ba": "FlowE", "subba": "Cards", "channel": "Back Office"}).json()
    assert len(got["rows"]) == 6
    bva = periods(metric(compute(client, pid)["tables"]["bva"], "Budgeted FTE (#)"))
    assert bva[WEEKS[0]] == pytest.approx(45, abs=0.01)


# --------------------------------------------------------------------------- Shrinkage page -> plan, per channel

def _voice_raw(ba, sba, day, base_h, ooo_h):
    return [{"date": day, "business area": ba, "sub business area": sba, "superstate": "SC_INCLUDED_TIME", "hours": base_h},
            {"date": day, "business area": ba, "sub business area": sba, "superstate": "SC_HOLIDAY", "hours": ooo_h}]


def _bo_raw(ba, sba, day, staff_h, down_h):
    return [{"date": day, "business area": ba, "sub business area": sba, "activity": "Staff Complement", "durationseconds": staff_h * 3600},
            {"date": day, "business area": ba, "sub business area": sba, "activity": "Downtime", "durationseconds": down_h * 3600}]


def test_shrinkage_uploads_are_kept_per_channel(client):  # noqa: F811
    voice_plan = plan(client, "FlowF", "Cards", "Voice", "Leeds")
    bo_plan = plan(client, "FlowF", "Cards", "Back Office", "Leeds")
    day = WEEKS[1]
    r = client.post("/api/forecast/shrinkage/raw", headers=BOSS, json={"kind": "bo", "rows": _bo_raw("FlowF", "Cards", day, 100, 20), "save": True})
    assert r.status_code == 200, r.text
    r = client.post("/api/forecast/shrinkage/raw", headers=BOSS, json={"kind": "voice", "rows": _voice_raw("FlowF", "Cards", day, 200, 10), "save": True})
    assert r.status_code == 200, r.text
    bo = periods(metric(compute(client, bo_plan)["tables"]["shr"], "OOO Shrinkage %"))
    vo = periods(metric(compute(client, voice_plan)["tables"]["shr"], "OOO Shrinkage %"))
    assert bo[WEEKS[1]] == pytest.approx(20, abs=0.01), bo     # BO upload survives the later Voice upload
    assert vo[WEEKS[1]] == pytest.approx(5, abs=0.01), vo      # and Voice is not mixed with BO


# --------------------------------------------------------------------------- New hire class -> plan supply

def test_new_hire_class_adds_supply_after_training_and_nesting(client):  # noqa: F811
    pid = plan(client, "FlowG", "Cards", "Back Office", "Leeds")
    agents(client, pid, 20)
    assert client.post("/api/forecast/settings", headers=BOSS, json={
        "scope": {"scope_type": "hier", "business_area": "FlowG", "sub_business_area": "Cards", "channel": "Back Office"},
        "effective_date": WEEKS[0], "settings": {"throughput_train_pct": 100, "throughput_nest_pct": 100, "planned_attrition_annual_pct": 0}}).status_code == 200
    r = client.post("/api/planning/plan/new-hire/class", headers=BOSS, json={"plan_id": pid, "data": {
        "training_start": WEEKS[0], "training_weeks": 1, "nesting_weeks": 1, "grads_needed": 10, "status": "confirmed"}})
    assert r.status_code == 200, r.text
    data = compute(client, pid)
    sup = periods(metric(data["upper"], "Projected Supply HC"))
    assert sup[WEEKS[0]] == pytest.approx(20, abs=0.01)
    assert sup[WEEKS[3]] == pytest.approx(30, abs=0.01)
    nh = periods(metric(data["tables"]["nh"], "Planned New Hire HC (#)"))
    assert sum(v or 0 for v in nh.values()) == pytest.approx(10, abs=0.01)


# --------------------------------------------------------------------------- Business-area roll-up math

def test_business_area_rollup_weights_aht_and_percentages(client):  # noqa: F811
    for sba, sut in (("Cards", 300), ("Loans", 600)):
        plan(client, "FlowH", sba, "Back Office", "Leeds", ptype="Volume Based")
        r = client.post("/api/uploads/timeseries", headers=BOSS, json={
            "kind": "bo_forecast", "scope_key": f"FlowH|{sba}|Back Office|Leeds", "mode": "replace",
            "rows": [{"date": w, "items": 1000 if sba == "Cards" else 3000, "sut_sec": sut} for w in WEEKS]})
        assert r.status_code == 200, r.text
    res = client.post("/api/planning/rollup", headers=BOSS, json={"business_area": "FlowH", "grain": "week"}).json()["data"]
    fw = res["tables"]["fw"]
    vol = periods(metric(fw, "Forecast"))
    aht = periods(metric(fw, "Forecast AHT/SUT"))
    assert vol[WEEKS[0]] == pytest.approx(4000, abs=0.01)
    assert aht[WEEKS[0]] == pytest.approx((1000 * 300 + 3000 * 600) / 4000, abs=0.01)   # volume-weighted, not summed
    for r in res["upper"]:
        if "%" in r["metric"]:
            assert all(v is None or 0 <= v <= 100 for v in periods(r).values()), r


# --------------------------------------------------------------------------- Dataflow panel

def test_dataflow_debug_lists_sources(client):  # noqa: F811
    pid = plan(client, "FlowI", "Cards", "Back Office", "Leeds")
    demand(client, "FlowI", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 10} for w in WEEKS])
    agents(client, pid, 3)
    r = client.get("/api/planning/plan/debug", headers=BOSS, params={"plan_id": pid})
    assert r.status_code == 200, r.text
    src = r.json()["sources"]
    assert src["fte_demand"]["rows"] == 6 and src["roster"]["rows"] == 3


# --------------------------------------------------------------------------- Accidental empty saves

_NEXT_MON = (dt.date.today() - dt.timedelta(days=dt.date.today().weekday()) + dt.timedelta(weeks=1)).isoformat()
EMPTY_SAVE = [  # (url, key in the POST body, one valid row, key in the GET reply)
    ("/api/forecast/headcount", "rows", {"Business Area": "Retail", "Level 4": "Cards", "BRID": "B1", "Full Name": "A"}, "rows"),
    ("/api/forecast/new-hire", "rows", {"business_area": "Retail", "class_reference": "NH-E1", "training_start": _NEXT_MON}, "rows"),
    ("/api/forecast/roster", "wide", {"BRID": "R1", "Business Area": "Retail"}, "wide"),
    ("/api/forecast/shrinkage", "rows", {"week": _NEXT_MON, "program": "Retail", "overall_pct": 30}, "rows"),
]


@pytest.mark.parametrize("url, body_key, row, get_key", EMPTY_SAVE, ids=[d[0].rsplit("/", 1)[-1] for d in EMPTY_SAVE])
def test_empty_save_does_not_wipe_org_data(client, url, body_key, row, get_key):  # noqa: F811
    """RE12-3: only headcount was stored before the empty saves, so the other three returned 200
    with nothing to lose and the test passed with their guards removed."""
    assert client.post(url, headers=BOSS, json={body_key: [row]}).status_code == 200
    stored = client.get(url, headers=BOSS).json()[get_key]
    assert len(stored) == 1
    r = client.post(url, headers=BOSS, json={body_key: []})
    assert r.status_code == 422 and "allow_empty" in r.text, r.text
    assert client.get(url, headers=BOSS).json()[get_key] == stored
    assert client.post(url, headers=BOSS, json={body_key: [], "allow_empty": True}).status_code == 200
    assert client.get(url, headers=BOSS).json()[get_key] == []


def test_empty_save_does_not_wipe_a_plan_roster(client):  # noqa: F811
    pid = plan(client, "FlowJ", "Cards", "Back Office", "Leeds")
    agents(client, pid, 2)
    r = client.post("/api/planning/plan/table", headers=BOSS, json={"plan_id": pid, "name": "emp", "rows": []})
    assert r.status_code == 422
    r = client.post("/api/planning/plan/table", headers=BOSS, json={"plan_id": pid, "name": "emp", "rows": [], "allow_empty": True})
    assert r.status_code == 200


# --------------------------------------------------------------------------- Scenario compare

def test_scenario_compare_summary_and_deltas(client):  # noqa: F811
    pid = plan(client, "FlowK", "Cards", "Back Office", "Leeds")
    demand(client, "FlowK", "Cards", "Back Office", "Leeds", [{"week": w, "total_fte": 50} for w in WEEKS])
    agents(client, pid, 40)
    r = client.post("/api/planning/plan/scenarios", headers=BOSS, json={"plan_id": pid, "name": "Demand +10%", "overrides": {"vol_delta": 10}})
    assert r.status_code == 200, r.text
    sid = r.json()["scenarios"][-1]["scenario_id"]
    cols = client.post("/api/planning/plan/scenarios/compare", headers=BOSS,
                       json={"plan_id": pid, "scenario_ids": ["baseline", sid]}).json()["columns"]
    assert [c["scenario_id"] for c in cols] == ["baseline", sid]
    base, up = cols[0]["summary"], cols[1]["summary"]
    assert base["avg_required"] == pytest.approx(50, abs=0.01) and base["avg_over_under"] == pytest.approx(-10, abs=0.01)
    assert up["avg_required"] == pytest.approx(55, abs=0.01) and up["peak_hiring_need"] == pytest.approx(15, abs=0.01)
    assert cols[1]["delta"]["avg_over_under"] == pytest.approx(-5, abs=0.01) and cols[0]["delta"]["avg_required"] == 0
    assert up["weeks_short"] == 6
    too_many = client.post("/api/planning/plan/scenarios/compare", headers=BOSS, json={"plan_id": pid, "scenario_ids": ["a", "b", "c", "d", "e"]})
    assert too_many.status_code == 422


def test_plan_rollup_view_combines_peers(client):  # noqa: F811
    a = plan(client, "FlowR", "Cards", "Back Office", "Leeds")
    b = plan(client, "FlowR", "Cards", "Voice", "Glasgow")
    c = plan(client, "FlowR", "Loans", "Back Office", "Leeds")
    for sba, ch, site, fte in (("Cards", "Back Office", "Leeds", 30), ("Cards", "Voice", "Glasgow", 20), ("Loans", "Back Office", "Leeds", 10)):
        demand(client, "FlowR", sba, ch, site, [{"week": w, "total_fte": fte} for w in WEEKS])
    for pid, n in ((a, 25), (b, 20), (c, 5)):
        agents(client, pid, n)
    def view(level):
        r = client.post("/api/planning/plan/rollup-view", headers=BOSS, json={"plan_id": a, "level": level, "grain": "week"})
        assert r.status_code == 200, r.text
        return r.json()["data"]
    sba = view("sba")
    assert len(sba["plans"]) == 2 and sba["value"] == "FlowR / Cards"
    req = next(r for r in sba["upper"] if r["metric"] == "FTE Required (#)")
    assert req[WEEKS[0]] == pytest.approx(50, abs=0.01)                      # 30 + 20
    shr = next(r for r in sba["tables"]["fw"] if r["metric"] == "Planned Shrinkage %")
    assert shr[WEEKS[0]] == pytest.approx(30, abs=0.01)                      # weighted, not 60
    ba = view("ba")
    assert len(ba["plans"]) == 3
    assert next(r for r in ba["upper"] if r["metric"] == "FTE Required (#)")[WEEKS[0]] == pytest.approx(60, abs=0.01)
    assert client.post("/api/planning/plan/rollup-view", headers=BOSS, json={"plan_id": a, "level": "x"}).status_code == 422


def test_billable_upload_keeps_volume_for_same_dates(client):  # noqa: F811
    key = "FlowS|Cards|Back Office|Leeds"
    vol = [{"date": WEEKS[0], "items": 1000, "sut_sec": 300}]
    bill = [{"date": WEEKS[0], "billable_hours": 400}]
    assert client.post("/api/uploads/timeseries", headers=BOSS, json={"kind": "bo_forecast", "scope_key": key, "mode": "replace", "rows": vol}).status_code == 200
    assert client.post("/api/uploads/timeseries", headers=BOSS, json={"kind": "bo_forecast", "scope_key": key, "mode": "append", "rows": bill}).status_code == 200
    pid = plan(client, "FlowS", "Cards", "Back Office", "Leeds", ptype="Volume Based")
    src = client.get("/api/planning/plan/debug", headers=BOSS, params={"plan_id": pid}).json()["sources"]
    assert src["volume_aht"]["bo_forecast"] == 1
    fw = compute(client, pid)["tables"]["fw"]
    assert metric(fw, "Forecast")[WEEKS[0]] == 1000 and metric(fw, "Forecast AHT/SUT")[WEEKS[0]] == 300


# --------------------------------------------------------------------------- Leaver files (attrition)

def ago(n):
    return (TODAY - dt.timedelta(weeks=n)).isoformat()


def leaver(brid, left, **extra):
    return {"BRID": brid, "Hire Date": ago(50), "Termination Date": ago(left), **extra}


def save_leavers(c, sc, rows, mode="replace", **more):
    return c.post("/api/forecast/attrition/raw", headers=BOSS, json={"scope": sc, "rows": rows, "save": True, "mode": mode, **more})


def attrition_history(c, sc):
    q = {"ba": sc["business_area"], "sba": sc["sub_business_area"], "channel": sc["channel"], "site": sc["site"]}
    weekly = c.get("/api/forecast/attrition", headers=BOSS, params=q)
    tenure = c.get("/api/forecast/settings/tenure-suggestions", headers=BOSS, params=q)
    assert weekly.status_code == tenure.status_code == 200, weekly.text + tenure.text
    return [(r["week"], r["leavers_fte"]) for r in weekly.json()["rows"]], tenure.json()["leavers"]


UNREADABLE = [{"BRID": "A", "Leave dt": ago(10)}]          # the leaving-date column is not recognised


def test_unreadable_leaver_file_does_not_wipe_the_history(client):  # noqa: F811
    sc = scope("LeaveA", "Cards", "Voice", "Leeds")
    assert save_leavers(client, sc, [leaver("A", 10), leaver("B", 6)]).status_code == 200
    before = attrition_history(client, sc)
    assert len(before[0]) == 2 and before[1] == 2
    for rows in ([], UNREADABLE):
        r = save_leavers(client, sc, rows)
        assert r.status_code == 422 and "Existing data was kept" in r.text, r.text
        # The page sends the weekly rows as a second call: refused too, as the history is still there.
        r = client.post("/api/forecast/attrition", headers=BOSS, json={"scope": sc, "rows": [], "mode": "replace"})
        assert r.status_code == 422, r.text
        assert attrition_history(client, sc) == before
    assert save_leavers(client, sc, [], allow_empty=True).status_code == 200      # cleared on purpose
    assert attrition_history(client, sc) == ([], 0)


def test_appended_leaver_file_keeps_the_stored_leavers(client):  # noqa: F811
    sc = scope("LeaveB", "Cards", "Voice", "Leeds")
    assert save_leavers(client, sc, [leaver("A", 10), leaver("B", 6)]).status_code == 200
    assert save_leavers(client, sc, [leaver("C", 3)], "append").status_code == 200
    weekly, tenure = attrition_history(client, sc)
    assert len(weekly) == 3 and tenure == 3                      # tenure suggestions used to see only "C"
    # A week in the new file replaces that week, in the weekly rows and in the leavers behind them.
    assert save_leavers(client, sc, [leaver("C", 3), leaver("D", 3)], "append").status_code == 200
    weekly, tenure = attrition_history(client, sc)
    assert [n for _w, n in weekly] == [1, 1, 2] and tenure == 4
    # A file with no readable leaving date is refused and loses nothing.
    assert save_leavers(client, sc, UNREADABLE, "append").status_code == 422
    assert attrition_history(client, sc) == (weekly, 4)


def test_replace_keeps_the_weeks_the_file_does_not_name(client):  # noqa: F811
    """Owner decision: past weeks stay for an audit, whatever the mode."""
    sc = scope("LeaveK", "Cards", "Voice", "Leeds")
    assert save_leavers(client, sc, [leaver("A", 10), leaver("B", 6)]).status_code == 200
    assert save_leavers(client, sc, [leaver("C", 6), leaver("D", 6), leaver("E", 2)], "replace").status_code == 200
    weekly, tenure = attrition_history(client, sc)
    assert [n for _w, n in weekly] == [1, 2, 1] and tenure == 4            # A; C and D instead of B; E
    r = client.post("/api/forecast/attrition", headers=BOSS, json={
        "scope": sc, "mode": "replace", "rows": [{"week": weekly[0][0], "program": "leavek", "leavers_fte": 9}]})
    assert r.status_code == 200, r.text
    assert [n for _w, n in attrition_history(client, sc)[0]] == [9, 2, 1]  # same area in another spelling: replaced


def test_tenure_suggestions_count_each_leaver_of_the_scope_once(client):  # noqa: F811
    pid = plan(client, "LeaveC", "Cards", "Back Office", "Leeds")
    r = client.post("/api/planning/plan/table", headers=BOSS, json={"plan_id": pid, "name": "emp", "rows": [
        {"brid": "X1", "role": "Agent", "hire_date": ago(50), "terminate_date": ago(5)}]})
    assert r.status_code == 200, r.text

    def leavers(rows, **q):
        r = save_leavers(client, {}, [{"Business Area": "LeaveC", **x} for x in rows])     # organisation-wide file
        assert r.status_code == 200, r.text
        r = client.get("/api/forecast/settings/tenure-suggestions", headers=BOSS, params={"ba": "LeaveC", **q})
        assert r.status_code == 200, r.text
        return r.json()["leavers"]

    full = {"sba": "Cards", "channel": "Back Office", "site": "Leeds"}
    for other in ({"Sub Business Area": "Loans"}, {"Channel": "Voice"}, {"Site": "Pune"}):
        assert leavers([leaver("Y", 5, **other)], **full) == 1, other        # only the roster's own leaver
        assert leavers([leaver("Y", 5, **other)]) == 2, other                # the whole business area: both
    assert leavers([leaver("Y", 5, **{"Sub Business Area": "cards", "LOB": "BO"})], **full) == 2
    assert leavers([leaver("Y", 5)], **full) == 2                            # names no sub-area: counts for all of them
    # The same person in the file and on the roster left once.
    assert leavers([leaver(" x1 ", 5)], **full) == 1
    # A file row that could not be used (no hire date) does not hide the roster's leaver.
    assert leavers([{"BRID": "X1", "Termination Date": ago(5)}], **full) == 1


# --------------------------------------------------------------------------- Clearing uploads

def test_volume_upload_can_be_cleared_on_purpose(client):  # noqa: F811
    def send(rows, **more):
        return client.post("/api/uploads/timeseries", headers=BOSS, json={
            "kind": "voice_forecast", "scope_key": "ClearA|Cards|Voice", "rows": rows, "mode": "replace", **more})

    assert send([{"date": WEEKS[0], "volume": 10, "aht_sec": 300}]).status_code == 200
    r = send([])
    assert r.status_code == 422 and "allow_empty" in r.text
    r = send([], mode="append", allow_empty=True)
    assert r.status_code == 200 and r.json()["total"] == 1       # nothing to add: the stored rows stay
    r = send([], allow_empty=True)
    assert r.status_code == 200 and r.json()["total"] == 0, r.text
