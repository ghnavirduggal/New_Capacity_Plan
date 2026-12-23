"""Cost view through the API and the database: who may see and change costs.

Costs are visible to planners and admins of the plan's business area only. Viewers
and recruiters get plans without any cost figures (API), and the cost settings
table returns them no rows (RLS, migration 007).
"""

from __future__ import annotations

import datetime as dt
import io

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

psycopg = pytest.importorskip("psycopg")
from tests.pg import create_database  # noqa: E402

TENANT_ADMIN = as_("cost-admin", ["capacity.admin"], tid="org-b")
PLANNER = as_("cost-planner", ["capacity.planner@CostBA"], tid="org-b")
OTHER_PLANNER = as_("cost-other", ["capacity.planner@OtherBA", "capacity.viewer@CostBA"], tid="org-b")
VIEWER = as_("cost-viewer", ["capacity.viewer@CostBA"], tid="org-b")
RECRUITER = as_("cost-hr", ["capacity.recruiter@CostBA"], tid="org-b")
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday()) + dt.timedelta(weeks=1)
END = MON + dt.timedelta(weeks=9)

# Loaded cost 36,400 INR a year = 700 a week; 1 INR = 0.01 GBP.
GLOBAL = {"reporting_currency": "GBP", "fx_rates": {"INR": 0.01}, "annual_cost_per_fte": 36400, "cost_per_hire": 1000,
          "agency_cost_per_hour": 25}


