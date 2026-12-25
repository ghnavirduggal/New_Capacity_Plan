"""Regression tests for review RC5-3 (remainder): a read-only request loads each plan's
inputs once, and a request that writes always reads them afresh."""

from __future__ import annotations

from types import SimpleNamespace

from app.calc import cache, loader
from app.calc.engine import PlanInputs
from app.db import Db
from app.scope import stored_by_scope
from app.store import ds_get
from tests.test_pool_cache import ADMIN, env  # noqa: F401 - module fixture (own database)


def test_alert_bell_loads_each_plans_inputs_once(env, monkeypatch):
    # Before: alerts, data flow and hiring cadence each loaded every plan (3 loads a plan).
    calls = {"n": 0}
    real = loader._load_inputs

    def counting(db, plan, with_cost=False):
        calls["n"] += 1
        return real(db, plan, with_cost)

    # Alerts read the plans of record (RB6-10): make the module's plan current.
    p = env.c.get(f"/api/planning/plan?plan_id={env.pid}", headers=ADMIN).json()["plan"]
    assert env.c.post("/api/planning/plan", headers=ADMIN,
                      json={**p, "id": env.pid, "is_current": True, "confirm_demote": True}).status_code == 200
    monkeypatch.setattr(loader, "_load_inputs", counting)
    cache.clear()
    n_plans = len(env.c.get("/api/planning/plan?status=current", headers=ADMIN).json()["plans"])
    assert n_plans >= 1
    r = env.c.post("/api/alerts/summary", headers=ADMIN, json={})
    assert r.status_code == 200, r.text
    assert calls["n"] == n_plans, (calls, n_plans)


def test_memory_is_per_request_copy_and_dropped_after_a_write(monkeypatch):
    calls = {"n": 0}

    def fake(db, plan, with_cost=False):
        calls["n"] += 1
        return PlanInputs(plan=plan, settings_for=dict, roster=[1, 2, 3], settings_fp=str(calls["n"]))

    monkeypatch.setattr(loader, "_load_inputs", fake)
    db = Db(None, None, "u", "t")
    plan = {"id": 7, "end_week": "2027-03-29"}
    a = loader.load_inputs(db, plan)
    a.roster.append(99)                                          # a caller changing its copy...
    b = loader.load_inputs(db, plan)
    assert calls["n"] == 1 and b.roster == [1, 2, 3]             # ...does not change what others get
    loader.load_inputs(db, {**plan, "end_week": "2027-04-05"})   # another plan record: its own load
    assert calls["n"] == 2
    db._dirty = True                                             # the request wrote something
    c = loader.load_inputs(db, plan)
    assert calls["n"] == 3 and c.settings_fp == "3"              # read afresh
    assert loader.load_inputs(SimpleNamespace(), plan).settings_fp == "4"   # a plain object: never remembered


class _Uploads(Db):
    """A Db over a dictionary: (kind, scope key) -> rows, newest last."""

    def __init__(self, data):
        super().__init__(None, None, "u", "t")
        self.data, self.reads = data, 0

    def all(self, sql, params=()):
        self.reads += 1
        kind, *keys = params
        if keys:
            return [{"scope_key": k, "rows": [dict(r) for r in v]} for (d, k), v in self.data.items() if d == kind and k in keys[0]]
        return [{"scope_key": k} for d, k in reversed(self.data) if d == kind]


def test_shared_uploads_are_read_once_and_afresh_after_a_write():
    db = _Uploads({("settings", "Retail|Cards|Voice"): [{"a": 1}]})
    first = ds_get(db, "settings", "retail|cards|voice")
    first[0]["a"] = 99                                           # a caller changing its copy...
    n = db.reads
    assert ds_get(db, "settings", "RETAIL|cards|voice") == [{"a": 1}] and db.reads == n     # ...changes nobody else's
    assert ds_get(db, "settings", "Other|X|Y") == [] and db.reads == n                      # nothing stored: no read
    db.data["settings", "Retail|Cards|Voice"] = [{"a": 2}]
    db._dirty = True                                             # the request wrote or locked something
    assert ds_get(db, "settings", "Retail|Cards|Voice") == [{"a": 2}]
    db.commit_and_release()
    db._dirty = False                                            # the next unit of a batch starts empty
    db.data["settings", "Retail|Cards|Voice"] = [{"a": 3}]
    assert ds_get(db, "settings", "Retail|Cards|Voice") == [{"a": 3}]


def test_an_empty_exact_upload_is_empty_alone_but_does_not_hide_a_match():
    db = _Uploads({("budget", "retail|cards|voice"): [{"w": 1}], ("budget", "Retail|Cards|Voice"): []})
    assert ds_get(db, "budget", "Retail|Cards|Voice") == []
    assert stored_by_scope(db, "budget", ["Retail|Cards|Voice"]) == [[{"w": 1}]]


def test_the_alert_bell_does_not_read_shared_data_once_per_plan(env, monkeypatch):
    # Before: about 50 statements for every plan (3,168 for 60 plans).
    from app import db as dbmod

    p = env.c.get(f"/api/planning/plan?plan_id={env.pid}", headers=ADMIN).json()["plan"]

    def add(i):
        body = {**{k: v for k, v in p.items() if k != "id"}, "sub_business_area": f"Speed{i}", "plan_name": f"speed {i}",
                "is_current": True, "confirm_demote": True}
        r = env.c.post("/api/planning/plan", headers=ADMIN, json=body)
        assert r.status_code == 200, r.text
    seen = []
    real = dbmod.Db._exec
    monkeypatch.setattr(dbmod.Db, "_exec", lambda self, sql, params: seen.append(sql) or real(self, sql, params))

    def statements():
        seen.clear()
        assert env.c.post("/api/alerts/summary", headers=ADMIN, json={}).status_code == 200
        return len(seen)
    add(0)
    before = statements()
    for i in range(1, 6):
        add(i)
    assert statements() - before <= 5 * 4                        # a plan adds its own uploads only
