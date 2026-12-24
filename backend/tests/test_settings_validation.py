"""Regression tests for review RC6-5: ordinary Settings are range-checked when saved
(fractions as fractions, 0-500 % a year attrition, whole days, interval lengths), and a
bad value stored before the checks can no longer break uploads."""

from __future__ import annotations

import datetime as dt

import pytest

from app import dq
from app.calc.engine import validate_general_settings
from tests.test_api_db import ALICE, client  # noqa: F401

SCOPE = {"scope_type": "hier", "business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice", "site": "Glasgow"}


@pytest.mark.parametrize("key, bad", [
    ("shrinkage_pct", 1.5), ("shrinkage_pct", 150), ("shrinkage_pct", -0.1), ("bo_shrinkage_pct", 30),
    ("target_sl", 0), ("target_sl", 1), ("target_sl", 80), ("occupancy_cap_voice", 0), ("occupancy_cap_voice", 3),
    ("interval_minutes", -15), ("interval_minutes", 7), ("interval_minutes", 45),
    ("planned_attrition_annual_pct", -50), ("planned_attrition_annual_pct", 5000),
    ("workdays_per_week", 0), ("workdays_per_week", 9), ("workdays_per_week", 4.5), ("workdays_per_week", "x"),
    ("tl_agent_ratio", -5), ("tl_agent_ratio", "abc"), ("default_aht_sec", -300), ("bo_tat_days", -2),
    ("throughput_train_pct", 500), ("nesting_weeks", -3), ("dq_max_years_back", 3000), ("chat_concurrency", 0),
    ("open_hours_per_day", 0), ("open_hours_per_day", 25), ("bo_capacity_model", "magic"),
    ("nesting_productivity_pct", [50, 150]), ("nesting_productivity_pct", "x"), ("sl_seconds", float("nan")),
])
def test_out_of_range_settings_are_refused(key, bad):
    assert validate_general_settings({key: bad}), (key, bad)


@pytest.mark.parametrize("good", [
    {"shrinkage_pct": 0.32, "tl_agent_ratio": 12, "bo_shrinkage_pct": 0.28, "planned_attrition_annual_pct": 26,
     "nesting_productivity_pct": [50, 75]},
    {"planned_attrition_annual_pct": 150, "target_sl": 0.8, "occupancy_cap_voice": 1, "interval_minutes": 30,
     "workdays_per_week": 5, "max_lend_pct": 1, "cross_skill_efficiency_pct": 0, "bo_capacity_model": "Erlang"},
    {"shrinkage_pct": None, "target_sl": ""},          # empty clears a key
])
def test_sensible_settings_pass(good):
    assert validate_general_settings(good) == []


def test_api_refuses_a_percentage_sent_for_a_fraction(client):
    r = client.post("/api/forecast/settings", headers=ALICE, json={"scope": SCOPE, "settings": {"shrinkage_pct": 1.5}})
    assert r.status_code == 422 and "send 0.30 for 30%" in r.text
    r = client.post("/api/forecast/settings", headers=ALICE, json={"scope": SCOPE, "settings": {"shrinkage_pct": 0.3}})
    assert r.status_code == 200, r.text
    r = client.post("/api/forecast/settings/supply-preview", headers=ALICE, json={"settings": {"interval_minutes": -15}})
    assert r.status_code == 200 and any("interval_minutes" in e for e in r.json().get("errors", [])), r.text


def test_a_stored_bad_dq_threshold_cannot_break_uploads(monkeypatch):
    # Values saved before the checks are clamped when read (dq_max_years_back=3000 made
    # every upload in scope fail with 500).
    monkeypatch.setattr("app.calc.loader.make_settings_resolver",
                        lambda db, keys: (lambda d: {"dq_max_years_back": 3000, "dq_max_years_ahead": -4, "dq_outlier_z": "x"}))
    cfg = dq.thresholds(object(), "Retail|Cards|Voice|Glasgow")
    assert cfg["dq_max_years_back"] == 100 and cfg["dq_max_years_ahead"] == 1 and cfg["dq_outlier_z"] == dq.DEFAULTS["dq_outlier_z"]
    # check_raw clamps it too: 3000 years back is no date at all.
    rows = [{"week": dt.date.today().isoformat(), "productive_fte": 1}]
    assert dq.check_raw(dq.SPECS["fte_demand"], rows, {**cfg, "dq_max_years_back": 3000.0}) == []
