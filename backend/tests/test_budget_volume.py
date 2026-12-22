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


def test_budget_requirement_independent_of_forecast_erlang():
    """RB9-9: a Voice budget was sized by scaling the forecast's Erlang hours in proportion, so
    the same budget needed 8.93 to 14.29 FTE depending on the forecast. It is now re-sized
    through Erlang: the same budget needs the same FTE whatever the forecast."""
    def interval_ts(per_ivl):
        return {"voice_forecast": [{"date": iso(W[0] + dt.timedelta(days=d)), "interval": f"{h:02d}:{m:02d}",
                                    "volume": per_ivl, "aht_sec": 300, "_grain": "interval"}
                                   for d in range(5) for h in range(8, 18) for m in (0, 30)]}
    budget = [{"week": iso(W[0]), "budget_volume": 2000, "budget_aht_sec": 300}]
    need = [20 - _upper(_run(budget, interval_ts(v)), "FTE Over/Under vs Budgeted")[iso(W[0])] for v in (10, 20, 40)]
    assert need[0] == pytest.approx(need[1], abs=0.01) and need[1] == pytest.approx(need[2], abs=0.01)
    # 2,000 calls over 100 half-hours = 20 per interval: the forecast of 20 needs exactly the same.
    same = _upper(_run(budget, interval_ts(20)), "FTE Required @ Forecast Volume")[iso(W[0])]
    assert need[1] == pytest.approx(same, abs=0.01)


# RB10-1 / RB10-9: every alternative volume (a budget, a typed Tactical Forecast) is sized
# exactly like the same volume uploaded, at every data grain and for every queue model.
ERL = {**ST, "daily_volume_sizing": "erlang", "open_hours_per_day": 10, "interval_minutes": 30, "target_sl": 0.8,
       "sl_seconds": 20, "bo_capacity_model": "erlang", "bo_hours_per_day": 8}


def _erl(budget=(), ts=None, channel="Voice", overrides=None, whatif=None):
    inputs = PlanInputs(plan=_plan(channel), settings_for=lambda d: ERL, timeseries=ts or {},
                        budget_rows=list(budget), roster=ROSTER, overrides=overrides or {})
    return compute(inputs, whatif=whatif)


def _daily(key, per_day, aht=300, vol_key="volume", aht_key="aht_sec"):
    return {key: [{"date": iso(w + dt.timedelta(days=d)), vol_key: per_day, aht_key: aht, "_grain": "day"}
                  for w in W for d in range(5)]}


def _need(res):
    supply = _upper(res, "Projected Supply HC")[iso(W[0])]
    return supply - _upper(res, "FTE Over/Under vs Budgeted")[iso(W[0])]


@pytest.mark.parametrize("channel,key", [("Voice", "voice_forecast"), ("Chat", "chat_forecast")])
def test_daily_budget_does_not_depend_on_the_forecast(channel, key):
    budget = [{"week": iso(W[0]), "budget_volume": 2000, "budget_aht_sec": 300}]
    need = [_need(_erl(budget, _daily(key, v), channel)) for v in (200, 400, 800)]
    assert need[0] == pytest.approx(need[1], abs=0.01) and need[1] == pytest.approx(need[2], abs=0.01)
    # The forecast of 400 a day (2,000 a week) needs exactly the budget's FTE.
    same = _upper(_erl(budget, _daily(key, 400), channel), "FTE Required @ Forecast Volume")[iso(W[0])]
    assert need[1] == pytest.approx(same, abs=0.01)


def test_back_office_erlang_budget_does_not_depend_on_the_forecast():
    """Blue's neighbour: the Back Office Erlang model was budget-scaled linearly too."""
    budget = [{"week": iso(W[0]), "budget_volume": 2000, "budget_sut_sec": 300}]
    need = [_need(_erl(budget, _daily("bo_forecast", v, vol_key="items", aht_key="sut_sec"), "Back Office"))
            for v in (200, 400, 800)]
    assert need[0] == pytest.approx(need[1], abs=0.01) and need[1] == pytest.approx(need[2], abs=0.01)


def test_budget_week_past_the_forecast_is_sized_through_erlang():
    """Decision RB10-1: a budget week with no forecast is spread over the working days and sized
    through Erlang like a weekly upload, not linearly (35 % low for small queues)."""
    budget = [{"week": iso(w), "budget_volume": 2000, "budget_aht_sec": 300} for w in W]
    res = _erl(budget, {"voice_forecast": [r for r in _daily("voice_forecast", 400)["voice_forecast"]
                                           if r["date"] < iso(W[1])]})
    supply = _upper(res, "Projected Supply HC")
    need = [supply[iso(w)] - _upper(res, "FTE Over/Under vs Budgeted")[iso(w)] for w in W]
    assert need[1] == pytest.approx(need[0], abs=0.01)
    assert need[1] > _fte(2000, 300) * 1.2               # linear (workload ÷ 85 %) under-sized it


def test_budget_aht_alone_equals_the_forecast_at_that_aht():
    budget = [{"week": iso(W[0]), "budget_aht_sec": 600}]
    need = _need(_erl(budget, _daily("voice_forecast", 400)))
    at_600 = _upper(_erl((), _daily("voice_forecast", 400, aht=600)), "FTE Required @ Forecast Volume")[iso(W[0])]
    assert need == pytest.approx(at_600, abs=0.01)


