"""Business-area optimiser, round-4 fixes that need sites and several business areas:

* lending default (product decision): teams lend only within the same LOB / channel AND
  the same site; the "Allow cross-site lending" toggle widens that to other sites, and a
  shared Cross-skill group puts teams together whatever their site;
* R4-3: a site's trainer capacity counts the classes of EVERY plan at the site, in any
  business area, through app.site_training_load (counts only; planners only; one tenant).

Costs as in test_optimiser_api: 1,000 per FTE-week salary, agency 1,200 per FTE-week,
overtime 1,500 per FTE-week (cap 1 FTE); 20 FTE required (14 productive / 0.7).
"""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

psycopg = pytest.importorskip("psycopg")
from psycopg import errors  # noqa: E402

from tests.pg import create_database  # noqa: E402

ADMIN = as_("site-admin", ["capacity.admin"])
PLANNER = as_("site-planner", ["capacity.planner@SiteBA"])
TRA = as_("tra-planner", ["capacity.planner@TrA"])
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday()) + dt.timedelta(weeks=1)
END = MON + dt.timedelta(weeks=11)
COSTS = {"reporting_currency": "GBP", "annual_cost_per_fte": 52000, "cost_per_hire": 1000, "agency_cost_per_hour": 30,
         "overtime_premium": 1.5, "max_overtime_pct": 10}


