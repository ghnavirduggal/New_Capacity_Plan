"""Staff-to-target service level: the SL and ASA the projected supply gives.

Hand-checked Erlang C. For A = 4 Erlangs and N = 5 agents:
    sum_{k=0..4} A^k / k! = 1 + 4 + 8 + 10.6667 + 10.6667 = 34.3333
    A^N / N! x N / (N - A)  = 1024 / 120 x 5 / 1        = 42.6667
    P(wait) = 42.6667 / (34.3333 + 42.6667)              = 0.554113
    SL(20 s, AHT 300 s) = 1 - 0.554113 x e^(-(5 - 4) x 20 / 300)
                        = 1 - 0.554113 x 0.935507       = 0.481624  -> 48.16 %
    ASA = P(wait) x AHT / (N - A) = 0.554113 x 300 / 1  = 166.23 s
"""

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute

MON = dt.date(2030, 1, 7)
iso = lambda d: d.isoformat()  # noqa: E731
SL_ROWS = ["SL @ Projected Supply %", "ASA @ Projected Supply (s)", "SL Gap vs Target (pts)"]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def voice_plan(channel="Voice", weeks=1):
    return {"plan_type": "Volume Based", "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=weeks - 1)),
            "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def row(res, metric):
    return next(r for r in res["upper"] if r["metric"] == metric)


# 1 FT agent + a part-timer on 10 h (10 / 40 = 0.25 FTE) = 1.25 FTE.
ROSTER = [{"brid": "A1", "role": "Agent", "ftpt_status": "FT"}, {"brid": "A2", "role": "Agent", "ftpt_hours": 10}]
SETTINGS = {"shrinkage_pct": 0.2, "interval_minutes": 60, "open_hours_per_day": 8, "target_sl": 0.8, "sl_seconds": 20,
            "occupancy_cap_voice": 0.85}


def test_daily_volume_sl_and_asa_at_projected_supply():
    # 384 calls on Monday only, AHT 300 s, 8 open hours of 60-minute intervals:
    #   calls per interval = 384 / 8 = 48; traffic = 48 x 300 / 3600 = 4 Erlangs.
    # Productive hours in the week = 1.25 FTE x 40 h x (1 - 0.2) = 40 h, all on Monday
    # (the only day with demand), so agents per open hour = 40 / 8 = 5.
    # Erlang C (module docstring): SL 48.16 %, ASA 166.23 s; gap = 48.16 - 80 = -31.84 pts.
    ts = {"voice_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"}]}
    for grain in ("week", "day", "month"):
        res = compute(PlanInputs(plan=voice_plan(), settings_for=lambda d: SETTINGS, timeseries=ts, roster=ROSTER), grain=grain)
        p = iso(MON) if grain != "month" else "2030-01-01"
        assert row(res, SL_ROWS[0])[p] == pytest.approx(48.16, abs=0.01)
        assert row(res, SL_ROWS[1])[p] == pytest.approx(166.23, abs=0.01)
        assert row(res, SL_ROWS[2])[p] == pytest.approx(-31.84, abs=0.01)
        names = [r["metric"] for r in res["upper"]]
        assert names[names.index("Projected Service Level") + 1:][:3] == SL_ROWS


def test_supply_follows_the_demand_shape_across_days_and_grains_agree():
    # Monday 384 calls, Tuesday 192 calls (AHT 300 s, 8 h open, 60-min intervals).
    # Required productive hours split 2 : 1, so supply hours split the same way.
    # 1.875 FTE x 40 x 0.8 = 60 h -> Monday 40 h (5 agents, A = 4), Tuesday 20 h
    # (2.5 -> 2 whole agents, A = 192 / 8 x 300 / 3600 = 2 Erlangs: unstable, SL 0).
    # Week SL = (384 x 48.16 + 192 x 0) / 576 = 32.11 %. ASA is blank (unstable Tuesday).
    roster = ROSTER + [{"brid": "A3", "role": "Agent", "ftpt_hours": 25}]
    ts = {"voice_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"},
                             {"date": iso(MON + dt.timedelta(days=1)), "volume": 192, "aht_sec": 300, "_grain": "day"}]}
    inp = PlanInputs(plan=voice_plan(), settings_for=lambda d: SETTINGS, timeseries=ts, roster=roster)
    week = compute(inp, "week")
    day = compute(inp, "day")
    assert row(day, SL_ROWS[0])[iso(MON)] == pytest.approx(48.16, abs=0.01)
    assert row(day, SL_ROWS[0])[iso(MON + dt.timedelta(days=1))] == pytest.approx(0.0)
    assert row(day, SL_ROWS[1])[iso(MON + dt.timedelta(days=1))] is None
    assert row(week, SL_ROWS[0])[iso(MON)] == pytest.approx((384 * 48.1624 + 0) / 576, abs=0.01)
    assert row(week, SL_ROWS[1])[iso(MON)] is None
    assert row(day, SL_ROWS[0])[iso(MON + dt.timedelta(days=2))] is None   # no contacts that day


