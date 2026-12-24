"""Every row of an organisation-wide file needs its business area (decision after round 11):
blank, "All" and "*" are refused at upload, and an admin report lists rows stored before."""

from __future__ import annotations

import pytest

from tests.test_api_db import ALICE, BOB, DAVE, MON, client  # noqa: F401
from tests.new_hire_push import push_classes


@pytest.mark.parametrize("url,body", [
    ("/api/forecast/roster", {"wide": [{"BRID": "A1", "Business Area": "Retail"}, {"BRID": "A2", "Business Area": ""}]}),
    ("/api/forecast/headcount", {"rows": [{"BRID": "A1", "Journey": "Retail"}, {"BRID": "A2", "Journey": "All"}]}),
    ("/api/forecast/attrition", {"rows": [{"week": MON, "program": "All", "attrition_pct": 1}]}),
])
def test_rows_without_a_business_area_are_refused(client, url, body):  # noqa: F811
    r = client.post(url, headers=DAVE, json=body)
    assert r.status_code == 422, (url, r.text[:300])
    assert "name no business area" in r.text and "is not accepted" in r.text


def test_a_class_without_a_business_area_is_refused(client):  # noqa: F811
    r = push_classes(client, DAVE, {"business_area": "*", "class_reference": "NH-1", "training_start": MON})
    assert r.status_code == 422, r.text[:300]
    assert "name no business area" in r.text and "is not accepted" in r.text


def test_a_file_for_one_business_area_takes_it_from_the_upload(client):  # noqa: F811
    r = client.post("/api/forecast/attrition", headers=ALICE,
                    json={"scope": {"scope_type": "hier", "business_area": "Retail"}, "rows": [{"week": MON, "attrition_pct": 1}]})
    assert r.status_code == 200, r.text[:300]


def test_admin_report_lists_rows_stored_without_a_business_area(client, monkeypatch):  # noqa: F811
    from app.routers import integrations
    stored = {("roster_wide", "global"): [{"BRID": "A1", "Business Area": "Retail"}, {"BRID": "A2", "Name": "Ann", "Business Area": ""}],
              ("attrition_weekly", "location|UK"): [{"week": MON, "program": "All", "attrition_pct": 1}],
              ("attrition_weekly", "Retail"): [{"week": MON, "attrition_pct": 1}]}                 # scoped: fine
    monkeypatch.setattr(integrations, "ds_get", lambda db, kind, scope="global": stored.get((kind, scope), []))
    monkeypatch.setattr(integrations, "ds_scope_keys", lambda db, kind: [k for (kd, k) in stored if kd == kind])
    r = client.get("/api/dq/missing-business-area", headers=DAVE)
    assert r.status_code == 200 and r.json()["datasets"] == [
        {"kind": "roster_wide", "label": "Shift schedule", "scope_key": "global", "count": 1, "rows": ["row 3"]},
        {"kind": "attrition_weekly", "label": "Attrition (UK)", "scope_key": "location|UK", "count": 1, "rows": ["row 2"]}]
    assert "Ann" not in r.text
    assert client.get("/api/dq/missing-business-area", headers=ALICE).status_code == 403


# ---------------------------------------------------------------------------- round 12: one rule (RA12-1/5/8/9, RC12-4)
from app import dq  # noqa: E402
from app.access import row_ba  # noqa: E402
from app.domain import normalize_new_hire  # noqa: E402
from app.scope import BA_FIELDS, ba_of, header_key, is_org_wide_key  # noqa: E402

SPELLINGS = ["Business Area", "business_area", "BUSINESS  AREA ", "BusinessArea", "Business-Area", "Business.Area",
             "Busi\u200bness Area", "business\u00a0area"]


@pytest.mark.parametrize("header", SPELLINGS)
def test_every_reader_agrees_on_the_business_area(header):
    """RA12-1: the upload rule, the read filter, the stored new-hire class and the engine's pick
    read the same business area under every spelling."""
    row = {header: "Cards", "class_reference": "NH-1", "BRID": "B1"}
    for kind in ("headcount", "roster_wide", "new_hire", "shrinkage_weekly", "attrition_weekly"):
        fields = BA_FIELDS[kind]
        assert ba_of(row, fields) == ("Cards", False), (kind, header)
        assert row_ba(row, fields) == "Cards", (kind, header)
        assert dq.business_area_issues(dq.spec_for(kind), "global", [row]) == [], (kind, header)
    assert normalize_new_hire([row])[0]["business_area"] == "Cards"
    assert header_key(header) == header_key("business area")


