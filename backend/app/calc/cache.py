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
  start one within ``CALC_WAIT_SECONDS`` (default 60) gets ``Busy`` (HTTP 503, retry later).
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import threading
from collections import OrderedDict
from typing import Any

from . import engine

def _env_num(name: str, default: float, low: float) -> float:
    try:
        return max(low, float(os.environ.get(name, default)))
    except ValueError:
        return default


MAX_BYTES = int(_env_num("CALC_CACHE_MB", 256, 1) * 1024 * 1024)
CONCURRENCY = int(_env_num("CALC_CONCURRENCY", 2, 1))
WAIT_SECONDS = _env_num("CALC_WAIT_SECONDS", 60, 1)

_lock = threading.Lock()
_store: OrderedDict[str, tuple[dict, int]] = OrderedDict()  # key -> (result, approx bytes)
_bytes = 0
_inflight: dict[str, threading.Event] = {}
_slots = threading.BoundedSemaphore(CONCURRENCY)
stats = {"hits": 0, "misses": 0, "uncached": 0, "shared": 0, "busy": 0}


class Busy(Exception):
    """No calculation slot became free in time (mapped to HTTP 503 with Retry-After)."""


def _size(result: dict) -> int:
    # Python objects take roughly twice their JSON text; good enough for a budget.
    return 2 * len(json.dumps(result, default=str, separators=(",", ":")))


def _release_connection() -> None:
    from .. import db  # late import: the engine itself never touches the database

    db.release_request_connections()


def _run(inputs: engine.PlanInputs, grain: str, whatif: dict | None, interval_date: str | None) -> dict:
    _release_connection()
    if not _slots.acquire(timeout=WAIT_SECONDS):
        stats["busy"] += 1
        raise Busy()
    try:
        return engine.compute(inputs, grain=grain, whatif=whatif, interval_date=interval_date)
    finally:
        _slots.release()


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
        return copy.deepcopy(hit)
    if not leader:
        # Someone is computing this exact result: wait for it rather than repeat the work.
        _release_connection()
        event.wait(WAIT_SECONDS)
        hit = _lookup(key)
        if hit is not None:
            stats["shared"] += 1
            return copy.deepcopy(hit)
    stats["misses"] += 1
    try:
        result = _run(inputs, grain, whatif, interval_date)
        _put(key, copy.deepcopy(result))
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
