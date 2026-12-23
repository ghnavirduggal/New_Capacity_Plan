"""Round 11 security lows: RA11-6 (unscoped activity), RA11-7 (DQ details of other areas),
RA11-8 (non-Latin names broke the PDF pack), RA11-10 (false "saved" and History lines)."""

from __future__ import annotations

from app.downloads import content_disposition
from tests.test_api_db import ALICE, BOB, DAVE, MON, as_, client, new_plan  # noqa: F401

OTHER_PLANNER = as_("otto", ["capacity.planner@Mortgages", "capacity.viewer@Retail"])


def test_content_disposition_keeps_any_script_and_stays_latin1():
    for name in ("Продажи_leadership_pack.pdf", "销售_leadership_pack.pdf", "Café_pack.pdf", "plan_1.xlsx"):
        h = content_disposition(name)
        h.encode("latin-1")
        assert "filename*=UTF-8''" in h and 'filename="' in h


def test_plan_pdf_with_a_cyrillic_name(client):  # noqa: F811
    pid = new_plan(client, ALICE, name="Продажи план").json()["id"]
    r = client.post("/api/planning/plan/pdf", headers=ALICE, json={"plan_id": pid})
    assert r.status_code == 200 and "filename*=UTF-8''" in r.headers["content-disposition"]


def test_another_areas_planner_cannot_change_a_plan(client):  # noqa: F811
    pid = new_plan(client, ALICE, name="ra11-10 plan").json()["id"]
    for path, body in (("/api/planning/plan/extend", {"plan_id": pid, "weeks": 4}),
                       ("/api/planning/plan/segment", {"plan_id": pid, "segment": "To be closed"}),
                       ("/api/planning/plan/dimensions", {"plan_id": pid, "dimensions": {"x": "y"}})):
        assert client.post(path, headers=OTHER_PLANNER, json=body).status_code == 403, path
    hist = client.get(f"/api/planning/plan/history?plan_id={pid}", headers=ALICE)
    assert hist.status_code == 200
    assert "To be closed" not in hist.text and "extended plan" not in hist.text      # no false History lines


def test_api_key_activity_is_for_tenant_admins(client):  # noqa: F811
    r = client.post("/api/integrations/keys", headers=DAVE, json={"name": "ra11-6 key", "kinds": ["fte_demand"], "business_areas": ["*"]})
    assert r.status_code == 200, r.text
    feed = lambda h: client.get("/api/planning/activity?limit=200", headers=h)  # noqa: E731
    assert feed(DAVE).status_code == 200 and feed(BOB).status_code == 200
    assert "ra11-6 key" in feed(DAVE).text and "ra11-6 key" not in feed(BOB).text


def test_dq_details_of_other_areas_are_left_out(client):  # noqa: F811
    rows = [{"week": MON, "program": "Retail", "leavers_fte": -1}, {"week": MON, "program": "Secret", "leavers_fte": -2}]
    assert client.post("/api/forecast/attrition", headers=DAVE, json={"scope": {}, "rows": rows}).status_code == 422
    st = client.get("/api/dq/status?kind=attrition", headers=BOB).json()["datasets"]
    neg = [i for d in st for i in d["issues"] if i["check"] == "negative"]
    assert neg, st
    assert neg[0]["details"] == ["row 2: leavers_fte is -1"] and "1 of 2" in neg[0]["message"]
    assert "is -2" not in str(st)


def test_dq_lines_not_traceable_to_a_row_are_for_readers_of_every_area():
    """Review on #128: an untraceable detail line (no "row N") reached readers of one area."""
    from app.access import access
    from app.security import Principal
    from app.dq import _visible_issue
    issue = {"check": "x", "severity": "warning", "message": "m", "count": 2,
             "details": ["row 1: Retail value", "the file mixes 1.250 and 3,5"], "detail_ba": ["Retail", None]}
    scoped = access(Principal(subject="s", roles=frozenset({"capacity.viewer@Retail"}), issuer="t"))
    everyone = access(Principal(subject="o", roles=frozenset({"capacity.viewer"}), issuer="t"))
    assert _visible_issue(issue, scoped)["details"] == ["row 1: Retail value"]
    assert len(_visible_issue(issue, everyone)["details"]) == 2


def test_activity_deleted_plan_scoped(client):  # noqa: F811
    """RA12-3: "deleted plan" had no scope, so every viewer of the tenant saw another area's
    deletions."""
    pid = new_plan(client, ALICE, name="ra12-3 deleted").json()["id"]
    assert client.post("/api/planning/plan/delete", headers=ALICE, json={"plan_id": pid}).status_code == 200
    stranger = as_("ra12-3-viewer", ["capacity.viewer@Mortgages"])
    feed = lambda h: [x for x in client.get("/api/planning/activity?limit=200", headers=h).json()["rows"]  # noqa: E731
                      if x["action"] == "deleted plan"]
    assert feed(ALICE) and not feed(stranger)


def test_every_unplanned_activity_line_is_scoped():
    """Guard (RA12-3): an activity line with no plan names its scope (a business area, 'global'
    or 'admin'); the database treats a missing scope as admins only (migration 024)."""
    import ast
    from pathlib import Path
    bad = []
    for p in sorted((Path(__file__).resolve().parents[1] / "app").rglob("*.py")):
        for n in ast.walk(ast.parse(p.read_text())):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "activity":
                kw = {k.arg: k.value for k in n.keywords}
                plan = n.args[2] if len(n.args) > 2 else kw.get("plan_id")
                payload = n.args[3] if len(n.args) > 3 else kw.get("payload")
                if (plan is None or (isinstance(plan, ast.Constant) and plan.value is None)) \
                        and (payload is None or "scope" not in ast.unparse(payload)):
                    bad.append(f"{p.name}:{n.lineno}")
    assert not bad, bad
