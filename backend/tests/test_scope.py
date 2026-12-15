"""app.scope: one rule for matching scope names (case and spaces ignored)."""

from __future__ import annotations

import pytest

from app.scope import name_key, name_set, same_name, scope_norm, sql_name


@pytest.mark.parametrize("a, b", [("Retail", "retail"), ("  Retail ", "RETAIL"), ("North  West", "north west"),
                                  ("Back\tOffice", "back office"), ("Straße", "STRASSE")])
def test_same_name_ignores_case_and_spaces(a, b):
    assert same_name(a, b)


def test_scope_keys_and_sets():
    assert scope_norm(" RETAIL | Cards |Back  Office") == "retail|cards|back office"
    assert name_set(["Retail", " retail ", "", None, "Cards"]) == {"retail", "cards"}
    assert name_key(None) == "" and not same_name("Retail", "Retail Banking")


def test_sql_name_only_takes_identifiers():
    assert "btrim(business_area)" in sql_name("business_area")
    with pytest.raises(ValueError):
        sql_name("x; drop table y")


def test_location_settings_match_case_insensitively(client):  # noqa: F811
    """settings_versions used to fall back to case-insensitive keys only with 3+ keys, so a
    location scope ('location|uk' vs 'UK') never matched."""
    from tests.test_api_db import DAVE

    r = client.post("/api/forecast/settings", headers=DAVE, json={
        "scope": {"scope_type": "location", "location": "uk"}, "effective_date": "2027-01-04", "settings": {"tl_agent_ratio": 9}})
    assert r.status_code == 200, r.text
    got = client.get("/api/forecast/settings", headers=DAVE, params={"scope_type": "location", "location": " UK ",
                                                                    "effective_date": "2027-02-01"}).json()["settings"]
    assert got["tl_agent_ratio"] == 9


from tests.test_api_db import client  # noqa: E402,F401
