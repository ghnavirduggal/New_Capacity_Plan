"""Content-keyed cache of calculation results (review RC-3).

A result is stored under a hash of everything the engine reads: the plan record, every
input table, deflection initiatives (and channel-shift source rows), the effective-dated settings (by their stored versions), holidays, typed
overrides, cost settings, the grain, the what-if and "today". Identical inputs always
give an identical result, so a hit can never be stale: any edit, upload or settings
change produces a different key. This lets pages that recalculate every plan of a tenant
(Ops hub, alerts, hiring cadence, roll-ups) and the multi-step views (drift, PDF pack,
risk band) reuse a calculation instead of repeating it.

Inputs whose settings are not backed by stored versions (``settings_fp`` unset, e.g. a
hand-built resolver in tests) are never cached. Callers get their own deep copy.

Under load (review RC5-2 / RC5-3):
- the cache is sized in bytes (``CALC_CACHE_MB``, default 256), not entries, so a tenant's
  week and day results for every plan fit together;
- single-flight: when several requests miss on the same key at once, one computes and the
  others wait for its result instead of repeating the work;
- before computing, the request gives its pooled database connection back if it has only
  read (see ``db.release_request_connections``), so a slow calculation never starves the pool;
- at most ``CALC_CONCURRENCY`` (default 2) calculations run at once; a request that cannot
  start one within ``CALC_WAIT_SECONDS`` (default 10) gets ``Busy`` (HTTP 503, retry later).

Fairness (review RA6-3: one viewer firing 45 what-ifs parked 40 worker threads on the gate
and stalled every tenant's requests): one caller may have at most ``CALC_PER_CALLER``
(default 2) calculations running or waiting (``TooMany``, HTTP 429), and when
``CALC_QUEUE`` (default 4 x concurrency) requests already wait for a slot, the next gets
``Busy`` at once instead of holding a thread.
"""

from __future__ import annotations

import contextvars
import dataclasses
import hashlib
import json
import os
import threading
from collections import Counter, OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from . import engine
from .util import plain_copy

def _env_num(name: str, default: float, low: float) -> float:
    try:
        return max(low, float(os.environ.get(name, default)))
    except ValueError:
        return default


MAX_BYTES = int(_env_num("CALC_CACHE_MB", 256, 1) * 1024 * 1024)
CONCURRENCY = int(_env_num("CALC_CONCURRENCY", 2, 1))
WAIT_SECONDS = _env_num("CALC_WAIT_SECONDS", 10, 1)
PER_CALLER = int(_env_num("CALC_PER_CALLER", 2, 1))
QUEUE = int(_env_num("CALC_QUEUE", 4 * CONCURRENCY, 0))

_lock = threading.Lock()
_store: OrderedDict[str, tuple[dict, int]] = OrderedDict()  # key -> (result, approx bytes)
_bytes = 0
_inflight: dict[str, threading.Event] = {}
_active: Counter[str] = Counter()   # caller -> calculations running or waiting
stats = {"hits": 0, "misses": 0, "uncached": 0, "shared": 0, "busy": 0, "too_many": 0}


class Busy(Exception):
    """No calculation slot became free in time (mapped to HTTP 503 with Retry-After)."""


class TooMany(Exception):
    """This caller already has its share of calculations running (HTTP 429, Retry-After)."""


def _caller() -> str | None:
    from .. import db  # late import: the engine itself never touches the database

    return db.request_caller()


# Analyses (Monte Carlo, Risk Band, hiring solver) run in their own lane of one calculation per
# caller, so they never take the grid's share: a grain switch is not refused while one runs
# (RC9-4: it waited ~13 s behind a 429).
_analysis: contextvars.ContextVar[bool] = contextvars.ContextVar("calc_analysis", default=False)
ANALYSIS_PER_CALLER = 1


@contextmanager
def analysis_lane() -> Iterator[None]:
    token = _analysis.set(True)
    try:
        yield
    finally:
        _analysis.reset(token)


@contextmanager
def _admitted() -> Iterator[None]:
    """Count this calculation against its caller (none outside a request: worker, tests)."""
    who = _caller()
    if who is None:
        yield
        return
    limit = PER_CALLER
    if _analysis.get():
        who, limit = f"{who}|analysis", ANALYSIS_PER_CALLER
    with _lock:
        if _active[who] >= limit:
            stats["too_many"] += 1
            raise TooMany()
        _active[who] += 1
    try:
        yield
    finally:
        with _lock:
            _active[who] -= 1
            if _active[who] <= 0:
                del _active[who]


