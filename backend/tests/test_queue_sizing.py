"""Regression tests for review RB5-6 (Projected Service Level was a staircase: fractional
agents were dropped) and RB5-7 (daily / weekly / monthly Voice and Chat volume was sized
with workload ÷ occupancy, which small queues cannot reach at their service target)."""

from __future__ import annotations

import datetime as dt
import math

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute, validate_queue_settings
from app.erlang import TooManyAgents, required_agents, service_level

MON = dt.date(2030, 1, 7)
W = MON.isoformat()


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _upper(res):
    return {r["metric"]: r.get(W) for r in res["upper"]}


def _roster(fte):
    n = int(fte)
    rows = [{"Employee ID": str(i), "Role": "Agent", "production_start": "2029-01-01"} for i in range(n)]
    if fte - n > 1e-9:
        rows.append({"Employee ID": "part", "Role": "Agent", "production_start": "2029-01-01", "weekly_hours": (fte - n) * 40})
    return rows


# ------------------------------------------------------------------ RB5-6

def _interval_rows():
    rows = []
    for d in range(5):
        day = MON + dt.timedelta(days=d)
        for h in range(8, 18):
            for m in (0, 30):
                rows.append({"date": day.isoformat(), "interval": f"{h:02d}:{m:02d}",
                             "volume": 60 + 40 * math.sin((h - 8) / 10 * math.pi), "aht_sec": 300, "_grain": "interval"})
    return rows


def _voice(fte, settings=None):
    p = {"plan_type": "Volume Based", "start_week": W, "end_week": W, "channel": "Voice", "ft_weekly_hours": 40,
         "business_area": "R"}
    s = {"shrinkage_pct": 0.25, **(settings or {})}
    return compute(PlanInputs(plan=p, settings_for=lambda d: s, timeseries={"voice_forecast": _interval_rows()},
                              roster=_roster(fte) if fte else []))


def test_projected_sl_moves_smoothly_with_supply():
    req = _upper(_voice(0))["FTE Required @ Forecast Volume"]
    grid = [req + d for d in (-1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5)]
    sl = [_upper(_voice(f))["Projected Service Level"] for f in grid]
    assert all(b > a for a, b in zip(sl, sl[1:])), sl                   # strictly increasing
    assert max(b - a for a, b in zip(sl, sl[1:])) < 4.0, sl             # no 9.5-point jump at the requirement
    # A 1-FTE surplus now shows a better SL than zero surplus (the floor showed the same).
    assert sl[5] - sl[3] > 2.0


def test_projected_sl_at_the_requirement_meets_the_target():
    req = _upper(_voice(0))["FTE Required @ Forecast Volume"]
    up = _upper(_voice(req + 0.005))
    assert up["Projected Service Level"] >= 80.0


def test_interpolation_matches_whole_agents_and_is_linear_between_them():
    a, aht, t = 4.0, 300.0, 20.0
    assert engine._erlang_at(6.0, a, aht, t)[0] == pytest.approx(service_level(6, a, aht, t))
    mid = engine._erlang_at(6.25, a, aht, t)[0]
    assert mid == pytest.approx(service_level(6, a, aht, t) + 0.25 * (service_level(7, a, aht, t) - service_level(6, a, aht, t)))
    # Below the stable point ASA stays unknown (shown blank) rather than invented.
    assert math.isinf(engine._erlang_at(4.5, a, aht, t)[1])


# ------------------------------------------------------------------ RB5-7

def _daily(channel, vol, settings=None, fte=None):
    key = "voice_forecast" if channel == "Voice" else "chat_forecast"
    rows = [{"date": (MON + dt.timedelta(days=d)).isoformat(), "volume": vol, "aht_sec": 300, "_grain": "day"} for d in range(5)]
    p = {"plan_type": "Volume Based", "start_week": W, "end_week": W, "channel": channel, "ft_weekly_hours": 40,
         "business_area": "R"}
    s = {"shrinkage_pct": 0.25, "chat_shrinkage_pct": 0.25, **(settings or {})}
    return compute(PlanInputs(plan=p, settings_for=lambda d: s, timeseries={key: rows}, roster=_roster(fte) if fte else []))


@pytest.mark.parametrize("calls, linear_fte, erlang_fte", [(300, 4.90, 8.33), (1500, 24.51, 28.33), (6000, 98.04, 98.33)])
def test_daily_voice_requirement_uses_the_queue_model(calls, linear_fte, erlang_fte):
    req = _upper(_daily("Voice", calls))["FTE Required @ Forecast Volume"]
    assert req == pytest.approx(erlang_fte, abs=0.01)                                # was the linear figure
    lin = _upper(_daily("Voice", calls, {"daily_volume_sizing": "linear"}))["FTE Required @ Forecast Volume"]
    assert lin == pytest.approx(linear_fte, abs=0.01)                                # still available as a setting
    # Staffed at the requirement, the Projected Service Level meets the 80 % target.
    assert _upper(_daily("Voice", calls, fte=req + 0.01))["Projected Service Level"] >= 80.0


def test_daily_chat_requirement_uses_concurrency_in_the_queue_model():
    s = {"chat_concurrency": 2.0, "util_chat": 0.85, "open_hours_per_day": 10, "interval_minutes": 30}
    req = _upper(_daily("Chat", 1000, s))["FTE Required @ Forecast Volume"]
    # 1,000 chats over 20 half-hours = 50 a half-hour, effective handling 300 s / 2 = 150 s.
    agents = required_agents(50, 150, 1800, 0.8, 20, 0.85).agents
    assert req == pytest.approx(agents * 10 * 5 / 0.75 / 40, abs=0.01)
    one = _upper(_daily("Chat", 1000, {**s, "chat_concurrency": 1.0}))["FTE Required @ Forecast Volume"]
    assert one > req


@pytest.mark.parametrize("value, ok", [("erlang", True), ("linear", True), ("LINEAR", True), ("", True), ("fast", False)])
def test_daily_volume_sizing_setting_is_validated(value, ok):
    problems = validate_queue_settings({"daily_volume_sizing": value})
    assert (not problems) is ok, problems


@pytest.mark.parametrize("model", ["erlang_c", "erlang_a"])
@pytest.mark.parametrize("daily", [True, False], ids=["daily volume", "interval volume"])
def test_a_very_large_plan_is_calculated_under_both_queue_models(model, daily):
    """Spec 0005: no volume is refused for its size; every grain answers, also the interval view."""
    row = {"date": W, "volume": 1_100_000, "aht_sec": 300, "_grain": "day"}
    if not daily:
        row.update(interval="09:00", volume=110_000, _grain="interval")
    s = {"queue_model_voice": model, "patience_sec_voice": 120, "open_hours_per_day": 10}
    inp = PlanInputs(plan={"plan_type": "Volume Based", "start_week": W, "end_week": W, "channel": "Voice", "ft_weekly_hours": 40,
                           "pt_weekly_hours": 20, "business_area": "Retail"}, settings_for=lambda d: s,
                     timeseries={"voice_forecast": [row]})
    for grain in ("week", "month", "day", "interval"):
        res = compute(inp, grain, interval_date=W)
        req = next(r for r in res["upper"] if r["metric"].startswith("FTE Required"))
        assert max(v for k, v in req.items() if k != "metric" and v is not None) > 300
    row["volume"], row["aht_sec"] = 1e200, 1e200          # not a number any more
    with pytest.raises(TooManyAgents, match="too large to be a number"):
        compute(inp, "week")
