"""Regression tests for review RA6-2 (plan notes and the bulk upload log are append-only;
the author and time are set by the server) and RA6-7 (control characters in table rows
never break the plan's Excel export)."""

from __future__ import annotations

import datetime as dt
import io

from app import store
from app.routers import governance
from tests.test_api_db import ALICE, BOB, client, new_plan  # noqa: F401


def _plan(client, name):
    r = new_plan(client, ALICE, ba="Retail", name=name)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_note_append_stamps_server_author_and_time(client):
    pid = _plan(client, "Notes plan")
    me = client.get("/api/user", headers=ALICE).json()["key"]
    r = client.post("/api/planning/plan/table/append", headers=ALICE, json={
        "plan_id": pid, "name": "notes",
        "row": {"note": "Approved hiring of 40 FTE", "user": "Chief Financial Officer", "when": "2020-01-01", "x": "y"}})
    assert r.status_code == 200, r.text
    row = r.json()["rows"][-1]
    assert set(row) == {"note", "user", "when"}
    assert row["user"] == me and row["note"] == "Approved hiring of 40 FTE"
    when = dt.datetime.fromisoformat(row["when"])
    assert abs((dt.datetime.now(dt.timezone.utc) - when).total_seconds()) < 120
    acts = client.get(f"/api/planning/activity?plan_id={pid}", headers=ALICE).json()
    assert any(a.get("action") == "added a note" for a in acts.get("activity", acts.get("rows", [])))


def test_bulk_log_keeps_known_fields_only(client):
    pid = _plan(client, "Bulk log plan")
    r = client.post("/api/planning/plan/table/append", headers=ALICE, json={
        "plan_id": pid, "name": "bulk_files",
        "row": {"file_name": "r.xlsx", "ext": "xlsx", "size_kb": 4, "is_valid": "Yes", "status": "Uploaded", "user": "x", "y": 1}})
    assert r.status_code == 200, r.text
    row = r.json()["rows"][-1]
    assert set(row) == {"file_name", "ext", "size_kb", "is_valid", "status", "user", "when"} and row["user"] != "x"


def test_notes_and_bulk_log_cannot_be_replaced(client):
    pid = _plan(client, "Replace plan")
    assert client.post("/api/planning/plan/table/append", headers=ALICE, json={"plan_id": pid, "name": "notes", "row": {"note": "keep"}}).status_code == 200
    for name in ("notes", "bulk_files"):
        r = client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": name, "rows": []})
        assert r.status_code == 422 and "append" in r.text, (name, r.text)
    notes = client.get(f"/api/planning/plan/table?plan_id={pid}&name=notes", headers=ALICE).json()["rows"]
    assert [n["note"] for n in notes] == ["keep"]


def test_viewer_cannot_append(client):
    pid = _plan(client, "Viewer plan")
    r = client.post("/api/planning/plan/table/append", headers=BOB, json={"plan_id": pid, "name": "notes", "row": {"note": "x"}})
    assert r.status_code == 403


def test_pdf_notes_show_unverified_author_for_free_text(monkeypatch):
    rows = [{"user": "Chief Financial Officer", "when": "2020-01-01", "note": "forged"},
            {"user": "11111111-2222-3333-4444-555555555555", "when": "2026-12-15T10:00:00+00:00", "note": "real"}]
    monkeypatch.setattr(governance, "load_table", lambda db, pid, name: rows)
    monkeypatch.setattr(governance, "user_names", lambda db, ids: {"11111111-2222-3333-4444-555555555555": "Dana Planner"})
    out = governance._notes(object(), {"id": 1})
    assert [n["user"] for n in out] == ["Unverified author", "Dana Planner"]


def test_as_rows_strips_control_characters():
    rows = store.as_rows([{"Team\x02": "Agent\x0b", "note": "line1\nline2\tx\x01"}])
    assert rows == [{"Team": "Agent", "note": "line1\nline2\tx"}]


def test_plan_export_survives_control_characters(client):
    from openpyxl import load_workbook

    pid = _plan(client, "Export plan")
    roster = [{"brid": "A1", "role": "Agent\x0b", "Team\x02": "Blue"}]
    assert client.post("/api/planning/plan/table", headers=ALICE, json={"plan_id": pid, "name": "emp", "rows": roster}).status_code == 200
    assert client.post("/api/planning/plan/table/append", headers=ALICE, json={"plan_id": pid, "name": "notes", "row": {"note": "ok\x01"}}).status_code == 200
    r = client.post("/api/planning/plan/export", headers=ALICE, json={"plan_id": pid})
    assert r.status_code == 200, r.text[:300]
    wb = load_workbook(io.BytesIO(r.content), read_only=True)
    emp = [list(x) for x in wb["EMP"].iter_rows(values_only=True)]
    assert "Team" in emp[0] and "Agent" in emp[1]
    notes = [list(x) for x in wb["NOTES"].iter_rows(values_only=True)]
    assert any("ok" == v for v in notes[1])


def test_export_strips_illegal_characters_from_rows_stored_before_the_fix():
    from app.routers.planning import _safe_cell

    assert _safe_cell("Agent\x0b") == "Agent"
    assert _safe_cell("\x01=SUM(A1)") == "'=SUM(A1)"
