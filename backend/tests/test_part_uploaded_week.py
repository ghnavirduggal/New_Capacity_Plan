"""Spec 0006: a past week whose actuals were uploaded for some days only."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.test_past_on_actuals import W1, _run, _shr, _today  # noqa: F401  (autouse fixture)

NEED = "FTE Required @ Actual Volume"


def _days(items, days=range(5), sut=360):
    return [{"date": (W1 + dt.timedelta(days=i)).isoformat(), "items": items, "sut_sec": sut} for i in days]


def _both(actual, grain="week"):
    return _run(_days(448), actual, [_shr(W1, 20)], grain)


def test_missing_days_are_as_planned_and_marked():
    """448 items x 360 s / 80 % = 56 h a day; 512 x 400 s = 71.11 h. Three actual days and two
    planned: 325.33 h / 40 / (1 - 20 %) = 10.17 FTE. It was 6.67, as if two days had no work."""
    up, planned = _both(_days(512, range(3), 400))
    assert up[NEED][W1.isoformat()] == pytest.approx(10.17, abs=0.01)
    assert planned[W1.isoformat()] == ["volume on some days"]


def test_a_day_uploaded_as_zero_is_an_actual():
    up, planned = _both(_days(512, range(3), 400) + _days(0, range(3, 5)))
    assert up[NEED][W1.isoformat()] == pytest.approx(6.67, abs=0.01)
    assert W1.isoformat() not in planned


def test_a_whole_week_is_not_marked():
    assert W1.isoformat() not in _both(_days(512))[1]


def test_the_day_view_names_only_the_planned_days():
    _up, planned = _both(_days(512, range(3), 400), "day")
    day = lambda i: planned.get((W1 + dt.timedelta(days=i)).isoformat(), [])  # noqa: E731
    assert [day(i) for i in range(5)] == [[], [], [], ["volume"], ["volume"]]
