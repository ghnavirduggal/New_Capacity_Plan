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


def _plan(c, name, headers=None, **kw):
    from tests.test_api_db import DAVE, MON

    body = {"business_area": "ScopeBA", "sub_business_area": "Cards", "channels": ["Voice"], "plan_name": name,
            "plan_type": "FTE Demand Based", "start_week": MON, "end_week": MON, "location": "UK", "site": "S",
            "is_current": True, "confirm_demote": True, **kw}
    r = c.post("/api/planning/plan", headers=headers or DAVE, json=body)
    assert r.status_code == 200, r.text


def _names(c, headers=None, **params):
    from tests.test_api_db import DAVE

    r = c.get("/api/planning/plan", headers=headers or DAVE, params=params)
    assert r.status_code == 200, r.text
    return sorted(p["plan_name"] for p in r.json()["plans"])


def test_a_name_with_sharp_s_matches_in_the_database(client):  # noqa: F811
    """Python folds ß to ss and the database did not: the filter found nothing, and the second
    current plan of the scope was refused with 409 instead of replacing the first."""
    _plan(client, "G1", site="Gießen")
    assert _names(client, site="gießen", status="current") == ["G1"]
    _plan(client, "G2", site="Gießen")
    assert _names(client, site="GIESSEN", status="current") == ["G2"]


def test_matching_sharp_s_shows_nobody_another_area(client):  # noqa: F811
    from tests.test_api_db import as_

    who = {ba: as_(f"scope-{i}", [f"capacity.planner@{ba}"]) for i, ba in enumerate(("Strasse", "Straße"))}
    for ba, headers in who.items():
        _plan(client, f"In {ba}", headers, business_area=ba)
    for ba, headers in who.items():
        assert _names(client, headers, ba="Straße", status="current") == [f"In {ba}"]


@pytest.mark.parametrize("channel, plans", [("Chat", ["VBC", "VC"]), (" voice ", ["V", "VBC", "VC"]), ("back  office", ["BO", "VBC"]),
                                            ("Voice, Chat", ["VBC", "VC"]), ("ice", []), ("%", []), ("_", [])])
def test_channel_filter_matches_whole_names(client, channel, plans):  # noqa: F811
    if not _names(client, ba="ChanBA"):
        for name, chans in (("V", ["Voice"]), ("VC", ["Voice", "Chat"]), ("VBC", ["Voice", "Back Office", "Chat"]), ("BO", ["Back Office"])):
            _plan(client, name, business_area="ChanBA", channels=chans, site=name)
    assert _names(client, ba="ChanBA", channel=channel) == plans


from tests.test_api_db import client  # noqa: E402,F401
