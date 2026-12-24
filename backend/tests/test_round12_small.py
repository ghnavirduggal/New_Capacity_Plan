"""Round-12 small calculation and intake fixes (RB12-6, RB12-7, RB12-12, RB12-13, RC12-10)."""

from __future__ import annotations

import datetime as dt
import io

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute

MON = dt.date(2030, 1, 7)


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


def _bo(monkeypatch, settings, today=dt.date(2030, 1, 1), **ts):
    monkeypatch.setattr(engine, "TODAY", lambda: today)
    p = {"plan_type": "Volume Based", "start_week": MON.isoformat(), "end_week": (MON + dt.timedelta(weeks=3)).isoformat(),
         "channel": "Back Office", "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8, **settings}
    res = compute(PlanInputs(plan=p, settings_for=lambda d: s, timeseries=ts))
    row = lambda m: next(r for r in res["upper"] if r["metric"] == m).get(MON.isoformat())  # noqa: E731
    return row


@pytest.mark.parametrize("model", [{}, {"bo_capacity_model": "tat_window", "bo_tat_days": 5}])
def test_bo_opening_backlog_not_in_empty_actual_or_tactical(monkeypatch, model):
    """RB12-7: with no actuals or tactical data, the opening backlog alone made FTE Required @
    Actual Volume 8.4 and a tactical gap of -8.4."""
    fc = [{"date": (MON + dt.timedelta(weeks=w, days=d)).isoformat(), "items": 1000, "sut_sec": 360, "_grain": "day"}
          for w in range(4) for d in range(5)]
    row = _bo(monkeypatch, {"bo_opening_backlog": 2000, **model}, bo_forecast=fc)
    assert row("FTE Required @ Forecast Volume")
    assert row("FTE Required @ Actual Volume") is None
    assert row("FTE Over/Under vs Tactical") in (None, 0)
    if model:
        return    # the TAT model reads the backlog in place of pre-plan arrivals, so totals match
    # With actuals in the backlog window, the backlog is part of a completed week's actual requirement.
    later = MON + dt.timedelta(weeks=1)
    with_actuals = _bo(monkeypatch, {"bo_opening_backlog": 2000, **model}, later, bo_forecast=fc, bo_actual=fc)
    no_backlog = _bo(monkeypatch, model, later, bo_forecast=fc, bo_actual=fc)
    assert with_actuals("FTE Required @ Actual Volume") > no_backlog("FTE Required @ Actual Volume")


def _interval_forecast(monkeypatch, channel, settings, **ts):
    """The Forecast row of the interval view on MON: slot -> contacts."""
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
    p = {"plan_type": "Volume Based", "start_week": MON.isoformat(), "end_week": MON.isoformat(), "channel": channel,
         "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    s = {"shrinkage_pct": 0.3, "hours_per_fte": 8, **settings}
    iv = compute(PlanInputs(plan=p, settings_for=lambda d: s, timeseries=ts), grain="interval", interval_date=MON.isoformat())
    fc = next(r for r in iv["upper"] + sum(iv["tables"].values(), []) if r["metric"] == "Forecast")
    return {k: v for k, v in fc.items() if k != "metric" and isinstance(v, (int, float))}


@pytest.mark.parametrize("open_h, ivl", [(7.5, 60), (10.25, 30), (10, 30)])
def test_interval_view_day_total_matches_day(monkeypatch, open_h, ivl):
    """RB12-12: 7.5 open hours at 60-min intervals were laid into 8 slots (640 of 600 calls);
    10.25 h at 30 min into 20 (585)."""
    fc = _interval_forecast(monkeypatch, "Voice", {"open_hours_per_day": open_h, "interval_minutes": ivl},
                            voice_forecast=[{"date": MON.isoformat(), "volume": 600, "aht_sec": 300, "_grain": "day"}])
    assert sum(fc.values()) == pytest.approx(600, abs=0.1)   # slots are shown to 2 decimals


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
    reasons = O._binding(p, "2030-01-07", levers, [], {}, {}, {}, {}, {}, None, None, None, {1: p}, None, {})
    assert why in reasons


@pytest.mark.parametrize("roster, max_ot, planned_h, why", [
    (0, 10, 0, "overtime cap (no supply to work overtime)"),
    (0, 0, 0, "overtime cap (no supply to work overtime)"),          # both true: the missing team is said first
    (10, 0, 0, "overtime cap (max overtime % is 0, Settings › Cost)"),
    (10, 10, 50, "overtime cap (max overtime % already used by planned overtime)"),    # 10% of 400 h is 40 h
])
def test_optimiser_records_why_the_overtime_cap_is_zero(monkeypatch, roster, max_ot, planned_h, why):
    """RB12-13, where the cap is worked out: 20 FTE needed, ``roster`` agents of 40 h."""
    from app.calc.cost import CostConfig
    from app.routers import optimiser as R

    today, w = dt.date(2030, 1, 1), MON.isoformat()
    monkeypatch.setattr(engine, "TODAY", lambda: today)
    plan = {"id": 1, "plan_name": "P", "plan_type": "FTE Demand Based", "start_week": w, "end_week": w, "channel": "Back Office",
            "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail", "sub_business_area": "Cards", "site": "Leeds"}
    inputs = PlanInputs(
        plan=plan, settings_for=lambda d: {}, demand_rows=[{"week": w, "total_fte": 20}],
        roster=[{"brid": f"b{i}", "role": "Agent", "ftpt_status": "FT"} for i in range(roster)],
        overrides={"fw": {"Overtime Hours (#)": {w: planned_h}}} if planned_h else {},
        cost=CostConfig(lambda d: {"annual_cost_per_fte": 52000, "max_overtime_pct": max_ot}, as_of=today))
    monkeypatch.setattr(R, "load_inputs", lambda *a, **k: inputs)
    model, meta = R._plan_model(None, plan, 1.0, {}, today)
    assert model is not None, meta
    assert model.gap[w] > 0 and model.ot_cap_fte[w] == 0
    assert model.ot_why[w] == why


def test_negative_duration_cell_keeps_its_sign():
    """Review on #143: -330 s was formatted as "-1:54:30"."""
    from app.fileparse import _cell
    assert _cell(dt.timedelta(seconds=-330)) == "-00:05:30"


def test_partial_last_slot_spreads_only_over_its_part(monkeypatch):
    """Review on #143: the partial last slot kept the full interval length, so a finer grid on
    the same day spread its contacts over time it does not cover. Day totals still hold."""
    voice = [{"date": MON.isoformat(), "interval": f"{h:02d}:{m:02d}", "volume": 10, "aht_sec": 300}
             for h in range(8, 16) for m in (0, 15, 30, 45)]
    fc = _interval_forecast(monkeypatch, "Voice, Chat", {"open_hours_per_day": 7.5, "interval_minutes": 60}, voice_forecast=voice,
                            chat_forecast=[{"date": MON.isoformat(), "volume": 600, "aht_sec": 300, "_grain": "day"}])
    assert sum(fc.values()) == pytest.approx(600 + 10 * len(voice), abs=0.5)
    # Chat's last slot is 15:00-15:30: its 40 chats are in the first two quarters, none after.
    assert [fc[k] for k in ("15:00", "15:15", "15:30", "15:45")] == [30, 30, 10, 10]
