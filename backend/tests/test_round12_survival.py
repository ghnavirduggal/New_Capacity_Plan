"""Round 12: a 100 % attrition week (RB12-10), production pay speed (RC12-5) and nesting
weeks of 0 (RB12-8)."""

from __future__ import annotations

import ast
import datetime as dt
import random
import time
from pathlib import Path

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.calc.supply_model import class_phase_defaults
from app.routers import planning

MON = dt.date(2030, 1, 7)
APP = Path(__file__).resolve().parents[1] / "app"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def W(i: int) -> dt.date:
    return MON + dt.timedelta(weeks=i)


def iso(d: dt.date) -> str:
    return d.isoformat()


def plan(weeks=8):
    return {"plan_type": "FTE Demand Based", "start_week": iso(MON), "end_week": iso(W(weeks - 1)),
            "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def inputs(settings=None, weeks=8, **kw):
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8, **(settings or {})}
    return PlanInputs(plan=plan(weeks), settings_for=lambda d: s,
                      demand_rows=[{"week": iso(W(i)), "productive_fte": 5} for i in range(weeks)], **kw)


def hc_row(res):
    r = next(x for x in res["tables"]["hc"] if x["metric"] == "Planned/Tactical HC (#)")
    return [round(r.get(iso(W(i))) or 0.0, 4) for i in range(8)]


ROSTER = [{"name": f"A{i}", "role": "Agent"} for i in range(5)]
# A class of 10 starting in week 1: 2 training weeks, no nesting -> production from week 3.
CLASS = {"class_reference": "C1", "training_start": iso(W(1)), "training_weeks": 2, "nesting_weeks": 0, "grads_needed": 10}
LEAVERS_W1 = {"attr": {"Planned Attrition HC (#)": {iso(W(1)): 20}}}


# ---------------------------------------------------------------------------- RB12-10
def test_full_attrition_week_keeps_a_class_that_graduates_later():
    # 5 in production; 20 leavers typed in week 1 -> the 5 leave (capped, warned). The class
    # was in training then, so all 10 reach production in week 3 (was 0 for the rest of the plan).
    res = compute(inputs(roster=ROSTER, classes=[CLASS], overrides=LEAVERS_W1))
    assert hc_row(res) == [5, 0, 0, 10, 10, 10, 10, 10]
    assert any("only 5.0 people" in w and "not affected" in w for w in res["meta"]["warnings"])


def test_full_attrition_week_keeps_a_typed_tactical_hc():
    ov = {**LEAVERS_W1, "hc": {"Planned/Tactical HC (#)": {iso(W(5)): 30}}}
    assert hc_row(compute(inputs(roster=ROSTER, classes=[CLASS], overrides=ov))) == [5, 0, 0, 10, 10, 30, 30, 30]


def test_leavers_equal_to_the_headcount_are_warned():
    res = compute(inputs(roster=ROSTER, classes=[CLASS], overrides={"attr": {"Planned Attrition HC (#)": {iso(W(1)): 5}}}))
    assert hc_row(res) == [5, 0, 0, 10, 10, 10, 10, 10]
    assert any("all 5.0 people in production then leave" in w for w in res["meta"]["warnings"])


def test_full_attrition_week_keeps_a_later_roster_joiner():
    joiner = {"name": "J", "role": "Agent", "training_start": iso(W(2)), "training_end": iso(W(4) - dt.timedelta(days=1)),
              "production_start": iso(W(4))}
    res = compute(inputs(roster=ROSTER + [joiner], overrides={"attr": {"Planned Attrition %": {iso(W(1)): 100}}}))
    assert hc_row(res) == [5, 0, 0, 0, 1, 1, 1, 1]


@pytest.mark.parametrize("start_week", [0, 1])
def test_full_attrition_week_in_tenure_mode(start_week):
    bands = [{"from_months": 0, "to_months": None, "rate_pct": 1, "basis": "weekly"}]
    cls = {**CLASS, "training_start": iso(W(start_week))}
    res = compute(inputs({"tenure_attrition_bands": bands}, roster=ROSTER, classes=[cls],
                         overrides={"attr": {"Planned Attrition %": {iso(W(1)): 100}}}))
    hc = hc_row(res)
    prod = start_week + 2
    assert hc[1] == 0 and hc[prod] == pytest.approx(10) and all(v > 9 for v in hc[prod:])


def test_survival_property_class_production_is_the_product_over_its_own_weeks():
    """The RB-7 invariant with 0 % and 100 % weeks: a class's production in week k is its size
    times the survival over the weeks after its own production start, nothing earlier."""
    rnd = random.Random(12)
    for _ in range(25):
        rates = [rnd.choice([0.0, 0.0, 5.0, 20.0, 100.0]) for _ in range(8)]
        ov = {"attr": {"Planned Attrition %": {iso(W(i)): r for i, r in enumerate(rates)}}}
        res = compute(inputs(classes=[CLASS], overrides=ov))
        prod = next(x for x in res["tables"]["hc"] if x["metric"] == "Planned/Tactical HC (#)")
        for k in range(3, 8):
            expect = 10.0
            for j in range(4, k + 1):        # weeks after the production start (week 3)
                expect *= 1 - rates[j] / 100.0
            assert prod[iso(W(k))] == pytest.approx(expect, abs=0.006), (rates, k)   # grid values are rounded


