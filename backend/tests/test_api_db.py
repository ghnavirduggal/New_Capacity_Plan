"""End-to-end API tests against a real PostgreSQL with RLS.

Each request goes through JWT verification -> API role gate -> RLS-scoped
transaction, exactly as in production.
"""

from __future__ import annotations

import datetime as dt
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

pytest.importorskip("psycopg")
from app.config import Settings  # noqa: E402
from app.db import create_pool  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.pg import create_database  # noqa: E402

ISSUER = "https://idp.example.test/"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
MON = (dt.date.today() - dt.timedelta(days=dt.date.today().weekday()) + dt.timedelta(weeks=2)).isoformat()


@pytest.fixture(scope="module")
def client(admin_dsn):
    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"})
    settings = Settings(env="production", oidc_issuer=ISSUER, oidc_audience="capacity-api",
                        oidc_jwks_url="https://idp.example.test/jwks", allowed_hosts=["testserver"],
                        rate_limit_per_minute=100000, tenant_claim="tid")
    pool = create_pool(dsns["app"], 4)
    pool.wait()
    app = create_app(settings, pool=pool)
    app.state.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key()))
    with TestClient(app) as c:
        yield c
    pool.close()


def as_(sub, roles, tid="org-a"):
    now = int(time.time())
    tok = jwt.encode({"sub": sub, "iss": ISSUER, "aud": "capacity-api", "iat": now, "exp": now + 6 * 3600, "roles": roles,
                      "tid": tid, "name": sub.title(), "email": f"{sub}@example.test"}, KEY, algorithm="RS256", headers={"kid": "k"})
    return {"Authorization": f"Bearer {tok}"}


ALICE = as_("alice", ["capacity.planner@Retail", "capacity.viewer@Cards"])
BOB = as_("bob", ["capacity.viewer@Retail"])
DAVE = as_("dave", ["capacity.admin"])
ERIN = as_("erin", ["capacity.planner"])
MALLORY = as_("mallory", ["capacity.admin"], tid="org-b")
NOBODY = as_("nobody", [])


def new_plan(c, headers, ba="Retail", name="FTE plan", ptype="FTE Demand Based", channel="Back Office"):
    body = {"business_area": ba, "sub_business_area": "Cards", "channels": [channel], "plan_name": name, "plan_type": ptype,
            "start_week": MON, "end_week": (dt.date.fromisoformat(MON) + dt.timedelta(weeks=7)).isoformat(),
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "is_current": True, "location": "UK", "site": "Glasgow",
            "confirm_demote": True}
    return c.post("/api/planning/plan", json=body, headers=headers)


def upper(res, metric):
    return next(r for r in res["data"]["upper"] if r["metric"] == metric)


def test_fte_demand_plan_end_to_end(client):
    r = new_plan(client, ALICE)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    # Forecasting team shares weekly productive FTE demand; total is derived.
    d = client.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": MON, "productive_fte": 35}], "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text
    assert d.json()["rows"][0]["total_fte"] == pytest.approx(50)
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(40)]
    assert client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    cls = client.post("/api/planning/plan/new-hire/class", headers=ALICE, json={"plan_id": pid, "data": {
        "grads_needed": 10, "training_start": MON, "training_weeks": 2, "nesting_weeks": 1}})
    assert cls.status_code == 200 and cls.json()["rows"][0]["class_reference"].startswith(f"NH-{pid}-")
    res = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"}).json()
    assert upper(res, "FTE Required (#)")[MON] == pytest.approx(50)
    assert upper(res, "Projected Supply HC")[MON] == pytest.approx(40)
    assert upper(res, "FTE Over/Under (#)")[MON] == pytest.approx(-10)
    # Persisted snapshot is what the plan page loads.
    snap = client.get(f"/api/planning/plan/table?plan_id={pid}&name=upper", headers=ALICE).json()["rows"]
    assert snap and snap[0]["metric"] == "FTE Required (#)"
    # Hiring solver proposes classes for the shortfall.
    hp = client.post("/api/planning/plan/hiring-plan", headers=ALICE, json={"plan_id": pid, "params": {"training_weeks": 0, "nesting_weeks": 0}}).json()
    assert hp["status"] == "ok" and hp["summary"]["total_grads"] >= 10
    # With a lead time longer than the gap is away, hiring cannot help: no classes,
    # the gap weeks are reported as too soon instead.
    hp = client.post("/api/planning/plan/hiring-plan", headers=ALICE, json={"plan_id": pid, "params": {"training_weeks": 10, "nesting_weeks": 2}}).json()
    assert MON in hp["too_soon_weeks"]
    assert all(c["production_week"] > MON for c in hp["classes"])
    assert hp["lead_weeks"] == 12


def test_reference_form_payload_shape(client):
    """The planning page sends channel as a list and may omit end_week."""
    r = client.post("/api/planning/plan", headers=ERIN, json={
        "business_area": "Payments", "sub_business_area": "Disputes", "channel": ["Voice", "Chat"], "plan_name": "form",
        "plan_type": "FTE Demand Based", "start_week": MON, "end_week": "", "is_current": True,
        "hierarchy_json": {"upper_options": ["req_queue"]}})
    assert r.status_code == 200, r.text
    plan = client.get(f"/api/planning/plan?plan_id={r.json()['id']}", headers=ERIN).json()["plan"]
    assert plan["channel"] == "Voice, Chat"
    assert plan["end_week"] == (dt.date.fromisoformat(MON) + dt.timedelta(weeks=51)).isoformat()


def test_viewer_reads_but_cannot_write(client):
    pid = new_plan(client, ALICE, name="viewer test").json()["id"]
    assert client.get(f"/api/planning/plan?plan_id={pid}", headers=BOB).status_code == 200
    assert client.post("/api/planning/plan/table", headers=BOB, json={"plan_id": pid, "name": "emp", "rows": []}).status_code == 403
    assert new_plan(client, BOB, name="nope").status_code == 403
    assert client.post("/api/forecast/settings", headers=BOB, json={"scope": {"scope_type": "global"}, "settings": {"shrinkage_pct": 0.2}}).status_code == 403


def test_business_area_isolation(client):
    pid = new_plan(client, ALICE, name="retail only").json()["id"]
    cards_viewer = as_("carl", ["capacity.viewer@Cards"])
    assert client.get(f"/api/planning/plan?plan_id={pid}", headers=cards_viewer).status_code == 404
    assert pid not in [p["id"] for p in client.get("/api/planning/plan", headers=cards_viewer).json()["plans"]]
    # Alice is only a viewer in Cards: RLS refuses the insert.
    assert new_plan(client, ALICE, ba="Cards", name="cards plan").status_code == 403


def test_tenant_isolation(client):
    pid = new_plan(client, DAVE, name="org a plan").json()["id"]
    assert client.get(f"/api/planning/plan?plan_id={pid}", headers=MALLORY).status_code == 404
    assert client.post("/api/planning/plan/delete", headers=MALLORY, json={"plan_id": pid}).status_code == 404
    assert client.post("/api/planning/plan/detail/compute", headers=MALLORY, json={"plan_id": pid}).status_code == 404
    assert client.get("/api/forecast/shrinkage", headers=MALLORY).json()["rows"] == []


def test_no_roles_is_refused(client):
    assert client.get("/api/planning/plan", headers=NOBODY).status_code == 403


def test_delete_rules(client):
    pid = new_plan(client, ALICE, name="alice owns").json()["id"]
    assert client.post("/api/planning/plan/delete", headers=ERIN, json={"plan_id": pid}).status_code == 403
    assert client.post("/api/planning/plan/delete", headers=ALICE, json={"plan_id": pid}).status_code == 200
    assert client.get(f"/api/planning/plan?plan_id={pid}", headers=ALICE).status_code == 404


