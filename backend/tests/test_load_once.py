"""RC11-7: a warm recalculation loaded the plan's inputs twice (once without costs for the
snapshot key, once with them for the calculation), and every load fetched and decoded every
scope's upload of each kind in the tenant, then kept one."""

from __future__ import annotations

import re
from pathlib import Path

from app.calc import loader
from tests.test_api_db import ALICE, MON, client, new_plan  # noqa: F401

APP = Path(__file__).resolve().parents[1] / "app"


def _demand(c, fte, sba="Cards"):
    r = c.post("/api/demand", headers=ALICE, json={
        "scope": {"business_area": "Retail", "sub_business_area": sba, "channel": "Back Office"},
        "rows": [{"week": MON, "productive_fte": fte}], "default_shrinkage_pct": 30, "mode": "replace"})
    assert r.status_code == 200, r.text


def test_warm_compute_loads_inputs_once(client, monkeypatch):  # noqa: F811
    pid = new_plan(client, ALICE, name="rc11-7 once").json()["id"]
    _demand(client, 30)
    body = {"plan_id": pid, "grain": "week"}
    assert client.post("/api/planning/plan/detail/compute", headers=ALICE, json=body).status_code == 200
    calls: list[bool] = []
    real = loader._load_inputs
    monkeypatch.setattr(loader, "_load_inputs", lambda db, plan, with_cost=False: calls.append(with_cost) or real(db, plan, with_cost))
    r = client.post("/api/planning/plan/detail/compute", headers=ALICE, json=body)
    assert r.status_code == 200 and r.json()["data"]["meta"]["cost_visible"] is True
    assert len(calls) == 1, calls


def test_plan_load_reads_only_its_own_scope(client, monkeypatch):  # noqa: F811
    pid = new_plan(client, ALICE, name="rc11-7 scope").json()["id"]
    _demand(client, 30)
    _demand(client, 99, sba="Mortgages")          # another scope's upload of the same kind
    fetched: list[str] = []
    from app import db as dbmod
    real_all = dbmod.Db.all

    def spy(self, sql, params=()):
        rows = real_all(self, sql, params)
        if "rows FROM app.datasets" in sql:
            fetched.extend(str(r.get("scope_key")) for r in rows if isinstance(r, dict))
        return rows
    monkeypatch.setattr(dbmod.Db, "all", spy)
    r = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid, "grain": "week", "persist": False})
    assert r.status_code == 200
    assert any("cards" in k.lower() for k in fetched)          # the spy saw the plan's own upload
    assert not [k for k in fetched if "mortgages" in k.lower()], fetched


def test_dataset_reads_are_scoped():
    """Guard: the calculation's loader never fetches the rows of every scope of a kind."""
    text = (APP / "calc" / "loader.py").read_text() + (APP / "scope.py").read_text()
    unscoped = re.findall(r"SELECT scope_key, rows FROM app\.datasets WHERE kind = %s(?! AND)", text)
    assert not unscoped


def test_an_emptied_exact_dataset_does_not_hide_a_matching_one():
    """Review on #120: an exact key storing [] (or a non-list) fell through to nothing."""
    from app.scope import stored_by_scope

    class FakeDb:
        data = [("Retail|Cards|Voice", [], 3), ("retail|cards|voice", [{"week": "w"}], 2),
                ("RETAIL|CARDS|VOICE", "broken", 1)]

        def all(self, sql, params):
            kind, *rest = params
            if "scope_key = ANY" in sql:
                return [{"scope_key": k, "rows": r} for k, r, _ in self.data if k in rest[0]]
            return [{"scope_key": k} for k, _, _ in sorted(self.data, key=lambda t: -t[2])]
    assert stored_by_scope(FakeDb(), "k", ["Retail|Cards|Voice", "Other|X|Y"]) == [[{"week": "w"}], None]
