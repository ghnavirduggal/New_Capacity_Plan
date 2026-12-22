"""RB8-2: Monte Carlo and the Risk Band use one demand model (lognormal, median 1), and
Monte Carlo reads a queue-sized plan's requirement from the plan recalculated at several
demand levels instead of scaling it in proportion. For a 6-agent Voice queue the old
proportional method said P(covered) = 0.80 where the recalculated plan gives about 0.95."""

from __future__ import annotations

import datetime as dt
import math

import pytest

from app.calc.engine import compute
from app.routers import planning
from tests.test_engine import W0, inputs, iso, plan, row  # noqa: F401 - fixed_today is autouse there
from tests.test_engine import fixed_today  # noqa: F401

M = "FTE Required @ Forecast Volume"


def voice(vol: float):
    rows = [{"date": iso(W0 + dt.timedelta(days=d)), "interval": f"{h:02d}:{m:02d}", "volume": vol, "aht_sec": 300,
             "_grain": "interval"} for d in range(5) for h in range(8, 18) for m in (0, 30)]
    return inputs(plan("Volume Based", weeks=1, channel="Voice"), timeseries={"voice_forecast": rows})


def back_office():
    rows = [{"week": iso(W0), "volume": 5000, "aht_sec": 600, "_grain": "week"}]
    return inputs(plan("Volume Based", weeks=1, channel="Back Office"), timeseries={"bo_forecast": rows})


def test_one_demand_model_and_p50_is_the_plan():
    assert planning.demand_multiplier(0.5, 0.2) == 1.0
    assert planning.demand_multiplier(0.9, 0.1) == pytest.approx(math.exp(1.28155 * math.sqrt(math.log(1.01))), rel=1e-4)


def test_small_queue_is_recalculated_and_matches_the_risk_band():
    inp = voice(20)
    res = planning.plan_coverage(inp, 0.2, 4000, 1)
    assert res["requirement_model"] == "recalculated"
    assert res["supply"] == 0.0 and res["coverage_prob"] == 0.0            # no roster: never covered
    m90 = planning.demand_multiplier(0.9, 0.2)
    band_p90 = row(compute(inp, "week", whatif={"vol_delta": (m90 - 1) * 100}), "upper", M)[iso(W0)]
    assert res["required_p90"] == pytest.approx(band_p90, abs=1.0)      # within one agent step


def test_small_queue_coverage_is_no_longer_understated():
    inp = voice(20)
    req = {iso(W0): row(compute(inp, "week"), "upper", M)[iso(W0)]}
    sup = {iso(W0): 12.5}
    curve = planning.requirement_curve(inp, req, 0.2, list(req))
    assert curve is not None
    curve = planning.refine_curve(inp, req, sup, curve, list(req))
    recalculated = planning.coverage_simulation(req, sup, 0.2, 4000, 1, W0, curve)
    proportional = planning.coverage_simulation(req, sup, 0.2, 4000, 1, W0)
    assert recalculated["coverage_prob"] >= 0.9 > proportional["coverage_prob"]


def test_linear_plan_keeps_the_proportional_method():
    inp = back_office()
    res = planning.plan_coverage(inp, 0.2, 4000, 1)
    assert res["requirement_model"] == "proportional"
    req = {iso(W0): row(compute(inp, "week"), "upper", M)[iso(W0)]}
    assert planning.requirement_curve(inp, req, 0.2, list(req)) is None


def test_curve_helpers():
    ms, vals = [0.8, 1.0, 1.2], [8.0, 10.0, 11.0]
    assert planning._curve_value(ms, vals, 1.1) == pytest.approx(10.5)
    assert planning._curve_value(ms, vals, 1.5) == pytest.approx(11.0 * 1.5 / 1.2)   # proportional beyond the ends
    assert planning._curve_limit(ms, vals, 10.5) == pytest.approx(1.1)
    assert planning._curve_limit(ms, vals, 4.0) == pytest.approx(0.4)
    assert planning._curve_limit(ms, vals, 12.0) == pytest.approx(1.2 * 12 / 11)


