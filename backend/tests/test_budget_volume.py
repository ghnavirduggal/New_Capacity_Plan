"""RB7-8: the requirement at budget is budget volume x budget AHT (Help: "the requirement at the
budget volume and AHT"), not forecast volume at the budget AHT. Weeks with no budget volume
keep the forecast volume at the budget AHT; multi-channel plans size each channel's budget
with that channel's own workload."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute

iso = dt.date.isoformat
MON = dt.date(2030, 1, 7)
W = [MON + dt.timedelta(weeks=i) for i in range(2)]
ST = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "daily_volume_sizing": "linear",
      "occupancy_cap_voice": 0.85, "util_bo": 0.85}


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _plan(channel="Voice"):
    return {"plan_type": "Volume Based", "start_week": iso(W[0]), "end_week": iso(W[-1]), "channel": channel,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


ROSTER = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(20)]


def _upper(res, metric):
    return next(r for r in res["upper"] if r["metric"] == metric)


def _run(budget, ts=None, channel="Voice"):
    ts = ts if ts is not None else {"voice_forecast": [{"week": iso(w), "volume": 5000, "aht_sec": 300, "_grain": "week"} for w in W]}
    return compute(PlanInputs(plan=_plan(channel), settings_for=lambda d: ST, timeseries=ts,
                              budget_rows=budget, roster=ROSTER))


def _fte(vol, aht):
    return vol * aht / 3600 / 0.85 / 0.7 / 40


def test_budget_volume_sets_the_budget_requirement():
    b = [{"week": iso(w), "budget_volume": 10000, "budget_aht_sec": 300, "budget_headcount": 40} for w in W]
    res = _run(b)
    got = _upper(res, "FTE Over/Under vs Budgeted")[iso(W[0])]
    assert got == pytest.approx(20 - _fte(10000, 300), abs=0.01)        # -15.01 (was +2.49)
    # The forecast requirement itself is unchanged.
    assert _upper(res, "FTE Required @ Forecast Volume")[iso(W[0])] == pytest.approx(_fte(5000, 300), abs=0.01)


def test_budget_volume_and_aht_both_count():
    b = [{"week": iso(w), "budget_volume": 2500, "budget_aht_sec": 600} for w in W]
    got = _upper(_run(b), "FTE Over/Under vs Budgeted")[iso(W[0])]
    assert got == pytest.approx(20 - _fte(2500, 600), abs=0.01)


def test_no_budget_volume_keeps_forecast_volume_at_budget_aht():
    b = [{"week": iso(w), "budget_aht_sec": 600} for w in W]
    got = _upper(_run(b), "FTE Over/Under vs Budgeted")[iso(W[0])]
    assert got == pytest.approx(20 - _fte(5000, 600), abs=0.01)


def test_budget_week_with_no_forecast_is_sized_linearly():
    b = [{"week": iso(w), "budget_volume": 10000, "budget_aht_sec": 300} for w in W]
    res = _run(b, ts={})
    got = _upper(res, "FTE Over/Under vs Budgeted")[iso(W[0])]
    assert got == pytest.approx(20 - _fte(10000, 300), abs=0.01)


def test_blended_plan_sizes_each_channels_budget_volume():
    ts = {"voice_forecast": [{"week": iso(w), "volume": 5000, "aht_sec": 300, "_grain": "week"} for w in W],
          "bo_forecast": [{"week": iso(w), "items": 1000, "sut_sec": 600, "_grain": "week"} for w in W]}
    b = ([{"week": iso(w), "budget_volume": 10000, "budget_aht_sec": 300, "_channel": "Voice"} for w in W]
         + [{"week": iso(w), "budget_volume": 1000, "budget_sut_sec": 600, "_channel": "Back Office"} for w in W])
    res = _run(b, ts=ts, channel="Voice, Back Office")
    supply = _upper(res, "Projected Supply HC")[iso(W[0])]
    got = _upper(res, "FTE Over/Under vs Budgeted")[iso(W[0])]
    assert got == pytest.approx(supply - _fte(10000, 300) - _fte(1000, 600), abs=0.02)
