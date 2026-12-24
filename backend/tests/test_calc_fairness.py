"""Regression tests for review RA6-3: one caller cannot occupy the calculation gate. Each
caller may have CALC_PER_CALLER (2) calculations running or waiting (HTTP 429 beyond),
and when CALC_QUEUE requests already wait for a slot the next is refused at once (503)
instead of parking a worker thread for every tenant to wait behind."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.calc import cache, engine
from tests.test_pool_cache import ADMIN, PLANNER, env  # noqa: F401 - module fixture (own database)


@pytest.fixture
def fresh(monkeypatch):
    cache.clear()
    monkeypatch.setattr(cache, "_fair", cache._FairSlots(2))
    monkeypatch.setattr(cache, "_active", cache.Counter())
    monkeypatch.setattr(cache, "fingerprint", lambda inputs: str(inputs))
    yield
    cache.clear()


def _slow(gate: threading.Event):
    def compute(inputs, **k):
        gate.wait(5)
        return {"id": inputs}
    return compute


def test_a_caller_gets_429_beyond_its_share(fresh, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(engine, "compute", _slow(gate))
    monkeypatch.setattr(cache, "_caller", lambda: "t|iss|alice")
    with ThreadPoolExecutor(2) as ex:
        running = [ex.submit(cache.cached_compute, name) for name in "AB"]
        time.sleep(0.2)
        with pytest.raises(cache.TooMany):
            cache.cached_compute("C")                     # a third at once
        monkeypatch.setattr(cache, "_caller", lambda: "t|iss|bob")
        gate.set()
        assert [f.result() for f in running] == [{"id": "A"}, {"id": "B"}]
    monkeypatch.setattr(cache, "_caller", lambda: "t|iss|alice")
    assert cache.cached_compute("C") == {"id": "C"}      # freed again
    assert not cache._active


def test_a_full_queue_is_refused_at_once(fresh, monkeypatch):
    monkeypatch.setattr(engine, "compute", lambda inputs, **k: {})
    monkeypatch.setattr(cache, "_caller", lambda: None)
    slots = cache._FairSlots(1)
    slots._take("held", "held|x")                      # the only slot is taken
    monkeypatch.setattr(cache, "_fair", slots)
    monkeypatch.setattr(cache, "QUEUE", 0)
    monkeypatch.setattr(cache, "WAIT_SECONDS", 30)
    started = time.perf_counter()
    with pytest.raises(cache.Busy):
        cache.cached_compute("A")
    assert time.perf_counter() - started < 0.5
    slots.release("held|x")
    assert cache.cached_compute("A") == {}
    assert not cache._fair.waiters


def test_requests_without_a_caller_are_not_capped(fresh, monkeypatch):
    # The worker and scripts run outside a request: only the slots bound them.
    gate = threading.Event()
    monkeypatch.setattr(engine, "compute", _slow(gate))
    monkeypatch.setattr(cache, "_caller", lambda: None)
    with ThreadPoolExecutor(4) as ex:
        fs = [ex.submit(cache.cached_compute, n) for n in "ABCD"]
        time.sleep(0.2)
        gate.set()
        assert len([f.result() for f in fs]) == 4


def test_waiting_for_an_identical_result_is_free_and_a_refused_leader_lets_go(fresh, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(engine, "compute", _slow(gate))
    monkeypatch.setattr(cache, "_caller", lambda: "t|iss|alice")
    with ThreadPoolExecutor(3) as ex:
        fs = [ex.submit(cache.cached_compute, n) for n in "AB"]
        time.sleep(0.2)
        # Waiting for A's result runs nothing, so it uses none of alice's share (review RC7-4:
        # it used to, and alert bells waiting on the same plans locked her out of opening a plan).
        waiter = ex.submit(cache.cached_compute, "A")
        time.sleep(0.2)
        with pytest.raises(cache.TooMany):
            cache.cached_compute("C")                    # a third calculation of her own still is not
        gate.set()
        [f.result() for f in fs]
        assert waiter.result() is not None and cache.stats["shared"] >= 1
    with pytest.raises(cache.TooMany):
        # A leader refused at admission must not leave its key in flight for others.
        monkeypatch.setattr(cache, "PER_CALLER", 0)
        cache.cached_compute("Z")
    assert len(cache._inflight) == 0


def test_one_user_flooding_computes_does_not_stall_others(env, monkeypatch):
    real = engine.compute

    def slow(*a, **k):
        time.sleep(1.5)
        return real(*a, **k)

    monkeypatch.setattr(engine, "compute", slow)
    cache.clear()
    with ThreadPoolExecutor(12) as ex:
        flood = [ex.submit(env.c.post, "/api/planning/plan/detail/compute", headers=PLANNER,
                           json={"plan_id": env.pid, "grain": "week", "persist": False, "whatif": {"vol_delta": i + 1}})
                 for i in range(10)]
        time.sleep(0.5)
        started = time.perf_counter()
        other = env.c.get("/api/planning/plan", headers=ADMIN)
        waited = time.perf_counter() - started
        codes = sorted(f.result().status_code for f in flood)
    assert other.status_code == 200 and waited < 1.0, (other.status_code, waited)
    assert codes.count(429) >= 8 and set(codes) <= {200, 429}, codes
    # Ten requests from one user meet two limits: the per-user in-flight cap (8 at once,
    # Retry-After 2) and the calculation slots (Retry-After 5). Which refusal comes first
    # depends on timing, so look for the calculation one among the 429s.
    refused = [f.result() for f in flood if f.result().status_code == 429]
    calc = [r for r in refused if "already have calculations" in r.text]
    assert calc and all(r.headers.get("Retry-After") == "5" for r in calc)
    assert all(r.headers.get("Retry-After") in ("2", "5") for r in refused)


def _waiting(slots, who, results, timeout=3):
    def go():
        try:
            results[who] = slots.acquire(who, timeout, 4)
        except cache.Busy:
            results[who] = "busy"
    t = threading.Thread(target=go)
    t.start()
    return t


def test_fair_slots_second_tenant_admitted_when_queue_full():
    """Review RA12-4: one tenant filled the whole queue and another tenant was refused at once.
    A tenant holds at most half the queue, and a tenant with nothing running or waiting is always
    let in to wait."""
    slots = cache._FairSlots(1)
    slots._take("A", "A|u0")                        # tenant A holds the only slot
    res: dict = {}
    threads = [_waiting(slots, f"A|u{i}", res) for i in (1, 2, 3)]
    time.sleep(0.2)
    assert res.get("A|u3") == "busy"                # A's share of a queue of 4 is 2
    assert len(slots.waiters) == 2
    threads.append(_waiting(slots, "C|c1", res))
    threads.append(_waiting(slots, "B|b1", res))
    time.sleep(0.2)
    assert len(slots.waiters) == 4                  # the queue is now full
    threads.append(_waiting(slots, "D|d1", res))    # a tenant with nothing in flight: admitted
    threads.append(_waiting(slots, "B|b2", res))    # B already waits: refused
    time.sleep(0.2)
    assert res.get("B|b2") == "busy"
    assert len(slots.waiters) == 5
    slots.release("A|u0")
    # The freed slot goes to a tenant with nothing running, not to A again.
    time.sleep(0.2)
    assert any(res.get(w) is True for w in ("C|c1", "B|b1", "D|d1"))
    assert "A|u1" not in res and "A|u2" not in res
    for _ in range(6):
        time.sleep(0.05)
        running = [w for w, ok in res.items() if ok is True]
        for w in running:
            slots.release(w)
            res[w] = "done"
    for t in threads:
        t.join(5)
    assert {res[w] for w in ("A|u1", "A|u2", "B|b1", "C|c1", "D|d1")} <= {"done", True}


def test_heavy_reads_have_their_own_fair_lane(monkeypatch):
    """Review RA12-6: heavy organisation-wide reads go through a fair lane of their own, and give
    back the request's pooled connection before waiting."""
    released = []
    monkeypatch.setattr(cache, "_release_connection", lambda: released.append(1))
    monkeypatch.setattr(cache, "_caller", lambda: "t|alice")
    monkeypatch.setattr(cache, "_reads", cache._FairSlots(1))
    with cache.heavy_read():
        assert cache._reads.running_t["t"] == 1
        assert not cache._fair.running_t.get("t")    # the calculation slots are untouched
    assert released == [1] and not cache._reads.running_t