def test_history_plan_is_locked(client):
    old = new_plan(client, ERIN, name="lockme", channel="Chat").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ERIN, json={"plan_id": old}).status_code == 200
    # A new current plan for the same scope demotes the old one to history.
    assert new_plan(client, ERIN, name="lockme v2", channel="Chat").status_code == 200
    assert client.get(f"/api/planning/plan?plan_id={old}", headers=ERIN).json()["plan"]["status"] == "history"
    assert client.post("/api/planning/plan/table", headers=ERIN, json={"plan_id": old, "name": "emp", "rows": []}).status_code == 409


def test_history_export_has_the_frozen_figures(client):
    """The Excel file of a History plan was calculated again with today's data and Settings."""
    import io

    from openpyxl import load_workbook

    old = new_plan(client, ERIN, ba="Frozen", name="frozen").json()["id"]
    demand = {"scope": {"business_area": "Frozen", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"}, "mode": "replace"}
    assert client.post("/api/demand", headers=ERIN, json={**demand, "rows": [{"week": MON, "total_fte": 10}]}).status_code == 200
    page = {"plan_id": old, "grain": "week"}
    assert client.post("/api/planning/plan/detail/compute", headers=ERIN, json=page).status_code == 200
    assert new_plan(client, ERIN, ba="Frozen", name="frozen v2").status_code == 200
    assert client.post("/api/demand", headers=ERIN, json={**demand, "rows": [{"week": MON, "total_fte": 99}]}).status_code == 200
    shown = client.post("/api/planning/plan/detail/compute", headers=ERIN, json=page).json()["data"]["upper"]
    r = client.post("/api/planning/plan/export", headers=ERIN, json={"plan_id": old})
    assert r.status_code == 200, r.text
    sheet = [list(row) for row in load_workbook(io.BytesIO(r.content))["Summary"].iter_rows(values_only=True)]
    cells = {row[0]: dict(zip(sheet[0], row)) for row in sheet[1:]}
    for row in shown:
        if isinstance(row.get(MON), (int, float)):
            assert cells[row["metric"]][MON] == pytest.approx(row[MON]), row["metric"]
    assert 99 not in [c for row in sheet for c in row]
    # The append route has the same lock (RE12-B-2: only the replace route was tested).
    assert client.post("/api/planning/plan/table/append", headers=ERIN,
                       json={"plan_id": old, "name": "notes", "row": {"note": "x"}}).status_code == 409
    r = client.post("/api/planning/plan/detail/compute", headers=ERIN, json={"plan_id": old})
    assert r.status_code == 200 and r.json()["job"]["locked"] is True


def test_grid_edits_become_overrides(client):
    pid = new_plan(client, ALICE, name="override test").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).status_code == 200
    rows = client.get(f"/api/planning/plan/table?plan_id={pid}&name=hc", headers=ALICE).json()["rows"]
    for r in rows:
        if r["metric"] == "Planned/Tactical HC (#)":
            r[MON] = 25
    assert client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "hc", "rows": rows}).status_code == 200
    res = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json()
    assert upper(res, "Projected Supply HC")[MON] == pytest.approx(25)


def test_approval_requires_admin_and_separation_of_duties(client):
    pid = new_plan(client, ERIN, name="approve me").json()["id"]
    st = client.get(f"/api/planning/plan/approval?plan_id={pid}", headers=ERIN).json()
    assert st["available_actions"] == ["submit"]
    assert client.post("/api/planning/plan/approval", headers=ERIN, json={"plan_id": pid, "action": "approve"}).status_code == 403
    assert client.post("/api/planning/plan/approval", headers=ERIN, json={"plan_id": pid, "action": "submit"}).json()["status"] == "submitted"
    r = client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid, "action": "approve", "note": "ok"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    # Admin who submitted cannot approve their own submission.
    pid2 = new_plan(client, DAVE, name="self approve").json()["id"]
    assert client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid2, "action": "submit"}).status_code == 200
    assert client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid2, "action": "approve"}).status_code == 403


def test_registry_admin_only(client):
    assert client.post("/api/planning/dimensions", headers=ERIN, json={"dimensions": []}).status_code == 403
    assert client.post("/api/planning/dimensions", headers=DAVE, json={"dimensions": [{"label": "Tenure"}]}).json()["dimensions"][0]["key"] == "tenure"


def test_demand_validation(client):
    scope = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office"}
    r = client.post("/api/demand", headers=ALICE, json={"scope": scope, "rows": [{"date": MON, "interval": "09:00", "productive_fte": 3}]})
    assert r.status_code == 422 and "interval" in r.json()["detail"]
    r = client.post("/api/demand", headers=ALICE, json={"scope": scope, "rows": [{"week": MON, "productive_fte": -1}]})
    assert r.status_code == 422


def test_ops_and_dataset_views(client):
    new_plan(client, ERIN, ba="Mortgages", name="ops plan")
    f = {"start_date": MON, "end_date": (dt.date.fromisoformat(MON) + dt.timedelta(days=13)).isoformat(), "grain": "W"}
    r = client.post("/api/ops/hub", headers=ERIN, json={"filters": f})
    assert r.status_code == 200 and "kpis" in r.json()["data"]
    assert client.post("/api/forecast/dataset", headers=ERIN, json=f).status_code == 200


def test_profile_photo_validation(client):
    assert client.patch("/api/user", headers=BOB, json={"name": "Bobby", "photo_url": "javascript:alert(1)"}).status_code == 422
    me = client.patch("/api/user", headers=BOB, json={"name": "Bobby", "photo_url": ""}).json()
    assert me["name"] == "Bobby" and me["email"] == "bob@example.test"


def test_export_is_xlsx(client):
    pid = new_plan(client, ALICE, name="export me").json()["id"]
    r = client.post("/api/planning/plan/export", headers=ALICE, json={"plan_id": pid})
    assert r.status_code == 200 and r.content[:2] == b"PK"


def _plan_with(client, headers, ba, sba, channel, site, location, demand_total, agents):
    body = {"business_area": ba, "sub_business_area": sba, "channels": [channel], "plan_name": f"{ba}-{sba}-{channel}-{site}",
            "plan_type": "FTE Demand Based", "start_week": MON, "end_week": MON, "location": location, "site": site,
            "is_current": True}
    pid = client.post("/api/planning/plan", json=body, headers=headers).json()["id"]
    assert client.post("/api/demand", headers=headers, json={"scope": {"business_area": ba, "sub_business_area": sba, "channel": channel, "site": site},
                                                      "rows": [{"week": MON, "total_fte": demand_total}], "default_shrinkage_pct": 30}).status_code == 200
    assert client.post("/api/planning/plan/table", headers=headers, json={"plan_id": pid, "name": "emp",
                                                                   "rows": [{"brid": f"{pid}-{i}", "role": "Agent"} for i in range(agents)]}).status_code == 200
    return pid


