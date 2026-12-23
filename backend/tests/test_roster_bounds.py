"""RA9-7: /api/forecast/roster/normalize let any viewer turn a 24.7 MB body into 1.3 M rows,
~1.8 GB of server memory and a ~250 MB reply. It is planner-only now, builds and returns only
a preview with the total count, and a save whose long form is too large is refused."""

from __future__ import annotations

from app import domain
from app.routers import data
from tests.test_api_db import BOB, DAVE, ERIN, client  # noqa: F401


def _wide(people: int, days: int) -> list[dict]:
    heads = [f"2027-01-{d + 1:02d}" for d in range(days)]
    return [{"BRID": f"P{i}", "Name": f"Person {i}", **{h: "Shift" for h in heads}} for i in range(people)]


def test_roster_normalize_is_planner_only_and_bounded(client):  # noqa: F811
    wide = _wide(2000, 30)
    assert client.post("/api/forecast/roster/normalize", headers=BOB, json={"rows": wide[:2]}).status_code == 403
    r = client.post("/api/forecast/roster/normalize", headers=ERIN, json={"rows": wide})
    assert r.status_code == 200
    body = r.json()
    assert len(body["rows"]) == data.ROSTER_PREVIEW_ROWS and body["count"] == 60_000


def test_roster_save_refuses_an_oversized_long_form(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(data, "MAX_ROSTER_LONG_ROWS", 100)
    r = client.post("/api/forecast/roster", headers=ERIN, json={"wide": _wide(10, 11)})
    assert r.status_code == 413 and "Split it" in r.json()["detail"]


def test_wide_to_long_parses_each_header_once(monkeypatch):
    calls = []
    real = domain.to_date
    monkeypatch.setattr(domain, "to_date", lambda k: calls.append(k) or real(k))
    rows = domain.roster_wide_to_long(_wide(50, 5) + [{"BRID": "X", "Notes": "a"}])
    assert len(rows) == 250
    assert len(calls) == len(set(calls)) == 5        # "Notes" has no digit: never parsed


# ---- RA9-3 / RA9-4: deep JSON and nested cells are refused at intake ----

def test_depth_between_limits_is_422(client):  # noqa: F811
    """1,000-10,000 levels used to pass the parser and fail in a route's own code (a 500); ~280
    levels saved into a table made every later load of it fail."""
    from tests.test_api_db import ALICE, new_plan
    pid = new_plan(client, ALICE, name="deep").json()["id"]
    for depth in (100, 1500, 9000):
        body = '{"plan_id": %d, "name": "notes", "rows": [{"note": %s1%s}]}' % (pid, "[" * depth, "]" * depth)
        r = client.post("/api/planning/plan/table", headers={**ALICE, "Content-Type": "application/json"}, content=body)
        assert r.status_code == 422, (depth, r.status_code)


def test_too_deep_counts_levels():
    from app.api_route import too_deep
    v: object = 1
    for _ in range(64):
        v = [v]
    assert not too_deep(v) and too_deep([v])


def test_table_rows_refuse_nested_values(client):  # noqa: F811
    from tests.test_api_db import ALICE, new_plan
    pid = new_plan(client, ALICE, name="nested").json()["id"]
    for cell in ([1, 2], {"a": 1}):
        r = client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": [{"brid": "A1", "role": cell}]})
        assert r.status_code == 422 and "text or a number" in r.json()["detail"]


def test_export_stringifies_legacy_nested_cells():
    from app.routers.planning import _safe_cell
    assert _safe_cell(["x", 1]) == '["x", 1]'
    assert _safe_cell({"a": "=1+1"}) == '{"a": "=1+1"}'


def test_roster_save_caps_a_supplied_long_form(client, monkeypatch):  # noqa: F811
    """Review on #108: a long array sent directly skipped the cap."""
    monkeypatch.setattr(data, "MAX_ROSTER_LONG_ROWS", 5)
    long = [{"BRID": f"P{i}", "date": "2027-01-01", "entry": "Shift"} for i in range(6)]
    r = client.post("/api/forecast/roster", headers=ERIN, json={"wide": _wide(1, 1), "long": long})
    assert r.status_code == 413


def test_roster_long_count_matches_the_expansion():
    rows = _wide(7, 4) + [{"BRID": "X", "Notes": "a", "2027-01-01": ""}]
    assert domain.roster_long_count(rows) == len(domain.roster_wide_to_long(rows)) == 28


def test_roster_save_caps_the_wide_form_even_with_a_long_form(client, monkeypatch):  # noqa: F811
    """Review on #108: a small long array beside a huge wide roster skipped the cap."""
    monkeypatch.setattr(data, "MAX_ROSTER_LONG_ROWS", 20)
    long = [{"BRID": "P0", "date": "2027-01-01", "entry": "Shift"}]
    assert client.post("/api/forecast/roster", headers=ERIN, json={"wide": _wide(5, 5), "long": long}).status_code == 413


def test_roster_long_form_is_never_stored_as_sent(client):  # noqa: F811
    """With no schedule rows a long form sent by the caller was stored without any check."""
    r = client.post("/api/forecast/roster", headers=DAVE, json={"wide": [], "long": [{"BRID": "Q", "date": "garbage"}], "allow_empty": True})
    assert r.status_code == 200 and r.json()["counts"] == {"wide": 0, "long": 0}, r.text
