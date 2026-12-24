"""Regression tests for review RC5-3 (remainder): a read-only request loads each plan's
inputs once, and a request that writes always reads them afresh."""

from __future__ import annotations

from types import SimpleNamespace

from app.calc import cache, loader
from app.calc.engine import PlanInputs
from tests.test_pool_cache import ADMIN, PLANNER, env  # noqa: F401 - module fixture (own database)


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
    db = SimpleNamespace(_dirty=False)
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
