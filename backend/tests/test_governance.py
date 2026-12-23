"""Baselines, drift, readable history and the PDF leadership pack: API + database
(RLS) with several roles."""

from __future__ import annotations

import datetime as dt

import psycopg
import pytest

from tests.test_api_db import as_, client  # noqa: F401  (module-scoped fixture)

ADMIN = as_("gov-admin", ["capacity.admin@GovBA"], tid="org-b")          # BA admin (approves)
PLANNER = as_("gov-planner", ["capacity.planner@GovBA"], tid="org-b")
PLANNER2 = as_("gov-planner2", ["capacity.planner@GovBA"], tid="org-b")
VIEWER = as_("gov-viewer", ["capacity.viewer@GovBA"], tid="org-b")
HR = as_("gov-hr", ["capacity.recruiter@GovBA"], tid="org-b")
OUTSIDER = as_("gov-out", ["capacity.planner@OtherBA"], tid="org-b")
TODAY = dt.date.today()
MON = TODAY - dt.timedelta(days=TODAY.weekday()) + dt.timedelta(weeks=1)   # next Monday
WEEKS = [(MON + dt.timedelta(weeks=i)).isoformat() for i in range(4)]
SCOPE = {"business_area": "GovBA", "sub_business_area": "Cards", "channel": "Back Office", "site": "Leeds"}


