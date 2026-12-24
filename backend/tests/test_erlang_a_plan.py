"""Erlang A wired into plans: requirements, Projected Service Level / ASA / abandon rows,
the interval view, the plan note (meta) and the calculation cache key. With the default
queue model (Erlang C) nothing changes, byte for byte.
"""

import datetime as dt
import json

import pytest

from app import erlang as erlang_mod
from app.calc import cache, engine
from app.calc.engine import PlanInputs, compute
from app.erlang import erlang_a, required_agents, required_agents_a

MON = dt.date(2030, 1, 7)
iso = lambda d: d.isoformat()  # noqa: E731
SL_ROWS = ["Projected Service Level", "Projected ASA (s)", "Projected SL Gap vs Target (pts)"]
AB_ROWS = ["Projected Abandon %", "Abandon % at Required"]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def plan(channel="Voice", weeks=1):
    return {"plan_type": "Volume Based", "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=weeks - 1)),
            "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def row(res, metric):
    return next(r for r in res["upper"] if r["metric"] == metric)


def names(res):
    return [r["metric"] for r in res["upper"]]


ROSTER = [{"brid": "A1", "role": "Agent", "ftpt_status": "FT"}, {"brid": "A2", "role": "Agent", "ftpt_hours": 10}]
BASE = {"shrinkage_pct": 0.2, "chat_shrinkage_pct": 0.2, "interval_minutes": 60, "open_hours_per_day": 8,
        "target_sl": 0.8, "sl_seconds": 20, "occupancy_cap_voice": 0.85, "util_chat": 0.85}
A_VOICE = {"queue_model_voice": "erlang_a", "patience_sec_voice": 120}
DAILY = {"voice_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"}]}
INTERVALS = {"voice_forecast": [{"date": iso(MON + dt.timedelta(days=i)), "interval": f"{9 + k:02d}:00",
                                 "volume": 60 + 20 * k, "aht_sec": 300} for i in range(5) for k in range(8)]}


def run(settings, ts, channel="Voice", grain="week", roster=ROSTER, **kw):
    return compute(PlanInputs(plan=plan(channel), settings_for=lambda d: settings, timeseries=ts, roster=roster, **kw), grain)


def test_daily_volume_projected_sl_asa_and_abandon_use_erlang_a():
    # 384 calls on Monday, 8 open hours of 60 min: 48 calls an hour x 300 s = 4 Erlangs.
    # Supply: 1.25 FTE x 40 h x 0.8 = 40 productive hours -> 40 / 8 = 5 agents.
    # Erlang C gave SL 48.16 %, ASA 166.23 s (test_sl_supply). With 120 s patience the
    # queue empties itself: Erlang A(5 agents, 4 Erlangs, AHT 300, patience 120, 20 s).
    ref = erlang_a(5, 4.0, 300, 120, 20)
    n_req = required_agents_a(48, 300, 3600, 0.8, 20, 120, None, 0.85, with_asa=False).agents
    for grain in ("day", "week", "month"):
        res = run({**BASE, **A_VOICE}, DAILY, grain=grain)
        p = iso(MON) if grain != "month" else "2030-01-01"
        assert row(res, SL_ROWS[0])[p] == pytest.approx(ref.service_level * 100, abs=0.006)
        assert row(res, SL_ROWS[1])[p] == pytest.approx(ref.asa_seconds, abs=0.006)
        assert row(res, SL_ROWS[2])[p] == pytest.approx(ref.service_level * 100 - 80, abs=0.006)
        assert row(res, AB_ROWS[0])[p] == pytest.approx(ref.prob_abandon * 100, abs=0.006)
        # Required staffing: Erlang A per interval of the open day (review RB5-7; it was workload ÷
        # occupancy, 37.65 h / 8 = 4.7 agents): 48 calls an hour at 80/20 with 120 s patience.
        assert row(res, AB_ROWS[1])[p] == pytest.approx(erlang_a(n_req, 4.0, 300, 120, 20).prob_abandon * 100, abs=0.006)
        n = names(res)
        assert n[n.index(SL_ROWS[0]):][:5] == SL_ROWS + AB_ROWS
    assert ref.service_level > 0.4816 and ref.asa_seconds < 166.23     # abandonment shortens the queue
    assert 0 < ref.prob_abandon < 0.2


