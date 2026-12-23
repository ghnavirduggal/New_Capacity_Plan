"""Round-12 small calculation and intake fixes (RB12-6, RB12-7, RB12-12, RB12-13, RC12-10)."""

from __future__ import annotations

import datetime as dt
import io

import pytest


def test_feed_xlsx_time_formatted_aht_reads_seconds():
    """RB12-6: an Excel mm:ss AHT cell reached feeds and API pushes as a time object and was
    refused; the browser path read the same file as 330 s. The reader now gives "HH:MM:SS"."""
    from openpyxl import Workbook

    from app.calc.util import duration_seconds
    from app.fileparse import _read_xlsx

    wb = Workbook()
    ws = wb.active
    ws.append(["date", "aht"])
    ws.append([dt.date(2030, 1, 7), dt.time(0, 5, 30)])
    ws.append([dt.date(2030, 1, 8), dt.timedelta(minutes=6)])
    buf = io.BytesIO()
    wb.save(buf)
    rows = _read_xlsx(buf.getvalue())
    assert [r["aht"] for r in rows] == ["00:05:30", "00:06:00"]
    assert [duration_seconds(r["aht"]) for r in rows] == [330.0, 360.0]


def _bo(monkeypatch, settings, **ts):
    from app.calc import engine
    from app.calc.engine import PlanInputs, compute

    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    mon = dt.date(2030, 1, 7)
    p = {"plan_type": "Volume Based", "start_week": mon.isoformat(), "end_week": (mon + dt.timedelta(weeks=3)).isoformat(),
         "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8, **settings}
    res = compute(PlanInputs(plan=p, settings_for=lambda d: s, timeseries=ts))
    row = lambda m: next(r for r in res["upper"] if r["metric"] == m).get(mon.isoformat())  # noqa: E731
    return row


@pytest.mark.parametrize("model", [{}, {"bo_capacity_model": "tat_window", "bo_tat_days": 5}])
def test_bo_opening_backlog_not_in_empty_actual_or_tactical(monkeypatch, model):
    """RB12-7: with no actuals or tactical data, the opening backlog alone made FTE Required @
    Actual Volume 8.4 and a tactical gap of -8.4."""
    mon = dt.date(2030, 1, 7)
    fc = [{"date": (mon + dt.timedelta(weeks=w, days=d)).isoformat(), "items": 1000, "sut_sec": 360, "_grain": "day"}
          for w in range(4) for d in range(5)]
    row = _bo(monkeypatch, {"bo_opening_backlog": 2000, **model}, bo_forecast=fc)
    assert row("FTE Required @ Forecast Volume")
    assert not row("FTE Required @ Actual Volume")
    assert row("FTE Over/Under vs Tactical") in (None, 0)
    if model:
        return    # the TAT model reads the backlog in place of pre-plan arrivals, so totals match
    # With actuals in the backlog window, the backlog is part of the actual requirement.
    with_actuals = _bo(monkeypatch, {"bo_opening_backlog": 2000, **model}, bo_forecast=fc, bo_actual=fc)
    no_backlog = _bo(monkeypatch, model, bo_forecast=fc, bo_actual=fc)
    assert with_actuals("FTE Required @ Actual Volume") > no_backlog("FTE Required @ Actual Volume")


@pytest.mark.parametrize("open_h, ivl", [(7.5, 60), (10.25, 30), (10, 30)])
def test_interval_view_day_total_matches_day(monkeypatch, open_h, ivl):
    """RB12-12: 7.5 open hours at 60-min intervals were laid into 8 slots (640 of 600 calls);
    10.25 h at 30 min into 20 (585)."""
    from app.calc import engine
    from app.calc.engine import PlanInputs, compute

    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    mon = dt.date(2030, 1, 7)
    p = {"plan_type": "Volume Based", "start_week": mon.isoformat(), "end_week": mon.isoformat(), "channel": "Voice",
         "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"shrinkage_pct": 0.3, "hours_per_fte": 8, "open_hours_per_day": open_h, "interval_minutes": ivl}
    inp = PlanInputs(plan=p, settings_for=lambda d: s,
                     timeseries={"voice_forecast": [{"date": mon.isoformat(), "volume": 600, "aht_sec": 300, "_grain": "day"}]})
    iv = compute(inp, grain="interval", interval_date=mon.isoformat())
    rows = iv["upper"] + sum(iv["tables"].values(), [])
    fc = next(r for r in rows if r["metric"] == "Forecast")
    assert sum(v for k, v in fc.items() if k != "metric" and isinstance(v, (int, float))) == pytest.approx(600, abs=0.1)   # slots are shown to 2 decimals


@pytest.mark.parametrize("why", ["overtime cap (no supply to work overtime)",
                                 "overtime cap (max overtime % is 0, Settings › Cost)",
                                 "overtime cap (max overtime % already used by planned overtime)"])
def test_unmet_reason_overtime_says_why_the_cap_is_zero(why):
    """RB12-13: a zero overtime cap always read "already used by planned overtime", also for a
    team with no supply or a 0 % setting. The reason is recorded where the cap is worked out."""
    from app.calc import optimiser as O

    p = O.PlanModel(plan_id=1, name="P", weeks=["2030-01-07"], gap={"2030-01-07": 5.0}, spare={}, ft_hours=40.0,
                    ot_cap_fte={"2030-01-07": 0.0}, ot_cost_fte={"2030-01-07": 1000.0}, ot_why={"2030-01-07": why})
    levers = O.Levers(hiring=False, overtime=True)
    reasons = O._binding(p, "2030-01-07", levers, [], {}, {}, {}, {}, {}, {}, None, None, None, {1: p}, None)
    assert why in reasons


def test_optimiser_records_why_the_overtime_cap_is_zero():
    import inspect

    from app.routers import optimiser as R
    src = inspect.getsource(R)
    assert "no supply to work overtime" in src and "max overtime % is 0" in src and "ot_why=ot_why" in src


def test_negative_duration_cell_keeps_its_sign():
    """Review on #143: -330 s was formatted as "-1:54:30"."""
    from app.fileparse import _cell
    assert _cell(dt.timedelta(seconds=-330)) == "-00:05:30"


def test_partial_last_slot_spreads_only_over_its_part(monkeypatch):
    """Review on #143: the partial last slot kept the full interval length, so a finer grid on
    the same day spread its contacts over time it does not cover. Day totals still hold."""
    from app.calc import engine
    from app.calc.engine import PlanInputs, compute

    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    mon = dt.date(2030, 1, 7)
    p = {"plan_type": "Volume Based", "start_week": mon.isoformat(), "end_week": mon.isoformat(), "channel": "Voice, Chat",
         "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"shrinkage_pct": 0.3, "hours_per_fte": 8, "open_hours_per_day": 7.5, "interval_minutes": 60}
    voice = [{"date": mon.isoformat(), "interval": f"{h:02d}:{m:02d}", "volume": 10, "aht_sec": 300}
             for h in range(8, 16) for m in (0, 15, 30, 45)]
    inp = PlanInputs(plan=p, settings_for=lambda d: s, timeseries={
        "voice_forecast": voice, "chat_forecast": [{"date": mon.isoformat(), "volume": 600, "aht_sec": 300, "_grain": "day"}]})
    iv = compute(inp, grain="interval", interval_date=mon.isoformat())
    rows = iv["upper"] + sum(iv["tables"].values(), [])
    fc = next(r for r in rows if r["metric"] == "Forecast")
    total = sum(v for k, v in fc.items() if k != "metric" and isinstance(v, (int, float)))
    assert total == pytest.approx(600 + 10 * len(voice), abs=0.5)
