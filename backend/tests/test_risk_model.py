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