def test_survival_between_helper():
    a = engine.survival_step((1.0, 0), 0.5)          # 0.5
    z = engine.survival_step(a, 0.0)                 # a 100 % week
    b = engine.survival_step(z, 0.8)                 # 0.4 of what was there after it
    assert engine.survival_between(None, a) == 0.5
    assert engine.survival_between(a, z) == 0.0 and engine.survival_between(None, b) == 0.0
    assert engine.survival_between(z, b) == pytest.approx(0.8)


# ---------------------------------------------------------------------------- RC12-5 + RB12-8 (hiring side)
def _reference_paid(hc, start, prod, week):
    """The round-11 production pay: rescan every plan week (the definition)."""
    k = hc["throughput"](start)
    for wj in hc["wk_dates"]:
        if prod < wj <= week:
            k *= 1 - hc["attr_by_week"][wj.isoformat()]
    limits = hc["limits"]
    prod_d = limits.start_date(start) + dt.timedelta(weeks=hc["lead"])
    return k * sum(1 for i in range(7) if week + dt.timedelta(days=i) >= prod_d) / 7.0


def test_paid_and_keep_match_the_reference_product_with_zero_and_full_weeks():
    rnd = random.Random(5)
    weeks = 26
    rates = {iso(W(i)): rnd.choice([0, 2, 10, 100]) for i in range(weeks)}
    inp = inputs({"nesting_weeks": 1}, weeks=weeks, roster=ROSTER * 4,
                 overrides={"attr": {"Planned Attrition %": rates}})
    hc = planning._hiring_context(inp, None, no_buffer=True)
    wk = hc["wk_dates"]
    for s in wk[:10]:
        prod = s + dt.timedelta(weeks=hc["lead"])
        for w in wk:
            assert hc["paid"](s, prod, w) == pytest.approx(_reference_paid(hc, s, prod, w), abs=1e-12)


def test_paid_is_fast_on_a_three_year_plan():
    weeks = 156
    inp = inputs({"planned_attrition_annual_pct": 25}, weeks=weeks, roster=ROSTER * 8)
    hc = planning._hiring_context(inp, None, no_buffer=True)
    wk = hc["wk_dates"]
    t0 = time.perf_counter()
    for s in wk:
        prod = s + dt.timedelta(weeks=hc["lead"])
        for w in wk:
            if w >= prod:
                hc["paid"](s, prod, w)
    # Round 11: ~0.3 s here and cubic in the plan length (10 plans: seconds per optimiser run).
    assert time.perf_counter() - t0 < 1.0


def test_settings_nesting_of_zero_is_used_by_the_hiring_solvers():
    inp = inputs({"nesting_weeks": 0}, roster=ROSTER)
    hc = planning._hiring_context(inp, None, no_buffer=True)
    assert (hc["tw"], hc["nw"], hc["lead"]) == (4, 0, 4)
    assert class_phase_defaults({"nesting_weeks": 0}) == (4, 0)
    assert class_phase_defaults({"nesting_weeks": 3}) == (4, 3)
    assert class_phase_defaults({}) == (4, 0)


def test_throughput_of_zero_is_refused_by_the_settings_rules():
    assert engine.validate_general_settings({"throughput_train_pct": 0})
    assert engine.validate_general_settings({"throughput_nest_pct": 0})
    assert not engine.validate_general_settings({"throughput_train_pct": 0.5, "throughput_nest_pct": 100})


def test_no_zero_valid_setting_falls_back_with_or():
    """Guard (RB12-8): ``to_float(x.get("key")) or N`` turns a saved 0 into N. Refused for every
    setting whose rule allows 0."""
    zero_ok = {k for k, (lo, _hi, kind, _w) in engine.GENERAL_SETTING_RULES.items()
               if kind in ("num", "int") and isinstance(lo, (int, float)) and lo <= 0}
    bad = []
    for path in sorted(APP.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and len(node.values) == 2):
                continue
            left, right = node.values
            if not (isinstance(right, ast.Constant) and isinstance(right.value, (int, float)) and right.value):
                continue
            if not (isinstance(left, ast.Call) and getattr(left.func, "id", getattr(left.func, "attr", "")) == "to_float"
                    and left.args and isinstance(left.args[0], ast.Call) and getattr(left.args[0].func, "attr", "") == "get"
                    and left.args[0].args and isinstance(left.args[0].args[0], ast.Constant)):
                continue
            if left.args[0].args[0].value in zero_ok:
                bad.append(f"{path.relative_to(APP)}:{node.lineno} {left.args[0].args[0].value}")
    assert not bad, bad
