"""RC-3: the speed-ups must not change a single calculated number.

Every optimised path is compared with the original code on randomised plans, at every
grain, with and without a what-if: structure and text must match exactly, numbers within one
rounding step (see _same). Plus a performance budget for a 5,000-agent, 156-week plan.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import time

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute

TODAY = dt.date(2030, 1, 1)
START = dt.date(2029, 11, 5)          # a Monday before "today": past and future weeks


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: TODAY)


def _d(base: dt.date, days: int) -> str:
    return (base + dt.timedelta(days=days)).isoformat()


def synthetic(n: int, weeks: int, seed: int, *, ptype: str = "FTE Demand Based", channel: str = "Back Office",
              settings: dict | None = None, overrides: dict | None = None, start: dt.date = START) -> PlanInputs:
    """A plan with every kind of roster row the supply model distinguishes."""
    rnd = random.Random(seed)
    roster = []
    for i in range(n):
        kind = rnd.random()
        row: dict = {"brid": f"E{i}", "role": "Agent", "ftpt_status": "PT" if i % 5 == 0 else "FT"}
        if kind < 0.05:
            row["role"] = rnd.choice(["Team Leader", "Supervisor", "TL"])
        elif kind < 0.10:
            row["role"] = "SME"
        if i % 7 == 0:
            row["ftpt_hours"] = rnd.choice([16, 30, 45, 0])
        ph = rnd.random()
        if ph < 0.5:     # long-serving agent
            row["production_start"] = _d(start, -rnd.randint(30, 2000))
            row["hire_date"] = _d(start, -rnd.randint(2000, 2100))
        elif ph < 0.75:  # ramping up during the plan
            t = rnd.randint(-40, weeks * 7)
            row.update(training_start=_d(start, t), training_end=_d(start, t + 20), nesting_start=_d(start, t + 21),
                       nesting_end=_d(start, t + 34), production_start=_d(start, t + 35))
            if rnd.random() < 0.3:
                row.update(nesting_start="", nesting_end="")     # gap between training and production
        elif ph < 0.85:  # dates from its class
            row["class_ref"] = f"C{rnd.randint(0, 3)}"
        elif ph < 0.9:   # no dates at all
            pass
        else:            # production start only, inside the plan
            row["production_start"] = _d(start, rnd.randint(0, weeks * 7))
        if rnd.random() < 0.08:
            row["terminate_date"] = _d(start, rnd.randint(-10, weeks * 7 + 10))
        if rnd.random() < 0.03:
            row["current_status"] = "Resigned"
        if rnd.random() < 0.05:
            loa = rnd.randint(0, weeks * 7)
            row["loa_date"] = _d(start, loa)
            if rnd.random() < 0.7:
                row["back_from_loa_date"] = _d(start, loa + rnd.randint(1, 60))
        roster.append(row)
    classes = [{"class_reference": f"C{k}", "grads_needed": 10 + k, "training_start": _d(start, 14 * k), "training_weeks": 3,
                "nesting_weeks": 2, "status": "confirmed"} for k in range(5)]
    demand = [{"date": _d(start, i), "productive_fte": 50 + (i % 9), "total_fte": 70 + (i % 9), "_grain": "day"}
              for i in range(weeks * 7)]
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "planned_attrition_annual_pct": 18.0, "sda_weeks": 3,
         "sda_productivity_pct": [60, 80, 90], "nesting_productivity_pct": [50, 70], **(settings or {})}
    plan = {"plan_type": ptype, "start_week": start.isoformat(), "end_week": (start + dt.timedelta(weeks=weeks - 1)).isoformat(),
            "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail", "id": seed}
    return PlanInputs(plan=plan, settings_for=lambda d: s, roster=roster, classes=classes, demand_rows=demand,
                      holidays={start + dt.timedelta(days=24)}, overrides=overrides or {})


def _dump(res) -> str:
    return json.dumps(res, sort_keys=True, default=str)


def _reference(monkeypatch, inputs, grain, whatif=None):
    monkeypatch.setattr(engine, "USE_REFERENCE_ROSTER_LOOP", True)
    try:
        return _dump(compute(inputs, grain=grain, whatif=whatif))
    finally:
        monkeypatch.setattr(engine, "USE_REFERENCE_ROSTER_LOOP", False)


CASES = [
    dict(n=300, weeks=20, seed=1),
    dict(n=300, weeks=20, seed=2, settings={"sda_weeks": 0}),
    dict(n=250, weeks=30, seed=3, overrides={"hc": {"Planned/Tactical HC (#)": {"2030-01-14": 400.0}},
                                              "attr": {"Planned Attrition %": {"2030-02-04": 2.5},
                                                       "Planned Attrition HC (#)": {"2030-03-04": 6.0}},
                                              "fw": {"Overtime Hours (#)": {"2030-01-21": 120.0}}}),
    dict(n=200, weeks=12, seed=4, start=dt.date(2030, 3, 4)),           # plan starting in the future
    dict(n=200, weeks=16, seed=5, ptype="FTE Based", channel="Voice"),
    # Not tenure bands: those plans always run the reference loop itself (B21-3; test_round12_survival.py).
]


def _same(a, b, path="") -> list[str]:
    """Differences between two results: structure and text must match exactly; numbers may
    differ by one rounding step (0.01). The fast loop adds agents with identical details as
    one group (FTE x count) instead of one by one, which can change the last binary digit of
    a sum and so tip a figure on a .xx5 boundary (performance pass; 16 of ~10^5 cells here)."""
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            return [f"{path}: keys {sorted(set(a) ^ set(b))[:5]}"]
        return [d for k in a for d in _same(a[k], b[k], f"{path}/{k}")]
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f"{path}: length {len(a)} vs {len(b)}"]
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in _same(x, y, f"{path}[{i}]")]
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return [] if abs(a - b) <= 0.0100001 else [f"{path}: {a} vs {b}"]
    return [] if a == b else [f"{path}: {a!r} vs {b!r}"]


@pytest.mark.parametrize("case", CASES, ids=[f"plan{c['seed']}" for c in CASES])
@pytest.mark.parametrize("grain", ["week", "month", "day"])
def test_fast_roster_supply_matches_the_reference_loop(monkeypatch, case, grain):
    inputs = synthetic(**case)
    fast_runs = []
    real = engine._roster_flat
    monkeypatch.setattr(engine, "_roster_flat", lambda *a, **k: fast_runs.append(1) or real(*a, **k))
    for whatif in (None, {"attr_delta": 0.5, "vol_delta": 10}):
        ref = json.loads(_reference(monkeypatch, inputs, grain, whatif))
        assert not fast_runs             # the reference run really is the other loop
        fast = json.loads(_dump(compute(inputs, grain=grain, whatif=whatif)))
        assert fast_runs                 # and this one the fast loop, or the test compares code with itself
        fast_runs.clear()
        diffs = _same(ref, fast)
        assert not diffs, diffs[:5]


def test_interval_view_is_byte_identical(monkeypatch):
    inputs = synthetic(n=120, weeks=6, seed=7, channel="Voice", ptype="Volume Based")
    ref = _reference(monkeypatch, inputs, "interval")
    assert _dump(compute(inputs, grain="interval")) == ref


def _cacheable(inputs: PlanInputs, tag: str = "v1") -> PlanInputs:
    inputs.settings_fp = f"test-settings-{tag}"
    return inputs


def test_cached_compute_returns_the_same_result_and_never_a_stale_one():
    from app.calc import cache

    cache.clear()
    inputs = _cacheable(synthetic(n=200, weeks=12, seed=21))
    ref = _dump(compute(inputs, grain="week"))
    first = cache.cached_compute(inputs, "week")
    assert _dump(first) == ref and cache.stats["misses"] == 1
    first["upper"][0]["metric"] = "changed by the caller"        # callers get their own copy
    again = cache.cached_compute(inputs, "week")
    assert _dump(again) == ref and cache.stats["hits"] == 1
    # Any change to the inputs is a different key: a roster edit, a typed override,
    # settings, the what-if, the grain.
    inputs.roster[0]["production_start"] = "2030-02-04"
    assert _dump(cache.cached_compute(inputs, "week")) == _dump(compute(inputs, grain="week"))
    inputs.overrides = {"fw": {"Overtime Hours (#)": {"2029-11-12": 40.0}}}
    assert _dump(cache.cached_compute(inputs, "week")) == _dump(compute(inputs, grain="week"))
    assert _dump(cache.cached_compute(inputs, "week", whatif={"vol_delta": 5})) == _dump(compute(inputs, "week", whatif={"vol_delta": 5}))
    assert _dump(cache.cached_compute(inputs, "month")) == _dump(compute(inputs, grain="month"))
    inputs.settings_fp = "test-settings-v2"
    cache.cached_compute(inputs, "week")
    assert cache.stats["hits"] == 1 and cache.stats["misses"] == 6
    # Cost settings: cached only with an identity, keyed on it.
    from app.calc.cost import CostConfig, make_resolver

    inputs.cost = CostConfig(make_resolver({}, ["global"]), as_of=TODAY)
    assert cache.fingerprint(inputs) is None
    inputs.cost = CostConfig(make_resolver({}, ["global"]), as_of=TODAY, fp="cost-v1")
    fp1 = cache.fingerprint(inputs)
    inputs.cost = CostConfig(make_resolver({}, ["global"]), as_of=TODAY, fp="cost-v2")
    assert fp1 and cache.fingerprint(inputs) != fp1
    inputs.cost = None
    # Without a settings identity (a hand-built resolver) nothing is cached.
    inputs.settings_fp = None
    cache.cached_compute(inputs, "week")
    assert cache.stats["uncached"] == 1
    cache.clear()


@pytest.mark.parametrize("ptype,channel", [("FTE Demand Based", "Back Office"), ("Volume Based", "Voice"), ("FTE Based", "Voice")])
def test_a_zero_volume_what_if_is_the_plan_itself(ptype, channel):
    """The risk band reuses the plan's own result for P50 (multiplier exactly 1)."""
    inputs = synthetic(n=150, weeks=10, seed=31, ptype=ptype, channel=channel)
    assert _dump(compute(inputs, "week", whatif={"vol_delta": 0.0})) == _dump(compute(inputs, "week"))