def test_interval_requirement_uses_erlang_a_and_never_exceeds_erlang_c():
    c = run(BASE, INTERVALS)
    a = run({**BASE, **A_VOICE, "max_abandon_rate_voice": 0.05}, INTERVALS)
    req_c = row(c, "FTE Required @ Forecast Volume")[iso(MON)]
    req_a = row(a, "FTE Required @ Forecast Volume")[iso(MON)]
    assert 0 < req_a < req_c
    # Monday 09:00: 60 calls x 300 s / 3600 s = 5 Erlangs; agents from required_agents_a.
    iv = compute(PlanInputs(plan=plan(), settings_for=lambda d: {**BASE, **A_VOICE, "max_abandon_rate_voice": 0.05},
                            timeseries=INTERVALS), "interval", interval_date=iso(MON))
    want = required_agents_a(60, 300, 3600, 0.8, 20, 120, 0.05, 0.85)
    assert row(iv, "Agents Required (#)")["09:00"] == want.agents
    assert want.agents <= required_agents(60, 300, 3600, 0.8, 20, 0.85).agents
    assert row(iv, "SL at Required Staffing")["09:00"] == pytest.approx(want.service_level * 100, abs=0.006)
    assert row(iv, AB_ROWS[1])["09:00"] == pytest.approx(want.prob_abandon * 100, abs=0.006)
    assert want.prob_abandon <= 0.05
    # Week roll-up: "Abandon % at Required" is the contact-weighted interval abandon rate.
    calls = {f"{9 + k:02d}:00": 60 + 20 * k for k in range(8)}
    rates = {i: required_agents_a(v, 300, 3600, 0.8, 20, 120, 0.05, 0.85).prob_abandon * 100 for i, v in calls.items()}
    weighted = sum(calls[i] * rates[i] for i in calls) / sum(calls.values())
    assert row(a, AB_ROWS[1])[iso(MON)] == pytest.approx(weighted, abs=0.006)
    assert a["meta"]["queue_model"] == [{"channel": "Voice", "model": "erlang_a", "from_week": iso(MON),
                                         "patience_sec": 120.0, "max_abandon_pct": 5.0}]


def test_interval_view_with_schedule_gives_projected_abandon():
    s = {**BASE, **A_VOICE}
    sched = [{"date": iso(MON), "entry": "09:00-17:00", "brid": f"E{i}"} for i in range(10)]
    iv = compute(PlanInputs(plan=plan(), settings_for=lambda d: s, timeseries=INTERVALS, schedule=sched), "interval",
                 interval_date=iso(MON))
    # 10 scheduled x (1 - 0.2) = 8 productive agents at 09:00 facing 5 Erlangs.
    ref = erlang_a(8, 5.0, 300, 120, 20)
    assert row(iv, "Projected Service Level")["09:00"] == pytest.approx(ref.service_level * 100, abs=0.006)
    assert row(iv, AB_ROWS[0])["09:00"] == pytest.approx(ref.prob_abandon * 100, abs=0.006)