def test_interval_demand_staffed_in_proportion_to_required_agents():
    # One 60-minute interval, 48 calls x 300 s = 4 Erlangs; 40 productive hours on
    # Monday all land in that interval: 40 h / 1 h = 40 agents -> SL 100 %, ASA ~0.
    # A 5-hour part-timer gives 5 / 40 x 40 h x 0.8 = 4 h -> 4 agents = A: unstable queue, SL 0.
    ts = {"voice_forecast": [{"date": iso(MON), "interval": "09:00", "volume": 48, "aht_sec": 300}]}
    res = compute(PlanInputs(plan=voice_plan(), settings_for=lambda d: SETTINGS, timeseries=ts, roster=ROSTER), "week")
    assert row(res, SL_ROWS[0])[iso(MON)] == pytest.approx(100.0, abs=0.01)
    assert row(res, SL_ROWS[1])[iso(MON)] == pytest.approx(0.0, abs=0.01)
    assert row(res, SL_ROWS[2])[iso(MON)] == pytest.approx(20.0, abs=0.01)
    small = [{"brid": "A1", "role": "Agent", "ftpt_hours": 5}]   # 5 / 40 x 40 x 0.8 = 4 h -> 4 agents
    res = compute(PlanInputs(plan=voice_plan(), settings_for=lambda d: SETTINGS, timeseries=ts, roster=small), "week")
    assert row(res, SL_ROWS[0])[iso(MON)] == pytest.approx(0.0)
    assert row(res, SL_ROWS[1])[iso(MON)] is None


def test_chat_uses_concurrency_and_back_office_keeps_within_tat():
    # Chat: effective handling time = 600 s / concurrency 2 = 300 s, so 384 chats
    # behave exactly like the voice case above (SL 48.16 %).
    s = {**SETTINGS, "chat_shrinkage_pct": 0.2, "chat_concurrency": 2}
    ts = {"chat_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 600, "_grain": "day"}]}
    res = compute(PlanInputs(plan=voice_plan("Chat"), settings_for=lambda d: s, timeseries=ts, roster=ROSTER), "week")
    assert row(res, SL_ROWS[0])[iso(MON)] == pytest.approx(48.16, abs=0.01)
    # Back Office: no extra rows; "Projected Service Level" is already % within TAT.
    ts = {"bo_forecast": [{"date": iso(MON), "items": 100, "sut_sec": 300}]}
    res = compute(PlanInputs(plan=voice_plan("Back Office"), settings_for=lambda d: SETTINGS, timeseries=ts, roster=ROSTER), "week")
    assert not any(r["metric"] in SL_ROWS for r in res["upper"])


def test_outbound_only_on_the_erlang_model():
    # Outbound Erlang: target = 1 - abandon rate (3 %) answered within 2 s.
    ts = {"ob_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"}]}
    lin = compute(PlanInputs(plan=voice_plan("Outbound"), settings_for=lambda d: SETTINGS, timeseries=ts, roster=ROSTER), "week")
    assert not any(r["metric"] in SL_ROWS for r in lin["upper"])
    s = {**SETTINGS, "ob_capacity_model": "erlang", "ob_hours_per_day": 8, "ob_shrinkage_pct": 0.2}
    erl = compute(PlanInputs(plan=voice_plan("Outbound"), settings_for=lambda d: s, timeseries=ts, roster=ROSTER), "week")
    sl = row(erl, SL_ROWS[0])[iso(MON)]
    # Same 4 Erlangs on 5 agents, but a 2-second answer target:
    # 1 - 0.554113 x e^(-(1) x 2 / 300) = 1 - 0.554113 x 0.993355 = 0.449570 -> 44.96 %.
    assert sl == pytest.approx(44.96, abs=0.01)
    assert row(erl, SL_ROWS[2])[iso(MON)] == pytest.approx(44.96 - 97.0, abs=0.01)


def test_rollup_weights_sl_and_asa_by_required_fte_instead_of_adding():
    from app.routers.planning import combine_plan_results

    ts = {"voice_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"}]}
    res = compute(PlanInputs(plan=voice_plan(), settings_for=lambda d: SETTINGS, timeseries=ts, roster=ROSTER), "week")
    comb = combine_plan_results([res, res])
    for metric, value in zip(SL_ROWS, (48.16, 166.23, -31.84)):
        assert row(comb, metric)[iso(MON)] == pytest.approx(value, abs=0.01)   # two identical plans: same rate, not doubled