def test_hierarchy_and_location_rollups(client):
    boss = as_("rollup-admin", ["capacity.admin"], tid="org-b")  # clean tenant: only these plans
    _plan_with(client, boss, "Retail", "Cards", "Voice", "Glasgow", "UK", 50, 40)         # short by 10
    _plan_with(client, boss, "Retail", "Cards", "Back Office", "Chennai", "India", 60, 70)  # surplus 10
    _plan_with(client, boss, "Retail", "Loans", "Voice", "Leeds", "UK", 20, 15)           # short by 5
    _plan_with(client, boss, "Mortgages", "Servicing", "Back Office", "Leeds", "UK", 10, 10)

    org = client.post("/api/planning/rollup/hierarchy", headers=boss, json={"dimension": "business", "path": {}}).json()
    assert org["summary"]["plans"] == 4 and org["child_level"]["label"] == "Business Area"
    assert org["series"]["required"][0] == pytest.approx(140)
    assert org["series"]["supply"][0] == pytest.approx(135)
    assert org["series"]["over_under"][0] == pytest.approx(-5)       # net: surplus offsets shortfall
    assert org["series"]["hiring_need"][0] == pytest.approx(15)      # gross: sum of each plan's shortfall
    assert {c["label"] for c in org["children"]} == {"Retail", "Mortgages"}

    retail = client.post("/api/planning/rollup/hierarchy", headers=boss, json={"dimension": "business", "path": {"ba": "retail"}}).json()
    assert retail["summary"]["plans"] == 3 and {c["label"] for c in retail["children"]} == {"Cards", "Loans"}
    cards = client.post("/api/planning/rollup/hierarchy", headers=boss,
                        json={"dimension": "business", "path": {"ba": "Retail", "sba": "Cards"}}).json()
    assert cards["child_level"]["label"] == "LOB"
    lob = {c["label"]: c for c in cards["children"]}
    assert lob["Voice"]["avg_over_under"] == pytest.approx(-10) and lob["Back Office"]["avg_over_under"] == pytest.approx(10)
    site = client.post("/api/planning/rollup/hierarchy", headers=boss,
                       json={"dimension": "business", "path": {"ba": "Retail", "sba": "Cards", "channel": "Voice", "site": "Glasgow"}}).json()
    assert site["child_level"] is None and site["summary"]["plans"] == 1

    uk = client.post("/api/planning/rollup/hierarchy", headers=boss, json={"dimension": "location", "path": {"location": "UK"}}).json()
    assert uk["summary"]["plans"] == 3 and {c["label"] for c in uk["children"]} == {"Glasgow", "Leeds"}
    assert uk["series"]["required"][0] == pytest.approx(80)

    # RLS: a viewer of Mortgages only sees Mortgages in the organisation roll-up.
    mort = as_("mort-viewer", ["capacity.viewer@Mortgages"], tid="org-b")
    seen = client.post("/api/planning/rollup/hierarchy", headers=mort, json={"dimension": "business", "path": {}}).json()
    assert seen["summary"]["plans"] == 1 and [c["label"] for c in seen["children"]] == ["Mortgages"]
    assert client.post("/api/planning/rollup/hierarchy", headers=boss, json={"dimension": "galaxy"}).status_code == 422
    # A path that skips a level is refused: it used to answer with the whole organisation's figures.
    for path in ({"site": "Nowhere"}, {"ba": "Retail", "channel": "Voice"}):
        r = client.post("/api/planning/rollup/hierarchy", headers=boss, json={"dimension": "business", "path": path})
        assert r.status_code == 422 and "path" in r.json()["detail"], path
    blank = client.post("/api/planning/rollup/hierarchy", headers=boss, json={"path": {"ba": "Retail", "sba": None, "site": None}})
    assert blank.status_code == 200 and blank.json()["summary"]["plans"] == 3


def test_submitter_sees_withdraw_not_approve(client):
    pid = new_plan(client, DAVE, name="own submission").json()["id"]
    st = client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid, "action": "submit"}).json()
    assert st["available_actions"] == ["withdraw"]
    st = client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid, "action": "withdraw"}).json()
    assert st["status"] == "draft"


def test_scope_options_cover_whole_business_area(client):
    a = new_plan(client, DAVE, name="scope A").json()["id"]
    b = new_plan(client, DAVE, name="scope B", channel="Voice").json()["id"]
    opts = client.get(f"/api/planning/plan/scope-options?plan_id={a}", headers=DAVE).json()["options"]
    assert b in [o["id"] for o in opts] and a not in [o["id"] for o in opts]


def test_compare_plans_at_other_grains(client):
    a = new_plan(client, DAVE, name="cmp A").json()["id"]
    b = new_plan(client, DAVE, name="cmp B", channel="Voice", ptype="Volume Based").json()["id"]
    for grain, key in (("day", MON), ("month", MON[:8] + "01"), ("week", MON)):
        r = client.post("/api/planning/plan/compare", headers=DAVE, json={"plan_id": a, "compare_id": b, "grain": grain}).json()
        assert r["grain"] == grain
        cols = {k for row in r["current"] for k in row if k != "metric"}
        assert key in cols                        # the month id is the month start
    r = client.post("/api/planning/plan/compare", headers=DAVE, json={"plan_id": a, "compare_id": b, "grain": "interval", "interval_date": MON}).json()
    assert r["grain"] == "interval" and r["interval_date"] == MON


def test_workspace_summary_reads_saved_gap_and_approval(client):
    pid = new_plan(client, DAVE, name="ws summary").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=DAVE, json={"plan_id": pid, "grain": "week"}).status_code == 200
    assert client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid, "action": "submit"}).status_code == 200
    r = client.get("/api/planning/workspace-summary?status=current", headers=DAVE).json()
    card = r["plans"][str(pid)]
    assert card["approval"] == "submitted"
    assert "gap" in card and r["business_areas"]["Retail"]["plans"] >= 1
    assert r["business_areas"]["Retail"]["pending"] >= 1


# ---------------------------------------------------------------------------
# Red-team regressions
# ---------------------------------------------------------------------------

def test_reference_data_writes_need_planner_in_that_business_area(client):
    """R-1: data keyed to a business area needs planner rights in THAT business area."""
    cards = {"business_area": "Cards", "sub_business_area": "X", "channel": "Voice"}
    retail = {"business_area": "Retail", "sub_business_area": "X", "channel": "Voice"}
    rows = [{"week": MON, "productive_fte": 5}]
    assert client.post("/api/demand", headers=ALICE, json={"scope": cards, "rows": rows}).status_code == 403
    assert client.post("/api/demand", headers=ALICE, json={"scope": {**cards, "business_area": "cArDs "}, "rows": rows}).status_code == 403
    assert client.post("/api/demand", headers=ALICE, json={"scope": retail, "rows": rows}).status_code == 200
    hier = lambda ba: {"scope_type": "hier", "business_area": ba, "sub_business_area": "S", "channel": "Back Office"}  # noqa: E731
    assert client.post("/api/forecast/settings", headers=ALICE, json={"scope": hier("Mortgages"), "settings": {"shrinkage_pct": 0.9}}).status_code == 403
    assert client.post("/api/forecast/settings", headers=ALICE, json={"scope": hier("Retail"), "settings": {"shrinkage_pct": 0.3}}).status_code == 200
    assert client.post("/api/forecast/budget", headers=ALICE, json={"scope": cards, "rows": [{"week": MON, "budget_headcount": 5}]}).status_code == 403
    assert client.post("/api/forecast/budget", headers=ALICE, json={"scope": retail, "rows": [{"week": MON, "budget_headcount": 5}]}).status_code == 200
    assert client.post("/api/forecast/holidays", headers=ALICE, json={"scope": hier("Cards"), "rows": [{"date": MON, "name": "x"}]}).status_code == 403
    ts = {"kind": "voice_forecast", "rows": [{"date": MON, "volume": 10, "aht_sec": 300}]}
    assert client.post("/api/uploads/timeseries", headers=ALICE, json={**ts, "scope_key": "Cards|X|Voice"}).status_code == 403
    assert client.post("/api/uploads/timeseries", headers=ALICE, json={**ts, "scope_key": "Retail|X|Voice"}).status_code == 200
    assert client.post("/api/forecast/attrition", headers=ALICE, json={"scope": cards, "rows": [{"week": MON, "attrition_pct": 1}]}).status_code == 403
    # Nothing was written for Cards; a Cards planner (or tenant-wide planner) still can.
    assert client.get("/api/demand/rows", headers=ERIN, params={"ba": "Cards", "sba": "X", "channel": "Voice"}).json()["rows"] == []
    assert client.post("/api/demand", headers=ERIN, json={"scope": cards, "rows": rows}).status_code == 200