def test_typed_tactical_equals_the_same_volume_uploaded_and_follows_the_volume_dial():
    """RB10-9: 4,000 typed calls needed 21.43 FTE against 17.86 uploaded, and ignored the dial."""
    fc = _daily("voice_forecast", 400)
    typed = _erl((), fc, overrides={"fw": {"Tactical Forecast": {iso(W[0]): 4000}}})
    uploaded = _erl((), {**fc, "voice_tactical": _daily("voice_tactical", 800)["voice_tactical"]})
    req = lambda r: r["upper"]  # noqa: E731
    row = lambda r, m: next(x for x in req(r) if x["metric"] == m)[iso(W[0])]  # noqa: E731
    metric = "FTE Over/Under vs Tactical"
    assert row(typed, metric) == pytest.approx(row(uploaded, metric), abs=0.01)
    dialled = _erl((), fc, overrides={"fw": {"Tactical Forecast": {iso(W[0]): 4000}}}, whatif={"vol_delta": 10})
    assert row(dialled, metric) < row(typed, metric) - 0.5          # more volume, a bigger shortfall


def test_budget_on_a_deflected_channel_is_not_deflected():
    """Review on #115: a budget AHT alone keeps the forecast volume as uploaded (before
    deflection), and a budget volume is sized the same with or without an initiative."""
    init = {"id": "b1", "name": "Bot", "channel": "Voice", "start_date": iso(W[0]), "target_pct": 20,
            "ramp_weeks": 0, "status": "active"}
    fc = _daily("voice_forecast", 400)

    def need(budget, deflection):
        res = compute(PlanInputs(plan=_plan(), settings_for=lambda d: ERL, timeseries=fc, budget_rows=budget,
                                 roster=ROSTER, deflection=deflection))
        return _need(res)

    aht_only = [{"week": iso(W[0]), "budget_aht_sec": 600}]
    assert need(aht_only, [init]) == pytest.approx(need(aht_only, []), abs=0.01)
    volume = [{"week": iso(W[0]), "budget_volume": 2000, "budget_aht_sec": 300}]
    assert need(volume, [init]) == pytest.approx(need(volume, []), abs=0.01)


# ---------------------------------------------------------------------------- RB11-1

def _sparse_forecast():
    """Week 1 a full 15-minute grid, week 2 every other slot (quiet: empty slots left out)."""
    out = []
    for wk, step in ((0, 15), (1, 30)):
        for di in range(5):
            d = W[wk] + dt.timedelta(days=di)
            m = 8 * 60
            while m < 18 * 60:
                out.append({"date": iso(d), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 20, "aht_sec": 300,
                            "_grain": "interval"})
                m += step
    return out


def _tot(rows, w):
    return sum(r["volume"] for r in rows if dt.date.fromisoformat(r["date"]) - dt.timedelta(days=dt.date.fromisoformat(r["date"]).weekday()) == w)


def test_a_budget_on_a_sparse_week_only_is_sized_at_the_forecasts_interval_length():
    """The budget's own rows (one sparse week) had a 30-minute dominant gap: the same volume as
    the forecast needed 10.71 FTE against the forecast's 8.93."""
    fc = _sparse_forecast()
    both = _run([{"week": iso(w), "budget_volume": _tot(fc, w), "budget_aht_sec": 300} for w in W], {"voice_forecast": fc})
    one = _run([{"week": iso(W[1]), "budget_volume": _tot(fc, W[1]), "budget_aht_sec": 300}], {"voice_forecast": fc})
    req = _upper(one, "FTE Required @ Forecast Volume")[iso(W[1])]
    assert _upper(one, "FTE Over/Under vs Budgeted")[iso(W[1])] == pytest.approx(_upper(both, "FTE Over/Under vs Budgeted")[iso(W[1])])
    supply = _upper(one, "Projected Supply HC")[iso(W[1])]
    assert supply - _upper(one, "FTE Over/Under vs Budgeted")[iso(W[1])] == pytest.approx(req, abs=0.01)   # 8.93, not 10.71


def test_typing_one_tactical_week_does_not_resize_an_uploaded_tactical_week():
    """A 15-minute forecast and a 30-minute tactical upload: typing week 1 pooled its 15-minute
    copies with the uploaded rows, and week 2 (not typed) was resized (-17.86 to -16.07)."""
    fc = [{"date": iso(W[wk] + dt.timedelta(days=di)), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 20,
           "aht_sec": 300, "_grain": "interval"} for wk in (0, 1) for di in range(5) for m in range(8 * 60, 18 * 60, 15)]
    tac = [{"date": iso(W[wk] + dt.timedelta(days=di)), "interval": f"{m // 60:02d}:{m % 60:02d}", "volume": 40,
            "aht_sec": 300, "_grain": "interval"} for wk in (0, 1) for di in range(5) for m in range(8 * 60, 18 * 60, 30)]
    ts = {"voice_forecast": fc, "voice_tactical": tac}
    plain = compute(PlanInputs(plan=_plan(), settings_for=lambda d: ST, timeseries=ts, roster=ROSTER))
    typed = compute(PlanInputs(plan=_plan(), settings_for=lambda d: ST, timeseries=ts, roster=ROSTER,
                               overrides={"fw": {"Tactical Forecast": {iso(W[0]): 4000}}}))
    metric = next(m["metric"] for m in plain["upper"] if m["metric"].startswith("FTE Over/Under vs Tactical"))
    assert _upper(typed, metric)[iso(W[1])] == pytest.approx(_upper(plain, metric)[iso(W[1])])
