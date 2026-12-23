"""Round 11 low findings in the calculation: RB11-7 (TAT pre-plan days), RB11-11 (TAT setting
cap), RB11-12 (a day-total channel's interval block cut at midnight)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute, validate_general_settings

iso = dt.date.isoformat
MON = dt.date(2030, 1, 7)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def _plan(channel, weeks=1):
    return {"plan_type": "Volume Based", "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=weeks - 1)),
            "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}


def _row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


def test_a_late_first_slot_does_not_cut_a_day_total_channel_at_midnight():
    S = {"shrinkage_pct": 0.3, "hours_per_fte": 8, "open_hours_per_day": 10, "interval_minutes": 30}
    chat = [{"date": iso(MON), "volume": 600, "aht_sec": 600, "_grain": "day"}]

    def contacts(start_hour):
        voice = [{"date": iso(MON), "interval": f"{h:02d}:{m:02d}", "volume": 20, "aht_sec": 300, "_grain": "interval"}
                 for h in range(start_hour, start_hour + 6) for m in (0, 30)]
        res = compute(PlanInputs(plan=_plan("Voice, Chat"), settings_for=lambda d: S,
                                 timeseries={"voice_forecast": voice, "chat_forecast": chat}), grain="interval", interval_date=iso(MON))
        return sum(v for k, v in _row(res, "fw", "Forecast").items() if k != "metric" and v)
    assert contacts(18) == pytest.approx(contacts(8)) == pytest.approx(240 + 600)


def test_tat_setting_rule_matches_the_engine_cap():
    assert validate_general_settings({"bo_tat_days": 60}) == []
    assert validate_general_settings({"bo_tat_days": 61})


def test_pre_plan_days_follow_the_first_weeks_weekday_shape():
    """A Monday-peaked week: week 1 needed 12.5 % more than the same week later (pre-plan days
    copied the Monday)."""
    S = {"bo_shrinkage_pct": 0.3, "hours_per_fte": 8, "bo_capacity_model": "tat_window", "bo_tat_days": 3, "util_bo": 0.85}
    shape = [400, 150, 150, 150, 150]
    rows = [{"date": iso(MON + dt.timedelta(weeks=w, days=d)), "items": shape[d], "sut_sec": 600, "_grain": "day"}
            for w in range(6) for d in range(5)]
    res = compute(PlanInputs(plan=_plan("Back Office", weeks=6), settings_for=lambda d: S, timeseries={"bo_forecast": rows}))
    req = _row(res, "upper", "FTE Required @ Forecast Volume")
    assert req[iso(MON)] == pytest.approx(req[iso(MON + dt.timedelta(weeks=5))], rel=0.01)


def test_close_gap_hire_cost_equals_the_engines_cost_after_apply():
    """RB11-5: close-the-gap priced 250,000 for a class the engine then costs at 240,000: nesting
    weeks were paid as trainee weeks AND as production output."""
    from app.calc.cost import CostConfig, close_gap
    from app.routers import planning as P
    W = [MON + dt.timedelta(weeks=i) for i in range(30)]
    p = {"plan_type": "FTE Demand Based", "start_week": iso(W[0]), "end_week": iso(W[-1]), "channel": "Back Office",
         "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    dem = [{"week": iso(w), "total_fte": (10 if i < 12 else 20)} for i, w in enumerate(W)]
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(10)]
    cost = CostConfig(settings_for=lambda d: {"annual_cost_per_fte": 52000, "cost_per_hire": 0, "max_overtime_pct": 0},
                      as_of=dt.date(2030, 1, 1))
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8, "throughput_train_pct": 100,
         "throughput_nest_pct": 100, "nesting_weeks": 2, "nesting_productivity_pct": [50]}
    inp = lambda **kw: PlanInputs(plan=p, settings_for=lambda d: s, demand_rows=dem, roster=roster, cost=cost, **kw)  # noqa: E731
    h = P._solve_hiring_plan(inp(), {"training_weeks": 4, "nesting_weeks": 2})
    solved = {"shortfall": h["shortfall"], "added": h["out"]["added"], "added_paid": h["out"]["added_paid"],
              "residual": h["residual"], "classes": h["classes"], "too_soon": h["too_soon"]}
    out = close_gap(cost, h["weeks"], h["req"], h["sup"], 40.0, dt.date(2030, 1, 1), solved, 4, 2, h["ot_hours"],
                    avail_hours=h["avail"])
    hire = next(o for o in out["options"] if o["key"] == "hiring")
    cls = [{"class_reference": "X", "grads_needed": c["grads_needed"], "emp_type": "full-time", "status": "tentative",
            "training_start": c["start_date"], "training_weeks": 4, "nesting_weeks": 2} for c in h["classes"]]
    after, before = compute(inp(classes=cls)), compute(inp())
    tot = lambda res, m: sum(v for k, v in next(r for r in res["cost"]["rows"] if r["metric"] == m).items()  # noqa: E731
                             if k != "metric" and v)
    engine_delta = tot(after, "Supply Cost") - tot(before, "Supply Cost") + tot(after, "Hiring Cost")
    assert hire["cost"] == pytest.approx(engine_delta, rel=0.005), (hire["cost"], engine_delta)


def test_interval_aht_of_a_blended_slot_is_contact_weighted():
    """RC11-6: Voice 20 contacts at 300 s plus Chat at 600 s in one slot showed 300 s."""
    S = {"shrinkage_pct": 0.3, "hours_per_fte": 8, "open_hours_per_day": 10, "interval_minutes": 30}
    voice = [{"date": iso(MON), "interval": "09:00", "volume": 20, "aht_sec": 300, "_grain": "interval"}]
    chat = [{"date": iso(MON), "interval": "09:00", "volume": 10, "aht_sec": 600, "_grain": "interval"}]
    res = compute(PlanInputs(plan=_plan("Voice, Chat"), settings_for=lambda d: S,
                             timeseries={"voice_forecast": voice, "chat_forecast": chat}), grain="interval", interval_date=iso(MON))
    aht = _row(res, "fw", "Forecast AHT/SUT")
    col = next(k for k in aht if k != "metric" and "09:00" in k)
    assert aht[col] == pytest.approx((20 * 300 + 10 * 600) / 30, rel=0.01)


def test_leavers_typed_above_headcount_are_applied_up_to_it_and_said():
    """RC11-5 (decision: save and warn): 12 leavers typed over 8 people showed 8, without a word."""
    S = {"bo_shrinkage_pct": 0.3, "hours_per_fte": 8}
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2020-01-01"} for i in range(8)]
    wk = iso(MON + dt.timedelta(weeks=1))
    p = {**_plan("Back Office", weeks=3), "plan_type": "FTE Demand Based"}
    res = compute(PlanInputs(plan=p, settings_for=lambda d: S, roster=roster,
                             demand_rows=[{"week": iso(MON + dt.timedelta(weeks=i)), "total_fte": 8} for i in range(3)],
                             overrides={"attr": {"Planned Attrition HC (#)": {wk: 12}}}))
    warns = [w for w in res["meta"]["warnings"] if w.startswith("Planned Attrition HC (#)")]
    assert len(warns) == 1 and "12 leavers typed" in warns[0] and wk in warns[0], res["meta"]["warnings"]


def test_blended_slot_with_a_day_total_channel_weights_as_typed_ahts():
    """Review on #127: a day-total Chat queue carried the concurrency-adjusted AHT (400 s), not 600 s."""
    S = {"shrinkage_pct": 0.3, "hours_per_fte": 8, "open_hours_per_day": 10, "interval_minutes": 30}
    voice = [{"date": iso(MON), "interval": f"{h:02d}:{m:02d}", "volume": 20, "aht_sec": 300, "_grain": "interval"}
             for h in range(8, 18) for m in (0, 30)]
    chat = [{"date": iso(MON), "volume": 200, "aht_sec": 600, "_grain": "day"}]          # 10 a slot over 20 slots
    res = compute(PlanInputs(plan=_plan("Voice, Chat"), settings_for=lambda d: S,
                             timeseries={"voice_forecast": voice, "chat_forecast": chat}), grain="interval", interval_date=iso(MON))
    aht = _row(res, "fw", "Forecast AHT/SUT")
    col = next(k for k in aht if k != "metric" and "09:00" in k)
    assert aht[col] == pytest.approx((20 * 300 + 10 * 600) / 30, rel=0.01)


def test_pre_plan_days_without_first_week_data_are_not_zero():
    """Review on #127: a first-week workday with no data made every earlier such weekday a 0, so
    the backlog those days leave on the plan's first Monday and Tuesday was missing (5.6, not 7)."""
    S = {"bo_shrinkage_pct": 0.3, "hours_per_fte": 8, "bo_capacity_model": "tat_window", "bo_tat_days": 5, "util_bo": 0.85}
    rows = [{"date": iso(MON + dt.timedelta(weeks=w, days=d)), "items": 200, "sut_sec": 600, "_grain": "day"}
            for w in range(6) for d in range(5) if not (w == 0 and d == 2)]           # no Wednesday in week 1
    res = compute(PlanInputs(plan=_plan("Back Office", weeks=6), settings_for=lambda d: S, timeseries={"bo_forecast": rows}),
                  grain="day")
    req = _row(res, "upper", "FTE Required @ Forecast Volume")
    assert req[iso(MON)] == pytest.approx(7.0, abs=0.05) and req[iso(MON + dt.timedelta(days=1))] == pytest.approx(7.0, abs=0.05)