def test_saveas_starts_as_unapproved_draft(client):
    """R-3: Save-As must not copy the source plan's approval."""
    pid = new_plan(client, ALICE, name="approved src").json()["id"]
    assert client.post("/api/planning/plan/approval", headers=ALICE, json={"plan_id": pid, "action": "submit"}).status_code == 200
    assert client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid, "action": "approve"}).json()["status"] == "approved"
    assert client.post("/api/planning/plan/whatif", headers=ALICE, json={"plan_id": pid, "overrides": {"vol_delta": 5}}).status_code == 200
    new = client.post("/api/planning/plan/save-as", headers=ALICE, json={"plan_id": pid, "name": "approved copy"}).json()["id"]
    st = client.get(f"/api/planning/plan/approval?plan_id={new}", headers=ALICE).json()
    assert st["status"] == "draft" and st["history"] == []
    assert client.get("/api/planning/workspace-summary?status=draft", headers=ALICE).json()["plans"][str(new)]["approval"] == "draft"
    # A what-if is a personal view of the source plan (decision R-18): the copy starts without one.
    assert client.get(f"/api/planning/plan/whatif?plan_id={new}", headers=ALICE).json()["overrides"] == {}


def test_promoting_a_plan_demotes_the_current_one(client):
    """R-19: updating a plan to current applies the single-current-per-scope rule."""
    scope = {"business_area": "Retail", "sub_business_area": "Promo", "channels": ["Voice"], "location": "UK", "site": "Leeds",
             "plan_type": "FTE Demand Based", "start_week": MON}
    a = client.post("/api/planning/plan", headers=ALICE, json={**scope, "plan_name": "cur A", "is_current": True}).json()["id"]
    b = client.post("/api/planning/plan", headers=ALICE, json={**scope, "plan_name": "cur B", "is_current": False}).json()["id"]
    p = client.get(f"/api/planning/plan?plan_id={b}", headers=ALICE).json()["plan"]
    assert client.post("/api/planning/plan", headers=ALICE, json={**p, "id": b, "is_current": True}).status_code == 409
    assert client.post("/api/planning/plan", headers=ALICE, json={**p, "id": b, "is_current": True, "confirm_demote": True}).status_code == 200
    status = {x: client.get(f"/api/planning/plan?plan_id={x}", headers=ALICE).json()["plan"]["status"] for x in (a, b)}
    assert status == {a: "history", b: "current"}
    # Re-saving the current plan keeps it current (it does not demote itself).
    p = client.get(f"/api/planning/plan?plan_id={b}", headers=ALICE).json()["plan"]
    assert client.post("/api/planning/plan", headers=ALICE, json={**p, "id": b, "is_current": True}).status_code == 200
    assert client.get(f"/api/planning/plan?plan_id={b}", headers=ALICE).json()["plan"]["status"] == "current"


def test_planner_elsewhere_can_open_plan_they_only_view(client):
    """R-20: write rights are checked for the plan's business area, not any business area."""
    pid = new_plan(client, DAVE, ba="Cards", name="cards view only").json()["id"]
    r = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week"})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/planning/plan/approval?plan_id={pid}", headers=ALICE).json()["available_actions"] == []
    # A reader without write rights gets the current numbers (RC9-11), computed live: the same
    # as the page shows, never a stale or empty snapshot. Their view still writes nothing.
    live = client.get(f"/api/planning/plan/table?plan_id={pid}&name=upper", headers=ALICE).json()["rows"]
    assert live == r.json()["data"]["upper"]


def test_registry_needs_tenant_wide_admin(client):
    """R-21: a business-area admin cannot replace the tenant-wide dimension list."""
    ba_admin = as_("carol", ["capacity.admin@Retail"])
    assert client.post("/api/planning/dimensions", headers=ba_admin, json={"dimensions": [{"label": "Hijacked"}]}).status_code == 403
    assert client.post("/api/planning/dimensions", headers=DAVE, json={"dimensions": [{"label": "Tenure"}]}).status_code == 200


def test_fte_delta_whatif_is_kept_and_applied(client):
    """R-5: the FTE Demand Delta dial survives Apply and saved scenarios."""
    pid = new_plan(client, ALICE, name="fte delta").json()["id"]
    assert client.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": MON, "total_fte": 20}]}).status_code == 200
    base = upper(client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json(), "FTE Required (#)")[MON]
    r = client.post("/api/planning/plan/whatif", headers=ALICE, json={"plan_id": pid, "overrides": {"fte_delta": 10, "vol_delta": 0}})
    assert r.json()["overrides"]["fte_delta"] == 10
    assert client.get(f"/api/planning/plan/whatif?plan_id={pid}", headers=ALICE).json()["overrides"]["fte_delta"] == 10
    res = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json()
    assert upper(res, "FTE Required (#)")[MON] == pytest.approx(base + 10)
    sc = client.post("/api/planning/plan/scenarios", headers=ALICE, json={"plan_id": pid, "name": "plus ten", "overrides": {"fte_delta": 10}})
    assert sc.json()["scenarios"][-1]["overrides"] == {"fte_delta": 10.0}


def test_compute_whatif_is_validated(client):
    """R-6: a what-if sent to compute is cleaned like an applied one (no negative FTE)."""
    pid = new_plan(client, ALICE, name="neg whatif").json()["id"]
    assert client.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": MON, "total_fte": 20}]}).status_code == 200
    for wf in ({"vol_delta": -300}, {"vol_delta": "1e300"}):
        res = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "whatif": wf}).json()
        assert 0 <= upper(res, "FTE Required (#)")[MON] <= 20 * 6