def test_program_column_is_kept_on_a_new_hire_class():
    """RA12-8: the rule accepted "Program" but the class was stored with a blank business area."""
    assert normalize_new_hire([{"Program": "Cards", "class_reference": "NH-2"}])[0]["business_area"] == "Cards"


def test_blank_new_hire_rows_are_skipped():
    """A blank row passed the business-area rule and was saved as a class with no business area."""
    rows = [{"business_area": "Cards"}, {"business_area": "", "class_reference": " "}, {"business_area": "Cards"}]
    out = normalize_new_hire(rows)
    assert [r["business_area"] for r in out] == ["Cards", "Cards"]
    assert [r["class_reference"][-3:] for r in out] == ["001", "003"]       # numbered by their place in the file


def test_a_row_naming_two_business_areas_is_refused(client):  # noqa: F811
    r = client.post("/api/forecast/headcount", headers=DAVE,
                    json={"rows": [{"BRID": "T1", "Business Area": "Retail", "business_area": "Cards"}]})
    assert r.status_code == 422 and "two different business areas" in r.text and "row 2" in r.text
    r = client.post("/api/forecast/headcount", headers=DAVE,
                    json={"rows": [{"BRID": "T2", "Journey": "Cards", "Business Area": "Retail"}]})
    assert r.status_code == 422 and "two different business areas" in r.text
    # The same value twice is one business area.
    assert ba_of({"Business Area": "Retail", "business_area": " retail "}, BA_FIELDS["headcount"]) == ("Retail", False)


def test_level_3_is_not_a_business_area():
    assert ba_of({"Level 3": "Gold"}, BA_FIELDS["headcount"]) == ("", False)


def test_camel_case_business_area_stays_in_its_area(client):  # noqa: F811
    """RA12-1: "BusinessArea: Cards" passed the upload rule but read as untagged, so every
    area's viewers saw the row."""
    assert client.post("/api/forecast/headcount", headers=DAVE,
                       json={"rows": [{"BRID": "C1", "Full Name": "Cara", "BusinessArea": "Cards", "Site": "Leeds"}]}).status_code == 200
    assert client.get("/api/forecast/headcount", headers=BOB).json()["rows"] == []      # Retail viewer
    assert [r.get("Site") for r in client.get("/api/forecast/headcount", headers=ALICE).json()["rows"]] == ["Leeds"]


def test_attrition_needs_its_business_area_when_it_names_a_sub_area(client):  # noqa: F811
    """RA12-5: "|Gold" or "|||Glasgow" keys were neither organisation-wide nor any area's."""
    for scope in ({"sub_business_area": "Gold"}, {"site": "Glasgow"}, {"channel": "Voice"}):
        r = client.post("/api/forecast/attrition", headers=DAVE, json={"scope": scope, "rows": [{"week": MON, "attrition_pct": 1}]})
        assert r.status_code == 422 and "needs its business area" in r.text, scope
    from fastapi import HTTPException

    from app import ingest
    with pytest.raises(HTTPException):
        ingest.clean_scope("attrition", {"sub_business_area": "Gold"})
    assert ingest.clean_scope("attrition", {})["business_area"] == ""


def test_org_wide_keys_match_the_database(client):  # noqa: F811
    keys = ["global", "GLOBAL", " Global ", "", "|Gold", "|||Glasgow", "Location|UK", "location|uk", "Retail|Gold", "Retail"]
    with client.app.state.pool.connection() as conn:
        for k in keys:
            sql = conn.execute("SELECT app.dataset_ba(%s) IS NULL AS org", (k,)).fetchone()
            org = sql["org"] if isinstance(sql, dict) else sql[0]
            assert is_org_wide_key(k) is org, k


