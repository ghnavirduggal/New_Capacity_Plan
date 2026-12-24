"""Round-7 review: data uploaded for a business area is used only by that business area's
plans (product rule, RB7-1 / RB7-2), and a scope has one stored copy whatever the spelling
(RC7-5)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc.engine import history_attrition_weekly, shrinkage_rows_for
from app.calc.loader import schedule_rows_for
from app.scope import row_in_scope
from tests.test_api_db import ALICE, BOB, DAVE, MALLORY, MON, as_, client, new_plan, upper  # noqa: F401

PLAN = {"business_area": "Retail Banking", "sub_business_area": "Cards", "channel": "Voice", "site": "Glasgow"}


# ------------------------------------------------------------------ the rule (unit)

@pytest.mark.parametrize("row, ok", [
    (("Retail Banking", "Cards", "Voice", "Glasgow"), True),
    ((" retail  banking ", "CARDS", "voice", ""), True),           # case and spaces ignored; blank site = BA-wide
    (("Retail Banking", "All", "", None), True),                    # "All" below the business area = BA-wide
    (("Retail", "Cards", "Voice", "Glasgow"), False),              # a name contained in the BA is another BA (RB7-2)
    (("Collections", "Cards", "Voice", "Glasgow"), False),         # another business area (RB7-1)
    (("", "Cards", "Voice", "Glasgow"), False),                    # no business area: belongs to no plan
    (("All", "Cards", "Voice", "Glasgow"), False),                 # organisation-wide "All" rows: no plan
    (("Retail Banking", "Mortgages", "Voice", ""), False),         # another sub business area
    (("Retail Banking", "Cards", "Chat", ""), False),              # another channel
    (("Retail Banking", "Cards", "Voice", "Manila"), False),       # another site
])
def test_row_in_scope(row, ok):
    assert row_in_scope(PLAN, *row) is ok


def test_shrinkage_rows_are_never_matched_by_substring():
    rows = [{"week": "2027-01-04", "program": "Retail", "ooo_hours": 400, "base_hours": 1000},
            {"week": "2027-01-04", "program": "Retail Banking", "ooo_hours": 100, "base_hours": 1000},
            {"week": "2027-01-04", "program": "All", "ooo_hours": 900, "base_hours": 1000},
            {"week": "2027-01-04", "program": "Retail Banking|Cards", "ooo_hours": 50, "base_hours": 1000},
            {"week": "2027-01-04", "program": "Retail Banking", "channel": "BO", "ooo_hours": 7, "base_hours": 1000}]
    got = shrinkage_rows_for(PLAN, ["Voice"], rows)
    assert [r["ooo_hours"] for r in got] == [100, 50]
    assert [r["ooo_hours"] for r in shrinkage_rows_for({**PLAN, "channel": "Back Office"}, ["Back Office"], rows)] == [100, 50, 7]


def test_shift_roster_rows_need_the_plan_business_area():
    rows = [{"Business Area": "Retail Banking", "LOB": "Voice", "Site": "Glasgow", "id": 1},
            {"Business Area": "", "LOB": "Voice", "id": 2},             # used to match every plan
            {"Business Area": "Retail", "LOB": "Voice", "id": 3},
            {"Business Area": "retail banking", "LOB": "", "id": 4}]
    assert [r["id"] for r in schedule_rows_for(PLAN, rows)] == [1, 4]


def test_history_attrition_averages_the_last_8_weeks_not_rows():
    rows = [{"week": f"2027-01-{d:02d}", "program": "Retail", "attrition_pct": 52.0} for d in (4, 11, 18, 25)]
    rows += [{"week": "2027-01-25", "sub_business_area": "Other", "attrition_pct": 104.0}]   # same week, second row
    # weeks: 52, 52, 52, mean(52, 104) = 78 -> (52*3 + 78) / 4 = 58.5 % a year -> 1.125 % a week
    assert history_attrition_weekly(rows) == pytest.approx(58.5 / 52)
    assert history_attrition_weekly([]) is None


# ------------------------------------------------------------------ attrition default (RB7-1)

def _attrition_rate(c, pid, headers=ALICE):
    res = c.post("/api/planning/plan/detail/compute", headers=headers, json={"plan_id": pid, "grain": "week"})
    assert res.status_code == 200, res.text
    attr = next(r for r in res.json()["data"]["tables"]["attr"] if r["metric"] == "Planned Attrition %")
    return {v for k, v in attr.items() if k != "metric"}


def test_plan_uses_only_its_own_business_areas_attrition_rows(client, monkeypatch):
    c = client                    # its own business area: other tests here store attrition for Retail
    m = dt.date.fromisoformat(MON)
    past = [m - dt.timedelta(weeks=20 - i) for i in range(16)]
    rows = [{"week": w.isoformat(), "program": "Attrition BA", "attrition_pct": 13.0} for w in past[:8]]
    rows += [{"week": w.isoformat(), "program": "Collections", "attrition_pct": 260.0} for w in past[8:]]
    # "All" rows are refused at upload (every row needs its business area)...
    old_all = [{"week": w.isoformat(), "program": "All", "attrition_pct": 500.0} for w in past[8:]]
    assert client.post("/api/forecast/attrition", headers=DAVE, json={"rows": rows + old_all}).status_code == 422
    # ...but rows stored before that rule must still be ignored by plans (review on #131).
    from app import dq
    with monkeypatch.context() as m:
        m.setattr(dq, "business_area_issues", lambda *a: [])
        assert c.post("/api/forecast/attrition", headers=DAVE, json={"rows": rows + old_all}).status_code == 200
    pid = new_plan(c, DAVE, ba="Attrition BA", name="attr scope").json()["id"]
    # 13 % a year -> 0.25 % a week; Collections' 260 % (5 % a week) and the "All" rows are not used.
    assert _attrition_rate(c, pid, DAVE) == {0.25}


def test_business_area_level_attrition_upload_is_read(client):
    """An upload for the business area only (key "Retail") used to be read by no plan."""
    c = client
    m = dt.date.fromisoformat(MON)
    rows = [{"week": (m - dt.timedelta(weeks=9 - i)).isoformat(), "attrition_pct": 26.0} for i in range(8)]
    r = c.post("/api/forecast/attrition", headers=ALICE, json={"rows": rows, "scope": {"ba": "Retail"}})
    assert r.status_code == 200, r.text
    pid = new_plan(c, ALICE, name="attr ba level").json()["id"]
    assert _attrition_rate(c, pid) == {0.5}            # 26 % a year / 52


def test_uploads_can_be_read_by_plan(client):
    """Home asks what the shown plan uses: attrition is saved per scope, so the unscoped list said
    it was missing, and any area's shrinkage row counted as this plan's."""
    c, weeks = client, [(dt.date.fromisoformat(MON) - dt.timedelta(weeks=n)).isoformat() for n in (2, 1)]
    pid = new_plan(c, ALICE, name="uploads by plan").json()["id"]
    other = new_plan(c, DAVE, ba="Cards", name="uploads by plan, other area").json()["id"]
    scope = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"}
    r = c.post("/api/forecast/attrition", headers=ALICE, json={"scope": scope, "rows": [{"week": w, "attrition_pct": 26.0} for w in weeks]})
    assert r.status_code == 200, r.text
    r = c.post("/api/forecast/attrition", headers=DAVE, json={"rows": [{"week": weeks[0], "program": "Cards", "attrition_pct": 9.0},
                                                                       {"week": weeks[0], "program": "Mortgages", "attrition_pct": 8.0}]})
    assert r.status_code == 200, r.text
    r = c.post("/api/forecast/shrinkage", headers=DAVE, json={"rows": [
        {"week": weeks[0], "program": "Retail", "channel": "Back Office", "ooo_hours": 10, "base_hours": 100},
        {"week": weeks[0], "program": "Retail", "channel": "Voice", "ooo_hours": 20, "base_hours": 100},
        {"week": weeks[0], "program": "Mortgages", "channel": "Back Office", "ooo_hours": 30, "base_hours": 100}]})
    assert r.status_code == 200, r.text

    def rows(kind, plan_id, who):
        res = c.get(f"/api/forecast/{kind}?plan_id={plan_id}", headers=who)
        assert res.status_code == 200, res.text
        return res.json()["rows"]

    for who in (ALICE, BOB, DAVE):                                     # a viewer of the area reads them too
        assert [r["week"] for r in rows("attrition", pid, who)] == sorted(weeks)
        assert [(r["program"], r["channel"]) for r in rows("shrinkage", pid, who)] == [("Retail", "Back Office")]
    assert [r["program"] for r in rows("attrition", other, DAVE)] == ["Cards"]   # the organisation-wide upload's own rows
    assert rows("shrinkage", other, DAVE) == []
    # Without plan_id both answers are as before.
    assert {r["program"] for r in c.get("/api/forecast/attrition", headers=DAVE).json()["rows"]} >= {"Cards", "Mortgages"}
    assert len(c.get("/api/forecast/shrinkage", headers=DAVE).json()["rows"]) == 3
    # The caller's own access decides: another business area or another organisation learns nothing.
    for who in (as_("cardsonly", ["capacity.viewer@Cards"]), MALLORY):
        for kind in ("attrition", "shrinkage"):
            res = c.get(f"/api/forecast/{kind}?plan_id={pid}", headers=who)
            assert res.status_code == 404 and "rows" not in res.json(), res.text


# ------------------------------------------------------------------ one stored scope per name (RC7-5)

def _hier(ba, sba, ch):
    return {"scope_type": "hier", "business_area": ba, "sub_business_area": sba, "channel": ch}


def _get(c, path, ba, sba, ch):
    r = c.get(path, headers=DAVE, params={"scope_type": "hier", "ba": ba, "sba": sba, "channel": ch,
                                          "effective_date": "2027-02-01"})
    assert r.status_code == 200, r.text
    return r.json()


def test_settings_saved_under_another_spelling_update_the_same_scope(client):
    c = client
    base = _hier("Retail", "Spell", "Voice")
    assert c.post("/api/forecast/settings", headers=DAVE, json={
        "scope": base, "effective_date": "2027-01-04", "settings": {"tl_agent_ratio": 11, "target_sl": 0.9}}).status_code == 200
    r = c.post("/api/forecast/settings", headers=DAVE, json={
        "scope": _hier(" retail ", "SPELL", "voice"), "effective_date": "2027-01-04", "settings": {"tl_agent_ratio": 33}})
    assert r.status_code == 200, r.text
    # The second save merged into the stored scope: the other value was kept, not dropped.
    assert r.json()["settings"] == {"tl_agent_ratio": 33, "target_sl": 0.9}
    for spelling in (("Retail", "Spell", "Voice"), ("retail", "spell", "voice"), ("RETAIL", "Spell", "VOICE")):
        got = _get(c, "/api/forecast/settings", *spelling)["settings"]
        assert got["tl_agent_ratio"] == 33 and got["target_sl"] == 0.9, spelling
    d = c.post("/api/forecast/settings/delete", headers=DAVE, json={"scope": _hier("RETAIL", "SPELL", "VOICE"),
                                                                    "effective_date": "2027-01-04"})
    assert d.status_code == 200, d.text


def test_holidays_list_and_save_match_any_spelling(client):
    c = client
    r = c.post("/api/forecast/holidays", headers=DAVE, json={"scope": _hier("Retail", "HolSpell", "Voice"),
                                                              "rows": [{"date": "2027-01-01", "name": "New Year"}]})
    assert r.status_code == 200, r.text
    assert len(_get(c, "/api/forecast/holidays", "retail", "holspell", "VOICE")["rows"]) == 1
    r = c.post("/api/forecast/holidays", headers=DAVE, json={"scope": _hier("RETAIL", "holspell", "voice"),
                                                              "rows": [{"date": "2027-12-25", "name": "Christmas"}]})
    assert r.status_code == 200
    assert [h["name"] for h in _get(c, "/api/forecast/holidays", "Retail", "HolSpell", "Voice")["rows"]] == ["Christmas"]


def test_new_plans_reuse_the_existing_spelling_and_pickers_show_one(client):
    c = client
    body = {"business_area": "retail", "sub_business_area": "cards", "channels": ["Voice"], "plan_name": "spelling",
            "plan_type": "FTE Demand Based", "start_week": MON, "end_week": MON, "ft_weekly_hours": 40,
            "pt_weekly_hours": 20, "is_current": False, "location": "uk", "site": "GLASGOW"}
    assert new_plan(c, ALICE, name="spelling base").status_code == 200        # stores "Retail / Cards / UK / Glasgow"
    r = c.post("/api/planning/plan", headers=ALICE, json=body)
    assert r.status_code == 200, r.text
    plan = c.get("/api/planning/plan", headers=ALICE, params={"plan_id": r.json()["id"]}).json()["plan"]
    assert (plan["business_area"], plan["sub_business_area"], plan["location"], plan["site"]) == ("Retail", "Cards", "UK", "Glasgow")
    opts = c.get("/api/forecast/headcount/options", headers=DAVE, params={"ba": "RETAIL"}).json()
    assert [b for b in opts["business_areas"] if b.casefold() == "retail"] == ["Retail"]
    assert [s for s in opts["sub_business_areas"] if s.casefold() == "cards"] == ["Cards"]


# ------------------------------------------------------------------ migration 017

def test_migration_merges_existing_spelling_variants(admin_dsn):
    """Variants stored before the fix are merged: settings versions combined by date (the
    newer save wins a shared date), holidays by date, and the spelling the plans use kept."""
    from pathlib import Path

    import psycopg
    from psycopg.types.json import Jsonb

    from tests.pg import create_database

    dsns = create_database(admin_dsn, {"org-m": "Org M"})
    sql = (Path(__file__).resolve().parents[2] / "db" / "migrations" / "017_merge_scope_spellings.sql").read_text()
    with psycopg.connect(dsns["su"], autocommit=True) as conn:
        tid = conn.execute("SELECT id FROM app.tenants WHERE tenant_key = 'org-m'").fetchone()[0]
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tid),))
        conn.execute("ALTER TABLE app.plans NO FORCE ROW LEVEL SECURITY")
        conn.execute("ALTER TABLE app.users NO FORCE ROW LEVEL SECURITY")
        uid = conn.execute("INSERT INTO app.users (tenant_id, idp_issuer, idp_subject) VALUES (%s, 'iss', 'm') RETURNING id",
                           (tid,)).fetchone()[0]
        conn.execute("ALTER TABLE app.users FORCE ROW LEVEL SECURITY")
        conn.execute("SELECT set_config('app.user_id', %s, false)", (str(uid),))
        conn.execute("INSERT INTO app.plans (tenant_id, business_area, sub_business_area, channel, location, site, plan_name,"
                     " plan_type, start_week, end_week, status, is_current, created_by) VALUES"
                     " (%s, 'Retail', 'Cards', 'Voice', 'UK', '', 'p', 'Volume Based', '2027-01-04', '2027-03-01', 'current', true, %s)",
                     (tid, uid))
        conn.execute("ALTER TABLE app.plans FORCE ROW LEVEL SECURITY")
        conn.execute("ALTER TABLE app.datasets NO FORCE ROW LEVEL SECURITY")
        put = "INSERT INTO app.datasets (tenant_id, kind, scope_key, rows) VALUES (%s, %s, %s, %s)"
        conn.execute(put, (tid, "settings", "retail|cards|voice", Jsonb([
            {"effective_date": "2027-01-04", "settings": {"tl_agent_ratio": 33}},
            {"effective_date": "2027-02-01", "settings": {"tl_agent_ratio": 40}}])))
        conn.execute(put, (tid, "settings", "Retail|Cards|Voice", Jsonb([
            {"effective_date": "2027-01-04", "settings": {"tl_agent_ratio": 11}}])))   # saved later: wins 2027-01-04
        conn.execute(put, (tid, "holidays", "RETAIL | cards|voice", Jsonb([{"date": "2027-01-01", "name": "NY"}])))
        conn.execute(put, (tid, "holidays", "Retail|Cards|Voice", Jsonb([{"date": "2027-12-25", "name": "Xmas"}])))
        conn.execute(put, (tid, "settings", "Collections|X|Voice", Jsonb([{"effective_date": "2027-01-04", "settings": {}}])))
        conn.execute("ALTER TABLE app.datasets FORCE ROW LEVEL SECURITY")
        conn.execute(sql.replace("BEGIN;", "").replace("COMMIT;", ""))
        conn.execute("ALTER TABLE app.datasets NO FORCE ROW LEVEL SECURITY")
        got = {(k, key): rows for k, key, rows in conn.execute(
            "SELECT kind, scope_key, rows FROM app.datasets WHERE tenant_id = %s ORDER BY kind, scope_key", (tid,)).fetchall()}
        conn.execute("ALTER TABLE app.datasets FORCE ROW LEVEL SECURITY")
    assert set(got) == {("holidays", "Retail|Cards|Voice"), ("settings", "Retail|Cards|Voice"), ("settings", "Collections|X|Voice")}
    assert got[("settings", "Retail|Cards|Voice")] == [{"effective_date": "2027-01-04", "settings": {"tl_agent_ratio": 11}},
                                                       {"effective_date": "2027-02-01", "settings": {"tl_agent_ratio": 40}}]
    assert [h["name"] for h in got[("holidays", "Retail|Cards|Voice")]] == ["NY", "Xmas"]