def test_hiring_solver_defaults_to_planned_attrition(client):
    """R-15: without a typed weekly attrition the solver uses the plan's planned attrition."""
    pid = new_plan(client, ERIN, ba="SolverBA", name="solver attrition").json()["id"]
    scope = {"scope_type": "hier", "business_area": "SolverBA", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"}
    assert client.post("/api/forecast/settings", headers=ERIN, json={"scope": scope, "settings": {"planned_attrition_annual_pct": 26},
                                                                       "effective_date": "2020-01-06"}).status_code == 200
    assert client.post("/api/demand", headers=ERIN, json={"scope": {k: v for k, v in scope.items() if k != "scope_type"},
                                                   "rows": [{"week": (dt.date.fromisoformat(MON) + dt.timedelta(weeks=i)).isoformat(),
                                                             "total_fte": 20} for i in range(8)]}).status_code == 200
    params = {"training_weeks": 0, "nesting_weeks": 0}
    hp = client.post("/api/planning/plan/hiring-plan", headers=ERIN, json={"plan_id": pid, "params": params}).json()
    assert hp["attrition_source"] == "plan" and hp["attrition_weekly_pct"] == pytest.approx(0.5)
    # 20 hired in week 1 then erode at 0.5%/week, so later weeks need small top-ups.
    assert hp["classes"][0]["grads_needed"] == 20 and len(hp["classes"]) > 1
    typed = client.post("/api/planning/plan/hiring-plan", headers=ERIN,
                        json={"plan_id": pid, "params": {**params, "attrition_weekly_pct": 0}}).json()
    assert typed["attrition_source"] == "params" and len(typed["classes"]) == 1


def test_malformed_input_gets_clear_errors(client):
    """R-25: malformed parameters give 422s with a reason, not 500s."""
    pid = new_plan(client, ALICE, name="malformed").json()["id"]
    assert client.post("/api/planning/plan/hiring-plan", headers=ALICE, json={"plan_id": pid, "params": "x"}).status_code == 422
    assert client.post("/api/planning/plan/rebalancing", headers=ALICE, json={"policy": "x"}).status_code == 422
    assert client.post("/api/planning/plan/extend", headers=ALICE, json={"plan_id": pid, "weeks": 100}).status_code == 200
    r = client.post("/api/planning/plan/extend", headers=ALICE, json={"plan_id": pid, "weeks": 100})
    assert r.status_code == 422 and "156 weeks" in r.json()["detail"]
    bad = client.post("/api/planning/plan/new-hire/class", headers=ALICE, json={"plan_id": pid, "data": {
        "training_start": MON, "training_weeks": -5, "grads_needed": 3}})
    assert bad.status_code == 422 and "Training weeks" in bad.json()["detail"]
    bad = client.post("/api/planning/plan/new-hire/class", headers=ALICE, json={"plan_id": pid, "data": {
        "training_start": MON, "grads_needed": "abc"}})
    assert bad.status_code == 422
    assert client.post("/api/planning/plan/new-hire/class", headers=ALICE, json={"plan_id": pid, "data": {
        "training_start": MON, "grads_needed": 3, "training_weeks": ""}}).status_code == 200


def test_weekly_upload_rows_map_to_monday_of_their_iso_week(client):
    """Decision R-10: weekly rows dated on another weekday map to the Monday of the same ISO
    week (Sunday -> the Monday before); two rows landing on one Monday are refused."""
    mon = dt.date.fromisoformat(MON)
    # Sunday, Wednesday and Saturday dates -> Mondays mon-6, mon+7, mon+14.
    rows = [{"week": (mon - dt.timedelta(days=1)).isoformat(), "items": 1000},
            {"week": (mon + dt.timedelta(days=9)).isoformat(), "items": 2000},
            {"week": (mon + dt.timedelta(days=19)).isoformat(), "items": 3000}]
    body = {"kind": "bo_forecast", "scope_key": "Retail|R10|Back Office", "rows": rows, "mode": "replace"}
    prev = client.post("/api/uploads/timeseries/preview", headers=ALICE, json=body).json()["rows"]
    want = [(mon - dt.timedelta(days=7)).isoformat(), (mon + dt.timedelta(days=7)).isoformat(), (mon + dt.timedelta(days=14)).isoformat()]
    assert [r["date"] for r in prev] == want and [r["items"] for r in prev] == [1000, 2000, 3000]
    assert client.post("/api/uploads/timeseries", headers=ALICE, json=body).json()["total"] == 3
    # Two rows in the same ISO week (a Sunday and the Monday six days before it) are refused, naming both.
    clash = [{"week": MON, "items": 5}, {"week": (mon + dt.timedelta(days=6)).isoformat(), "items": 7}]
    r = client.post("/api/uploads/timeseries", headers=ALICE, json={**body, "rows": clash})
    assert r.status_code == 422 and "row 2" in r.json()["detail"] and "row 3" in r.json()["detail"]
    assert "same week" in r.json()["detail"]
    # Daily rows on any weekday are kept as days.
    daily = [{"date": (mon - dt.timedelta(days=1)).isoformat(), "items": 10}]
    r = client.post("/api/uploads/timeseries/preview", headers=ALICE, json={**body, "rows": daily})
    assert r.json()["rows"][0]["date"] == (mon - dt.timedelta(days=1)).isoformat()


# ---------------------------------------------------------------------------
# Product decisions on the parked findings
# ---------------------------------------------------------------------------

def test_tenant_wide_reference_data_needs_tenant_admin(client):
    """Decision R-1: organisation-wide data is written by tenant admins only, with a clear 403."""
    ba_admin = as_("carol", ["capacity.admin@Retail"])
    wk = [{"week": MON, "program": "Retail", "overall_pct": 30}]
    writes = [
        ("/api/forecast/settings", {"scope": {"scope_type": "global"}, "settings": {"target_sl": 0.8}}),
        ("/api/forecast/settings", {"scope": {"scope_type": "location", "location": "UK"}, "settings": {"target_sl": 0.8}}),
        ("/api/forecast/holidays", {"scope": {"scope_type": "global"}, "rows": [{"date": "2040-12-25", "name": "x"}]}),
        ("/api/forecast/roster", {"wide": [{"BRID": "R1", "Business Area": "Retail"}]}),
        ("/api/forecast/headcount", {"rows": [{"BRID": "R1", "Journey": "Retail"}]}),
        ("/api/forecast/shrinkage", {"rows": wk}),
        ("/api/forecast/attrition", {"rows": [{"week": MON, "program": "Retail", "attrition_pct": 1}]}),
        ("/api/uploads/timeseries", {"kind": "voice_forecast", "scope_key": "global", "rows": [{"date": MON, "volume": 1}]}),
    ]
    for url, body in writes:
        for who in (ERIN, ALICE, ba_admin):
            r = client.post(url, headers=who, json=body)
            assert r.status_code == 403, (url, r.text)
            assert "system administrator" in r.json()["detail"], url
        assert client.post(url, headers=DAVE, json=body).status_code == 200, url
    # Business-area data is unaffected: a planner there still writes it.
    hier = {"scope_type": "hier", "business_area": "Retail", "sub_business_area": "S", "channel": "Voice"}
    assert client.post("/api/forecast/settings", headers=ALICE, json={"scope": hier, "settings": {"target_sl": 0.8}}).status_code == 200


PII_VIEWER = as_("vic", ["capacity.viewer@PiiBA"])
PII_PLANNER = as_("pam", ["capacity.planner@PiiBA", "capacity.viewer@OtherBA"])


def test_viewers_read_own_business_areas_without_personal_details(client):
    """Decision R-2: viewers read only their business areas' data; roster personal details are hidden."""
    wide = [{"BRID": "P1", "Name": "Pat Doe", "Team Manager": "Max Roe", "Business Area": "PiiBA", "LOB": "Voice", MON: "09:00-17:00"},
            {"BRID": "O1", "Name": "Oli Doe", "Team Manager": "Max Roe", "Business Area": "OtherBA", "LOB": "Voice", MON: "09:00-17:00"},
            {"BRID": "S1", "Name": "Sam Doe", "Team Manager": "Max Roe", "Business Area": "SecretBA", "LOB": "Voice", MON: "09:00-17:00"}]
    assert client.post("/api/forecast/roster", headers=DAVE, json={"wide": wide}).status_code == 200
    hc = [{"BRID": "P1", "Full Name": "Pat Doe", "Line Manager Full Name": "Max Roe", "Journey": "PiiBA", "Position Group": "Voice"},
          {"BRID": "S1", "Full Name": "Sam Doe", "Line Manager Full Name": "Max Roe", "Journey": "SecretBA", "Position Group": "Voice"}]
    assert client.post("/api/forecast/headcount", headers=DAVE, json={"rows": hc}).status_code == 200

    r = client.get("/api/forecast/roster", headers=PII_VIEWER).json()
    assert [x["Business Area"] for x in r["wide"]] == ["PiiBA"] and r["pii_hidden"] is True
    assert r["wide"][0]["BRID"] == "" and r["wide"][0]["Name"] == "" and r["wide"][0]["Team Manager"] == ""
    assert r["wide"][0][MON] == "09:00-17:00"            # the schedule itself is still there
    assert "long" not in r and r["total"] == 1           # the long form is never sent (RA11-9)
    r = client.get("/api/forecast/roster", headers=PII_PLANNER).json()
    by = {x["Business Area"]: x for x in r["wide"]}
    assert set(by) == {"PiiBA", "OtherBA"}
    assert by["PiiBA"]["Name"] == "Pat Doe" and by["OtherBA"]["Name"] == ""   # only a viewer in OtherBA
    h = client.get("/api/forecast/headcount", headers=PII_VIEWER).json()
    assert [x["Journey"] for x in h["rows"]] == ["PiiBA"] and h["rows"][0]["Full Name"] == "" and h["pii_hidden"]
    assert client.get("/api/forecast/headcount", headers=DAVE).json()["rows"][1]["Full Name"] == "Sam Doe"
    opts = client.get("/api/forecast/headcount/options", headers=PII_VIEWER).json()
    assert "SecretBA" not in opts["business_areas"]

    # Business-area keyed data of another business area is invisible.
    sec = {"business_area": "SecretBA", "sub_business_area": "S", "channel": "Voice"}
    assert client.post("/api/demand", headers=DAVE, json={"scope": sec, "rows": [{"week": MON, "total_fte": 5}]}).status_code == 200
    q = {"ba": "SecretBA", "sba": "S", "channel": "Voice"}
    assert client.get("/api/demand/rows", headers=PII_VIEWER, params=q).json()["rows"] == []
    assert "SecretBA|S|Voice" not in [s["scope_key"] for s in client.get("/api/demand", headers=PII_VIEWER).json()["scopes"]]
    assert client.get("/api/demand/rows", headers=DAVE, params=q).json()["rows"] != []
    acts = client.get("/api/planning/activity?limit=200", headers=PII_VIEWER).json()["rows"]
    assert not any("FTE demand" in a["action"] for a in acts)

    # Plan roster: names and ids hidden from viewers, kept for planners; plans still calculate.
    pid = new_plan(client, PII_PLANNER, ba="PiiBA", name="pii plan").json()["id"]
    emp = [{"brid": "P1", "name": "Pat Doe", "team_leader": "Max Roe", "role": "Agent", "ftpt_status": "Full-time"}]
    assert client.post("/api/planning/plan/table", headers=PII_PLANNER, json={"plan_id": pid, "name": "emp", "rows": emp}).status_code == 200
    seen = client.get(f"/api/planning/plan/table?plan_id={pid}&name=emp", headers=PII_VIEWER).json()
    assert seen["pii_hidden"] is True and seen["rows"][0]["brid"] == "" and seen["rows"][0]["name"] == ""
    assert seen["rows"][0]["role"] == "Agent"
    assert client.get(f"/api/planning/plan/table?plan_id={pid}&name=emp", headers=PII_PLANNER).json()["rows"][0]["name"] == "Pat Doe"
    res = client.post("/api/planning/plan/detail/compute", headers=PII_VIEWER, json={"plan_id": pid}).json()
    assert upper(res, "Projected Supply HC")[MON] == pytest.approx(1)
    import io as _io

    from openpyxl import load_workbook
    x = client.post("/api/planning/plan/export", headers=PII_VIEWER, json={"plan_id": pid})
    ws = load_workbook(_io.BytesIO(x.content))["EMP"]
    values = [c.value for row in ws.iter_rows() for c in row]
    assert "Pat Doe" not in values and "P1" not in values


def test_business_area_admin_edits_own_scope_tags(client):
    """Decision R-21: a business-area admin tags scopes in their own business area only."""
    ba_admin = as_("carol", ["capacity.admin@Retail"])
    r = client.post("/api/planning/scope/dimensions", headers=ba_admin, json={"scope_key": "Retail|Cards|Voice", "dimensions": {"tier": "Gold"}})
    assert r.status_code == 200, r.text
    r = client.post("/api/planning/scope/dimensions", headers=ba_admin, json={"scope_key": "Cards|X|Voice", "dimensions": {"tier": "Gold"}})
    assert r.status_code == 403 and "admin rights in business area" in r.json()["detail"]
    assert client.post("/api/planning/scope/dimensions", headers=ALICE, json={"scope_key": "Retail|Cards|Voice", "dimensions": {}}).status_code == 403
    assert client.get("/api/planning/scope/dimensions?scope_key=retail|cards|voice", headers=BOB).json()["dimensions"] == {"tier": "Gold"}
    cards_only = as_("carl", ["capacity.viewer@Cards"])
    assert "retail|cards|voice" not in client.get("/api/planning/scope/dimensions", headers=cards_only).json()["scopes"]
    # A tenant admin can tag any scope; clearing stores an empty set.
    assert client.post("/api/planning/scope/dimensions", headers=DAVE, json={"scope_key": "Cards|X|Voice", "dimensions": {"tier": "Silver"}}).status_code == 200
    assert client.post("/api/planning/scope/dimensions", headers=ba_admin, json={"scope_key": "Retail|Cards|Voice", "dimensions": {}}).status_code == 200
    assert "retail|cards|voice" not in client.get("/api/planning/scope/dimensions", headers=DAVE).json()["scopes"]


def _approve(client, pid, planner=ALICE):
    assert client.post("/api/planning/plan/approval", headers=planner, json={"plan_id": pid, "action": "submit"}).status_code == 200
    r = client.post("/api/planning/plan/approval", headers=DAVE, json={"plan_id": pid, "action": "approve"})
    assert r.json()["status"] == "approved", r.text


def test_editing_an_approved_or_submitted_plan_returns_it_to_draft(client):
    """Decision R-4: any edit to an approved (or submitted) plan sends it back to Draft, attributed."""
    pid = new_plan(client, ALICE, name="approved edit").json()["id"]
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).status_code == 200
    _approve(client, pid)
    # Not edits: recalculating, notes, a personal what-if, saving the grid unchanged.
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).status_code == 200
    # Notes go through the append route (RE12-B-1: the replace route refused them with 422).
    assert client.post("/api/planning/plan/table/append", headers=ALICE,
                       json={"plan_id": pid, "name": "notes", "row": {"note": "hi"}}).status_code == 200
    assert client.post("/api/planning/plan/whatif", headers=ALICE, json={"plan_id": pid, "overrides": {"vol_delta": 5}}).status_code == 200
    hc = client.get(f"/api/planning/plan/table?plan_id={pid}&name=hc", headers=ALICE).json()["rows"]
    assert client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "hc", "rows": hc}).status_code == 200
    assert client.get(f"/api/planning/plan/approval?plan_id={pid}", headers=ALICE).json()["status"] == "approved"
    # A grid edit is an edit.
    for r in hc:
        if r["metric"] == "Planned/Tactical HC (#)":
            r[MON] = 33
    assert client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "hc", "rows": hc}).status_code == 200
    st = client.get(f"/api/planning/plan/approval?plan_id={pid}", headers=ALICE).json()
    assert st["status"] == "draft" and st["available_actions"] == ["submit"]
    last = st["history"][-1]
    assert last["action"] == "edited" and last["from"] == "approved" and last["actor"] == "Alice"
    assert last["note"].startswith("edited after approval → draft")
    acts = client.get(f"/api/planning/activity?plan_id={pid}&limit=50", headers=ALICE).json()["rows"]
    assert any(a["action"] == "edited after approval → draft" for a in acts)

    # Submitted plans behave the same; so do roster, classes, extend and plan-detail edits.
    edits = [
        lambda: client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": [{"brid": "E1", "role": "Agent"}]}),
        lambda: client.post("/api/planning/plan/new-hire/class", headers=ALICE, json={"plan_id": pid, "data": {"training_start": MON, "grads_needed": 2}}),
        lambda: client.post("/api/planning/plan/extend", headers=ALICE, json={"plan_id": pid, "weeks": 1}),
        lambda: client.post("/api/planning/plan", headers=ALICE, json={
            **client.get(f"/api/planning/plan?plan_id={pid}", headers=ALICE).json()["plan"], "id": pid, "ft_weekly_hours": 37.5}),
    ]
    for edit in edits:
        assert client.post("/api/planning/plan/approval", headers=ALICE, json={"plan_id": pid, "action": "submit"}).json()["status"] == "submitted"
        assert edit().status_code == 200
        st = client.get(f"/api/planning/plan/approval?plan_id={pid}", headers=ALICE).json()
        assert st["status"] == "draft" and st["history"][-1]["note"].startswith("edited after submission → draft")