@pytest.mark.perf
def test_compute_budget_for_a_5000_agent_156_week_plan():
    """Before RC-3: ~5 s per compute on this plan (and drift/PDF ran 11-13 of them).
    Budget: under 2.5 s (measured ~1 s), generous for slower CI machines."""
    inputs = synthetic(n=5000, weeks=156, seed=11, settings={"sda_weeks": 0})
    compute(inputs, grain="week")          # warm-up (imports, settings cache)
    t = time.perf_counter()
    compute(inputs, grain="week")
    took = time.perf_counter() - t
    assert took < 2.5, f"compute(week) took {took:.2f}s"


def test_answers_kept_within_a_calculation_match_fresh_ones():
    """``engine._once``: a kept answer equals one worked out afresh, and belongs to one calculation."""
    import datetime as dt

    from app.calc import engine

    mon = TODAY - dt.timedelta(days=TODAY.weekday())
    week = [mon + dt.timedelta(days=i) for i in range(7)]
    plan = {"plan_type": "Volume Based", "channel": "Voice, Back Office", "start_week": mon.isoformat(), "end_week": mon.isoformat()}

    def ctx(typed, **whatif):
        return engine.Ctx(engine.PlanInputs(
            plan=plan, settings_for=lambda _d: {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.2, "bo_workdays_per_week": 6},
            overrides={"fw": {"Planned Shrinkage %": typed}}), whatif)

    def answers(c):
        return [(c.shrink(d, ch), c.week(d), c.settings(d), c.workdays(ch), c.vol_mult(d), c.override("fw", "Planned Shrinkage %", mon))
                for d in week for ch in (None, "Voice", "Back Office")]
    one = ctx({})
    first = answers(one)
    assert answers(one) == first == answers(ctx({}))
    assert one.shrink(mon, "Voice") == 0.3 and one.shrink(mon, "Back Office") == 0.2      # per channel
    assert len(one.workdays("Voice")) == 5 and len(one.workdays("Back Office")) == 6
    assert ctx({mon.isoformat(): 10}).shrink(mon, "Voice") == 0.1                         # another plan's typed week
    assert ctx({}, vol_delta=10).vol_mult(mon) == 1.1 and one.vol_mult(mon) == 1.0        # another what-if


def test_plain_copy_shares_nothing_that_can_change():
    from app.calc.util import plain_copy

    x = {"a": [1, {"b": [2, None, "t"]}], "c": {"d": 1.5}, "e": (1, [3])}
    y = plain_copy(x)
    assert y == x
    y["a"][1]["b"].append(9)
    y["c"]["d"] = 0
    y["e"][1].append(4)
    assert x == {"a": [1, {"b": [2, None, "t"]}], "c": {"d": 1.5}, "e": (1, [3])}