@pytest.fixture(scope="module")
def cost_plan(client):  # noqa: F811
    ok = client.post("/api/cost/settings", headers=TENANT_ADMIN, json={
        "scope": {"scope_type": "global"}, "effective_date": "2020-01-06", "settings": GLOBAL})
    assert ok.status_code == 200, ok.text
    ok = client.post("/api/cost/settings", headers=TENANT_ADMIN, json={
        "scope": {"scope_type": "site", "site": "Pune"}, "effective_date": "2020-01-06", "settings": {"currency": "INR"}})
    assert ok.status_code == 200, ok.text
    body = {"business_area": "CostBA", "sub_business_area": "Cards", "channels": ["Back Office"], "plan_name": "Cost plan",
            "plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": END.isoformat(), "location": "India",
            "site": "Pune", "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    pid = client.post("/api/planning/plan", json=body, headers=TENANT_ADMIN).json()["id"]
    d = client.post("/api/demand", headers=PLANNER, json={
        "scope": {"business_area": "CostBA", "sub_business_area": "Cards", "channel": "Back Office", "site": "Pune"},
        "rows": [{"week": (MON + dt.timedelta(weeks=k)).isoformat(), "productive_fte": 14} for k in range(10)],
        "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text
    roster = [{"brid": f"C{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(10)]
    assert client.post("/api/planning/plan/table", headers=PLANNER, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    return pid


def compute(c, pid, headers, grain="week"):
    r = c.post("/api/planning/plan/detail/compute", headers=headers, json={"plan_id": pid, "grain": grain})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def crow(data, metric):
    return next(r for r in data["cost"]["rows"] if r["metric"] == metric)


def test_who_may_change_cost_settings(client, cost_plan):  # noqa: F811
    # Tenant-wide scopes need a tenant admin; a business-area planner may set their own BA only.
    g = {"scope": {"scope_type": "global"}, "settings": {"annual_cost_per_fte": 1}}
    assert client.post("/api/cost/settings", headers=PLANNER, json=g).status_code == 403
    site = {"scope": {"scope_type": "site", "site": "Pune"}, "settings": {"currency": "INR"}}
    assert client.post("/api/cost/settings", headers=PLANNER, json=site).status_code == 403
    mine = {"scope": {"scope_type": "ba", "ba": "CostBA"}, "effective_date": "2099-01-05", "settings": {"cost_per_hire": 2000}}
    assert client.post("/api/cost/settings", headers=PLANNER, json=mine).status_code == 200
    theirs = {"scope": {"scope_type": "ba", "ba": "OtherBA"}, "settings": {"cost_per_hire": 2000}}
    assert client.post("/api/cost/settings", headers=PLANNER, json=theirs).status_code == 403
    for who in (VIEWER, RECRUITER):
        assert client.post("/api/cost/settings", headers=who, json=mine).status_code == 403
        assert client.get("/api/cost/settings", headers=who, params={"scope_type": "global"}).status_code == 403
        assert client.get("/api/cost/scopes", headers=who).status_code == 403
    # A planner elsewhere cannot read this business area's cost settings.
    assert client.get("/api/cost/settings", headers=OTHER_PLANNER, params={"scope_type": "ba", "ba": "CostBA"}).status_code == 403
    got = client.get("/api/cost/settings", headers=PLANNER, params={"scope_type": "ba", "ba": "CostBA"}).json()
    assert got["can_edit"] is True and got["versions"][0]["settings"] == {"cost_per_hire": 2000.0}
    scopes = client.get("/api/cost/scopes", headers=PLANNER).json()
    assert {s["scope_key"] for s in scopes["scopes"]} >= {"global", "site|Pune", "CostBA"}
    assert scopes["can_edit_tenant_wide"] is False
    # Remove the far-future version again.
    rm = {"scope": {"scope_type": "ba", "ba": "CostBA"}, "effective_date": "2099-01-05"}
    assert client.post("/api/cost/settings/delete", headers=PLANNER, json=rm).status_code == 200


def test_validation_gives_reasons(client):  # noqa: F811
    bad = [({"scope": {"scope_type": "ba", "ba": "CostBA"}, "settings": {"fx_rates": {"INR": 0.01}}}, "global"),
           ({"scope": {"scope_type": "ba", "ba": "CostBA"}, "settings": {"annual_cost_per_fte": -5}}, "between"),
           ({"scope": {"scope_type": "ba", "ba": "CostBA"}, "settings": {"currency": "rupees"}}, "3-letter"),
           ({"scope": {"scope_type": "ba", "ba": "CostBA"}, "settings": {"salary": 1}}, "unknown"),
           ({"scope": {"scope_type": "site"}, "settings": {}}, "site"),
           ({"scope": {"scope_type": "galaxy"}, "settings": {}}, "scope_type"),
           ({"scope": {"scope_type": "ba", "ba": "CostBA"}, "effective_date": "soon", "settings": {}}, "effective_date")]
    for body, reason in bad:
        r = client.post("/api/cost/settings", headers=PLANNER, json=body)
        assert r.status_code == 422 and reason in r.json()["detail"], (body, r.text)


def test_planner_sees_cost_rows_viewer_and_recruiter_do_not(client, cost_plan):  # noqa: F811
    data = compute(client, cost_plan, PLANNER)
    w = MON.isoformat()
    # 10 FTE x 700 INR a week; required 14 / 0.7 = 20 FTE, so the gap costs 10 x 700.
    assert data["cost"]["currency"] == "INR" and data["cost"]["fx_to_reporting"] == 0.01
    assert crow(data, "Supply Cost")[w] == pytest.approx(7000)
    assert crow(data, "Cost of FTE Gap")[w] == pytest.approx(7000)
    assert data["meta"]["cost_visible"] is True
    for who in (VIEWER, RECRUITER, OTHER_PLANNER):
        d = compute(client, cost_plan, who)
        assert "cost" not in d and d["meta"]["cost_visible"] is False
    # The saved snapshot (readable by viewers) carries no cost.
    snap = client.get("/api/planning/plan/table", headers=VIEWER, params={"plan_id": cost_plan, "name": "upper"}).json()["rows"]
    assert snap and not any("Cost" in r["metric"] for r in snap)
    month = compute(client, cost_plan, PLANNER, "month")
    assert month["cost"]["rows"][0]["metric"] == "Supply Cost"


def test_close_the_gap_is_analysis_only(client, cost_plan):  # noqa: F811
    assert client.post("/api/planning/plan/approval", headers=TENANT_ADMIN,
                       json={"plan_id": cost_plan, "action": "submit"}).json()["status"] == "submitted"
    r = client.post("/api/planning/plan/close-gap", headers=PLANNER, json={"plan_id": cost_plan})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "ok" and out["weeks_short"] == 10 and out["gap_fte"][MON.isoformat()] == pytest.approx(10)
    opt = {o["key"]: o for o in out["options"]}
    # Agency: 10 FTE x 40 h x 25 INR x 10 weeks = 100,000 INR = 1,000 GBP.
    assert opt["agency"]["cost"] == pytest.approx(100000) and opt["agency"]["cost_reporting"] == pytest.approx(1000)
    # Hiring needs 4 weeks (4 training + Settings nesting 0, RB12-8): the first weeks cannot be
    # covered in time.
    assert opt["hiring"]["weeks_not_covered_count"] >= 3
    # Not an edit: the plan stays submitted.
    st = client.get("/api/planning/plan/approval", headers=PLANNER, params={"plan_id": cost_plan}).json()
    assert st["status"] == "submitted"
    for who in (VIEWER, RECRUITER, OTHER_PLANNER):
        assert client.post("/api/planning/plan/close-gap", headers=who, json={"plan_id": cost_plan}).status_code == 403
    assert client.post("/api/planning/plan/close-gap", headers=PLANNER, json={"plan_id": cost_plan, "params": [1]}).status_code == 422


def test_cost_in_scenarios_compare_rollup_and_export(client, cost_plan):  # noqa: F811
    assert client.post("/api/planning/plan/scenarios", headers=PLANNER, json={
        "plan_id": cost_plan, "name": "More attrition", "overrides": {"attr_delta": 5}}).status_code == 200
    sc = client.post("/api/planning/plan/scenarios/compare", headers=PLANNER, json={"plan_id": cost_plan}).json()
    base, other = sc["columns"][0], sc["columns"][1]
    assert sc["currency"] == "INR" and base["summary"]["total_cost"] == pytest.approx(70000)   # 10 weeks x 7,000
    assert other["summary"]["total_cost"] < base["summary"]["total_cost"] and other["delta"]["total_cost"] < 0
    sv = client.post("/api/planning/plan/scenarios/compare", headers=VIEWER, json={"plan_id": cost_plan}).json()
    assert "total_cost" not in sv["columns"][0]["summary"] and sv["cost_visible"] is False

    cmp_ = client.post("/api/planning/plan/compare", headers=PLANNER, json={"plan_id": cost_plan, "compare_id": cost_plan}).json()
    assert cmp_["cost"]["currency"] == "GBP" and cmp_["cost"]["current_total"] == pytest.approx(700)
    assert cmp_["cost"]["difference"] == 0
    assert "cost" not in client.post("/api/planning/plan/compare", headers=VIEWER,
                                     json={"plan_id": cost_plan, "compare_id": cost_plan}).json()

    ru = client.post("/api/planning/rollup", headers=PLANNER, json={"business_area": "CostBA"}).json()["data"]
    assert ru["cost"]["currency"] == "GBP" and ru["cost"]["total"] == pytest.approx(700)
    rv = client.post("/api/planning/plan/rollup-view", headers=PLANNER, json={"plan_id": cost_plan, "level": "ba"}).json()["data"]
    assert rv["cost"]["total"] == pytest.approx(700)
    assert "cost" not in client.post("/api/planning/rollup", headers=VIEWER, json={"business_area": "CostBA"}).json()["data"]

    from openpyxl import load_workbook

    def sheets(headers):
        x = client.post("/api/planning/plan/export", headers=headers, json={"plan_id": cost_plan})
        assert x.status_code == 200
        return load_workbook(io.BytesIO(x.content)).sheetnames

    assert "COST (INR)" in sheets(PLANNER)
    assert not any(s.startswith("COST") for s in sheets(VIEWER))
    assert not any(s.startswith("COST") for s in sheets(RECRUITER))


# ---- Row-level security on app.cost_settings ---------------------------------------

ISS = "https://idp.example.test/"
PEOPLE = {
    "dave": ("org-a", ["capacity.admin"]),
    "alice": ("org-a", ["capacity.planner@Retail", "capacity.viewer@Cards"]),
    "bob": ("org-a", ["capacity.viewer@Retail"]),
    "rita": ("org-a", ["capacity.recruiter@Retail"]),
    "carol": ("org-b", ["capacity.admin"]),
}


class Session:
    def __init__(self, dsns, subject):
        self.conn = psycopg.connect(dsns["app"])
        if subject:
            tenant, roles = PEOPLE[subject]
            self.conn.execute("SELECT * FROM app.begin_request(%s, %s, %s, %s, %s, %s)",
                              (ISS, subject, tenant, subject.title(), f"{subject}@example.test", roles))

    def keys(self):
        return {r[0] for r in self.conn.execute("SELECT scope_key FROM app.cost_settings").fetchall()}

    def put(self, key):
        self.conn.execute("INSERT INTO app.cost_settings (scope_key, versions) VALUES (%s, '[]')", (key,))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.conn.rollback()
        self.conn.close()


@pytest.fixture(scope="module")
def rls_db(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"})
    with Session(dsns, "dave") as s:
        for key in ("global", "site|Pune", "Retail", "Cards"):
            s.put(key)
        s.conn.commit()
    return dsns


def test_rls_cost_settings_read(rls_db):
    with Session(rls_db, "dave") as s:
        assert s.keys() == {"global", "site|Pune", "Retail", "Cards"}
    with Session(rls_db, "alice") as s:   # planner in Retail, viewer in Cards
        assert s.keys() == {"global", "site|Pune", "Retail"}
    for who in ("bob", "rita"):            # viewer / recruiter: no costs at all
        with Session(rls_db, who) as s:
            assert s.keys() == set()
    with Session(rls_db, "carol") as s:    # another tenant
        assert s.keys() == set()
    with Session(rls_db, None) as s:       # no request context: fails closed
        assert s.keys() == set()


@pytest.mark.parametrize("who,key,allowed", [
    ("alice", "Retail|site|Leeds", True), ("alice", "retail|site|York", True),
    ("alice", "global2", False), ("alice", "site|Leeds", False), ("alice", "Cards|site|Leeds", False),
    ("bob", "Retail|site|Leeds", False), ("rita", "Retail|site|Leeds", False),
    ("dave", "site|Leeds", True),
])
def test_rls_cost_settings_write(rls_db, who, key, allowed):
    with Session(rls_db, who) as s:
        if allowed:
            s.put(key)
        else:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                s.put(key)


def test_rls_planner_cannot_change_tenant_wide_rows(rls_db):
    with Session(rls_db, "alice") as s:
        cur = s.conn.execute("UPDATE app.cost_settings SET versions = '[{}]' WHERE scope_key IN ('global', 'site|Pune')")
        assert cur.rowcount == 0
        assert s.conn.execute("DELETE FROM app.cost_settings WHERE scope_key = 'global'").rowcount == 0


def _cost_tab(c, headers):
    r = c.post("/api/ops/hub", headers=headers, json={"tab": "cost", "filters": {
        "start_date": MON.isoformat(), "end_date": (END + dt.timedelta(days=6)).isoformat(), "ba": ["CostBA"], "grain": "W"}})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_ops_cost_tab_totals_match_the_plan(client, cost_plan):  # noqa: F811
    """The plan's cost moved to Operational Dashboard › Cost: the same figures, in the reporting
    currency, per period, per business area and per plan."""
    cost = compute(client, cost_plan, PLANNER)["cost"]
    fx = cost["fx_to_reporting"]
    row = next(r for r in cost["rows"] if r["metric"] == "Total Cost")
    want = sum(v * fx for k, v in row.items() if k != "metric" and isinstance(v, (int, float)))
    gap_row = next(r for r in cost["rows"] if r["metric"] == "Cost of FTE Gap")
    want_gap = sum(v * fx for k, v in gap_row.items() if k != "metric" and isinstance(v, (int, float)))
    d = _cost_tab(client, PLANNER)
    assert d["currency"] == "GBP" and d["hidden_business_areas"] == []
    assert d["total_cost"] == pytest.approx(want, abs=0.05)
    assert d["gap_cost"] == pytest.approx(want_gap, abs=0.05)
    assert d["breakdown"] == [{"name": "CostBA", "plans": 1, "total_cost": pytest.approx(want, abs=0.05),
                               "gap_cost": pytest.approx(want_gap, abs=0.05)}]
    assert [p["plan_id"] for p in d["plans"]] == [cost_plan]
    total_row = next(r for r in d["rows"] if r["metric"] == "Total Cost")
    assert sum(v for k, v in total_row.items() if k != "metric") == pytest.approx(want, abs=0.05)
    assert _cost_tab(client, TENANT_ADMIN)["total_cost"] == pytest.approx(want, abs=0.05)   # admins: every BA


@pytest.mark.parametrize("who", [VIEWER, RECRUITER, OTHER_PLANNER])
def test_ops_cost_tab_hides_costs_without_planner_rights(client, cost_plan, who):  # noqa: F811
    d = _cost_tab(client, who)
    assert d["rows"] == [] and d["plans"] == [] and d["breakdown"] == [] and d["total_cost"] is None
    assert d["hidden_business_areas"] == ["CostBA"]              # the plan is readable, its cost is not


@pytest.mark.parametrize("grain", ["D", "W", "M", "Q", "Y"])
def test_cost_tab_clips_to_exact_days(client, cost_plan, grain):  # noqa: F811
    """RD9-1: a 14-day range starting mid-week costing 140 showed 210 at Week grain and 350 at
    Month (whole edge periods counted). Only the days inside the range count, at every grain."""
    lo, hi = MON + dt.timedelta(days=2), MON + dt.timedelta(days=15)
    full = client.post("/api/ops/hub", headers=PLANNER, json={"tab": "cost", "filters": {
        "start_date": lo.isoformat(), "end_date": hi.isoformat(), "ba": ["CostBA"], "grain": "D"}}).json()["data"]
    d = client.post("/api/ops/hub", headers=PLANNER, json={"tab": "cost", "filters": {
        "start_date": lo.isoformat(), "end_date": hi.isoformat(), "ba": ["CostBA"], "grain": grain}}).json()["data"]
    assert d["total_cost"] == pytest.approx(full["total_cost"], abs=0.05)
    total_row = next(r for r in d["rows"] if r["metric"] == "Total Cost")
    assert sum(v for k, v in total_row.items() if k != "metric") == pytest.approx(full["total_cost"], abs=0.05)
    assert d["grain"] == {"D": "day", "W": "week", "M": "month", "Q": "quarter", "Y": "year"}[grain]
    if grain == "W":
        assert d["partial_periods"] == [MON.isoformat(), (MON + dt.timedelta(weeks=2)).isoformat()]


def test_flow_in_range_is_grain_invariant():
    from app.calc.periods import flow_in_range
    vals = {(dt.date(2026, 12, 20) + dt.timedelta(days=i)).isoformat(): 10.0 for i in range(60)}
    lo, hi = dt.date(2026, 12, 30), dt.date(2027, 1, 12)
    totals = {g: sum(flow_in_range(vals, lo, hi, g).values()) for g in "DWMQY"}
    assert set(totals.values()) == {140.0}
    assert flow_in_range(vals, lo, hi, "Q") == {"2026-Q4": 20.0, "2027-Q1": 120.0}


def test_cost_save_on_an_existing_date_needs_replace(client):  # noqa: F811
    """RD12-5: the page opened on the latest version's date, so a routine save replaced that
    past version and re-priced every plan from it. Replacing now needs replace: true."""
    scope = {"scope_type": "site", "site": "Replace City"}
    first = {"scope": scope, "effective_date": "2030-01-07", "settings": {"annual_cost_per_fte": 30000}}
    assert client.post("/api/cost/settings", headers=TENANT_ADMIN, json=first).status_code == 200
    again = {**first, "settings": {"annual_cost_per_fte": 40000}}
    r = client.post("/api/cost/settings", headers=TENANT_ADMIN, json=again)
    assert r.status_code == 409 and "replace" in r.text
    newer = {**again, "effective_date": "2030-02-04"}
    r = client.post("/api/cost/settings", headers=TENANT_ADMIN, json=newer)
    assert r.status_code == 200 and [v["effective_date"] for v in r.json()["versions"]] == ["2030-01-07", "2030-02-04"]
    r = client.post("/api/cost/settings", headers=TENANT_ADMIN, json={**again, "replace": True})
    assert r.status_code == 200
    assert r.json()["versions"][0]["settings"]["annual_cost_per_fte"] == 40000


def _ba_cost(c, headers, ba, cost, eff="2020-01-06"):
    return c.post("/api/cost/settings", headers=headers, json={
        "scope": {"scope_type": "ba", "ba": ba}, "effective_date": eff, "settings": {"annual_cost_per_fte": cost}})


def test_one_cost_row_per_scope_whatever_the_case_and_spaces(client):  # noqa: F811
    """A second spelling used to make a second row, and either could price the plans."""
    assert _ba_cost(client, TENANT_ADMIN, "Spaced  Bank", 30000).json()["scope_key"] == "Spaced  Bank"
    r = _ba_cost(client, TENANT_ADMIN, "spaced BANK", 60000, "2020-01-13")
    assert r.status_code == 200 and r.json()["scope_key"] == "Spaced  Bank" and len(r.json()["versions"]) == 2
    rows = [s["scope_key"] for s in client.get("/api/cost/scopes", headers=TENANT_ADMIN).json()["scopes"]]
    assert [k for k in rows if "aced" in k.lower()] == ["Spaced  Bank"]
    got = client.get("/api/cost/settings", headers=TENANT_ADMIN, params={"scope_type": "ba", "ba": "Spaced Bank"}).json()
    assert [v["effective_date"] for v in got["versions"]] == ["2020-01-06", "2020-01-13"]
    # Deleting finds the same row, and another business area's planner still cannot.
    gone = {"scope": {"scope_type": "ba", "ba": "SPACED Bank"}, "effective_date": "2020-01-06"}
    assert client.post("/api/cost/settings/delete", headers=PLANNER, json=gone).status_code == 403
    r = client.post("/api/cost/settings/delete", headers=TENANT_ADMIN, json=gone)
    assert r.status_code == 200 and [v["effective_date"] for v in r.json()["versions"]] == ["2020-01-13"]


def test_deleting_a_cost_version_is_recorded_without_figures(client, cost_plan):  # noqa: F811
    assert _ba_cost(client, PLANNER, "CostBA", 41234, "2019-01-07").status_code == 200
    r = client.post("/api/cost/settings/delete", headers=PLANNER, json={
        "scope": {"scope_type": "ba", "ba": "CostBA"}, "effective_date": "2019-01-07"})
    assert r.status_code == 200, r.text
    h = client.get("/api/planning/plan/history", headers=VIEWER, params={"plan_id": cost_plan, "type": "data"})
    e = next(x for x in h.json()["entries"] if x["summary"] == "deleted cost settings version")
    assert e["details"] == ["Scope: CostBA", "Effective from 2019-01-07"] and "41234" not in h.text