def test_one_row_number_in_every_check_and_the_right_area_tag():
    """RA12-9: one bad row was "row 2" in one message and "row 3" in another, and its business-area
    line was tagged with the next row's area."""
    rows = [{"week": MON, "program": "Retail", "ooo_hours": 1},
            {"week": MON, "program": "", "ooo_hours": "abc"},
            {"week": MON, "program": "Cards", "ooo_hours": 2}]
    issues = dq.check_raw(dq.spec_for("shrinkage_weekly"), rows, {"dq_max_years_back": 10, "dq_max_years_ahead": 3}) + dq.business_area_issues(
        dq.spec_for("shrinkage_weekly"), "global", rows)
    named = {i["check"]: i["details"] for i in issues if i.get("details")}
    assert named["types"] == ["row 3: ooo_hours 'abc' is not a number"] and named["business_area"] == ["row 3"]
    dq._tag_details(dq.spec_for("shrinkage_weekly"), "global", rows, issues)
    assert [i["detail_ba"] for i in issues if i["check"] == "business_area"] == [[""]]


def test_raw_shrinkage_preview_reports_file_rows_and_templates_upload(client):  # noqa: F811
    """RC12-4: the raw template failed the rule after a preview that looked clean, with a row
    number from the derived weekly rows."""
    tpl = client.get("/api/forecast/shrinkage/template?kind=voice", headers=ALICE).json()["rows"]
    assert {r["Business Area"] for r in tpl} == {"Cards"}           # the caller's first business area
    assert {r["Business Area"] for r in client.get("/api/forecast/shrinkage/template?kind=bo", headers=DAVE).json()["rows"]} == {"Retail"}
    ok = client.post("/api/forecast/shrinkage/raw", headers=ALICE, json={"kind": "voice", "rows": tpl})
    assert ok.status_code == 200 and not (ok.json().get("data_quality") or {}).get("status") == "blocked"
    bad = [dict(r) for r in tpl]
    bad[1]["Business Area"] = ""
    bad[4]["Business Area"] = "All"
    pre = client.post("/api/forecast/shrinkage/raw", headers=DAVE, json={"kind": "voice", "rows": bad}).json()
    assert pre["data_quality"]["status"] == "blocked"
    assert pre["data_quality"]["issues"][0]["details"] == ["row 3", "row 6"]
    r = client.post("/api/forecast/shrinkage/raw", headers=DAVE, json={"kind": "voice", "rows": bad, "save": True})
    assert r.status_code == 422 and "row 3, row 6" in r.text


def test_weekly_table_save_keeps_older_rows_unchanged(client, monkeypatch):  # noqa: F811
    """RC12-4: while older rows lacked a business area, no edit of the Weekly table could be saved."""
    from app.routers import data
    legacy = {"week": MON, "program": "All", "sub_business_area": "All", "channel": "Voice", "ooo_hours": 1}
    real = data.ds_get
    monkeypatch.setattr(data, "ds_get", lambda db, kind, scope="global": [legacy] if kind == "shrinkage_weekly" else real(db, kind, scope))
    new = {"week": MON, "program": "Retail", "sub_business_area": "Cards", "channel": "Voice", "ooo_hours": 2}
    r = client.post("/api/forecast/shrinkage", headers=DAVE, json={"rows": [legacy, new]})
    assert r.status_code == 200, r.text[:300]
    r = client.post("/api/forecast/shrinkage", headers=DAVE, json={"rows": [{**legacy, "ooo_hours": 3}, new]})
    assert r.status_code == 422 and "name no business area" in r.text           # an edited row needs one


def test_dq_result_of_a_two_area_row_follows_the_read_rule():
    """Review on #136: a stored row naming two areas tagged its data-quality result with the first
    area only, while the read filter keeps such a row for readers of every area."""
    from app import dq

    spec = dq.SPECS["headcount"]
    one = [{"Business Area": "Retail", "Journey": "Retail"}]
    two = one + [{"Business Area": "Retail", "Journey": "Gold"}]
    assert dq.row_business_areas(spec, "global", one) == ["Retail"]
    assert dq.row_business_areas(spec, "global", two) == []