def test_making_a_plan_current_asks_for_confirmation(client):
    """Decision R-19: replacing the scope's current plan needs explicit confirmation; the 409
    names the plan and its owner, and nothing changes until confirmed."""
    scope = {"business_area": "Retail", "sub_business_area": "Confirm", "channels": ["Voice"], "location": "UK", "site": "Leeds",
             "plan_type": "FTE Demand Based", "start_week": MON}
    a = client.post("/api/planning/plan", headers=ALICE, json={**scope, "plan_name": "Ann's plan", "is_current": True}).json()["id"]
    r = client.post("/api/planning/plan", headers=ERIN, json={**scope, "plan_name": "Erin's plan", "is_current": True})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d["code"] == "current_plan_exists" and d["conflicts"] == [{"id": a, "plan_name": "Ann's plan", "owner": "Alice"}]
    assert "Ann's plan" in d["message"] and "Alice" in d["message"] and "History" in d["message"]
    names = [p["plan_name"] for p in client.get("/api/planning/plan?ba=Retail", headers=ALICE).json()["plans"]]
    assert "Erin's plan" not in names                                       # nothing was created
    assert client.get(f"/api/planning/plan?plan_id={a}", headers=ALICE).json()["plan"]["status"] == "current"
    # A draft never demotes anything, so it needs no confirmation.
    assert client.post("/api/planning/plan", headers=ERIN, json={**scope, "plan_name": "Erin draft", "is_current": False}).status_code == 200
    r = client.post("/api/planning/plan", headers=ERIN, json={**scope, "plan_name": "Erin's plan", "is_current": True, "confirm_demote": True})
    assert r.status_code == 200
    assert client.get(f"/api/planning/plan?plan_id={a}", headers=ALICE).json()["plan"]["status"] == "history"