def test_inflight_caps_validated_against_pool(monkeypatch):
    """Review RA12-6 (decision): 4 per user, per tenant at most half the pool, never above it."""
    from app import config

    for k in ("INFLIGHT_PER_USER", "INFLIGHT_PER_TENANT"):
        monkeypatch.delenv(k, raising=False)
    assert config._inflight_caps(10) == {"inflight_per_user": 4, "inflight_per_tenant": 5}
    assert config._inflight_caps(30) == {"inflight_per_user": 4, "inflight_per_tenant": 15}
    monkeypatch.setenv("INFLIGHT_PER_TENANT", "24")
    assert config._inflight_caps(10)["inflight_per_tenant"] == 5       # clamped to the pool
    monkeypatch.setenv("INFLIGHT_PER_TENANT", "2")
    assert config._inflight_caps(10) == {"inflight_per_user": 2, "inflight_per_tenant": 2}
    monkeypatch.setenv("INFLIGHT_PER_TENANT", "0")                    # 0 still switches it off
    assert config._inflight_caps(10) == {"inflight_per_user": 4, "inflight_per_tenant": 0}


def test_heavy_read_counts_a_full_queue_as_busy(monkeypatch):
    """Review on #137: a heavy read refused because the queue was full was not counted."""
    monkeypatch.setattr(cache, "_release_connection", lambda: None)
    monkeypatch.setattr(cache, "_caller", lambda: "t|alice")
    slots = cache._FairSlots(1)
    slots._take("t", "t|bob")
    slots.waiters.extend((i, "t", f"t|w{i}") for i in range(2 * cache.READ_CONCURRENCY))   # t's half of the queue
    monkeypatch.setattr(cache, "_reads", slots)
    before = cache.stats["busy"]
    with pytest.raises(cache.Busy):
        with cache.heavy_read():
            pass
    assert cache.stats["busy"] == before + 1