def roster(n, prefix="E"):
    return [{"brid": f"{prefix}{i}", "first_name": f"Person{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(n)]


def demand(c, fte):
    r = c.post("/api/demand", headers=PLANNER, json={"scope": SCOPE, "rows": [{"week": w, "productive_fte": fte} for w in WEEKS],
                                                      "default_shrinkage_pct": 30})
    assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def plan(client):  # noqa: F811
    body = {"business_area": "GovBA", "sub_business_area": "Cards", "channels": ["Back Office"], "plan_name": "Gov plan",
            "plan_type": "FTE Demand Based", "start_week": WEEKS[0], "end_week": WEEKS[-1], "location": "UK", "site": "Leeds",
            "is_current": True, "ft_weekly_hours": 40, "pt_weekly_hours": 20}
    r = client.post("/api/planning/plan", json=body, headers=PLANNER)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    demand(client, 14)                       # 14 / 0.7 = 20 FTE required
    assert client.post("/api/planning/plan/table", headers=PLANNER,
                       json={"plan_id": pid, "name": "emp", "rows": roster(18)}).status_code == 200
    # Submit (planner) and approve (BA admin): approval takes a baseline.
    assert client.post("/api/planning/plan/approval", headers=PLANNER, json={"plan_id": pid, "action": "submit"}).status_code == 200
    r = client.post("/api/planning/plan/approval", headers=ADMIN, json={"plan_id": pid, "action": "approve", "note": "FY27 sign-off"})
    assert r.status_code == 200, r.text
    return pid


def baselines(c, pid, headers=VIEWER):
    r = c.get(f"/api/planning/plan/baselines?plan_id={pid}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def approval(c, pid):
    return c.get(f"/api/planning/plan/approval?plan_id={pid}", headers=PLANNER).json()["status"]


def approve_if_draft(c, pid):
    """Earlier tests edit the plan, which sends it back to Draft."""
    if approval(c, pid) == "draft":
        assert c.post("/api/planning/plan/approval", headers=PLANNER, json={"plan_id": pid, "action": "submit"}).status_code == 200
        r = c.post("/api/planning/plan/approval", headers=ADMIN, json={"plan_id": pid, "action": "approve", "note": "ok"})
        assert r.status_code == 200, r.text


def test_approval_takes_an_immutable_baseline(client, plan):  # noqa: F811
    res = baselines(client, plan)
    assert [b["kind"] for b in res["baselines"]] == ["approval"]
    b = res["baselines"][0]
    assert b["summary"]["avg_required_fte"] == pytest.approx(20)   # 14 / (1 - 0.30)
    assert b["summary"]["avg_supply_fte"] == pytest.approx(18)
    assert b["summary"]["approval_status"] == "approved"
    assert res["can_take"] is False and res["can_delete_manual"] is False   # viewer
    # Approval baselines are kept, even for an admin.
    r = client.post("/api/planning/plan/baselines/delete", headers=ADMIN, json={"id": b["id"]})
    assert r.status_code == 409


def test_manual_baseline_is_not_an_edit_and_follows_roles(client, plan):  # noqa: F811
    assert approval(client, plan) == "approved"
    for who, code in ((VIEWER, 403), (HR, 403), (OUTSIDER, 404)):
        assert client.post("/api/planning/plan/baselines", headers=who, json={"plan_id": plan, "name": "x"}).status_code == code
    assert client.post("/api/planning/plan/baselines", headers=PLANNER, json={"plan_id": plan, "name": ""}).status_code == 422
    assert client.post("/api/planning/plan/baselines", headers=PLANNER, json={"plan_id": plan, "name": "x" * 121}).status_code == 422
    r = client.post("/api/planning/plan/baselines", headers=PLANNER, json={"plan_id": plan, "name": "Budget 2027", "note": "budget"})
    assert r.status_code == 200, r.text
    bid = r.json()["baseline"]["id"]
    assert approval(client, plan) == "approved"          # taking a baseline is not an edit
    assert client.get(f"/api/planning/plan/baselines?plan_id={plan}", headers=OUTSIDER).status_code == 404
    # Only an admin of the business area deletes a manual baseline.
    assert client.post("/api/planning/plan/baselines/delete", headers=PLANNER, json={"id": bid}).status_code == 403
    r2 = client.post("/api/planning/plan/baselines", headers=PLANNER2, json={"plan_id": plan, "name": "Q1 reforecast"})
    assert client.post("/api/planning/plan/baselines/delete", headers=ADMIN, json={"id": r2.json()["baseline"]["id"]}).status_code == 200
    names = [b["name"] for b in baselines(client, plan)["baselines"]]
    assert "Budget 2027" in names and "Q1 reforecast" not in names


def test_drift_attributes_changes_to_drivers(client, plan):  # noqa: F811
    base_id = next(b["id"] for b in baselines(client, plan)["baselines"] if b["kind"] == "approval")
    # Change: demand 14 -> 21 productive FTE (required 20 -> 30) and roster 18 -> 22 agents.
    demand(client, 21)
    assert client.post("/api/planning/plan/table", headers=PLANNER,
                       json={"plan_id": plan, "name": "emp", "rows": roster(22)}).status_code == 200
    assert approval(client, plan) == "draft"             # a real edit reopens the plan
    r = client.post("/api/planning/plan/drift", headers=VIEWER, json={"plan_id": plan, "baseline_id": base_id, "grain": "week"})
    assert r.status_code == 200, r.text
    d = r.json()
    row0 = next(x for x in d["rows"] if x["period"] == WEEKS[0])
    assert row0["d_req"] == pytest.approx(10) and row0["d_sup"] == pytest.approx(4) and row0["d_over"] == pytest.approx(-6)
    by = {x["key"]: x for x in d["drivers"]}
    assert by["volume"]["d_req"][WEEKS[0]] == pytest.approx(10)
    assert by["roster"]["d_sup"][WEEKS[0]] == pytest.approx(4)
    assert sum(x["d_req"][WEEKS[0]] for x in d["drivers"]) == pytest.approx(10)
    inputs = {x["key"]: x for x in d["inputs"]}
    assert inputs["roster.agents"]["baseline"] == 18 and inputs["roster.agents"]["now"] == 22
    assert any(e["type"] == "roster" for e in d["changes"])
    # Viewers see the roster change without names or employee ids.
    detail = " ".join(" ".join(e["details"]) for e in d["changes"] if e["type"] == "roster")
    assert "E19" not in detail and "Person" not in detail and "Employee 1" in detail
    m = client.post("/api/planning/plan/drift", headers=VIEWER, json={"plan_id": plan, "baseline_id": base_id, "grain": "month"})
    assert m.status_code == 200 and m.json()["grain"] == "month"
    assert client.post("/api/planning/plan/drift", headers=VIEWER,
                       json={"plan_id": plan, "baseline_id": base_id, "grain": "day"}).status_code == 422
    assert client.post("/api/planning/plan/drift", headers=VIEWER, json={"plan_id": plan, "baseline_id": 999999}).status_code == 404
    # Drift is read-only.
    assert approval(client, plan) == "draft"


def test_compare_with_baseline(client, plan):  # noqa: F811
    base_id = next(b["id"] for b in baselines(client, plan)["baselines"] if b["kind"] == "approval")
    r = client.post("/api/planning/plan/compare", headers=VIEWER, json={"plan_id": plan, "compare_baseline_id": base_id, "grain": "week"})
    assert r.status_code == 200, r.text
    req = next(x for x in r.json()["compare"] if x["metric"] == "FTE Required (#)")
    assert req[WEEKS[0]] == pytest.approx(20)
    assert r.json()["compare_label"].startswith("Baseline: ")
    assert client.post("/api/planning/plan/compare", headers=VIEWER,
                       json={"plan_id": plan, "compare_baseline_id": base_id, "grain": "day"}).status_code == 422


def test_history_shows_old_and_new_values_and_masks_people(client, plan):  # noqa: F811
    grid = [{"metric": "Planned Attrition %", WEEKS[1]: 2.5}]
    assert client.post("/api/planning/plan/table", headers=PLANNER, json={"plan_id": plan, "name": "attr", "rows": grid}).status_code == 200
    assert client.post("/api/planning/plan/extend", headers=PLANNER, json={"plan_id": plan, "weeks": 1}).status_code == 200
    # A personal what-if is never recorded.
    assert client.post("/api/planning/plan/whatif", headers=PLANNER, json={"plan_id": plan, "overrides": {"vol_delta": 10}}).status_code == 200
    h = client.get(f"/api/planning/plan/history?plan_id={plan}", headers=PLANNER).json()
    text = [" | ".join([e["summary"], *e["details"]]) for e in h["entries"]]
    assert any("Attrition › Planned Attrition %" in t and "→ 2.5" in t for t in text)
    assert any("End week: " + WEEKS[-1] + " → " in t for t in text)
    assert any(e["type"] == "approval" and "Note: FY27 sign-off" in e["details"] for e in h["entries"])
    assert any(e["type"] == "baseline" for e in h["entries"])
    assert not any("what-if" in t.lower() for t in text)
    # Reference data feeding the plan appears only when asked for.
    r = client.post("/api/forecast/settings", headers=PLANNER, json={
        "scope": {"scope_type": "hier", "business_area": "GovBA", "sub_business_area": "Cards", "channel": "Back Office"},
        "settings": {"bo_shrinkage_pct": 0.3}})
    assert r.status_code == 200, r.text
    assert not any(e["type"] == "data" for e in client.get(f"/api/planning/plan/history?plan_id={plan}", headers=VIEWER).json()["entries"])
    data = client.get(f"/api/planning/plan/history?plan_id={plan}&type=data", headers=VIEWER).json()["entries"]
    assert data and "Scope: GovBA|Cards|Back Office" in data[0]["details"]
    # Planners see who changed in the roster; viewers and recruiters do not.
    planner_roster = " ".join(t for e, t in zip(h["entries"], text) if e["type"] == "roster")
    assert "E18" in planner_roster
    for who in (VIEWER, HR):
        hv = client.get(f"/api/planning/plan/history?plan_id={plan}&type=roster", headers=who).json()
        assert hv["pii_hidden"] is True and hv["entries"]
        blob = str(hv["entries"])
        assert "E18" not in blob and "Person" not in blob
    # Filters.
    only = client.get(f"/api/planning/plan/history?plan_id={plan}&type=grid", headers=VIEWER).json()["entries"]
    assert only and all(e["type"] == "grid" for e in only)
    admin_key = next(u["key"] for u in h["users"] if u["name"] == "Gov-Admin")
    mine = client.get(f"/api/planning/plan/history?plan_id={plan}&user={admin_key}", headers=VIEWER).json()["entries"]
    assert mine and all(e["actor_key"] == admin_key for e in mine)
    future = (TODAY + dt.timedelta(days=30)).isoformat()
    assert client.get(f"/api/planning/plan/history?plan_id={plan}&date_from={future}", headers=VIEWER).json()["entries"] == []
    assert client.get(f"/api/planning/plan/history?plan_id={plan}&type=bogus", headers=VIEWER).status_code == 422
    assert client.get(f"/api/planning/plan/history?plan_id={plan}&date_from=nope", headers=VIEWER).status_code == 422
    assert client.get(f"/api/planning/plan/history?plan_id={plan}", headers=OUTSIDER).status_code == 404


def test_pdf_pack_for_plan_and_business_area(client, plan):  # noqa: F811
    pytest.importorskip("reportlab")
    # Leave a note with markup in it: it must come out as text (RE12-3: the setup posted to the
    # replace route, which refuses notes since RA6-2, so the note never reached the pack).
    from tests.pdftext import pdf_text
    r = client.post("/api/planning/plan/table/append", headers=PLANNER,
                    json={"plan_id": plan, "name": "notes", "row": {"note": "<img src='/etc/passwd'/> watch week 3 → hiring"}})
    assert r.status_code == 200, r.text
    before = approval(client, plan)
    r = client.post("/api/planning/plan/pdf", headers=VIEWER, json={"plan_id": plan})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
    text = pdf_text(r.content)
    assert "<img src='/etc/passwd'/> watch week 3 -> hiring" in text      # markup drawn as text
    assert "Figures are this plan's saved values" in text                   # the footer is drawn (RE12-4e)
    assert "leadership_pack.pdf" in r.headers["content-disposition"]
    assert approval(client, plan) == before              # exporting is not an edit
    r = client.post("/api/planning/rollup/pdf", headers=VIEWER, json={"business_area": "GovBA"})
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.post("/api/planning/plan/pdf", headers=OUTSIDER, json={"plan_id": plan}).status_code == 404
    assert client.post("/api/planning/rollup/pdf", headers=OUTSIDER, json={"business_area": "GovBA"}).status_code == 404
    assert client.post("/api/planning/rollup/pdf", headers=VIEWER, json={}).status_code == 422


def test_pdf_text_is_escaped():
    pytest.importorskip("reportlab")
    from app.pdf_pack import build_pack, safe

    assert safe("<b>x</b> → y") == "&lt;b&gt;x&lt;/b&gt; -&gt; y"
    data = build_pack({"title": "<img src='/etc/passwd'/>", "kind": "plan", "scope": [("Business area", "<br/>")],
                       "kpis": {}, "chart": {}, "monthly": [], "hiring": [], "risks": [], "notes": [
                           {"when": "2030-01-01", "user": "a", "note": "<img src='/nonexistent'/> x"}], "drift": None})
    # An unescaped <img> would make ReportLab open the path and fail (RE12-3): it is text.
    assert data.startswith(b"%PDF")
    from tests.pdftext import pdf_text
    assert "<img src='/nonexistent'/> x" in pdf_text(data)


def test_pdf_shows_names_as_typed():
    """Footer, document title and plain table cells do not read markup: they showed "R&amp;D"."""
    pytest.importorskip("reportlab")
    from app.pdf_pack import build_pack, plain
    from tests.pdftext import pdf_text

    data = build_pack({"title": "R&D <Team>", "kind": "rollup", "scope": [("Business area", "R&D")], "generated": "2030-01-01",
                       "generated_by": "A", "kpis": {"short_from": "2026-12-21"}, "chart": {}, "monthly": [], "risks": [],
                       "plans": [{"plan": "R&D", "approval": "submitted", "avg_over_under": -1.0, "weeks_short": 3}],
                       "hiring": [{"plan": "P", "class": "Q&A", "training_start": "2027-01-01", "production_start": "2027-02-01",
                                   "planned": 5, "joined": None, "status": "R&D status"}]})
    out = pdf_text(data)
    assert "R&D status" in out and "R&D <Team>" in out and "Q&A" in out and "&amp;" not in out and "&lt;" not in out
    assert b"R&amp;D" not in data                                      # the document title
    # The start week is in the note: in the narrow column header it was drawn over the next header.
    assert "Weeks short" in out.split("\n") and "Weeks short: from 2026-12-21." in out.replace("\n", " ")
    assert "these plans' saved values" in out and "this plan's" not in out
    assert plain("Škoda € œ") == "Škoda € œ" and plain("Ω") == "?"


def test_baselines_rls_in_the_database(client, plan):  # noqa: F811
    """PostgreSQL itself refuses updates, approval-baseline deletes and cross-business-area reads."""
    pool = client.app.state.pool
    with pool.connection() as conn:
        def ctx(sub, roles):
            conn.execute("SELECT * FROM app.begin_request(%s, %s, 'org-b', %s, %s, %s)",
                         ("https://idp.example.test/", sub, sub, f"{sub}@example.test", roles))
        ctx("gov-admin", ["capacity.admin@GovBA"])
        bid = conn.execute("SELECT id FROM app.plan_baselines WHERE plan_id=%s AND kind='approval'", (plan,)).fetchone()["id"]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE app.plan_baselines SET name='x' WHERE id=%s", (bid,))
        conn.rollback()
        ctx("gov-admin", ["capacity.admin@GovBA"])
        # Approval baselines match no delete policy (and a trigger refuses them as well).
        assert conn.execute("DELETE FROM app.plan_baselines WHERE id=%s", (bid,)).rowcount == 0
        conn.rollback()
        # A planner cannot delete a manual baseline (no rows match the delete policy).
        ctx("gov-planner", ["capacity.planner@GovBA"])
        manual = conn.execute("SELECT id FROM app.plan_baselines WHERE plan_id=%s AND kind='manual'", (plan,)).fetchone()["id"]
        assert conn.execute("DELETE FROM app.plan_baselines WHERE id=%s", (manual,)).rowcount == 0
        # Authorship is server-stamped and must be the caller.
        conn.execute("INSERT INTO app.plan_baselines (plan_id, name, kind) VALUES (%s, 'direct', 'manual')", (plan,))
        conn.rollback()
        ctx("gov-viewer", ["capacity.viewer@GovBA"])
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO app.plan_baselines (plan_id, name, kind) VALUES (%s, 'v', 'manual')", (plan,))
        conn.rollback()
        ctx("gov-out", ["capacity.planner@OtherBA"])
        assert conn.execute("SELECT count(*) AS n FROM app.plan_baselines").fetchone()["n"] == 0
        conn.rollback()


# ---- Review round 2 -----------------------------------------------------------------

def test_roster_history_hides_manager_type_fields_from_viewers(client, plan):  # noqa: F811
    """R2-7: only the fields the calculation uses are shown to viewers / recruiters in the
    roster history; supervisor, line lead, mobile, personal e-mail ... are hidden."""
    rows = roster(2, prefix="M")
    assert client.post("/api/planning/plan/table", headers=PLANNER, json={"plan_id": plan, "name": "emp", "rows": rows}).status_code == 200
    rows2 = [{**rows[0], "ftpt_status": "PT", "line_lead": "Lead X", "supervisor": "Sup Y", "tl_name": "TL Z",
              "mobile": "07700 900000", "personal_email": "zed@home.example", "site_manager": "Boss"}, rows[1]]
    assert client.post("/api/planning/plan/table", headers=PLANNER, json={"plan_id": plan, "name": "emp", "rows": rows2}).status_code == 200
    for who in (VIEWER, HR):
        blob = str(client.get(f"/api/planning/plan/history?plan_id={plan}&type=roster", headers=who).json()["entries"])
        for secret in ("Lead X", "Sup Y", "TL Z", "07700", "zed@home", "Boss", "M0"):
            assert secret not in blob, (secret, blob[:500])
        assert "ftpt_status: FT → PT" in blob                 # a field the calculation uses stays visible
    planner = str(client.get(f"/api/planning/plan/history?plan_id={plan}&type=roster", headers=PLANNER).json()["entries"])
    assert "Sup Y" in planner and "M0" in planner


def test_names_in_history_and_pdf_but_never_e_mail(client, plan, monkeypatch):  # noqa: F811
    """R2-7 (product decision): colleague names are shown to anyone who can read the plan;
    e-mail addresses are contact details and never appear for viewers or in the PDF."""
    h = client.get(f"/api/planning/plan/history?plan_id={plan}", headers=VIEWER).json()
    assert "Gov-Admin" in {e["actor"] for e in h["entries"]}
    assert "@example.test" not in str(h)
    pytest.importorskip("reportlab")
    import app.pdf_pack as pp

    captured = {}
    approve_if_draft(client, plan)       # the pack names an approver only while the plan is approved
    real = pp.build_pack
    monkeypatch.setattr(pp, "build_pack", lambda pack: (captured.update(pack), real(pack))[1])
    # Notes are appended with the server-stamped author (RA6-2); a client-sent e-mail is ignored.
    assert client.post("/api/planning/plan/table/append", headers=PLANNER, json={"plan_id": plan, "name": "notes", "row":
        {"when": TODAY.isoformat(), "user": "someone@example.test", "note": "check week 2"}}).status_code == 200
    assert client.post("/api/planning/plan/pdf", headers=VIEWER, json={"plan_id": plan}).status_code == 200
    assert captured["approval"]["by"] == "Gov-Admin"
    assert "@" not in str({k: captured[k] for k in ("approval", "notes", "scope", "generated_by")})
    assert captured["notes"][-1]["note"] == "check week 2"
    assert captured["notes"][-1]["user"] not in ("Unverified author", "someone@example.test")


def test_history_keeps_a_baseline_named_what_if_and_lists_holidays(client, plan):  # noqa: F811
    r = client.post("/api/planning/plan/baselines", headers=PLANNER, json={"plan_id": plan, "name": "Q1 what-if case"})
    assert r.status_code == 200, r.text
    r = client.post("/api/forecast/holidays", headers=PLANNER, json={
        "scope": {**SCOPE, "scope_type": "hier"}, "rows": [{"date": WEEKS[0], "name": "Founders day"}]})
    assert r.status_code == 200, r.text

    def seen(kind):
        h = client.get("/api/planning/plan/history", headers=VIEWER, params={"plan_id": plan, "type": kind})
        return [e["summary"] for e in h.json()["entries"]]
    assert "took baseline 'Q1 what-if case'" in seen("baseline")
    assert "updated holidays" in seen("data")


def test_pdf_names_an_approver_only_while_approved(client, plan, monkeypatch):  # noqa: F811
    """A plan edited after its approval printed "Draft - approved by ..."."""
    from app import pdf_pack
    captured: dict = {}
    monkeypatch.setattr(pdf_pack, "build_pack", lambda pack: captured.update(pack) or b"%PDF-1.4")

    def printed():
        assert client.post("/api/planning/plan/pdf", headers=VIEWER, json={"plan_id": plan}).status_code == 200
        return captured["approval"]
    approve_if_draft(client, plan)
    assert approval(client, plan) == "approved" and printed()["by"]
    assert client.post("/api/planning/plan/table", headers=PLANNER,
                       json={"plan_id": plan, "name": "emp", "rows": roster(17, "Z")}).status_code == 200
    assert printed() == {"status": "draft", "by": None, "at": None, "note": None}


def test_infinite_baseline_ids_are_a_422(client, plan):  # noqa: F811
    for url, body, who in (("baselines/delete", '{"id": 1e999}', ADMIN), ("drift", '{"plan_id": %d, "baseline_id": 1e999}' % plan, VIEWER)):
        r = client.post(f"/api/planning/plan/{url}", headers={**who, "content-type": "application/json"}, content=body)
        assert r.status_code == 422, (url, r.text)


def test_manual_baselines_are_capped_per_plan(client, plan):  # noqa: F811
    """R2-14: at most 50 baselines taken by hand per plan (approval baselines do not count)."""
    pool = client.app.state.pool
    with pool.connection() as conn:
        conn.execute("SELECT * FROM app.begin_request(%s, %s, 'org-b', %s, %s, %s)",
                     ("https://idp.example.test/", "gov-planner", "gov-planner", "gov-planner@example.test",
                      ["capacity.planner@GovBA"]))
        n = conn.execute("SELECT count(*) AS n FROM app.plan_baselines WHERE plan_id=%s AND kind='manual'", (plan,)).fetchone()["n"]
        for i in range(50 - n):
            conn.execute("INSERT INTO app.plan_baselines (plan_id, name, kind) VALUES (%s, %s, 'manual')", (plan, f"filler {i}"))
    r = client.post("/api/planning/plan/baselines", headers=PLANNER, json={"plan_id": plan, "name": "one too many"})
    assert r.status_code == 422 and "50" in r.json()["detail"]
    # Deleting one makes room again.
    bid = next(b["id"] for b in baselines(client, plan)["baselines"] if b["name"] == "filler 0")
    assert client.post("/api/planning/plan/baselines/delete", headers=ADMIN, json={"id": bid}).status_code == 200
    assert client.post("/api/planning/plan/baselines", headers=PLANNER, json={"plan_id": plan, "name": "fits"}).status_code == 200


# ---------------------------------------------------------------------------- history rules (no database)

def test_long_change_lists_say_there_are_more():
    """The "more" line was cut off in exactly the case it is for."""
    from app.history import MAX_DETAILS, render, row_changes

    diff = row_changes([], [{"brid": f"B{i}", "role": "Agent"} for i in range(250)], "emp")
    d = render({"plan_id": 1, "entity_type": "emp", "action": "x", "payload": {"diff": diff}}, True)["details"]
    assert len(d) == MAX_DETAILS + 1 and d[-1] == "… more rows changed"
    cells = [{"metric": "m", "week": "2030-01-07", "old": 1, "new": 2}] * MAX_DETAILS
    d = render({"plan_id": 1, "entity_type": "grid", "action": "x",
                "payload": {"table": "fw", "changes": cells, "count": 250}}, True)["details"]
    assert len(d) == MAX_DETAILS + 1 and d[-1] == "… and 50 more cells"


@pytest.mark.parametrize("scope, kind, listed", [
    ("Retail", "budget", True), ("retail|Cards", "budget", True), ("Retail|Cards|BO", "budget", True),
    ("Retail|Cards|Voice|glasgow", "timeseries", True), ("Retail|Cards||", "attrition", True),
    ("Retail|Cards|Voice|Leeds", "timeseries", False), ("Retail|Cards|Chat", "budget", False),
    ("Retail|Loans|Voice", "budget", False), ("Mortgages|Cards|Voice", "budget", False),
    # Another channel's volume can reach the plan through a channel shift.
    ("Retail|Cards|Chat", "timeseries", True), ("Retail|Cards|Chat|Leeds", "timeseries", False),
])
def test_history_lists_only_uploads_that_can_feed_the_plan(scope, kind, listed):
    from app.history import scope_matches

    plan = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Voice, Back Office", "site": "Glasgow"}
    assert scope_matches(scope, plan, ["global", "Retail|Cards|Voice|Glasgow"], kind) is listed