def test_monte_carlo_p50_is_exactly_the_plan_and_recalculates_little(monkeypatch):
    """RC9-4: a cold run made 15 full recalculations (2-11 s) and its P50 tile, a sample
    quantile, was ~0.3 % off the plan. P50 is now the plan; at most 10 recalculations."""
    inp = voice(20)
    calls = []
    real = planning.compute
    monkeypatch.setattr(planning, "compute", lambda *a, **k: calls.append(k.get("whatif")) or real(*a, **k))
    res = planning.plan_coverage(inp, 0.2, 2000, 1)
    assert res["required_p50"] == res["required_peak_base"]
    assert len(calls) <= 10, len(calls)


def test_coverage_bisects_on_every_week_not_one_guess():
    """RB9-1: the bisection followed the week that looked binding on straight lines. Two weeks
    whose Erlang steps fall in different places: the headline matches a dense grid."""
    def two_weeks(vols):
        rows = [{"date": iso(W0 + dt.timedelta(weeks=k, days=d)), "interval": f"{h:02d}:{m:02d}", "volume": v,
                 "aht_sec": 300, "_grain": "interval"}
                for k, v in enumerate(vols) for d in range(5) for h in range(8, 18) for m in (0, 30)]
        return inputs(plan("Volume Based", weeks=2, channel="Voice"), timeseries={"voice_forecast": rows})
    inp = two_weeks([20, 22])
    base = compute(inp, "week")
    req = {k: v for k, v in row(base, "upper", M).items() if k != "metric"}
    sup = {w: v * 1.12 for w, v in req.items()}                     # 12 % above each week's need
    weeks = list(req)
    curve = planning.requirement_curve(inp, req, 0.15, weeks)
    curve = planning.refine_curve(inp, req, sup, curve, weeks, cv=0.15)
    got = planning.coverage_simulation(req, sup, 0.15, 4000, 1, W0, curve)["coverage_prob"]
    dense = [(m, {k: v for k, v in row(compute(inp, "week", whatif={"vol_delta": (m - 1) * 100}), "upper", M).items()
                  if k != "metric"}) for m in [1 + i * 0.01 for i in range(-20, 41)]]
    want = planning.coverage_simulation(req, sup, 0.15, 4000, 1, W0, dense)["coverage_prob"]
    assert got == pytest.approx(want, abs=0.03)


def test_per_week_coverage_matches_a_dense_grid():
    """RB10-3 (decision: a few extra recalculations): with four curve points each week's
    coverage was read off a straight line across a whole Erlang step (0.59 where the truth was
    0.89). Every week now matches a dense grid closely."""
    vols = [20, 21, 22, 23]
    rows = [{"date": iso(W0 + dt.timedelta(weeks=k, days=d)), "interval": f"{h:02d}:{m:02d}", "volume": v,
             "aht_sec": 300, "_grain": "interval"}
            for k, v in enumerate(vols) for d in range(5) for h in range(8, 18) for m in (0, 30)]
    inp = inputs(plan("Volume Based", weeks=4, channel="Voice"), timeseries={"voice_forecast": rows})
    base = compute(inp, "week")
    req = {k: v for k, v in row(base, "upper", M).items() if k != "metric"}
    sup = {w: v * 1.12 for w, v in req.items()}
    weeks = list(req)
    curve = planning.requirement_curve(inp, req, 0.15, weeks)
    curve = planning.refine_curve(inp, req, sup, curve, weeks, cv=0.15)
    got = planning.coverage_simulation(req, sup, 0.15, 4000, 1, W0, curve)["coverage_by_week"]
    dense = [(m, {k: v for k, v in row(compute(inp, "week", whatif={"vol_delta": (m - 1) * 100}), "upper", M).items()
                  if k != "metric"}) for m in [1 + i * 0.005 for i in range(-40, 81)]]
    want = planning.coverage_simulation(req, sup, 0.15, 4000, 1, W0, dense)["coverage_by_week"]
    assert got and len(got) == len(want) == 4
    for g, w in zip(got, want):
        assert g["week"] == w["week"]
        assert g["coverage_prob"] == pytest.approx(w["coverage_prob"], abs=0.05), (g, w)