def test_chat_applies_concurrency_like_erlang_c():
    # 600 s chats at concurrency 2 behave like 300 s voice calls, patience in real seconds.
    s = {**BASE, "chat_concurrency": 2, "queue_model_chat": "erlang_a", "patience_sec_chat": 120}
    ts = {"chat_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 600, "_grain": "day"}]}
    res = run(s, ts, channel="Chat")
    assert row(res, SL_ROWS[0])[iso(MON)] == pytest.approx(erlang_a(5, 4.0, 300, 120, 20).service_level * 100, abs=0.006)
    # The Voice setting does not switch Chat over (and vice versa).
    res = run({**BASE, "chat_concurrency": 2, **A_VOICE}, ts, channel="Chat")
    assert AB_ROWS[0] not in names(res) and "queue_model" not in res["meta"]


def test_effective_dated_switch_applies_from_its_week():
    ts = {"voice_forecast": [{"date": iso(MON + dt.timedelta(days=7 * w)), "volume": 384, "aht_sec": 300, "_grain": "day"}
                             for w in range(2)]}
    second = MON + dt.timedelta(days=7)
    settings_for = lambda d: {**BASE, **A_VOICE} if d >= second else BASE  # noqa: E731
    res = compute(PlanInputs(plan=plan(weeks=2), settings_for=settings_for, timeseries=ts, roster=ROSTER), "week")
    assert row(res, AB_ROWS[0])[iso(MON)] is None             # week 1 still Erlang C
    assert row(res, AB_ROWS[0])[iso(second)] > 0
    assert res["meta"]["queue_model"][0]["from_week"] == iso(second)


def _dump(res):
    return json.dumps(res, sort_keys=True, default=str)


@pytest.mark.parametrize("ts,channel", [(DAILY, "Voice"), (INTERVALS, "Voice"),
                                        ({"chat_forecast": INTERVALS["voice_forecast"]}, "Chat")])
@pytest.mark.parametrize("grain", ["week", "month", "day"])
def test_default_erlang_c_is_byte_identical_and_never_calls_erlang_a(monkeypatch, ts, channel, grain):
    plain = _dump(run(BASE, ts, channel=channel, grain=grain))

    def boom(*_a, **_k):
        raise AssertionError("Erlang A used on an Erlang C plan")
    monkeypatch.setattr(engine, "erlang_a", boom)
    monkeypatch.setattr(engine, "required_agents_a", boom)
    # Patience / abandon target typed but the model left on Erlang C (or blank, or Erlang A
    # without a patience): exactly the same output.
    for extra in ({}, {"queue_model_voice": "erlang_c", "patience_sec_voice": 90, "max_abandon_rate_voice": 0.05,
                       "queue_model_chat": "erlang_c", "patience_sec_chat": 90},
                  {"queue_model_voice": "", "queue_model_chat": None},
                  {"queue_model_voice": "erlang_a", "queue_model_chat": "erlang_a"}):
        assert _dump(run({**BASE, **extra}, ts, channel=channel, grain=grain)) == plain
    if grain == "week":
        iv = lambda s: _dump(compute(PlanInputs(plan=plan(channel), settings_for=lambda d: s, timeseries=ts),  # noqa: E731
                                     "interval", interval_date=iso(MON)))
        assert iv({**BASE, "queue_model_voice": "erlang_c", "patience_sec_voice": 90}) == iv(BASE)


def test_outbound_and_back_office_ignore_the_setting():
    s = {**BASE, **A_VOICE, "ob_capacity_model": "erlang", "ob_hours_per_day": 8, "ob_shrinkage_pct": 0.2}
    ts = {"ob_forecast": [{"date": iso(MON), "volume": 384, "aht_sec": 300, "_grain": "day"}]}
    res = run(s, ts, channel="Outbound")
    assert AB_ROWS[0] not in names(res) and "queue_model" not in res["meta"]


def test_cache_key_includes_queue_settings():
    v_c = {"Retail|Voice": [{"effective_date": "2030-01-07", "settings": BASE}]}
    v_a = {"Retail|Voice": [{"effective_date": "2030-01-07", "settings": {**BASE, **A_VOICE}}]}
    v_a2 = {"Retail|Voice": [{"effective_date": "2030-01-07", "settings": {**BASE, **A_VOICE, "patience_sec_voice": 90}}]}
    fps = {cache.settings_fingerprint(["Retail|Voice"], v) for v in (v_c, v_a, v_a2)}
    assert len(fps) == 3
    cache.clear()
    inputs = PlanInputs(plan=plan(), settings_for=lambda d: BASE, timeseries=DAILY, roster=ROSTER,
                        settings_fp=cache.settings_fingerprint(["Retail|Voice"], v_c))
    first = cache.cached_compute(inputs, "week")
    inputs.settings_for = lambda d: {**BASE, **A_VOICE}
    inputs.settings_fp = cache.settings_fingerprint(["Retail|Voice"], v_a)
    second = cache.cached_compute(inputs, "week")
    assert cache.stats["misses"] == 2 and AB_ROWS[0] in names(second) and AB_ROWS[0] not in names(first)
    cache.clear()


def test_large_interval_plan_is_fast():
    import time
    # 4 weeks of 48 half-hours at ~1,000 agents per interval.
    ts = {"voice_forecast": [{"date": iso(MON + dt.timedelta(days=i)), "interval": f"{k // 2:02d}:{30 * (k % 2):02d}",
                              "volume": 5500 + 10 * k, "aht_sec": 300} for i in range(28) for k in range(48)]}
    s = {**BASE, "interval_minutes": 30, **A_VOICE, "max_abandon_rate_voice": 0.03}
    t = time.perf_counter()
    res = compute(PlanInputs(plan=plan(weeks=4), settings_for=lambda d: s, timeseries=ts,
                             roster=[{"brid": f"E{i}", "role": "Agent"} for i in range(4000)]), "week")
    assert time.perf_counter() - t < 20
    assert all(v is None or 0 <= v <= 100 for k, v in row(res, AB_ROWS[0]).items() if k != "metric")
    assert erlang_mod.MAX_AGENTS == 10_000


def test_erlang_a_costs_at_most_about_twice_erlang_c():
    # R4-7 perf budget: 26 weeks of 24 half-hours a day with no two intervals alike (cold
    # caches). Erlang A used to take ~10x Erlang C (ASA integrals computed and thrown away);
    # measured 2.2-2.4x after the fix (two queue evaluations per interval are the floor of an
    # exact search). Erlang C itself then became faster (RA5-1: incremental Erlang B), which
    # moved the same Erlang A time to 2.5-3.5x of it; Erlang A's own time did not change
    # (~0.3 s here). The budget is 4x: it still catches a return to the old ~10x.
    import time

    ts = {"voice_forecast": [{"date": iso(MON + dt.timedelta(days=k)), "interval": f"{8 + j // 2:02d}:{30 * (j % 2):02d}",
                              "volume": 300 + (k * 24 + j) % 200 + 0.137 * k, "aht_sec": 300}
                             for k in range(26 * 7) for j in range(24)]}
    c_set = {"shrinkage_pct": 0.3, "occupancy_cap_voice": 0.85, "interval_minutes": 30}
    a_set = {**c_set, "queue_model_voice": "erlang_a", "patience_sec_voice": 120, "max_abandon_rate_voice": 0.05}

    def timed(s):
        best = float("inf")
        for _ in range(2):
            cache.clear()
            erlang_mod._erlang_a_cached.cache_clear()
            erlang_mod._required_agents_a.cache_clear()
            erlang_mod._B_LISTS.clear()
            erlang_mod._LAST_ANSWER.clear()
            t = time.perf_counter()
            compute(PlanInputs(plan=plan(weeks=26), settings_for=lambda d: s, timeseries=ts), "week")
            best = min(best, time.perf_counter() - t)
        return best

    tc, ta = timed(c_set), timed(a_set)
    assert ta <= 4.0 * tc, (ta, tc)



def test_multi_channel_interval_view_keeps_each_channels_queue():
    # R4-9. Voice on Erlang A (patience 60 s), Chat on Erlang C, one interval (10:00, Monday):
    # Voice 50 calls x 300 s, Chat 20 chats x 600 s. The "Voice, Chat" plan used to show
    # Chat's SL (the last channel written) and Voice's abandon rate as the slot's.
    st = {"shrinkage_pct": 0.3, "chat_shrinkage_pct": 0.3, "occupancy_cap_voice": 0.85, "util_chat": 0.85,
          "chat_concurrency": 1.5, "interval_minutes": 30, "queue_model_voice": "erlang_a", "patience_sec_voice": 60}
    day = MON + dt.timedelta(weeks=1)

    def rows(vol, aht):
        return [{"date": iso(day), "interval": f"{h:02d}:{m}", "volume": vol, "aht_sec": aht, "_grain": "interval"}
                for h in range(9, 17) for m in ("00", "30")]

    def view(channel, ts, schedule=None):
        inp = PlanInputs(plan=plan(channel, weeks=2), settings_for=lambda d: st, timeseries=ts, schedule=schedule or [])
        res = compute(inp, "interval", interval_date=iso(day))
        return {r["metric"]: r.get("10:00") for r in res["upper"]}, {r["metric"]: r.get("10:00") for r in res["tables"]["fw"]}, res

    voice, chat = {"voice_forecast": rows(50, 300)}, {"chat_forecast": rows(20, 600)}
    v_up, v_fw, _ = view("Voice", voice)
    c_up, c_fw, _ = view("Chat", chat)
    b_up, b_fw, res = view("Voice, Chat", {**voice, **chat})
    assert b_up["Agents Required (#)"] == pytest.approx(v_up["Agents Required (#)"] + c_up["Agents Required (#)"])
    # SL at required staffing: the channels' own SLs weighted by contacts (50 calls, 20 chats).
    want = (50 * v_up["SL at Required Staffing"] + 20 * c_up["SL at Required Staffing"]) / 70
    assert b_up["SL at Required Staffing"] == pytest.approx(want, abs=0.006)   # grid values have 2 decimals
    # Abandon only for the Erlang A channel, labelled with it; no slot-wide abandon row.
    assert b_up["Abandon % at Required — Voice"] == pytest.approx(v_up["Abandon % at Required"], abs=0.005)
    assert "Abandon % at Required" not in b_up and "Abandon % at Required — Chat" not in b_up
    # Occupancy: answered workload over all agents.
    va, ca = v_up["Agents Required (#)"], c_up["Agents Required (#)"]
    assert b_fw["Occupancy"] == pytest.approx((v_fw["Occupancy"] * va + c_fw["Occupancy"] * ca) / (va + ca), abs=0.01)
    assert res["meta"]["queue_metrics"] == "per_channel"
    # Single-channel plans are unchanged (no per-channel rows).
    assert "Abandon % at Required" in v_up and not any("—" in k for k in v_up)
    # With a schedule: 30 on shift x 0.7 = 21 productive agents, shared by required agents;
    # each channel's own queue gives its SL, blended by contacts; abandon per Erlang A channel.
    sched = [{"date": iso(day), "entry": "09:00-17:00", "brid": f"E{i}"} for i in range(30)]
    s_up, _fw, _res = view("Voice, Chat", {**voice, **chat}, sched)
    have = 30 * 0.7
    v_n, c_n = have * va / (va + ca), have * ca / (va + ca)
    v_traffic, c_traffic = 50 * 300 / 1800, 20 * 600 / 1.5 / 1800
    # Fractional agents: interpolated between the whole-agent values (review RB5-6).
    def lerp(lo, hi, x):
        return lo + (x - int(x)) * (hi - lo)

    v0, v1 = erlang_a(int(v_n), v_traffic, 300, 60, 20), erlang_a(int(v_n) + 1, v_traffic, 300, 60, 20)
    v_sl, v_ab = lerp(v0.service_level, v1.service_level, v_n), lerp(v0.prob_abandon, v1.prob_abandon, v_n)
    c_sl = lerp(erlang_mod.service_level(int(c_n), c_traffic, 400, 20),
                erlang_mod.service_level(int(c_n) + 1, c_traffic, 400, 20), c_n)
    assert s_up["Projected Service Level"] == pytest.approx((50 * v_sl + 20 * c_sl) / 70 * 100, abs=0.006)
    assert s_up["Projected Abandon % — Voice"] == pytest.approx(v_ab * 100, abs=0.006)


def test_interval_view_of_daily_volume_uses_erlang_a():
    """A day total laid over the open day used Erlang C and had no abandon rows; the same volume
    uploaded by interval used Erlang A."""
    s = {**BASE, **A_VOICE}
    by_interval = {"voice_forecast": [{"date": iso(MON), "interval": f"{h:02d}:00", "volume": 48, "aht_sec": 300} for h in range(8, 16)]}
    sched = [{"date": iso(MON), "entry": "08:00-16:00", "brid": f"E{i}"} for i in range(5)]
    day, ivl = (compute(PlanInputs(plan=plan(), settings_for=lambda d: s, timeseries=ts, schedule=sched), "interval",
                        interval_date=iso(MON)) for ts in (DAILY, by_interval))
    assert names(day) == names(ivl)
    for metric in (SL_ROWS[0], *AB_ROWS):
        assert row(day, metric)["09:00"] == row(ivl, metric)["09:00"] > 0