def _size(result: dict) -> int:
    # Python objects take roughly twice their JSON text; good enough for a budget.
    return 2 * len(json.dumps(result, default=str, separators=(",", ":")))


def _release_connection() -> None:
    from .. import db  # late import: the engine itself never touches the database

    db.release_request_connections()


class _FairSlots:
    """``CONCURRENCY`` calculation slots handed out fairly (review RA11-2: one viewer holding
    both slots made every other tenant wait behind it). A freed slot goes to the waiter whose
    tenant, then caller, has the fewest calculations running, then whose tenant was served
    least recently (round robin), then by arrival."""

    def __init__(self, n: int):
        self.free = n
        self.cond = threading.Condition()
        self.waiters: list[tuple[int, str, str]] = []   # (arrival, tenant, caller)
        self.running_t: Counter[str] = Counter()
        self.running_c: Counter[str] = Counter()
        self.seq = 0
        self.served = 0
        self.last_served: dict[str, int] = {}

    def _next(self) -> tuple[int, str, str] | None:
        if not self.waiters:
            return None
        return min(self.waiters, key=lambda w: (self.running_t[w[1]], self.running_c[w[2]],
                                                self.last_served.get(w[1], 0), w[0]))

    def acquire(self, who: str, timeout: float, queue_limit: int) -> bool:
        tenant = who.split("|", 1)[0]
        with self.cond:
            if self.free > 0 and not self.waiters:
                self._take(tenant, who)
                return True
            # Admission by tenant before the queue check (review RA12-4: five viewers of one tenant
            # filled the queue and another tenant was refused at once). A tenant holds at most half
            # the queue; a tenant with nothing running or waiting is always let in to wait, so the
            # queue is bounded by queue_limit plus the number of tenants.
            mine = sum(1 for w in self.waiters if w[1] == tenant)
            if queue_limit and mine >= max(1, queue_limit // 2):
                raise Busy()
            if len(self.waiters) >= queue_limit and (not queue_limit or mine or self.running_t[tenant]):
                raise Busy()   # the queue is full: say so now rather than hold a thread
            self.seq += 1
            me = (self.seq, tenant, who)
            self.waiters.append(me)
            try:
                ok = self.cond.wait_for(lambda: self.free > 0 and self._next() == me, timeout=timeout)
            finally:
                self.waiters.remove(me)
                self.cond.notify_all()
            if ok:
                self._take(tenant, who)
            return ok

    def _take(self, tenant: str, who: str) -> None:
        self.free -= 1
        self.served += 1
        self.last_served[tenant] = self.served
        self.running_t[tenant] += 1
        self.running_c[who] += 1

    def release(self, who: str) -> None:
        tenant = who.split("|", 1)[0]
        with self.cond:
            self.free += 1
            for c, k in ((self.running_t, tenant), (self.running_c, who)):
                c[k] -= 1
                if c[k] <= 0:
                    del c[k]
            self.cond.notify_all()


_fair = _FairSlots(CONCURRENCY)

# Heavy organisation-wide reads (the whole shift schedule or headcount file decoded and filtered
# per request) get their own small fair lane (review RA12-6: two viewers' roster reads held every
# pooled connection and most of the CPU, and another tenant waited 6-13 s).
READ_CONCURRENCY = int(_env_num("HEAVY_READ_CONCURRENCY", 2, 1))
_reads = _FairSlots(READ_CONCURRENCY)


@contextmanager
def heavy_read() -> Iterator[None]:
    """Run a heavy read in the fair read lane, without holding a pooled connection while it
    waits (the request's read-only connection is given back first; the next query takes one)."""
    _release_connection()
    who = _caller() or "|worker"
    try:
        ok = _reads.acquire(who, WAIT_SECONDS, 4 * READ_CONCURRENCY)
    except Busy:
        stats["busy"] += 1     # a full queue counts too (review on #137)
        raise
    if not ok:
        stats["busy"] += 1
        raise Busy()
    try:
        yield
    finally:
        _reads.release(who)


def _run(inputs: engine.PlanInputs, grain: str, whatif: dict | None, interval_date: str | None) -> dict:
    _release_connection()
    who = _caller() or "|worker"
    try:
        ok = _fair.acquire(who, WAIT_SECONDS, QUEUE)
    except Busy:
        stats["busy"] += 1
        raise
    if not ok:
        stats["busy"] += 1
        raise Busy()
    try:
        return engine.compute(inputs, grain=grain, whatif=whatif, interval_date=interval_date)
    finally:
        _fair.release(who)


def settings_fingerprint(keys: list[str], versions: dict) -> str:
    """Identity of a settings resolver built from stored versions (loader / baselines)."""
    raw = json.dumps({"keys": list(keys), "versions": versions}, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _default(o: Any) -> Any:
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return dataclasses.asdict(o)
    if isinstance(o, (set, frozenset)):
        return sorted(str(x) for x in o)
    return str(o)


def fingerprint(inputs: engine.PlanInputs) -> str | None:
    if not inputs.settings_fp:
        return None
    cost = inputs.cost
    if cost is not None and not getattr(cost, "fp", None):
        return None
    h = hashlib.sha256()
    h.update(json.dumps(None if cost is None else [cost.fp, cost.as_of.isoformat()]).encode())
    for name in ("plan", "timeseries", "demand_rows", "budget_rows", "shrinkage_weekly", "attrition_weekly", "roster",
                 "schedule", "classes", "overrides", "deflection", "shift_rows"):
        h.update(name.encode())
        h.update(json.dumps(getattr(inputs, name), sort_keys=True, default=_default, separators=(",", ":")).encode())
    h.update(json.dumps([sorted(d.isoformat() for d in inputs.holidays), sorted(d.isoformat() for d in inputs.open_holidays)],
                        separators=(",", ":")).encode())
    h.update(inputs.settings_fp.encode())
    return h.hexdigest()


def cached_compute(inputs: engine.PlanInputs, grain: str = "week", whatif: dict | None = None,
                   interval_date: str | None = None) -> dict:
    """``engine.compute`` with the content-keyed cache in front (same arguments, same result)."""
    fp = fingerprint(inputs) if grain != "interval" else None
    if fp is None:
        stats["uncached"] += 1
        with _admitted():
            return _run(inputs, grain, whatif, interval_date)
    key = hashlib.sha256(json.dumps([fp, grain, whatif or None, interval_date, engine.TODAY().isoformat()],
                                    sort_keys=True, default=str).encode()).hexdigest()
    with _lock:
        hit = _get(key)
        event = None if hit is not None else _inflight.get(key)
        leader = hit is None and event is None
        if leader:
            event = _inflight[key] = threading.Event()
    if hit is not None:
        return plain_copy(hit)
    if not leader:
        # Someone is computing this exact result: wait for it rather than repeat the work. The
        # wait uses no worker and so takes none of the caller's calculation share (review RC7-4:
        # three alert bells waiting on the same plans used up a user's share, and opening a plan
        # was refused with "You already have calculations running").
        _release_connection()
        event.wait(WAIT_SECONDS)
        hit = _lookup(key)
        if hit is not None:
            stats["shared"] += 1
            return plain_copy(hit)
        # The leader failed or is slow: compute it here, as any other calculation.
    try:
        with _admitted():
            return _miss(key, inputs, grain, whatif, interval_date, leader, event)
    except TooMany:
        if leader:   # let anyone waiting on this key compute it themselves
            with _lock:
                _inflight.pop(key, None)
            event.set()
        raise


def _miss(key: str, inputs: engine.PlanInputs, grain: str, whatif: dict | None, interval_date: str | None,
          leader: bool, event: threading.Event) -> dict:
    stats["misses"] += 1
    try:
        result = _run(inputs, grain, whatif, interval_date)
        _put(key, plain_copy(result))
        return result
    finally:
        if leader:
            with _lock:
                _inflight.pop(key, None)
            event.set()


def _get(key: str) -> dict | None:
    """Caller holds _lock."""
    entry = _store.get(key)
    if entry is None:
        return None
    _store.move_to_end(key)
    stats["hits"] += 1
    return entry[0]


def _lookup(key: str) -> dict | None:
    with _lock:
        return _get(key)


def _put(key: str, result: dict) -> None:
    global _bytes
    size = _size(result)
    if size > MAX_BYTES:
        return
    with _lock:
        old = _store.pop(key, None)
        if old is not None:
            _bytes -= old[1]
        _store[key] = (result, size)
        _bytes += size
        while _bytes > MAX_BYTES and _store:
            _bytes -= _store.popitem(last=False)[1][1]


def clear() -> None:
    global _bytes
    with _lock:
        _store.clear()
        _bytes = 0
        for k in stats:
            stats[k] = 0
