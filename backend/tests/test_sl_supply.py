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
# One service-level row (review RB-14): "Projected Service Level" is the SL at projected supply.
SL_ROWS = ["Projected Service Level", "Projected ASA (s)", "Projected SL Gap vs Target (pts)"]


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
        assert names[names.index("Projected Service Level"):][:3] == SL_ROWS
        assert "SL @ Projected Supply %" not in names   # the duplicate row is gone


def test_supply_follows_the_demand_shape_across_days_and_grains_agree():
    # Monday 384 calls, Tuesday 192 calls (AHT 300 s, 8 h open, 60-min intervals), sized by
    # workload ÷ occupancy so the split can be followed by hand (queue sizing: test_queue_sizing.py).
    # Required productive hours split 2 : 1, so supply hours split the same way.
    # 1.875 FTE x 40 x 0.8 = 60 h -> Monday 40 h (5 agents, A = 4), Tuesday 20 h = 2.5 agents
    # with A = 192 / 8 x 300 / 3600 = 2 Erlangs. 2.5 agents is 2 all interval plus a third for
    # half of it, so SL is halfway between 2 agents (unstable, 0 %) and 3 (review RB5-6;
    # flooring used to show 0 %). ASA stays blank: 2 agents cannot keep up with 2 Erlangs.
    from app.erlang import service_level

    tue = 0.5 * service_level(3, 2.0, 300, 20) * 100
    roster = ROSTER + [{"brid": "A3", "role": "Agent", "ftpt_hours": 25}]
    ts = {"voice_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"},
                             {"date": iso(MON + dt.timedelta(days=1)), "volume": 192, "aht_sec": 300, "_grain": "day"}]}
    s = {**SETTINGS, "daily_volume_sizing": "linear"}
    inp = PlanInputs(plan=voice_plan(), settings_for=lambda d: s, timeseries=ts, roster=roster)
    week = compute(inp, "week")
    day = compute(inp, "day")
    assert row(day, SL_ROWS[0])[iso(MON)] == pytest.approx(48.16, abs=0.01)
    assert row(day, SL_ROWS[0])[iso(MON + dt.timedelta(days=1))] == pytest.approx(tue, abs=0.01)
    assert row(day, SL_ROWS[1])[iso(MON + dt.timedelta(days=1))] is None
    assert row(week, SL_ROWS[0])[iso(MON)] == pytest.approx((384 * 48.1624 + 192 * tue) / 576, abs=0.01)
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
    assert not any(r["metric"] in SL_ROWS[1:] for r in res["upper"])


def test_outbound_only_on_the_erlang_model():
    # Outbound Erlang: target = 1 - abandon rate (3 %) answered within 2 s.
    ts = {"ob_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"}]}
    lin = compute(PlanInputs(plan=voice_plan("Outbound"), settings_for=lambda d: SETTINGS, timeseries=ts, roster=ROSTER), "week")
    # Linear dialler: no inbound service level (blank row, no ASA / gap rows).
    assert not any(r["metric"] in SL_ROWS[1:] for r in lin["upper"])
    assert row(lin, SL_ROWS[0])[iso(MON)] is None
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


# ---- Review round 3: RB-4 / RB-14 --------------------------------------------------

def _staffed(fte: float, n: int = 20) -> list[dict]:
    """n agents on equal part-time hours adding up to ``fte`` FTE (40 h week)."""
    return [{"employee_id": f"e{i}", "role": "Agent", "production_start": "2029-01-01", "weekly_hours": 40 * fte / n}
            for i in range(n)]


