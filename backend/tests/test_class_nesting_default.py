"""A new-hire class with no nesting weeks of its own follows Settings › Nesting (OJT) weeks
(promised on #134: a blank value was stored as 0 weeks of nesting)."""

from __future__ import annotations

import datetime as dt

from app.domain import normalize_new_hire
from tests.test_api_db import DAVE, client  # noqa: F401

START = dt.date(2030, 3, 4)


def test_blank_nesting_uses_the_settings_value_and_zero_stays_zero():
    rows = [{"business_area": "Retail", "class_reference": "A", "training_start": START.isoformat(), "training_weeks": 4},
            {"business_area": "Retail", "class_reference": "B", "training_start": START.isoformat(), "training_weeks": 4,
             "nesting_weeks": 0}]
    a, b = normalize_new_hire(rows, nesting_for=lambda r: 3)
    assert a["nesting_weeks"] == "" and a["nesting_end"] == (START + dt.timedelta(weeks=7, days=-1)).isoformat()
    assert a["production_start"] == (START + dt.timedelta(weeks=7)).isoformat()
    assert b["nesting_weeks"] == 0 and b["nesting_end"] == "" and b["production_start"] == (START + dt.timedelta(weeks=4)).isoformat()


def test_uploaded_class_reads_its_business_areas_settings(client):  # noqa: F811
    r = client.post("/api/forecast/settings", headers=DAVE, json={
        "scope": {"scope_type": "global"}, "effective_date": "2030-01-07", "settings": {"nesting_weeks": 2}})
    assert r.status_code == 200, r.text
    r = client.post("/api/forecast/new-hire", headers=DAVE, json={"rows": [
        {"business_area": "NestBA", "class_reference": "NB-1", "training_start": START.isoformat(), "training_weeks": 4}]})
    assert r.status_code == 200, r.text
    got = next(x for x in client.get("/api/forecast/new-hire", headers=DAVE).json()["rows"] if x["class_reference"] == "NB-1")
    assert got["production_start"] == (START + dt.timedelta(weeks=6)).isoformat()
