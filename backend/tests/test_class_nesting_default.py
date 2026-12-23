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


def test_spaces_count_as_blank():
    (a,) = normalize_new_hire([{"class_reference": "S", "training_start": START.isoformat(), "training_weeks": 4,
                                "nesting_weeks": "  "}], nesting_for=lambda r: 3)
    assert a["nesting_weeks"] == "" and a["production_start"] == (START + dt.timedelta(weeks=7)).isoformat()


def test_a_later_settings_change_reaches_a_saved_class():
    from app.domain import class_dates

    (saved,) = normalize_new_hire([{"class_reference": "L", "training_start": START.isoformat(), "training_weeks": 4}],
                                  nesting_for=lambda r: 3)
    assert saved["nesting_from_settings"] is True
    # Settings now says 1 week: the engine (which passes the current value) follows it ...
    assert class_dates(saved, 1.0)[4] == START + dt.timedelta(weeks=5)
    # ... and so do the pages, which show the class as it is today ...
    from app.domain import current_classes, mark_classes

    (shown,) = current_classes([saved], lambda: (lambda r: 1))
    assert shown["production_start"] == (START + dt.timedelta(weeks=5)).isoformat()
    # ... and a re-save of the class as shown keeps the marker.
    (again,) = normalize_new_hire([shown], nesting_for=lambda r: 1)
    assert again["nesting_from_settings"] is True
    assert again["production_start"] == (START + dt.timedelta(weeks=5)).isoformat()
    assert mark_classes([shown], lambda: (lambda r: 1))[0]["nesting_from_settings"] is True


def test_a_changed_date_counts_as_typed():
    from app.domain import current_classes, mark_classes

    (saved,) = normalize_new_hire([{"class_reference": "C", "training_start": START.isoformat(), "training_weeks": 4}],
                                  nesting_for=lambda r: 3)
    moved = {**saved, "production_start": (START + dt.timedelta(weeks=10)).isoformat()}
    for row in (normalize_new_hire([moved], nesting_for=lambda r: 3)[0], mark_classes([moved], lambda: (lambda r: 3))[0]):
        assert "nesting_from_settings" not in row
        assert current_classes([row], lambda: (lambda r: 1))[0]["production_start"] == moved["production_start"]


def test_pages_show_todays_settings(client):  # noqa: F811
    """Hiring Cadence, Governance and the New Hire tab show a Settings-derived class's dates
    from today's Settings, as the plan does."""
    r = client.post("/api/forecast/settings", headers=DAVE, json={
        "scope": {"scope_type": "global"}, "effective_date": "2030-01-07", "settings": {"nesting_weeks": 3}})
    assert r.status_code == 200, r.text
    r = client.post("/api/planning/plan", headers=DAVE, json={
        "plan_name": "Nest pages", "business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice",
        "location": "UK", "site": "Leeds", "start_week": "2030-01-07", "end_week": "2030-12-30"})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = client.post("/api/planning/plan/new-hire/class", headers=DAVE, json={
        "plan_id": pid, "data": {"class_reference": "PG-1", "training_start": START.isoformat(), "training_weeks": 4,
                                 "grads_needed": 5}})
    assert r.status_code == 200, r.text
    r = client.post("/api/forecast/settings", headers=DAVE, json={
        "scope": {"scope_type": "global"}, "effective_date": "2030-01-07", "settings": {"nesting_weeks": 1}})
    assert r.status_code == 200, r.text
    want = (START + dt.timedelta(weeks=5)).isoformat()
    tab = client.get(f"/api/planning/plan/new-hire/classes?plan_id={pid}", headers=DAVE).json()["rows"]
    assert next(c for c in tab if c["class_reference"] == "PG-1")["production_start"] == want
    table = client.get(f"/api/planning/plan/table?plan_id={pid}&name=nh_classes", headers=DAVE).json()["rows"]
    assert next(c for c in table if c["class_reference"] == "PG-1")["production_start"] == want
    r = client.post("/api/hiring/cadence", headers=DAVE, json={"start_date": "2030-01-07", "end_date": "2030-12-30"})
    assert r.status_code == 200, r.text
    assert next(c for c in r.json()["classes"] if c["class_reference"] == "PG-1")["production_start"] == want


def test_typed_dates_are_kept():
    typed = (START + dt.timedelta(weeks=9)).isoformat()
    (row,) = normalize_new_hire([{"class_reference": "T", "training_start": START.isoformat(), "training_weeks": 4,
                                  "production_start": typed}], nesting_for=lambda r: 3)
    assert "nesting_from_settings" not in row and row["production_start"] == typed


def test_a_copy_loaded_before_a_settings_change_keeps_following_settings():
    """Gitar on #146: a client re-sending a class loaded before a Settings change sends the
    old dates. They match the class as saved, so they are not typed: the marker stays."""
    from app.domain import current_classes, mark_classes

    (saved,) = normalize_new_hire([{"class_reference": "O", "training_start": START.isoformat(), "training_weeks": 4}],
                                  nesting_for=lambda r: 3)
    stale = {**saved, "grads_needed": 9}                  # edited elsewhere, dates as loaded (3 weeks)
    for row in (normalize_new_hire([stale], nesting_for=lambda r: 1, stored=[saved])[0],
                mark_classes([stale], lambda: (lambda r: 1), [saved])[0]):
        assert row["nesting_from_settings"] is True
        assert current_classes([row], lambda: (lambda r: 1))[0]["production_start"] == (START + dt.timedelta(weeks=5)).isoformat()


def test_settings_read_once_per_scope():
    from app.calc import loader

    calls = []
    real = loader.make_settings_resolver
    try:
        loader.make_settings_resolver = lambda db, keys: calls.append(keys) or (lambda d: {})
        cache: dict = {}
        plan = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice"}
        loader.plan_class_nesting(None, plan, cache)
        loader.plan_class_nesting(None, dict(plan), cache)
        assert len(calls) == 1
    finally:
        loader.make_settings_resolver = real