def test_whatif_is_a_personal_view(client):
    """Decision R-18: an applied what-if is visible only to the person who applied it; the saved
    snapshot, compare, export, roll-ups and the hiring solver use the plan of record."""
    pid = new_plan(client, ALICE, name="personal whatif").json()["id"]
    other = new_plan(client, ALICE, name="personal whatif peer", channel="Chat").json()["id"]
    assert client.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"},
        "rows": [{"week": MON, "total_fte": 20}]}).status_code == 200
    base = upper(client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json(), "FTE Required (#)")[MON]
    r = client.post("/api/planning/plan/whatif", headers=ALICE, json={"plan_id": pid, "overrides": {"fte_delta": 10}})
    assert r.status_code == 200 and r.json()["personal"] is True
    mine = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json()
    assert upper(mine, "FTE Required (#)")[MON] == pytest.approx(base + 10)
    assert mine["data"]["meta"]["whatif_personal"] is True and mine["data"]["meta"]["whatif"] == {"fte_delta": 10.0}
    # Everyone else, and every shared view, sees the plan of record.
    assert client.get(f"/api/planning/plan/whatif?plan_id={pid}", headers=BOB).json()["overrides"] == {}
    theirs = client.post("/api/planning/plan/detail/compute", headers=BOB, json={"plan_id": pid}).json()
    assert upper(theirs, "FTE Required (#)")[MON] == pytest.approx(base) and theirs["data"]["meta"]["whatif_personal"] is False
    snap = client.get(f"/api/planning/plan/table?plan_id={pid}&name=upper", headers=ALICE).json()["rows"]
    assert next(r for r in snap if r["metric"] == "FTE Required (#)")[MON] == pytest.approx(base)
    cmp = client.post("/api/planning/plan/compare", headers=ALICE, json={"plan_id": pid, "compare_id": other}).json()
    assert next(r for r in cmp["current"] if r["metric"] == "FTE Required (#)")[MON] == pytest.approx(base)
    hp = client.post("/api/planning/plan/hiring-plan", headers=ALICE, json={"plan_id": pid, "params": {"training_weeks": 0, "nesting_weeks": 0}}).json()
    assert hp["shortfall_before"][0] == pytest.approx(base)                # empty roster: shortfall = requirement
    roll = client.post("/api/planning/plan/rollup-view", headers=ALICE, json={"plan_id": pid, "level": "sba"}).json()
    assert roll["status"] == "ready"
    import io as _io

    from openpyxl import load_workbook
    ws = load_workbook(_io.BytesIO(client.post("/api/planning/plan/export", headers=ALICE, json={"plan_id": pid}).content))["Summary"]
    hdr = [c.value for c in ws[1]]
    req_row = next(r for r in ws.iter_rows(values_only=True) if r[0] == "FTE Required (#)")
    assert req_row[hdr.index(MON)] == pytest.approx(base)
    # A viewer may use their own what-if; it is not an edit and does not touch Alice's.
    assert client.post("/api/planning/plan/whatif", headers=BOB, json={"plan_id": pid, "overrides": {"fte_delta": -5}}).status_code == 200
    assert client.get(f"/api/planning/plan/whatif?plan_id={pid}", headers=ALICE).json()["overrides"] == {"fte_delta": 10.0}
    assert client.post("/api/planning/plan/whatif", headers=ALICE, json={"plan_id": pid, "action": "clear"}).json()["overrides"] == {}
    assert client.get(f"/api/planning/plan/whatif?plan_id={pid}", headers=BOB).json()["overrides"] == {"fte_delta": -5.0}



def test_backoffice_and_outbound_model_settings_drive_compute(client):
    """R-23: the Back Office queue and Outbound dialler settings save and change the plan."""
    mon = dt.date.fromisoformat(MON)
    weeks = [(mon + dt.timedelta(weeks=i)).isoformat() for i in range(2)]
    run = lambda pid: client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json()  # noqa: E731
    # Outbound: 10000 dials a week, AHT 300 s, util 80%, shrinkage 30%.
    ob = new_plan(client, ALICE, name="dialler", ptype="Volume Based", channel="Outbound").json()["id"]
    assert client.post("/api/uploads/timeseries", headers=ALICE, json={
        "kind": "ob_forecast", "scope_key": "Retail|Cards|Outbound",
        "rows": [{"week": w, "attempts": 10000, "aht_sec": 300} for w in weeks]}).status_code == 200
    scope = {"scope_type": "hier", "business_area": "Retail", "sub_business_area": "Cards", "channel": "Outbound", "site": "Glasgow"}
    base_s = {"util_ob": 0.8, "ob_shrinkage_pct": 0.3}
    assert client.post("/api/forecast/settings", headers=ALICE, json={"scope": scope, "settings": base_s,
                                                                        "effective_date": "2020-01-06"}).status_code == 200
    before = upper(run(ob), "FTE Required @ Forecast Volume")[MON]
    assert before == pytest.approx(10000 * 300 / 3600 / 0.8 / 0.7 / 40, abs=0.01)
    r = client.post("/api/forecast/settings", headers=ALICE, json={"scope": scope, "effective_date": "2020-01-06", "settings": {
        **base_s, "ob_capacity_model": "linear", "ob_connect_rate": 0.5, "ob_attempt_sec": 0, "ob_abandon_rate": 0.03,
        "ob_hours_per_day": 8}})
    assert r.status_code == 200, r.text
    assert upper(run(ob), "FTE Required @ Forecast Volume")[MON] == pytest.approx(before / 2, abs=0.01)
    # Back Office: an opening backlog with no supply stays in the queue.
    bo = new_plan(client, ALICE, name="bo queue", ptype="Volume Based", channel="Back Office").json()["id"]
    assert client.post("/api/uploads/timeseries", headers=ALICE, json={
        "kind": "bo_forecast", "scope_key": "Retail|Cards|Back Office",
        "rows": [{"week": w, "items": 0, "sut_sec": 360} for w in weeks]}).status_code == 200
    r = client.post("/api/forecast/settings", headers=ALICE, json={
        "scope": {**scope, "channel": "Back Office"}, "effective_date": "2020-01-06",
        "settings": {"bo_capacity_model": "tat_window", "bo_tat_days": 5, "bo_opening_backlog": 700, "bo_hours_per_day": 8}})
    assert r.status_code == 200, r.text
    fw = run(bo)["data"]["tables"]["fw"]
    assert next(x for x in fw if x["metric"] == "Backlog (Items)")[MON] == pytest.approx(700)
    assert client.post("/api/forecast/settings", headers=ALICE, json={"scope": scope, "settings": {"ob_magic": 1}}).status_code == 422
    # Uploads keep the optional model columns.
    pv = client.post("/api/uploads/timeseries/preview", headers=ALICE, json={"kind": "ob_forecast", "rows": [
        {"date": MON, "dials": 100, "aht": 200, "connect rate": "35%"}]}).json()["rows"][0]
    assert pv["volume"] == 100 and pv["connect_rate"] == 0.35
    pv = client.post("/api/uploads/timeseries/preview", headers=ALICE, json={"kind": "bo_actual", "rows": [
        {"date": MON, "items": 10, "backlog": 250}]}).json()["rows"][0]
    assert pv["backlog"] == 250


