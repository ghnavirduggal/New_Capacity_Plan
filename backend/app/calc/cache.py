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
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import threading
from collections import OrderedDict
from typing import Any

from . import engine

MAX_ENTRIES = 48
_lock = threading.Lock()
_store: OrderedDict[str, dict] = OrderedDict()
stats = {"hits": 0, "misses": 0, "uncached": 0}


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
        return engine.compute(inputs, grain=grain, whatif=whatif, interval_date=interval_date)
    key = hashlib.sha256(json.dumps([fp, grain, whatif or None, interval_date, engine.TODAY().isoformat()],
                                    sort_keys=True, default=str).encode()).hexdigest()
    with _lock:
        hit = _store.get(key)
        if hit is not None:
            _store.move_to_end(key)
            stats["hits"] += 1
    if hit is not None:
        return copy.deepcopy(hit)
    stats["misses"] += 1
    result = engine.compute(inputs, grain=grain, whatif=whatif, interval_date=interval_date)
    with _lock:
        _store[key] = copy.deepcopy(result)
        _store.move_to_end(key)
        while len(_store) > MAX_ENTRIES:
            _store.popitem(last=False)
    return result


def clear() -> None:
    with _lock:
        _store.clear()
        for k in stats:
            stats[k] = 0
