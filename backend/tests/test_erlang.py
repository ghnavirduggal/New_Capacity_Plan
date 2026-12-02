import math

import pytest

from app.erlang import (
    average_speed_of_answer,
    erlang_c,
    required_agents,
    service_level,
    traffic_intensity,
)


def erlang_c_direct(n: int, a: float) -> float:
    """Textbook closed form, used as an independent oracle."""
    top = a**n / math.factorial(n) * n / (n - a)
    bottom = sum(a**k / math.factorial(k) for k in range(n)) + top
    return top / bottom


@pytest.mark.parametrize("n,a", [(11, 10.0), (13, 10.0), (5, 2.5), (30, 25.3), (60, 50.0)])
def test_erlang_c_matches_closed_form(n, a):
    assert erlang_c(n, a) == pytest.approx(erlang_c_direct(n, a), rel=1e-9)


def test_traffic_intensity():
    assert traffic_intensity(100, 180, 1800) == pytest.approx(10.0)


def test_unstable_queue():
    assert erlang_c(10, 10.0) == 1.0
    assert service_level(10, 10.0, 180, 20) == 0.0
    assert math.isinf(average_speed_of_answer(9, 10.0, 180))


def test_required_agents_classic_example():
    # 100 calls / 30 min, AHT 180s => 10 Erlangs; 80/20 needs 14 agents.
    r = required_agents(100, 180, 1800, sl_target=0.8, sl_seconds=20)
    assert r.agents == 14
    assert r.service_level >= 0.8
    assert service_level(13, 10.0, 180, 20) < 0.8
    assert r.occupancy == pytest.approx(10 / 14)


def test_occupancy_cap_adds_agents():
    no_cap = required_agents(1000, 300, 1800, 0.8, 20, max_occupancy=1.0)
    capped = required_agents(1000, 300, 1800, 0.8, 20, max_occupancy=0.85)
    assert capped.agents >= no_cap.agents
    assert capped.occupancy <= 0.85


def test_zero_calls():
    r = required_agents(0, 300, 1800, 0.8, 20)
    assert r.agents == 0 and r.service_level == 1.0


@pytest.mark.parametrize("kwargs", [{"sl_target": 1.0}, {"sl_target": 0}, {"max_occupancy": 0}, {"sl_seconds": -1}])
def test_invalid_inputs(kwargs):
    base = dict(calls=10, aht_seconds=300, interval_seconds=1800, sl_target=0.8, sl_seconds=20)
    base.update(kwargs)
    with pytest.raises(ValueError):
        required_agents(**base)