# ---------------------------------------------------------------------------- RC5-1: malformed payloads -> 422, not 500

@pytest.mark.parametrize("url,body", [
    ("/api/planning/plan/risk-band", {"percentiles": 5}),
    ("/api/planning/plan/risk-band", {"percentiles": [{}]}),
    ("/api/planning/plan/risk-band", {"percentiles": [[1]]}),
    ("/api/planning/rollup/hierarchy", {"status": True}),
    ("/api/planning/rollup/hierarchy", {"status": "galaxy"}),
    ("/api/planning/plan/new-hire/confirm", {"class_refs": 5}),
    ("/api/planning/plan/new-hire/confirm", {"class_refs": [{"a": 1}]}),
    ("/api/planning/plan/hiring-plan/apply", {"classes": {"a": 1}}),
    ("/api/planning/plan/hiring-plan/apply", {"classes": ["x"]}),
    ("/api/planning/plan/save-as", {"name": {"a": 1}}),
    ("/api/planning/plan/scenarios", {"name": True, "overrides": {}}),
])
def test_rc5_malformed_payloads_are_422(client, url, body):
    pid = new_plan(client, ALICE, name=f"rc5 {url} {body}").json()["id"]
    r = client.post(url, headers=ALICE, json={"plan_id": pid, **body})
    assert r.status_code == 422, (r.status_code, r.text)
    assert r.json()["detail"]


def test_save_as_non_string_name_422(client):
    pid = new_plan(client, ALICE, name="rc5-name").json()["id"]
    assert client.post("/api/planning/plan/save-as", headers=ALICE, json={"plan_id": pid, "name": [None]}).status_code == 422
    names = [p["plan_name"] for p in client.get("/api/planning/plan", headers=ALICE).json()["plans"]]
    assert "[None]" not in names
    bad = new_plan(client, ALICE, name=["x"])
    assert bad.status_code == 422 and "plan_name" in bad.json()["detail"]


def test_upload_non_workbook_xlsx_422(client):
    import io as _io
    import zipfile as _zip
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>")
    r = client.post("/api/forecast/ingest/original", headers=ALICE,
                    files={"file": ("fake.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r.status_code == 422 and "xlsx" in r.json()["detail"]


def test_headcount_with_dotted_dates_and_phones_is_accepted_and_never_quoted(client):
    """RA10-3: a headcount file's dotted dates of birth and phone numbers are text, not two-way
    numbers: the upload is accepted and no data-quality message quotes them to a viewer."""
    hc = [{"BRID": "D1", "Full Name": "Dee Doe", "Date of Birth": "01.02.1990", "Home Phone": "0141.555.01.01",
           "Journey": "PiiBA", "Position Group": "Voice"},
          {"BRID": "D2", "Full Name": "Del Doe", "Date of Birth": "12.11.1985", "Home Phone": "1,5", "Journey": "PiiBA",
           "Position Group": "Voice"}]
    r = client.post("/api/forecast/headcount", headers=DAVE, json={"rows": hc})
    assert r.status_code == 200, r.text
    st = client.get("/api/dq/status", headers=PII_VIEWER).text
    for v in ("01.02.1990", "12.11.1985", "0141.555", "Dee Doe"):
        assert v not in st


@pytest.mark.parametrize("body,msg", [
    ({"ft_weekly_hours": 0}, "Full-time weekly hours must be"),
    ({"ft_weekly_hours": ""}, "Full-time weekly hours must be"),
    ({"ft_weekly_hours": 200}, "Full-time weekly hours must be"),
    ({"ft_weekly_hours": 37.5, "pt_weekly_hours": 40}, "cannot be more than full-time"),
    ({"start_week": "2027-13-01"}, "not a valid date"),
    ({"channels": ["Telepathy"]}, "Unknown channel 'Telepathy'"),
])
def test_plan_form_is_validated_with_clear_messages(client, body, msg):
    """RC10-10: 0 or blank hours became 40 silently, 200 h read 'data conflicts with existing
    records', part-time above full-time and unknown channels were accepted."""
    base = {"business_area": "Retail", "sub_business_area": "Cards", "channels": ["Voice"], "plan_name": "rc10-10 check",
            "plan_type": "Volume Based", "start_week": MON, "ft_weekly_hours": 40, "pt_weekly_hours": 20,
            "is_current": False, "location": "UK", "site": "Leeds"}
    r = client.post("/api/planning/plan", headers=ALICE, json={**base, **body})
    assert r.status_code == 422 and msg in r.text, r.text


def test_plan_get_reports_can_edit_per_role(client):
    """RC11-3: the plan page offered every edit to viewers and recruiters; Save then failed 403."""
    pid = new_plan(client, ALICE, name="rc11-3 can edit").json()["id"]
    recruiter = as_("rita", ["capacity.recruiter@Retail"])
    other_planner = as_("otto", ["capacity.planner@Mortgages", "capacity.viewer@Retail"])
    get = lambda h: client.get(f"/api/planning/plan?plan_id={pid}", headers=h).json()["plan"]["can_edit"]  # noqa: E731
    assert get(ALICE) is True and get(DAVE) is True
    assert get(BOB) is False and get(recruiter) is False and get(other_planner) is False


def test_holiday_upload_with_unreadable_rows_saves_nothing(client):
    """RC12-8: the upload is refused with the file's row numbers, and what was saved stays."""
    scope = {"scope_type": "location", "location": "RC12Land"}
    ok = client.post("/api/forecast/holidays", headers=DAVE, json={"scope": scope, "rows": [{"date": "2030-12-25"}]})
    assert ok.status_code == 200 and len(ok.json()["rows"]) == 1
    r = client.post("/api/forecast/holidays", headers=DAVE, json={"scope": scope, "rows": [
        {"date": "2030-12-26", "status": "working day"}, {"date": "26th Dec"}]})
    assert r.status_code == 422 and "row 2" in r.text and "row 3" in r.text, r.text
    got = client.get("/api/forecast/holidays?scope_type=location&location=RC12Land", headers=DAVE).json()["rows"]
    assert [g["date"] for g in got] == ["2030-12-25"]


@pytest.mark.parametrize("path, body", [
    ("/api/planning/plan/pdf", '{"plan_id": 1e400}'), ("/api/planning/plan/save-as", '{"plan_id": Infinity}'),
    ("/api/planning/plan/table", '{"plan_id": 1e400, "name": "emp", "rows": []}'),
    ("/api/planning/plan/baselines", '{"plan_id": 1e400}'), ("/api/hiring/actuals", '{"rows": [{"plan_id": 1e400}]}')])
def test_an_infinite_plan_id_is_refused(client, path, body):
    r = client.post(path, headers={**DAVE, "Content-Type": "application/json"}, content=body)
    assert r.status_code == 422, r.text                    # was a 500 (B09-14, B06-2)
