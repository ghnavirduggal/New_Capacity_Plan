"""Every row of an organisation-wide file needs its business area (decision after round 11):
blank, "All" and "*" are refused at upload, and an admin report lists rows stored before."""

from __future__ import annotations

import pytest

from tests.test_api_db import ALICE, DAVE, MON, client  # noqa: F401


@pytest.mark.parametrize("url,body", [
    ("/api/forecast/roster", {"wide": [{"BRID": "A1", "Business Area": "Retail"}, {"BRID": "A2", "Business Area": ""}]}),
    ("/api/forecast/headcount", {"rows": [{"BRID": "A1", "Journey": "Retail"}, {"BRID": "A2", "Journey": "All"}]}),
    ("/api/forecast/new-hire", {"rows": [{"business_area": "*", "class_reference": "NH-1", "training_start": MON}]}),
    ("/api/forecast/attrition", {"rows": [{"week": MON, "program": "All", "attrition_pct": 1}]}),
])
def test_rows_without_a_business_area_are_refused(client, url, body):  # noqa: F811
    r = client.post(url, headers=DAVE, json=body)
    assert r.status_code == 422, (url, r.text[:300])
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