def _plan(c, ba, sba, site, name, roster):
    d = c.post("/api/demand", headers=ADMIN, json={
        "scope": {"business_area": ba, "sub_business_area": sba, "channel": "Back Office", "site": site},
        "rows": [{"week": (MON + dt.timedelta(weeks=k)).isoformat(), "productive_fte": 14} for k in range(12)],
        "default_shrinkage_pct": 30})
    assert d.status_code == 200, d.text
    body = {"business_area": ba, "sub_business_area": sba, "channels": ["Back Office"], "plan_name": name,
            "plan_type": "FTE Demand Based", "start_week": MON.isoformat(), "end_week": END.isoformat(), "location": "UK",
            "site": site, "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    r = c.post("/api/planning/plan", json=body, headers=ADMIN)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    rows = [{"brid": f"{name}-{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(roster)]
    assert c.post("/api/planning/plan/table", headers=ADMIN, json={"plan_id": pid, "name": "emp", "rows": rows}).status_code == 200
    return pid


@pytest.fixture(scope="module")
def plans(client):  # noqa: F811
    ok = client.post("/api/cost/settings", headers=ADMIN, json={
        "scope": {"scope_type": "global"}, "effective_date": "2020-01-06", "settings": COSTS})
    assert ok.status_code == 200, ok.text
    return {"leeds": _plan(client, "SiteBA", "Claims", "Leeds", "Leeds team", 10),       # 10 short
            "manc": _plan(client, "SiteBA", "Motor", "Manchester", "Manchester team", 30),  # 10 spare
            "york_a": _plan(client, "TrA", "Claims", "York", "York A", 10),             # 10 short
            "york_b": _plan(client, "TrB", "Claims", " york ", "York B", 20)}           # another BA, same site


def run(c, headers, ba="SiteBA", **kw):
    r = c.post("/api/planning/optimiser/run", headers=headers, json={"business_area": ba, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_lending_stays_on_site_by_default(client, plans):  # noqa: F811
    # Same channel, different sites: no loans; plan by plan and the optimiser both buy agency
    # for all 10 FTE x 12 weeks = 144,000.
    out = run(client, PLANNER, levers={"hiring": False})
    assert out["loans"] == [] and out["summary"]["total_cost"] == pytest.approx(144000, abs=1)
    leeds = next(p for p in out["plans"] if p["plan_id"] == plans["leeds"])
    assert leeds["group_label"] == "Back Office at Leeds (channel and site)"
    # The page's toggle lets same-channel teams at other sites lend: Manchester lends 60% x 10 = 6
    # FTE worth 6 x 85% = 5.1; the other 4.9 x 1,200 x 12 = 70,560.
    out = run(client, PLANNER, levers={"hiring": False}, allow_cross_site_lending=True)
    assert out["allow_cross_site_lending"] is True
    (loan,) = out["loans"]
    assert loan["from"] == "Manchester team" and loan["to"] == "Leeds team"
    assert out["summary"]["total_cost"] == pytest.approx(70560, abs=1)


def test_shared_cross_skill_group_spans_sites(client, plans):  # noqa: F811
    for sba in ("Claims", "Motor"):
        ok = client.post("/api/forecast/settings", headers=PLANNER, json={
            "scope": {"scope_type": "hier", "ba": "SiteBA", "sba": sba, "channel": "Back Office", "location": "UK"},
            "effective_date": "2020-01-06", "settings": {"cross_skill_group": "North back office"}})
        assert ok.status_code == 200, ok.text
    out = run(client, PLANNER, levers={"hiring": False})
    assert len(out["loans"]) == 1 and out["summary"]["total_cost"] == pytest.approx(70560, abs=1)
    assert {p["group_label"] for p in out["plans"]} == {"North back office"}


def test_trainer_capacity_counts_other_business_areas_classes(client, plans):  # noqa: F811
    # Trainer capacity 10 for everyone. York A (business area TrA) needs a class; York B (TrB,
    # same site, a business area the TrA planner cannot read) has a confirmed class of 10 in
    # training for 4 weeks from MON + 1 week. York A's class must wait until those trainees
    # leave training: start >= MON + 5 weeks.
    r = client.post("/api/forecast/settings", headers=ADMIN, json={
        "scope": {"scope_type": "global"}, "effective_date": "2020-01-06", "settings": {"hiring_max_trainees": 10}})
    assert r.status_code == 200, r.text
    levers = {"overtime": False, "agency": False, "lending": False}
    first = run(client, TRA, ba="TrA", levers=levers)
    (a,) = first["plans"]
    assert a["classes"] and a["classes"][0]["start_week"] < (MON + dt.timedelta(weeks=5)).isoformat()
    cls = [{"class_reference": "TRB-1", "status": "confirmed", "grads_needed": 10, "training_weeks": 4, "nesting_weeks": 2,
            "training_start": (MON + dt.timedelta(weeks=1)).isoformat(), "class_type": "ramp-up",
            "class_level": "new-agent", "emp_type": "full-time"}]
    r = client.post("/api/planning/plan/table", headers=ADMIN, json={"plan_id": plans["york_b"], "name": "nh_classes", "rows": cls})
    assert r.status_code == 200, r.text
    # The TrA planner cannot see York B at all ...
    assert client.get("/api/planning/plan/new-hire/classes", headers=TRA, params={"plan_id": plans["york_b"]}).status_code in (403, 404)
    # ... but its trainees count against York's trainers.
    out = run(client, TRA, ba="TrA", levers=levers)
    (a,) = out["plans"]
    assert a["classes"], out
    assert all(c["start_week"] >= (MON + dt.timedelta(weeks=5)).isoformat() for c in a["classes"])
    # The same holds when the run is filtered (R4-3's in-business-area case).
    out = run(client, TRA, ba="TrA", levers=levers, sub_business_area="Claims", site="York")
    assert all(c["start_week"] >= (MON + dt.timedelta(weeks=5)).isoformat() for c in out["plans"][0]["classes"])


# ---------------------------------------------------------------------------
# app.site_training_load directly, as the runtime role (RLS)
# ---------------------------------------------------------------------------

ISS = "https://idp.example.test/"
PEOPLE = {
    "adm": ("org-a", ["capacity.admin"]),
    "pa": ("org-a", ["capacity.planner@BA1"]),
    "pb": ("org-a", ["capacity.planner@BA2"]),
    "v": ("org-a", ["capacity.viewer@BA1", "capacity.viewer@BA2"]),
    "hr": ("org-a", ["capacity.recruiter@BA1"]),
    "x": ("org-b", ["capacity.admin"]),
}


class Session:
    def __init__(self, dsns, subject):
        self.conn = psycopg.connect(dsns["app"])
        tenant, roles = PEOPLE[subject]
        self.conn.execute("SELECT * FROM app.begin_request(%s, %s, %s, %s, %s, %s)",
                          (ISS, subject, tenant, subject.title(), f"{subject}@example.test", roles))

    def all(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.conn.rollback()
        self.conn.close()


def _cls(start, size, **kw):
    return {"class_reference": f"C-{start}-{size}", "training_start": start, "grads_needed": size, **kw}


@pytest.fixture(scope="module")
def sqldb(admin_dsn):
    import json

    dsns = create_database(admin_dsn, {"org-a": "Org A", "org-b": "Org B"})
    for who in PEOPLE:
        with Session(dsns, who) as s:
            s.conn.commit()
    seed = [
        ("adm", "BA1", "York", "current", [_cls("2030-01-07", 10, training_weeks=4)]),
        ("adm", "BA2", " york ", "current", [_cls("2030-01-14", 5, training_end="2030-01-20"),
                                              _cls("2030-01-14", 50, training_weeks=4, status="Cancelled"),
                                              _cls("2030-01-14", 7)]),            # no training phase
        ("adm", "BA2", "Leeds", "current", [_cls("2030-01-07", 30, training_weeks=4)]),
        ("adm", "BA2", "York", "deleted", [_cls("2030-01-07", 40, training_weeks=4)]),
        # A Save-As alternative of BA1 York (status draft): its copied classes are not booked (RB6-10).
        ("adm", "BA1", "York", "draft", [_cls("2030-01-07", 60, training_weeks=4)]),
        ("x", "BA1", "York", "current", [_cls("2030-01-07", 3, training_weeks=2)]),
    ]
    for who, ba, site, status, classes in seed:
        with Session(dsns, who) as s:
            pid = s.all("INSERT INTO app.plans (business_area, plan_name, plan_type, start_week, end_week, site, created_by,"
                        " status, is_current)"
                        " VALUES (%s, %s, 'FTE Demand Based', '2030-01-07', '2030-06-24', %s, app.current_user_id(), %s, %s)"
                        " RETURNING id", (ba, f"{ba} {site} {status}", site,
                                          "draft" if status == "draft" else "current", status != "draft"))[0][0]
            s.conn.execute("INSERT INTO app.plan_tables (plan_id, name, rows) VALUES (%s, 'nh_classes', %s)",
                           (pid, json.dumps(classes)))
            if status == "deleted":
                s.conn.execute("SELECT app.soft_delete_plan(%s)", (pid,))
            s.conn.commit()
    return dsns


LOAD = "SELECT * FROM app.site_training_load(%s, '2030-01-01', '2030-03-01') ORDER BY 1, 2"


def test_site_load_sums_every_business_area(sqldb):
    # York: BA1 10 trainees 7 Jan - 3 Feb (4 weeks); BA2 5 trainees in the week of 14 Jan.
    # Ignored: the cancelled class, the class with no training phase, Leeds, the deleted plan
    # and the other tenant's York plan.
    with Session(sqldb, "pa") as s:
        rows = s.all(LOAD, (["York"],))
        cols = [d.name for d in s.conn.execute(LOAD, (["York"],)).description]
    assert cols == ["site_key", "week_start", "trainees", "classes"]   # counts only
    got = [(r[0], r[1].isoformat(), float(r[2]), r[3]) for r in rows]
    assert got == [("york", "2030-01-07", 10.0, 1), ("york", "2030-01-14", 15.0, 2),
                   ("york", "2030-01-21", 10.0, 1), ("york", "2030-01-28", 10.0, 1)]
    # The BA1 planner still cannot read BA2's plans or classes directly.
    with Session(sqldb, "pa") as s:
        assert s.all("SELECT id FROM app.plans WHERE business_area = 'BA2'") == []
        assert s.all("SELECT 1 FROM app.plan_tables t JOIN app.plans p ON p.id = t.plan_id WHERE p.business_area = 'BA2'") == []
    # A planner of the other business area sees the same totals.
    with Session(sqldb, "pb") as s:
        assert [(r[1].isoformat(), float(r[2])) for r in s.all(LOAD, (["york"],))][:2] == [("2030-01-07", 10.0), ("2030-01-14", 15.0)]


def test_site_load_uses_the_weeks_of_each_business_area(sqldb):
    # BA2's class runs Mon 14 to Sun 20 January. When BA2's week starts on Sunday, the 20th opens its
    # next week, named the 21st; BA1's class (Monday weeks) stays where it was.
    with Session(sqldb, "adm") as s:
        s.conn.execute("INSERT INTO app.datasets (kind, scope_key, rows) VALUES ('week_start', 'ba2', '[{\"day\": 2}, {\"day\": 6}]')")
        got = [(r[1].isoformat(), float(r[2]), r[3]) for r in s.all(LOAD, (["York"],))]
    assert got == [("2030-01-07", 10.0, 1), ("2030-01-14", 15.0, 2), ("2030-01-21", 15.0, 2), ("2030-01-28", 10.0, 1)]


@pytest.mark.parametrize("who", ["v", "hr"])
def test_site_load_is_for_planners_only(sqldb, who):
    with Session(sqldb, who) as s, pytest.raises(errors.InsufficientPrivilege):
        s.all(LOAD, (["York"],))


def test_site_load_is_scoped_to_the_tenant(sqldb):
    with Session(sqldb, "x") as s:
        got = [(r[1].isoformat(), float(r[2])) for r in s.all(LOAD, (["York"],))]
    assert got == [("2030-01-07", 3.0), ("2030-01-14", 3.0)]


def test_site_load_helpers_are_not_callable_by_the_app(sqldb):
    with Session(sqldb, "adm") as s, pytest.raises(errors.InsufficientPrivilege):
        s.all("SELECT app.try_num('1'::jsonb)")
