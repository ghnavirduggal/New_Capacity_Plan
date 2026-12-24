"""Regression tests for review RC5-10: a partial settings save merges into the version in
force instead of wiping the scope's other settings; an empty save is refused; a version
can be deleted."""

from __future__ import annotations

from tests.test_pool_cache import ADMIN, PLANNER, env  # noqa: F401 - module fixture (own database)

SCOPE = {"scope_type": "hier", "business_area": "Retail", "sub_business_area": "SetMerge", "channel": "Back Office"}
Q = {"scope_type": "hier", "ba": "Retail", "sba": "SetMerge", "channel": "Back Office"}


def _save(c, settings, date):
    return c.post("/api/forecast/settings", headers=PLANNER, json={"scope": SCOPE, "effective_date": date, "settings": settings})


def _get(c, date):
    r = c.get("/api/forecast/settings", headers=PLANNER, params={**Q, "effective_date": date})
    assert r.status_code == 200, r.text
    return r.json()["settings"]


def test_partial_save_keeps_the_other_settings(env):
    c = env.c
    full = {"bo_shrinkage_pct": 0.31, "tl_agent_ratio": 12, "target_sl": 0.8, "dq_max_years_back": 7}
    assert _save(c, full, "2027-03-01").status_code == 200
    r = _save(c, {"target_sl": 0.85}, "2027-03-15")                       # later date, one key
    assert r.status_code == 200 and r.json()["settings"] == {**full, "target_sl": 0.85}
    got = _get(c, "2027-03-16")
    assert got["target_sl"] == 0.85 and got["tl_agent_ratio"] == 12 and got["bo_shrinkage_pct"] == 0.31
    assert got["dq_max_years_back"] == 7                                  # a key the UI form never sends survives
    # The earlier date is untouched.
    assert _get(c, "2027-03-02")["target_sl"] == 0.8


def test_null_clears_a_key_and_empty_is_refused(env):
    c = env.c
    assert _save(c, {"tl_agent_ratio": 9, "target_sl": 0.9}, "2027-05-03").status_code == 200
    r = _save(c, {"tl_agent_ratio": None}, "2027-05-03")                  # same date: merge into it
    assert r.status_code == 200 and "tl_agent_ratio" not in r.json()["settings"] and r.json()["settings"]["target_sl"] == 0.9
    r = _save(c, {}, "2027-05-03")
    assert r.status_code == 422 and "Nothing to save" in r.text


def test_merged_settings_are_validated_as_a_whole(env):
    """A partial save that conflicts with a stored value (min class size above the stored
    max) is refused, not stored half-valid."""
    c = env.c
    assert _save(c, {"hiring_min_class_size": 5, "hiring_max_class_size": 10}, "2027-07-05").status_code == 200
    r = _save(c, {"hiring_min_class_size": 20}, "2027-07-12")
    assert r.status_code == 422, r.text


def test_delete_a_settings_version(env):
    c = env.c
    assert _save(c, {"target_sl": 0.7}, "2027-09-06").status_code == 200
    assert _save(c, {"target_sl": 0.95}, "2027-09-13").status_code == 200
    assert _get(c, "2027-09-14")["target_sl"] == 0.95
    r = c.post("/api/forecast/settings/delete", headers=PLANNER, json={"scope": SCOPE, "effective_date": "2027-09-15"})
    assert r.status_code == 200 and r.json()["effective_date"] == "2027-09-13"   # snapped to its Monday
    assert _get(c, "2027-09-14")["target_sl"] == 0.7                       # the earlier version applies again
    again = c.post("/api/forecast/settings/delete", headers=PLANNER, json={"scope": SCOPE, "effective_date": "2027-09-13"})
    assert again.status_code == 404


def test_unreadable_effective_date_is_refused(env):
    """It used to be saved from this week, so the change applied at once."""
    r = _save(env.c, {"target_sl": 0.66}, "31/31/2027")
    assert r.status_code == 422 and "effective_date" in r.text
    assert _get(env.c, "2027-01-04").get("target_sl") != 0.66


def test_a_global_version_before_the_first_keeps_what_was_in_force(env):
    """The first organisation-wide version also covers earlier dates, so an earlier-dated save
    merges over it (it used to drop every other setting for those dates)."""
    scope = {"scope_type": "global"}

    def save(settings, date):
        r = env.c.post("/api/forecast/settings", headers=ADMIN, json={"scope": scope, "effective_date": date, "settings": settings})
        assert r.status_code == 200, r.text

    def get(date):
        return env.c.get("/api/forecast/settings", headers=ADMIN, params={"effective_date": date}).json()["settings"]

    save({"tl_agent_ratio": 13, "workdays_per_week": 6}, "2027-01-04")
    assert get("2026-11-02")["tl_agent_ratio"] == 13
    save({"target_sl": 0.7, "workdays_per_week": None}, "2026-11-02")
    for date in ("2025-01-06", "2026-11-02"):
        got = get(date)
        assert got["tl_agent_ratio"] == 13 and got["target_sl"] == 0.7 and "workdays_per_week" not in got
    assert get("2027-01-04") == {"tl_agent_ratio": 13, "workdays_per_week": 6}
