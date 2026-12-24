"""Spec 0012: people per desk from the shift schedule. Expected values are worked out by hand."""

from __future__ import annotations

import pytest

from app.calc.desks import suggest
from tests.test_api_db import BOB, DAVE, MALLORY, client  # noqa: F401

EARLY, LATE = "08:00-16:00", "14:00-22:00"


def rows(*entries, date="2030-01-07", site="Leeds", start=0):
    return [{"BRID": f"P{start + i}", "Site": site, "date": date, "entry": e} for i, e in enumerate(entries)]


def test_the_overlap_of_two_shifts_needs_a_desk_each():
    """3 early, 2 late, 1 on leave: 5 people from 14:00 to 16:00. 6 / 5 = 1.2."""
    got = suggest(rows(EARLY, EARLY, EARLY, LATE, LATE, "Leave"), 0, 0)
    assert got["sites"] == [{"site": "Leeds", "most_on_shift": 5, "from": "2030-01-07T14:00", "to": "2030-01-07T16:00", "desks": 5}]
    assert (got["people"], got["desks"], got["suggested"]) == (6, 5, 1.2)


def test_shifts_that_meet_share_the_desk():
    got = suggest(rows("06:00-14:00", "06:00-14:00", LATE, LATE), 0, 0)
    assert (got["people"], got["desks"], got["suggested"]) == (4, 2, 2.0)


def test_home_working_and_spare_desks():
    """10 on shift, 20 % at home = 8, 5 % spare = 8.4, so 9 desks. 20 people / 9 = 2.22, down to 2.2."""
    got = suggest(rows(*["06:00-14:00"] * 10, *[LATE] * 10), 20, 5)
    assert (got["desks"], got["suggested"]) == (9, 2.2)
    assert suggest(rows(EARLY, EARLY), 0, 50)["suggested"] == 1.0          # 3 desks for 2 people: never below 1
    assert suggest(rows(*[EARLY] * 10), 0, 10)["desks"] == 11             # 11.000000000000002 is 11


def test_a_night_shift_meets_the_next_mornings():
    got = suggest(rows("22:00-06:00") + rows("05:00-13:00", date="2030-01-08", start=1), 0, 0)
    assert got["sites"][0] == {"site": "Leeds", "most_on_shift": 2, "from": "2030-01-08T05:00", "to": "2030-01-08T06:00", "desks": 2}


def test_each_site_has_its_own_desks():
    """Leeds is full in the morning and York at night; nobody shares across the two."""
    got = suggest(rows("06:00-14:00", "06:00-14:00") + rows("22:00-23:00", site="York", start=2) + rows("22:00-23:00", site=" york", start=3), 0, 0)
    assert [(s["site"], s["desks"]) for s in got["sites"]] == [("Leeds", 2), ("York", 2)] and got["suggested"] == 1.0


def test_people_are_counted_once_and_old_weeks_not_at_all():
    split = [{"BRID": "A", "date": "2030-02-04", "entry": e} for e in ("08:00-12:00", "11:00-15:00")]
    old = rows(*[EARLY] * 9, date="2030-01-07", start=50)                  # 28 days before the last date
    got = suggest(old + split + [{"BRID": " a ", "date": "2030-02-03", "entry": "Off"}, {"BRID": "B", "date": "2030-01-08", "entry": "9-17h?"}], 0, 0)
    assert (got["people"], got["desks"], got["from"], got["to"], got["unread"]) == (2, 1, "2030-01-08", "2030-02-04", 1)


@pytest.mark.parametrize("data", [[], [{"entry": EARLY}], rows("Leave", "Off")])
def test_no_shifts_no_suggestion(data):
    assert suggest(data, 0, 5)["suggested"] is None


def test_the_endpoint_counts_only_the_teams_people(client):  # noqa: F811
    def person(i, ba, entry, sba="Cards", lob="Voice"):
        return {"BRID": f"DK{i}", "Name": f"N{i}", "Business Area": ba, "Sub Business Area": sba, "LOB": lob, "Site": "Leeds", "2030-01-07": entry}
    wide = [person(1, "Retail", EARLY), person(2, "retail", LATE), person(3, "Retail", "Leave"), person(4, "Retail", EARLY, sba="Loans"),
            person(5, "Retail", EARLY, lob="Chat"), person(6, "Cards", EARLY)]
    r = client.post("/api/forecast/roster", headers=DAVE, json={"wide": wide, "mode": "append"})
    assert r.status_code == 200, r.text
    url, q = "/api/forecast/settings/desk-suggestion", {"ba": "Retail", "sba": "Cards", "channel": "Voice", "spare_pct": 0}
    got = client.get(url, headers=BOB, params=q)
    assert got.status_code == 200 and "DK1" not in got.text and "N1" not in got.text
    assert (got.json()["people"], got.json()["desks"], got.json()["suggested"]) == (3, 2, 1.5)
    # Bob reads Retail only; another organisation reads nothing.
    assert client.get(url, headers=BOB, params={**q, "ba": "Cards"}).json()["suggested"] is None
    assert client.get(url, headers=MALLORY, params=q).json()["suggested"] is None
    for bad in ({"ba": ""}, {"home_pct": 96}, {"home_pct": "x"}, {"spare_pct": -1}, {"spare_pct": "nan"}):
        assert client.get(url, headers=BOB, params={**q, **bad}).status_code == 422, bad
