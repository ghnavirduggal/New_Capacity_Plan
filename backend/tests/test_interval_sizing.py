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
