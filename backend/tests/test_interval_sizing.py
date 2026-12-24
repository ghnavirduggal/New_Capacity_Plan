"""Round-7 review: interval sizing.

* RB7-14: interval rows were sized with the Settings interval length, not their own spacing:
  15-minute data under the default 30-minute setting needed 34.29 FTE instead of 30.0.
* RB7-13: the Outbound (Erlang dialler) interval grid left out the agents' time on unconnected
  dials (the day and week views counted it since RB6-2), so it was about 10 % low."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute, interval_spacing

MON = dt.date(2030, 1, 7)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _plan(channel):
    return {"plan_type": "Volume Based", "start_week": MON.isoformat(), "end_week": MON.isoformat(), "channel": channel,
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def _row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


def _voice(step, setting):
    rows = [{"date": MON.isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 200 * step / 60, "aht_sec": 300,
             "_grain": "interval"} for m in range(9 * 60, 17 * 60, step)]
    s = {"shrinkage_pct": 0.3, "interval_minutes": setting}
    return PlanInputs(plan=_plan("Voice"), settings_for=lambda d: s, timeseries={"voice_forecast": rows})


@pytest.mark.parametrize("step, setting", [(30, 30), (15, 15), (15, 30), (60, 30), (30, 15)])
def test_requirement_does_not_depend_on_the_settings_interval_length(step, setting):
    """The same 1,600 calls a day need the same staff whether the data says 15, 30 or 60 minutes
    or Settings say otherwise (15-min rows under setting 30 used to need 34.29, hourly 28.57)."""
    day = compute(_voice(step, setting), "day")
    want = compute(_voice(step, step), "day")                # data and Settings agree
    got = _row(day, "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    assert got == _row(want, "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    if step == 30:
        assert got == pytest.approx(30.0, abs=0.01)
    warn = day["meta"]["warnings"]
    assert any("every 15 minutes" in w or "every 60 minutes" in w or "every 30 minutes" in w for w in warn) == (step != setting)


def test_interval_view_uses_the_datas_own_intervals():
    iv = compute(_voice(15, 30), "interval", interval_date=MON.isoformat())
    fc = {k: v for k, v in _row(iv, "fw", "Forecast").items() if k != "metric" and v}
    assert "09:15" in fc and "09:45" in fc and len(fc) == 32    # 15-minute rows were not shown at all


def test_interval_spacing_rules():
    def rows(*times):
        return [(MON, t, {}, "interval") for t in times]
    assert interval_spacing(rows("09:00", "09:15", "09:30")) == {MON: 15}
    assert interval_spacing(rows("09:00", "10:00", "11:00")) == {MON: 60}
    assert interval_spacing(rows("09:00")) == {}                         # one row: Settings apply
    assert interval_spacing(rows("09:00", "09:07")) == {}                # not a supported length


def test_outbound_interval_requirement_sums_to_the_day():
    ivls = [f"{h:02d}:{m:02d}" for h in range(9, 17) for m in (0, 30)]
    rows = [{"date": MON.isoformat(), "interval": i, "volume": 200, "aht_sec": 240, "connect_rate": 0.4, "_grain": "interval"}
            for i in ivls]
    st = {"ob_capacity_model": "erlang", "ob_attempt_sec": 25, "ob_shrinkage_pct": 0.3, "shrinkage_pct": 0.3,
          "interval_minutes": 30, "util_ob": 0.85}
    inp = PlanInputs(plan=_plan("Outbound"), settings_for=lambda d: st, timeseries={"ob_forecast": rows})
    iv = compute(inp, "interval", interval_date=MON.isoformat())
    hours_iv = sum(v for k, v in _row(iv, "upper", "FTE Required (#)").items() if k != "metric" and v) * 0.5
    day_fte = _row(compute(inp, "day"), "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    # 205.7 h before (dialling left out) vs 228.2 h for the day: now the same within rounding.
    assert hours_iv == pytest.approx(day_fte * 8, rel=0.005)


# ---- Round 8 (RB8-1, RB8-6): FTE demand and billable FTE read at their own grain and spacing ----

def _fte_rows(step, channel="Voice", fte=10):
    return [{"date": (MON + dt.timedelta(days=d)).isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "total_fte": fte,
             "_grain": "interval", "channel": channel} for d in range(5) for m in range(9 * 60, 17 * 60, step)]


def _fte_plan(channel, settings_minutes=30, **kw):
    p = {**_plan(channel), "plan_type": kw.pop("ptype", "FTE Demand Based")}
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "interval_minutes": settings_minutes}
    return PlanInputs(plan=p, settings_for=lambda d: s, **kw)


@pytest.mark.parametrize("step, setting", [(15, 30), (30, 30), (60, 30), (60, 15), (15, 15)])
def test_fte_demand_interval_rows_use_their_own_spacing(step, setting):
    """10 FTE staffed 09:00-17:00 Mon-Fri = 400 FTE-hours = 10 FTE a week, whatever the row spacing
    (RB8-1: 15-minute rows under Settings 30 gave 20, hourly gave 5, hourly under Settings 15 gave 2.5)."""
    res = compute(_fte_plan("Voice", setting, demand_rows=_fte_rows(step)))
    assert _row(res, "upper", "FTE Required (#)")[MON.isoformat()] == pytest.approx(10.0, abs=0.01)
    noted = any(f"every {step} minutes" in w for w in res["meta"]["warnings"])
    assert noted == (step != setting)


def test_interval_view_lists_every_uploaded_fte_demand_interval():
    iv = compute(_fte_plan("Voice", 30, demand_rows=_fte_rows(15)), "interval", interval_date=MON.isoformat())
    req = {k: v for k, v in _row(iv, "upper", "FTE Required (#)").items() if k != "metric" and v}
    assert len(req) == 32 and "09:15" in req       # every second 15-minute row used to be hidden


@pytest.mark.parametrize("step", [15, 30, 60])
def test_billable_fte_interval_rows_use_their_own_spacing(step):
    """FTE Based: 10 billable FTE in every interval is 10 FTE of work (14.29 with 30 % shrinkage) at
    any spacing (RB8-1: 28.57 / 14.29 / 7.14 for 15 / 30 / 60-minute rows)."""
    rows = [{**r, "billable_fte": r.pop("total_fte")} for r in _fte_rows(step)]
    res = compute(_fte_plan("Voice", 30, ptype="FTE Based", timeseries={"voice_forecast": rows}))
    assert _row(res, "upper", "FTE Required (#)")[MON.isoformat()] == pytest.approx(10 / 0.7, abs=0.01)


@pytest.mark.parametrize("voice_first", [True, False])
def test_blended_fte_demand_reads_each_channel_at_its_own_grain(voice_first):
    """Voice by 30-minute interval (10 FTE) + Back Office by week (40 FTE) = 50 FTE in either order
    (RB8-6: the first row's grain was used for every row: 10.5 or 840)."""
    voice = _fte_rows(30)
    bo = [{"date": MON.isoformat(), "total_fte": 40, "_grain": "week", "channel": "Back Office"}]
    rows = voice + bo if voice_first else bo + voice
    res = compute(_fte_plan("Voice, Back Office", 30, demand_rows=rows))
    assert _row(res, "upper", "FTE Required (#)")[MON.isoformat()] == pytest.approx(50.0, abs=0.01)
    assert res["meta"].get("demand_grain") == "interval"


def test_blended_channels_keep_their_own_interval_length():
    """Voice every 15 minutes and Chat every 30 on the same day: each sized at its own length."""
    from app.calc.engine import Demand, _note_spacing
    class _Ctx:
        span = type("S", (), {"days": [MON]})()
        def settings(self, d):
            return {"interval_minutes": 30}
    dem = Demand()
    _note_spacing(_Ctx(), dem, "Voice", {MON: 15})
    _note_spacing(_Ctx(), dem, "Chat", {MON: 30})
    _note_spacing(_Ctx(), dem, "Voice", {MON: 30})          # a second Voice queue: the finer one stays
    assert dem.ivl_minutes[MON] == 15                       # the view's grid shows every row
    assert dem.ivl_by_kind[("voice", MON)] == 15 and dem.ivl_by_kind[("chat", MON)] == 30


# ---- Round 9 (RB9-3): one rule for the data's own spacing (the most common gap) ----

def test_interval_spacing_ignores_one_stray_row():
    """One row 15 minutes off a 30-minute grid made the whole day 15-minute: Monday 10.71 -> 9.02
    and the interval view 8.57 -> 14.29 per slot with empty :15/:45 slots."""
    times = [f"{m // 60:02d}:{m % 60:02d}" for m in range(9 * 60, 17 * 60, 30)] + ["12:15"]
    assert interval_spacing([(MON, t, {}, "interval") for t in times]) == {MON: 30}
    base = _voice(30, 30)
    stray = _voice(30, 30)
    stray.timeseries["voice_forecast"].append({"date": MON.isoformat(), "interval": "12:15", "volume": 1, "aht_sec": 300,
                                                "_grain": "interval"})
    want = _row(compute(base, "day"), "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    day = compute(stray, "day")
    got = _row(day, "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    assert want <= got <= want * 1.02                       # one extra call, not a different interval length
    assert not any("every 15 minutes" in w for w in day["meta"]["warnings"])


def test_twenty_minute_rows_warn():
    """20 minutes is not an interval length the plan takes: the day used Settings silently."""
    day = compute(_voice(20, 30), "day")
    assert any("every 20 minutes" in w and "Settings (30)" in w for w in day["meta"]["warnings"])


def test_one_spacing_rule_for_engine_and_calculator():
    """The engine and the staffing calculator both use calc.intervals.dominant_gap (RB8-3 fixed
    the calculator only, RB9-3 found the engine still on the smallest gap)."""
    import inspect

    from app import staffing
    for fn in (interval_spacing, staffing.data_interval_minutes):
        src = inspect.getsource(fn)
        assert "dominant_gap(" in src and "min(gaps)" not in src, fn.__name__


def test_interval_view_blended_mixed_spacing_is_flat():
    """RB9-4: Voice every 15 minutes + Chat every 30: the chat requirement counted only in its
    start slot, so the view saw-toothed (14.29 / 8.57). Every 15-minute slot carries both."""
    voice = [{"date": MON.isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 10, "aht_sec": 300,
              "_grain": "interval"} for m in range(8 * 60, 10 * 60, 15)]
    chat = [{"date": MON.isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 20, "aht_sec": 300,
             "_grain": "interval"} for m in range(8 * 60, 10 * 60, 30)]
    s = {"shrinkage_pct": 0.3, "interval_minutes": 30}
    p = {**_plan("Voice"), "channel": "Voice, Chat"}
    inp = PlanInputs(plan=p, settings_for=lambda d: s, timeseries={"voice_forecast": voice, "chat_forecast": chat})
    iv = compute(inp, "interval", interval_date=MON.isoformat())
    req = {k: v for k, v in _row(iv, "upper", "FTE Required (#)").items() if k != "metric" and v}
    slots = ["08:00", "08:15", "08:30", "08:45"]
    assert len({round(req[k], 2) for k in slots}) == 1, {k: req[k] for k in slots}
    fc = _row(iv, "fw", "Forecast")
    assert fc["08:00"] == pytest.approx(10 + 20 / 2) and fc["08:15"] == pytest.approx(10 + 20 / 2)
    day = _row(compute(inp, "day"), "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    assert day > 0                                       # day totals are unchanged by the view


def test_spread_queue_uses_its_own_shrinkage():
    """Review on #111: the spread FTE used the blended slot's FTE per agent, not the coarse channel's."""
    from app.calc.engine import _spread_coarse_queues
    slots = {"08:00": {"Agents Required (#)": 10.0, "FTE Required (#)": 10 / 0.7 + 4 / 0.5, "Forecast": 30.0,
                       "_queues": {"Voice": {"agents": 6.0, "contacts": 10.0, "minutes": 15, "fte": 6 / 0.7},
                                   "Chat": {"agents": 4.0, "contacts": 20.0, "minutes": 30, "fte": 4 / 0.5}}},
             "08:15": {"Agents Required (#)": 6.0, "FTE Required (#)": 6 / 0.7, "Forecast": 10.0,
                       "_queues": {"Voice": {"agents": 6.0, "contacts": 10.0, "minutes": 15, "fte": 6 / 0.7}}}}
    out = _spread_coarse_queues(slots, 15)
    assert out["08:15"]["FTE Required (#)"] == pytest.approx(6 / 0.7 + 4 / 0.5)
    assert out["08:00"]["Forecast"] == pytest.approx(20) and out["08:15"]["Forecast"] == pytest.approx(20)


def test_sparse_day_keeps_the_files_spacing():
    """RB10-10 (decision: one length per upload): a quiet day whose empty 15-minute slots were
    left out read as 30-minute data (+33 %), with a warning that the data was every 30 minutes."""
    days = [MON + dt.timedelta(days=i) for i in range(2)]
    full = [{"date": days[0].isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 6, "aht_sec": 300,
             "_grain": "interval"} for m in range(8 * 60, 18 * 60, 15)]
    sparse = [{"date": days[1].isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 3, "aht_sec": 300,
               "_grain": "interval"} for m in range(8 * 60, 10 * 60, 30)]
    zeros = [{**r, "interval": f"{int(r['interval'][:2]):02d}:{int(r['interval'][3:]) + 15:02d}", "volume": 0} for r in sparse]
    s = {"shrinkage_pct": 0.3, "interval_minutes": 30}
    p = {**_plan("Voice"), "end_week": MON.isoformat()}
    def day_req(rows):
        res = compute(PlanInputs(plan=p, settings_for=lambda d: s, timeseries={"voice_forecast": rows}), "day")
        return _row(res, "upper", "FTE Required @ Forecast Volume")[days[1].isoformat()], res["meta"]["warnings"]
    left_out, warnings = day_req(full + sparse)
    written, _w = day_req(full + sparse + zeros)
    assert left_out == pytest.approx(written, abs=0.01)
    assert not any("every 30 minutes" in w for w in warnings)


def test_odd_day_in_a_file_with_a_length_is_still_reported():
    """Review on #118: a 20-minute day inside a 15-minute file took the file's length silently."""
    day0 = [{"date": MON.isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 6, "aht_sec": 300,
             "_grain": "interval"} for m in range(8 * 60, 18 * 60, 15)]
    day1 = [{"date": (MON + dt.timedelta(days=1)).isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 6,
             "aht_sec": 300, "_grain": "interval"} for m in range(8 * 60, 18 * 60, 20)]
    res = compute(PlanInputs(plan=_plan("Voice"), settings_for=lambda d: {"shrinkage_pct": 0.3, "interval_minutes": 30},
                             timeseries={"voice_forecast": day0 + day1}))
    assert any("every 20 minutes" in w and "file's own length (15 minutes)" in w for w in res["meta"]["warnings"])


def _ivl(minutes, volume, step, until=10 * 60):
    return [{"date": MON.isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": volume, "aht_sec": 300,
             "_grain": "interval"} for m in range(minutes, until, step)]


def test_interval_view_with_deflection_spreads_gross_and_deflected_volume():
    """RB10-4: with a deflection initiative, FTE Saved read the unspread gross grid (-5.71 in
    every :15/:45 slot) and Deflected Volume stayed in the chat row's start slot."""
    init = {"id": "c1", "name": "Bot", "channel": "Chat", "start_date": MON.isoformat(), "target_pct": 20,
            "ramp_weeks": 0, "status": "active"}
    s = {"shrinkage_pct": 0.3, "chat_shrinkage_pct": 0.3, "interval_minutes": 30}
    p = {**_plan("Voice"), "channel": "Voice, Chat"}
    inp = PlanInputs(plan=p, settings_for=lambda d: s, deflection=[init],
                     timeseries={"voice_forecast": _ivl(8 * 60, 10, 15), "chat_forecast": _ivl(8 * 60, 20, 30)})
    iv = compute(inp, "interval", interval_date=MON.isoformat())
    saved = {k: v for k, v in _row(iv, "upper", engine.FTE_SAVED_ROW).items() if k != "metric"}
    cut = _row(iv, "fw", "Deflected Volume (#)")
    for a, b in (("08:00", "08:15"), ("08:30", "08:45")):
        assert saved[a] >= -1e-9 and saved[b] >= -1e-9
        assert saved[a] == pytest.approx(saved[b])
        assert cut[a] == pytest.approx(2) and cut[b] == pytest.approx(2)        # 20 % of 20 chats, split


def test_interval_view_blended_fte_demand_mixed_spacing_is_flat():
    """RB10-5: an FTE Demand Based plan with Voice every 15 minutes and Chat every 30 read 16 / 10."""
    rows = ([{"date": MON.isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "channel": "Voice", "total_fte": 10,
              "_grain": "interval", "_given": "total"} for m in range(8 * 60, 10 * 60, 15)]
            + [{"date": MON.isoformat(), "interval": f"{m // 60:02d}:{m % 60:02d}", "channel": "Chat", "total_fte": 6,
                "_grain": "interval", "_given": "total"} for m in range(8 * 60, 10 * 60, 30)])
    p = {**_plan("Voice"), "plan_type": "FTE Demand Based", "channel": "Voice, Chat"}
    inp = PlanInputs(plan=p, settings_for=lambda d: {"shrinkage_pct": 0.3, "interval_minutes": 30}, demand_rows=rows)
    iv = compute(inp, "interval", interval_date=MON.isoformat())
    req = _row(iv, "upper", "FTE Required (#)")
    assert [round(req[k], 2) for k in ("08:00", "08:15", "08:30", "08:45")] == [16.0] * 4


def test_interval_view_includes_a_daily_chat_queue():
    """RC10-7 (decision: spread over the open hours): Voice every 30 minutes and Chat as a day
    total; the interval view left Chat out with no note, half the day's requirement."""
    s = {"shrinkage_pct": 0.3, "chat_shrinkage_pct": 0.3, "interval_minutes": 30, "open_hours_per_day": 10}
    chat = [{"date": MON.isoformat(), "volume": 1200, "aht_sec": 600, "_grain": "day"}]
    p = {**_plan("Voice"), "channel": "Voice, Chat"}
    both = PlanInputs(plan=p, settings_for=lambda d: s,
                      timeseries={"voice_forecast": _ivl(8 * 60, 60, 30, 18 * 60), "chat_forecast": chat})
    voice_only = PlanInputs(plan=_plan("Voice"), settings_for=lambda d: s,
                            timeseries={"voice_forecast": _ivl(8 * 60, 60, 30, 18 * 60)})
    iv_b = _row(compute(both, "interval", interval_date=MON.isoformat()), "upper", "FTE Required (#)")
    iv_v = _row(compute(voice_only, "interval", interval_date=MON.isoformat()), "upper", "FTE Required (#)")
    day_b = _row(compute(both, "day"), "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    day_v = _row(compute(voice_only, "day"), "upper", "FTE Required @ Forecast Volume")[MON.isoformat()]
    chat_slot = iv_b["08:00"] - iv_v["08:00"]
    assert chat_slot > 0
    # The same chat queue in each of the 20 open half-hours: its FTE-hours in the interval view
    # equal what the day view adds for Chat (40 h week over 5 days = 8 h per FTE-day).
    chat_hours = sum((iv_b.get(k) or 0) - (iv_v.get(k) or 0) for k in iv_b if k != "metric") * 0.5
    assert chat_hours == pytest.approx((day_b - day_v) * 8, rel=0.01)
    fc = _row(compute(both, "interval", interval_date=MON.isoformat()), "fw", "Forecast")
    assert fc["08:00"] == pytest.approx(60 + 1200 / 20)


def _interval_day(channel, settings=None, **ts):
    s = {"shrinkage_pct": 0.3, "chat_shrinkage_pct": 0.3, "interval_minutes": 30, "open_hours_per_day": 10, **(settings or {})}
    return compute(PlanInputs(plan=_plan(channel), settings_for=lambda d: s, timeseries=ts), "interval", interval_date=MON.isoformat())


def _shown(res):
    return sum(v or 0 for k, v in _row(res, "fw", "Forecast").items() if k != "metric")


def test_interval_view_shows_rows_that_start_off_the_hour():
    """Hourly rows from 08:30 matched no column of the hourly grid: the view was blank."""
    iv = _interval_day("Voice", voice_forecast=_ivl(8 * 60 + 30, 100, 60, 18 * 60))
    fc = _row(iv, "fw", "Forecast")
    assert len(iv["meta"]["periods"]) == 48 and _shown(iv) == pytest.approx(1000)
    assert fc["08:30"] == fc["09:00"] == pytest.approx(50) and not fc["08:00"]
    assert _row(iv, "upper", "FTE Required (#)")["08:30"] > 0


def test_interval_view_uses_a_grid_every_channel_fits():
    # Voice every 10 minutes and Chat every 15: Chat's 08:15 and 08:45 rows were dropped.
    iv = _interval_day("Voice, Chat", voice_forecast=_ivl(8 * 60, 20, 10), chat_forecast=_ivl(8 * 60, 30, 15))
    assert _shown(iv) == pytest.approx(12 * 20 + 8 * 30)
    # Hourly Voice and Chat as a day total at the 30-minute setting: half the chats were missing.
    chat = [{"date": MON.isoformat(), "volume": 1200, "aht_sec": 600, "_grain": "day"}]
    iv = _interval_day("Voice, Chat", voice_forecast=_ivl(8 * 60, 120, 60, 18 * 60), chat_forecast=chat)
    assert _shown(iv) == pytest.approx(2400)


def test_one_stray_row_does_not_split_the_interval_grid():
    rows = _ivl(8 * 60, 100, 30, 18 * 60)
    iv = _interval_day("Voice", voice_forecast=[*rows, {**rows[0], "interval": "12:15", "volume": 1}])
    assert len(iv["meta"]["periods"]) == 48


def test_fte_demand_rows_at_an_unsupported_spacing_are_reported():
    rows = [{"date": MON.isoformat(), "interval": f"{h:02d}:{m:02d}", "productive_fte": 10, "_grain": "interval",
             "_given": "productive"} for h in range(8, 16) for m in (0, 20, 40)]
    res = compute(PlanInputs(plan={**_plan("Voice"), "plan_type": "FTE Demand Based"}, demand_rows=rows,
                             settings_for=lambda d: {"shrinkage_pct": 0.3, "interval_minutes": 30}), "day")
    assert any("every 20 minutes" in w for w in res["meta"]["warnings"])