def test_rb4_chat_capacity_uses_concurrency_and_chat_utilisation():
    # 5 days x 1,000 chats, AHT 600 s, concurrency 2, util_chat 0.8, chat shrinkage 20 %.
    # Requirement: 5000 x 600 / 2 / 3600 / 0.8 = 520.83 productive h / 0.8 = 651.04 h / 40 = 16.276 FTE.
    # Staffed with exactly 16.276 FTE: capacity = 16.276 x 40 x 0.8 x 0.8 x 3600 / (600 / 2) = 5,000 chats
    # (the old voice formula gave 16.276 x 40 x 0.8 x 0.85 x 3600 / 600 = 2,656.9).
    # Workload ÷ occupancy sizing (the formula above); Erlang sizing of chat: test_queue_sizing.py.
    s = {"chat_concurrency": 2.0, "util_chat": 0.8, "occupancy_cap_voice": 0.85, "chat_shrinkage_pct": 0.2,
         "open_hours_per_day": 8, "interval_minutes": 30, "daily_volume_sizing": "linear"}
    ts = {"chat_forecast": [{"date": iso(MON + dt.timedelta(days=i)), "volume": 1000, "aht_sec": 600} for i in range(5)]}
    req = 5000 * 600 / 2 / 3600 / 0.8 / 0.8 / 40
    res = compute(PlanInputs(plan=voice_plan("Chat"), settings_for=lambda d: s, timeseries=ts, roster=_staffed(req)), "week")
    assert row(res, "FTE Required @ Forecast Volume")[iso(MON)] == pytest.approx(16.28, abs=0.01)
    assert row(res, "FTE Over/Under vs MTP")[iso(MON)] == pytest.approx(0.0, abs=0.01)
    assert row(res, "Projected Handling Capacity (#)")[iso(MON)] == pytest.approx(5000, abs=1)
    # Service level: 1,000 chats a day over 8 h of 30-min intervals = 62.5 per interval, effective
    # AHT 300 s -> A = 62.5 x 300 / 1800 = 10.42 Erlangs; 520.8 productive h a week = 104.2 h a day / 8 h
    # = 13.02 -> 13 whole agents. A real Erlang answer, not the 0 % the voice formula gave:
    sl = row(res, "Projected Service Level")[iso(MON)]
    assert sl is not None and 50 < sl < 100


def test_rb4_outbound_linear_capacity_in_attempts_and_no_inbound_sl():
    # 5,000 attempts, connect rate 50 %, 30 s per unconnected attempt, AHT 300 s, util_ob 0.85, shrinkage 30 %.
    # Work per attempt = 0.5 x 300 + 0.5 x 30 = 165 s; 5000 x 165 / 3600 / 0.85 = 269.61 h / 0.7 = 385.15 h / 40
    # = 9.629 FTE. Staffed exactly: capacity = 9.629 x 40 x 0.7 x 0.85 x 3600 / 165 = 5,000 attempts (was 2,750).
    s = {"ob_connect_rate": 0.5, "ob_attempt_sec": 30, "util_ob": 0.85, "ob_shrinkage_pct": 0.3}
    ts = {"ob_forecast": [{"date": iso(MON + dt.timedelta(days=i)), "volume": 1000, "aht_sec": 300} for i in range(5)]}
    req = 5000 * 165 / 3600 / 0.85 / 0.7 / 40
    res = compute(PlanInputs(plan=voice_plan("Outbound"), settings_for=lambda d: s, timeseries=ts, roster=_staffed(req)), "week")
    assert row(res, "FTE Required @ Forecast Volume")[iso(MON)] == pytest.approx(9.63, abs=0.01)
    assert row(res, "Projected Handling Capacity (#)")[iso(MON)] == pytest.approx(5000, abs=1)
    assert row(res, "Projected Service Level")[iso(MON)] is None   # was 0.0 (voice Erlang on dial attempts)


def test_rb14_one_voice_service_level_shaped_by_interval_demand():
    # Mon-Fri 09:00-16:30 (16 half-hours), 100 calls an interval, AHT 300 s, 30 % shrinkage, 85 % occupancy.
    # One SL row: it follows the uploaded interval shape, so Settings open hours (10 vs 8) no longer change it
    # (red probe p12: the old row gave 67.59 with 10 h and 82.63 with 8 h; the interval method gives 82.63).
    s = {"shrinkage_pct": 0.3, "interval_minutes": 30, "target_sl": 0.8, "sl_seconds": 20, "occupancy_cap_voice": 0.85}
    ts = {"voice_forecast": [{"date": iso(MON + dt.timedelta(days=i)),
                              "interval": f"{(540 + 30 * k) // 60:02d}:{(540 + 30 * k) % 60:02d}",
                              "volume": 100, "aht_sec": 300} for i in range(5) for k in range(16)]}
    base = compute(PlanInputs(plan=voice_plan(), settings_for=lambda d: s, timeseries=ts), "week")
    req = row(base, "FTE Required @ Forecast Volume")[iso(MON)]
    out = []
    for hours in (10, 8):
        s2 = {**s, "open_hours_per_day": hours}
        res = compute(PlanInputs(plan=voice_plan(), settings_for=lambda d, s2=s2: s2, timeseries=ts,
                                 roster=_staffed(req, 40)), "week")
        out.append(row(res, "Projected Service Level")[iso(MON)])
        assert "SL @ Projected Supply %" not in [r["metric"] for r in res["upper"]]
    assert out[0] == pytest.approx(out[1], abs=0.01)
    assert out[0] == pytest.approx(82.63, abs=0.01)
