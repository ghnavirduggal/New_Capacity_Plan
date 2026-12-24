"""Calculation engine tests with hand-computed expectations."""

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.erlang import required_agents

MON = dt.date(2030, 1, 7)  # a Monday, safely in the future


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def plan(ptype="FTE Demand Based", weeks=4, channel="Back Office", **kw):
    p = {
        "plan_type": ptype, "start_week": MON.isoformat(),
        "end_week": (MON + dt.timedelta(weeks=weeks - 1)).isoformat(),
        "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail",
    }
    p.update(kw)
    return p


def inputs(p, settings=None, **kw):
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, "hours_per_fte": 8, **(settings or {})}
    return PlanInputs(plan=p, settings_for=lambda d: s, **kw)


def row(result, table, metric):
    rows = result["upper"] if table == "upper" else result["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


W0, W1, W2, W3 = (MON + dt.timedelta(weeks=i) for i in range(4))
iso = lambda d: d.isoformat()  # noqa: E731


# ---- FTE Demand Based ------------------------------------------------------

def test_weekly_productive_demand_grosses_up_for_shrinkage():
    res = compute(inputs(plan(), demand_rows=[{"week": iso(W0), "productive_fte": 10}]))
    assert row(res, "upper", "Productive FTE Required (#)")[iso(W0)] == pytest.approx(10)
    assert row(res, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(10 / 0.7, abs=0.01)
    assert row(res, "fw", "Implied Shrinkage %")[iso(W0)] == pytest.approx(30)
    assert res["meta"]["demand_grain"] == "week"


def test_total_only_derives_productive():
    res = compute(inputs(plan(), demand_rows=[{"week": iso(W0), "total_fte": 20}], settings={"bo_shrinkage_pct": 0.25}))
    assert row(res, "upper", "Productive FTE Required (#)")[iso(W0)] == pytest.approx(15)
    assert row(res, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(20)


def test_both_supplied_used_as_given_with_implied_shrinkage():
    res = compute(inputs(plan(), demand_rows=[{"week": iso(W0), "productive_fte": 12, "total_fte": 16}]))
    assert row(res, "fw", "Implied Shrinkage %")[iso(W0)] == pytest.approx(25)
    assert row(res, "fw", "Planned Shrinkage %")[iso(W0)] == pytest.approx(30)


def test_weekly_demand_viewed_daily_preserves_fte():
    res = compute(inputs(plan(), demand_rows=[{"week": iso(W0), "productive_fte": 10}]), grain="day")
    # 400 productive hours spread over Mon–Fri = 80 h/day = 10 FTE at 8 h/day; weekend 0.
    assert row(res, "upper", "Productive FTE Required (#)")[iso(W0)] == pytest.approx(10)
    assert row(res, "upper", "Productive FTE Required (#)")[iso(W0 + dt.timedelta(days=5))] == 0


def test_daily_demand_rolls_up_to_week_and_month():
    rows = [{"date": iso(W0 + dt.timedelta(days=i)), "productive_fte": 10} for i in range(5)]
    res_w = compute(inputs(plan(), demand_rows=rows))
    assert row(res_w, "upper", "Productive FTE Required (#)")[iso(W0)] == pytest.approx(10)  # 400h / 40h
    assert res_w["meta"]["demand_grain"] == "day"
    res_m = compute(inputs(plan(), demand_rows=rows), grain="month")
    jan = res_m["meta"]["periods"][0]
    # Plan covers Jan 7-31 2030: 19 working weekdays at 40h / 5 days each.
    workdays = 19
    assert row(res_m, "upper", "Productive FTE Required (#)")[jan] == pytest.approx(400 / (40 / 5 * workdays), abs=0.01)


def test_interval_voice_demand_rolls_up_and_shows_interval_view():
    rows = [{"date": iso(W0), "interval": "09:00", "productive_fte": 10}, {"date": iso(W0), "interval": "09:30", "productive_fte": 10}]
    p = plan(channel="Voice")
    res = compute(inputs(p, demand_rows=rows))
    # 2 × 30 min × 10 agents = 10 productive hours -> 0.25 FTE for the week.
    assert row(res, "upper", "Productive FTE Required (#)")[iso(W0)] == pytest.approx(0.25)
    day = compute(inputs(p, demand_rows=rows), grain="day")
    assert row(day, "upper", "Productive FTE Required (#)")[iso(W0)] == pytest.approx(10 / 8)
    ivl = compute(inputs(p, demand_rows=rows), grain="interval", interval_date=iso(W0))
    assert ivl["meta"]["demand_grain"] == "interval"
    assert row(ivl, "fw", "Productive FTE Demand (#)")["09:00"] == pytest.approx(10)
    assert row(ivl, "upper", "FTE Required (#)")["09:30"] == pytest.approx(10 / 0.7, abs=0.01)


def test_monthly_demand():
    res = compute(inputs(plan(weeks=8), demand_rows=[{"month": "2030-01-01", "productive_fte": 10}]), grain="month")
    assert res["meta"]["demand_grain"] == "month"
    jan = "2030-01-01"
    # 10 FTE x January's own paid hours / the same hours = 10.
    assert row(res, "upper", "Productive FTE Required (#)")[jan] == pytest.approx(10)


def test_whatif_volume_and_shrinkage_dials():
    base = inputs(plan(), demand_rows=[{"week": iso(W0), "productive_fte": 10}])
    res = compute(base, whatif={"vol_delta": 10, "shrink_delta": 10})
    assert row(res, "upper", "Productive FTE Required (#)")[iso(W0)] == pytest.approx(11)
    assert row(res, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(11 / 0.6, abs=0.01)


# ---- Supply ---------------------------------------------------------------

def test_new_hire_class_flows_through_training_nesting_production():
    cls = {"class_reference": "C1", "grads_needed": 10, "emp_type": "full-time", "status": "confirmed",
           "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 1}
    res = compute(inputs(plan(), settings={"throughput_train_pct": 90, "nesting_productivity_pct": [50]}, classes=[cls]))
    assert row(res, "train", "In Training (#)")[iso(W0)] == pytest.approx(10)
    assert row(res, "train", "In Nesting (#)")[iso(W1)] == pytest.approx(9)
    assert row(res, "upper", "Projected Supply HC")[iso(W1)] == pytest.approx(4.5)  # 9 × 50% productivity
    assert row(res, "upper", "Projected Supply HC")[iso(W2)] == pytest.approx(9)
    assert row(res, "nh", "Planned New Hire HC (#)")[iso(W0)] == 10
    assert row(res, "train", "Nesting End (#)")[iso(W1)] == pytest.approx(9)


def test_roster_part_timers_team_leaders_and_leavers():
    roster = [
        {"brid": "A1", "role": "Agent", "ftpt_status": "FT"},
        {"brid": "A2", "role": "Agent", "ftpt_status": "PT"},
        {"brid": "A3", "role": "Agent", "terminate_date": iso(W1)},
        {"brid": "T1", "role": "Team Leader"},
    ]
    res = compute(inputs(plan(), roster=roster))
    assert row(res, "upper", "Projected Supply HC")[iso(W0)] == pytest.approx(2.5)
    assert row(res, "upper", "Projected Supply HC")[iso(W1)] == pytest.approx(1.5)
    assert row(res, "attr", "Actual Attrition HC (#)")[iso(W1)] == 1
    assert row(res, "ratio", "Actual TL/Agent Ratio")[iso(W0)] == pytest.approx(2.5)


def test_planned_attrition_and_tactical_override():
    roster = [{"brid": f"A{i}", "role": "Agent"} for i in range(100)]
    res = compute(inputs(plan(), settings={"planned_attrition_annual_pct": 52.0}, roster=roster))
    sup = row(res, "upper", "Projected Supply HC")
    assert sup[iso(W0)] == pytest.approx(99)            # first future Monday applies 1%
    assert sup[iso(W1)] == pytest.approx(99 * 0.99)
    ov = {"hc": {"Planned/Tactical HC (#)": {iso(W2): 120}}}
    res2 = compute(inputs(plan(), settings={"planned_attrition_annual_pct": 0.0}, roster=roster, overrides=ov))
    assert row(res2, "upper", "Projected Supply HC")[iso(W2)] == pytest.approx(120)
    assert row(res2, "upper", "Projected Supply HC")[iso(W3)] == pytest.approx(120)


def test_over_under_and_hiring_need():
    roster = [{"brid": f"A{i}", "role": "Agent"} for i in range(5)]
    res = compute(inputs(plan(), roster=roster, demand_rows=[{"week": iso(W0), "total_fte": 8}]))
    assert row(res, "upper", "FTE Over/Under (#)")[iso(W0)] == pytest.approx(-3)
    assert row(res, "upper", "Hiring Need (#)")[iso(W0)] == pytest.approx(3)
    even = compute(inputs(plan(), roster=roster, demand_rows=[{"week": iso(W0), "total_fte": 5}]))
    assert str(row(even, "upper", "Hiring Need (#)")[iso(W0)]) == "0.0"      # the page showed "-0"


def test_overtime_adds_supply():
    ov = {"fw": {"Overtime Hours (#)": {iso(W0): 80}}}
    res = compute(inputs(plan(), overrides=ov))
    assert row(res, "upper", "Projected Supply HC")[iso(W0)] == pytest.approx(2)


# ---- Other plan types --------------------------------------------------------

def test_volume_based_back_office_workload():
    ts = {"bo_forecast": [{"date": iso(W0 + dt.timedelta(days=i)), "items": 1000, "sut_sec": 300} for i in range(5)]}
    res = compute(inputs(plan("Volume Based"), settings={"util_bo": 0.85}, timeseries=ts))
    hours = 5 * 1000 * 300 / 3600 / 0.85 / 0.7
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == pytest.approx(hours / 40, rel=1e-3)
    assert row(res, "fw", "Forecast")[iso(W0)] == 5000


def test_volume_based_voice_interval_uses_erlang():
    ts = {"voice_forecast": [{"date": iso(W0), "interval": "09:00", "volume": 100, "aht_sec": 180}]}
    s = {"target_sl": 0.8, "sl_seconds": 20, "occupancy_cap_voice": 1.0, "interval_minutes": 30}
    res = compute(inputs(plan("Volume Based", channel="Voice"), settings=s, timeseries=ts), grain="interval", interval_date=iso(W0))
    expect = required_agents(100, 180, 1800, 0.8, 20, 1.0).agents
    assert row(res, "fw", "Agents Required (#)")["09:00"] == expect == 14


def test_fte_based_plan_uses_planner_input():
    ov = {"fw": {"Billable FTE Required": {iso(W0): 7}}}
    res = compute(inputs(plan("FTE Based"), overrides=ov))
    assert row(res, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(10)


def test_billable_transaction_plan():
    ov = {"fw": {"Billable Txns": {iso(W0): 3600}, "AHT/SUT": {iso(W0): 40}, "Efficiency": {iso(W0): 100}}}
    res = compute(inputs(plan("FTE Based Billable Transaction"), overrides=ov))
    # 3600 × 40 s = 40 h -> 1 productive FTE -> /0.7 with shrinkage
    assert row(res, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(1 / 0.7, abs=0.01)


def test_all_grids_present_for_every_type_and_grain():
    for ptype in engine.UPPER_SPEC:
        for grain in ("day", "week", "month"):
            res = compute(inputs(plan(ptype)), grain=grain)
            assert set(res["tables"]) == {"fw", "hc", "attr", "shr", "train", "ratio", "seat", "bva", "nh"}
            assert [r_["metric"] for r_ in res["upper"]] == engine.UPPER_SPEC[ptype]


# ---- ramp-up: nesting and SDA productivity from settings --------------------

def test_part_time_nesting_counts_productivity_share_of_pt_hours():
    # 10 part-timers (20h of a 40h FTE) nesting at 60% then 80%.
    cls = {"class_reference": "P1", "grads_needed": 10, "emp_type": "part-time", "status": "confirmed",
           "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 2}
    res = compute(inputs(plan(), settings={"nesting_productivity_pct": [60, 80]}, classes=[cls]))
    assert row(res, "train", "In Nesting (#)")[iso(W1)] == pytest.approx(5)          # 10 × 0.5 FTE
    assert row(res, "upper", "Projected Supply HC")[iso(W1)] == pytest.approx(3)    # 5 × 60%
    assert row(res, "upper", "Projected Supply HC")[iso(W2)] == pytest.approx(4)    # 5 × 80%
    assert row(res, "upper", "Projected Supply HC")[iso(W3)] == pytest.approx(5)    # production


def test_nesting_aht_uplift_reduces_output():
    cls = {"class_reference": "U1", "grads_needed": 10, "emp_type": "full-time", "status": "confirmed",
           "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 1}
    s = {"nesting_productivity_pct": [100], "nesting_aht_uplift_pct": [25]}
    res = compute(inputs(plan(), settings=s, classes=[cls]))
    assert row(res, "upper", "Projected Supply HC")[iso(W1)] == pytest.approx(8)  # 10 / 1.25


def test_sda_phase_ramps_production_after_nesting():
    cls = {"class_reference": "S1", "grads_needed": 10, "emp_type": "full-time", "status": "confirmed",
           "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 1}
    s = {"nesting_productivity_pct": [50], "sda_weeks": 1, "sda_productivity_pct": [90]}
    res = compute(inputs(plan(), settings=s, classes=[cls]))
    assert row(res, "upper", "Projected Supply HC")[iso(W2)] == pytest.approx(9)   # SDA week at 90%
    assert row(res, "upper", "Projected Supply HC")[iso(W3)] == pytest.approx(10)  # fully productive
    assert row(res, "hc", "Planned/Tactical HC (#)")[iso(W2)] == pytest.approx(10)  # headcount unaffected


def test_roster_agent_without_dates_follows_its_class():
    cls = {"class_reference": "R1", "grads_needed": 1, "emp_type": "full-time", "status": "confirmed",
           "training_start": iso(W0), "training_weeks": 1, "nesting_weeks": 1}
    roster = [{"brid": "N1", "role": "Agent", "ftpt_status": "PT", "class_ref": "R1"}]
    res = compute(inputs(plan(), settings={"nesting_productivity_pct": [40]}, classes=[cls], roster=roster))
    assert row(res, "train", "In Training (#)")[iso(W0)] == pytest.approx(0.5)
    assert row(res, "upper", "Projected Supply HC")[iso(W1)] == pytest.approx(0.2)  # 0.5 FTE × 40%
    assert row(res, "upper", "Projected Supply HC")[iso(W2)] == pytest.approx(0.5)


def test_interval_requirement_comes_from_uploaded_interval_demand_not_schedule():
    rows = [{"date": iso(W0), "interval": "09:00", "total_fte": 12}, {"date": iso(W0), "interval": "09:30", "total_fte": 8}]
    sched = [{"date": iso(W0), "entry": "09:00-10:00"}] * 5  # five agents scheduled 09:00-10:00
    ivl = compute(inputs(plan(channel="Voice"), demand_rows=rows, schedule=sched), grain="interval", interval_date=iso(W0))
    assert row(ivl, "upper", "FTE Required (#)")["09:00"] == pytest.approx(12)   # demand upload, not schedule
    assert row(ivl, "upper", "FTE Required (#)")["09:30"] == pytest.approx(8)
    assert row(ivl, "upper", "Scheduled Agents (#)")["09:00"] == pytest.approx(5)  # schedule only adds supply
    assert ivl["meta"]["requirement_source"] == "interval_fte_demand"
    assert ivl["meta"]["interval_days"] == [iso(W0)]


def test_fte_demand_whatif_flat_and_percent_and_aht():
    rows = [{"week": iso(W0), "total_fte": 20}]
    base = row(compute(inputs(plan(), demand_rows=rows)), "upper", "FTE Required (#)")[iso(W0)]
    assert base == pytest.approx(20)
    up = compute(inputs(plan(), demand_rows=rows), whatif={"fte_delta": 5})
    assert row(up, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(25)
    assert row(up, "upper", "FTE Required (#)")[iso(W1)] == pytest.approx(5)  # flat delta applies to every week
    down = compute(inputs(plan(), demand_rows=rows), whatif={"fte_delta": -5})
    assert row(down, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(15)
    pct = compute(inputs(plan(), demand_rows=rows), whatif={"vol_delta": 10})
    assert row(pct, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(22)
    # Back Office SUT +20% -> 20% more workload behind the same items.
    aht = compute(inputs(plan(), demand_rows=rows), whatif={"aht_delta": 20})
    assert row(aht, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(24)
    month = compute(inputs(plan(), demand_rows=rows), grain="month", whatif={"fte_delta": 5})
    # January: 20 FTE x 40 h over the 19 plan days x 8 h of January, + the flat 5.
    assert row(month, "upper", "FTE Required (#)")["2030-01-01"] == pytest.approx(20 * 40 / (19 * 8) + 5, abs=0.01)


def test_back_office_uses_its_own_default_sut():
    rows = [{"date": iso(W0 + dt.timedelta(days=i)), "items": 100} for i in range(5)]  # no SUT column
    s = {"default_aht_sec": 300, "bo_default_sut_sec": 1800}
    bo = compute(inputs(plan("Volume Based", channel="Back Office"), settings=s, timeseries={"bo_forecast": rows}))
    vo = compute(inputs(plan("Volume Based", channel="Voice"), settings=s, timeseries={"voice_forecast": rows}))
    assert row(bo, "fw", "Forecast AHT/SUT")[iso(W0)] == pytest.approx(1800)
    assert row(vo, "fw", "Forecast AHT/SUT")[iso(W0)] == pytest.approx(300)


# ---- Red-team regressions -------------------------------------------------

ROSTER10 = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "FT", "production_start": "2029-01-01"} for i in range(10)]


def test_whatif_never_gives_negative_requirement():
    """R-6: an extreme volume what-if is floored at zero demand."""
    res = compute(inputs(plan(), demand_rows=[{"week": iso(W0), "productive_fte": 10}]), whatif={"vol_delta": -300})
    assert row(res, "upper", "FTE Required (#)")[iso(W0)] == 0
    vres = compute(inputs(plan(ptype="Volume Based", channel="Voice"),
                          timeseries={"voice_forecast": [{"week": iso(W0), "volume": 1000, "aht_sec": 300}]}),
                   whatif={"vol_delta": -300, "aht_delta": -300})
    assert row(vres, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == 0


def test_whatif_applies_only_from_the_current_week(monkeypatch):
    """R-12: dials apply to the active/future window, never to past periods."""
    monkeypatch.setattr(engine, "TODAY", lambda: W1 + dt.timedelta(days=2))  # Wednesday of week 2
    rows = [{"week": iso(w), "total_fte": 10} for w in (W0, W1, W2)]
    res = compute(inputs(plan(), demand_rows=rows), whatif={"vol_delta": 50, "fte_delta": 2})
    req = row(res, "upper", "FTE Required (#)")
    assert req[iso(W0)] == pytest.approx(10)            # past week untouched
    assert req[iso(W1)] == pytest.approx(17)            # current week is active
    assert req[iso(W2)] == pytest.approx(17)
    # Workload ÷ occupancy keeps the arithmetic readable (Erlang sizing: test_queue_sizing.py).
    vol = compute(inputs(plan(ptype="Volume Based", channel="Voice"), settings={"daily_volume_sizing": "linear"},
                         timeseries={"voice_forecast": [{"week": iso(w), "volume": 1000, "aht_sec": 360} for w in (W0, W1)]}),
                  whatif={"vol_delta": 100, "shrink_delta": 10})
    fc = row(vol, "fw", "Forecast")
    assert fc[iso(W0)] == pytest.approx(1000) and fc[iso(W1)] == pytest.approx(2000)
    req = row(vol, "upper", "FTE Required @ Forecast Volume")
    assert req[iso(W0)] == pytest.approx(1000 * 360 / 3600 / 0.85 / 0.7 / 40, abs=0.01)   # 30% shrinkage
    assert req[iso(W1)] == pytest.approx(2000 * 360 / 3600 / 0.85 / 0.6 / 40, abs=0.01)   # 30% + 10 points


def test_attrition_applies_between_today_and_a_future_plan_start():
    """R-8: a plan starting 26 weeks out starts from the roster eroded by 26 weeks of attrition."""
    start = dt.date(2030, 7, 1)
    p = plan(start_week=iso(start), end_week=iso(start + dt.timedelta(weeks=3)))
    res = compute(inputs(p, settings={"planned_attrition_annual_pct": 52}, roster=ROSTER10))
    assert row(res, "upper", "Projected Supply HC")[iso(start)] == pytest.approx(10 * 0.99 ** 26, abs=0.01)
    # A plan already running is unaffected.
    res = compute(inputs(plan(), settings={"planned_attrition_annual_pct": 52}, roster=ROSTER10))
    assert row(res, "upper", "Projected Supply HC")[iso(W0)] == pytest.approx(9.9, abs=0.01)


@pytest.mark.parametrize("typed,expected_pct", [(1, 1), (0.5, 0.5), (2, 2), (30, 30)])
def test_shrinkage_override_is_a_percentage(typed, expected_pct):
    """R-9: typing 1 into 'Planned Shrinkage %' means 1%, not 100% (capped 95%)."""
    res = compute(inputs(plan(), demand_rows=[{"week": iso(W0), "productive_fte": 10}],
                         overrides={"fw": {"Planned Shrinkage %": {iso(W0): typed}}}))
    assert row(res, "fw", "Planned Shrinkage %")[iso(W0)] == pytest.approx(expected_pct)
    assert row(res, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(10 / (1 - expected_pct / 100), abs=0.01)


def test_fte_input_plan_shrinkage_override_is_a_percentage():
    """R-9: same for the 'Shrinkage' row of FTE Based plans."""
    res = compute(inputs(plan(ptype="FTE Based"), overrides={"fw": {"Billable FTE Required": {iso(W0): 10}, "Shrinkage": {iso(W0): 1}}}))
    assert row(res, "fw", "Shrinkage")[iso(W0)] == pytest.approx(1)


def test_tactical_hc_uplift_attrites():
    """R-26: headcount added by a tactical override leaves at the planned attrition rate too."""
    res = compute(inputs(plan(weeks=3), settings={"planned_attrition_annual_pct": 520}, roster=ROSTER10,
                         overrides={"hc": {"Planned/Tactical HC (#)": {iso(W0): 30}}}))
    hc = row(res, "hc", "Planned/Tactical HC (#)")
    assert hc[iso(W0)] == pytest.approx(30)
    assert hc[iso(W1)] == pytest.approx(27, abs=0.01)
    assert hc[iso(W2)] == pytest.approx(24.3, abs=0.01)


def _volume_and_fte_results():
    vol = compute(inputs(plan(ptype="Volume Based"),
                         timeseries={"bo_forecast": [{"week": iso(w), "items": 4000, "sut_sec": 360} for w in (W0, W1, W2, W3)]}))
    fte = compute(inputs(plan(), demand_rows=[{"week": iso(w), "productive_fte": 10} for w in (W0, W1, W2, W3)]))
    return vol, fte


def test_workspace_card_gap_for_volume_plans():
    """R-16: a computed Volume Based plan shows its gap on the workspace card."""
    from app.routers.planning import _gap_next_weeks

    vol, fte = _volume_and_fte_results()
    req = row(vol, "upper", "FTE Required @ Forecast Volume")[iso(W0)]
    g = _gap_next_weeks(vol["upper"], W0)
    assert g["weeks"] == 4 and g["gap"] == pytest.approx(-req, abs=0.1) and g["required"] == pytest.approx(req, abs=0.1)
    assert _gap_next_weeks(fte["upper"], W0)["gap"] == pytest.approx(-10 / 0.7, abs=0.1)


def test_mixed_rollup_has_total_requirement():
    """R-17: a roll-up of Volume and FTE plans carries the total requirement and gap."""
    from app.routers.planning import combine_plan_results

    vol, fte = _volume_and_fte_results()
    comb = combine_plan_results([vol, fte])
    v_req = row(vol, "upper", "FTE Required @ Forecast Volume")[iso(W0)]
    f_req = row(fte, "upper", "FTE Required (#)")[iso(W0)]
    assert row(comb, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(v_req + f_req, abs=0.02)
    assert row(comb, "upper", "FTE Over/Under (#)")[iso(W0)] == pytest.approx(-(v_req + f_req), abs=0.02)
    # A single-type roll-up is unchanged.
    same = combine_plan_results([fte, fte])
    assert row(same, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(2 * f_req, abs=0.02)
    assert not any(r["metric"] == "FTE Over/Under vs MTP" for r in same["upper"])


def test_interval_projected_sl_uses_scheduled_staffing():
    """R-13: 'Projected Service Level' is the SL the scheduled agents deliver."""
    ts = {"voice_forecast": [{"date": iso(W0), "interval": "09:00", "volume": 100, "aht_sec": 300}]}
    p = plan(ptype="Volume Based", channel="Voice")
    one = compute(inputs(p, timeseries=ts, schedule=[{"date": iso(W0), "brid": "A1", "entry": "08:00-17:00"}]),
                  grain="interval", interval_date=iso(W0))
    assert row(one, "upper", "Agents Required (#)")["09:00"] >= 15
    assert row(one, "upper", "Projected Service Level")["09:00"] < 5
    many = compute(inputs(p, timeseries=ts, schedule=[{"date": iso(W0), "brid": f"A{i}", "entry": "08:00-17:00"} for i in range(40)]),
                   grain="interval", interval_date=iso(W0))
    assert row(many, "upper", "Projected Service Level")["09:00"] > 80
    # Without a schedule the row says what it is: the SL at the required staffing.
    none = compute(inputs(p, timeseries=ts), grain="interval", interval_date=iso(W0))
    assert row(none, "upper", "SL at Required Staffing")["09:00"] >= 80
    assert not any(r["metric"] == "Projected Service Level" for r in none["upper"])


def test_schedule_counts_overnight_and_partial_shifts():
    """R-14: shifts past midnight count the next day; partly covered intervals count pro rata."""
    sched = [{"date": iso(W0), "brid": "A1", "entry": "22:00-06:00"}, {"date": iso(W1 - dt.timedelta(days=6)), "brid": "A2", "entry": "08:15-16:15"}]
    res = compute(inputs(plan(ptype="Volume Based", channel="Voice"), schedule=sched), grain="interval",
                  interval_date=iso(W0 + dt.timedelta(days=1)))
    up = row(res, "upper", "Scheduled Agents (#)")
    assert [up["00:00"], up["02:00"], up["05:30"], up["06:00"]] == [1, 1, 1, 0]
    assert [up["08:00"], up["08:30"], up["16:00"], up["16:30"]] == [0.5, 1, 0.5, 0]
    first = compute(inputs(plan(ptype="Volume Based", channel="Voice"), schedule=sched), grain="interval", interval_date=iso(W0))
    assert row(first, "upper", "Scheduled Agents (#)")["22:00"] == 1


@pytest.mark.parametrize("entry,span", [
    ("09:00-17:00", (540, 1020)), ("22:00-06:00", (1320, 1800)),
    ("9:00 AM-5:00 PM", (540, 1020)), ("10:00 PM - 6:00 AM", (1320, 1800)),     # were read as 20 hours, and 10:00 to 06:00
    # One side does not say AM or PM: the half that makes a shift of 12 hours at most.
    ("1:00-5:00 PM", (780, 1020)), ("9:00-5:00 PM", (540, 1020)), ("12:00-5:00 PM", (720, 1020)),
    ("5:00-5:00 PM", (300, 1020)), ("1:00-5:00 AM", (60, 300)),
    ("9:00 AM-5:00", (540, 1020)), ("10:00 PM-6:00", (1320, 1800)), ("10:00-6:00 AM", (1320, 1800)),      # 20 h, 8 h, not counted
    ("6:00 AM-18:30", (360, 1110)), ("13:00-5:00 PM", (780, 1020)), ("22:00-6:00 AM", (1320, 1800)),
    ("12:00-8:00 AM", (0, 480)), ("8:00 PM-12:00", (1200, 1440)), ("8:00 AM-12:00", (480, 720)),
])
def test_shift_times_in_12_hour_form(entry, span):
    assert engine._shift_minutes({"entry": entry}) == span


def test_actual_hc_in_progress_period_is_average_so_far(monkeypatch):
    """Decision R-7: Actual Agent HC / BvA Actual FTE for the week or month in progress average
    over the days elapsed so far, not over the whole period."""
    monkeypatch.setattr(engine, "TODAY", lambda: W0 + dt.timedelta(days=2))  # Wednesday of week 1
    roster = [{"brid": f"A{i}", "role": "Agent", "ftpt_status": "Full-time", "production_start": "2020-01-06"}
              for i in range(10)]
    p = plan(weeks=6)
    for grain, key in (("week", iso(W0)), ("month", "2030-01-01"), ("day", iso(W0))):
        res = compute(inputs(p, roster=roster), grain=grain)
        assert row(res, "hc", "Actual Agent HC (#)")[key] == pytest.approx(10), grain
        assert row(res, "bva", "Actual FTE (#)")[key] == pytest.approx(10), grain   # BvA: roster headcount
    res = compute(inputs(p, roster=roster), grain="week")
    assert row(res, "hc", "Actual Agent HC (#)")[iso(W1)] is None   # future weeks have no actuals


def test_day_and_week_use_the_plans_weekly_hours():
    """Decision R-11: paid hours per FTE per day = plan FT weekly hours / working days, whatever
    Settings 'hours per FTE' says, so day and week views agree."""
    rows = [{"week": iso(W0), "total_fte": 10}]
    p = plan(ft_weekly_hours=37.5)
    s = {"hours_per_fte": 8}       # conflicts with 37.5 / 5 = 7.5
    wk = row(compute(inputs(p, settings=s, demand_rows=rows), grain="week"), "upper", "FTE Required (#)")[iso(W0)]
    day = row(compute(inputs(p, settings=s, demand_rows=rows), grain="day"), "upper", "FTE Required (#)")
    assert wk == pytest.approx(10)
    assert day[iso(W0)] == pytest.approx(10) and day[iso(W0 + dt.timedelta(days=4))] == pytest.approx(10)
    fte = compute(inputs(p, settings=s, demand_rows=rows), grain="day", whatif={"fte_delta": 2})
    assert row(fte, "upper", "FTE Required (#)")[iso(W0)] == pytest.approx(12)

# ---- R-23: Back Office capacity models, backlog, Outbound dialler -----------------

BO_S = {"util_bo": 0.9}  # with bo_shrinkage_pct 0.3 and 8 paid hours/day from inputs()
DAY = dt.timedelta(days=1)


def bo_plan(weeks=2, **kw):
    return plan(ptype="Volume Based", weeks=weeks, channel="Back Office", **kw)


def test_bo_linear_default_is_unchanged_same_day_workload():
    """No capacity-model setting: same-day workload ÷ utilisation, as before."""
    ts = {"bo_forecast": [{"date": iso(W0 + 4 * DAY), "items": 1000, "sut_sec": 360}]}  # Friday only
    res = compute(inputs(bo_plan(), settings=BO_S, timeseries=ts))
    # 1000 × 360 s = 100 h ÷ 0.9 util = 111.11 h ÷ 0.7 = 158.73 paid h ÷ 40 h = 3.968 FTE, all in W0.
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == pytest.approx(3.97, abs=0.01)
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(W1)] == 0


def test_bo_legacy_tat_setting_reads_as_linear():
    """Older Settings pages saved bo_capacity_model="tat" on every save while it did nothing;
    that value must keep today's same-day (Linear) numbers. Only "tat_window" selects TAT."""
    ts = {"bo_forecast": [{"date": iso(W0 + 4 * DAY), "items": 1000, "sut_sec": 360}]}
    legacy = row(compute(inputs(bo_plan(), settings={**BO_S, "bo_capacity_model": "tat", "bo_tat_days": 5}, timeseries=ts)),
                 "upper", "FTE Required @ Forecast Volume")
    linear = row(compute(inputs(bo_plan(), settings=BO_S, timeseries=ts)), "upper", "FTE Required @ Forecast Volume")
    # All 158.73 paid hours land in Friday's week: 158.73 / 40 = 3.97 FTE in W0, none in W1.
    assert legacy[iso(W0)] == pytest.approx(linear[iso(W0)]) == pytest.approx(3.97, abs=0.01)
    assert legacy[iso(W1)] == pytest.approx(0.0, abs=0.01)


def test_bo_tat_spreads_work_over_the_tat_window():
    """TAT 5 days: Friday's items may be worked Fri–Thu, so 1/5 lands in W0 and 4/5 in W1."""
    ts = {"bo_forecast": [{"date": iso(W0 + 4 * DAY), "items": 1000, "sut_sec": 360}]}
    s = {**BO_S, "bo_capacity_model": "tat_window", "bo_tat_days": 5, "bo_opening_backlog": 0}
    res = compute(inputs(bo_plan(), settings=s, timeseries=ts))
    req = row(res, "upper", "FTE Required @ Forecast Volume")
    # 158.73 paid hours in total (see the linear test): W0 = 158.73 / 5 / 40 = 0.794; W1 = 4 × that = 3.175.
    assert req[iso(W0)] == pytest.approx(0.79, abs=0.01)
    assert req[iso(W1)] == pytest.approx(3.17, abs=0.01)
    # Same numbers at day grain: each of the 5 window days needs 158.73 / 5 / 8 = 3.968 FTE.
    day = row(compute(inputs(bo_plan(), settings=s, timeseries=ts), grain="day"), "upper", "FTE Required @ Forecast Volume")
    assert [day[iso(W0 + i * DAY)] for i in (3, 4, 5, 6, 7, 10, 11)] == pytest.approx([0, 3.97, 0, 0, 3.97, 3.97, 0], abs=0.01)
    # Month grain keeps the total: 158.73 paid hours over the 10 plan working days of Jan × 8 h.
    month = row(compute(inputs(bo_plan(), settings=s, timeseries=ts), grain="month"), "upper", "FTE Required @ Forecast Volume")
    assert month["2030-01-01"] == pytest.approx(158.73 / (10 * 8), abs=0.01)


def test_bo_tat_steady_flow_matches_linear():
    """A flat flow needs the same capacity under TAT: the work deferred out of each week equals the
    work deferred into it (days before the plan start are assumed to run at the first day's rate)."""
    ts = {"bo_forecast": [{"week": iso(w), "items": 5000, "sut_sec": 360} for w in (W0, W1, W2, W3)]}
    lin = compute(inputs(bo_plan(weeks=4), settings=BO_S, timeseries=ts))
    tat = compute(inputs(bo_plan(weeks=4), settings={**BO_S, "bo_capacity_model": "tat_window", "bo_tat_days": 5}, timeseries=ts))
    # 5000 × 0.1 h ÷ 0.9 ÷ 0.7 ÷ 40 = 19.84 FTE every week.
    for w in (W0, W1, W2, W3):
        assert row(lin, "upper", "FTE Required @ Forecast Volume")[iso(w)] == pytest.approx(19.84, abs=0.01)
        assert row(tat, "upper", "FTE Required @ Forecast Volume")[iso(w)] == pytest.approx(19.84, abs=0.01)


def test_bo_tat_and_whatif_volume_dial():
    ts = {"bo_forecast": [{"week": iso(w), "items": 5000, "sut_sec": 360} for w in (W0, W1)]}
    s = {**BO_S, "bo_capacity_model": "tat_window", "bo_tat_days": 5}
    res = compute(inputs(bo_plan(), settings=s, timeseries=ts), whatif={"vol_delta": 10})
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == pytest.approx(19.84 * 1.1, abs=0.01)


def test_bo_opening_backlog_is_cleared_within_the_tat():
    """900 waiting items, TAT 3 days: 900 × 360 s ÷ 0.9 = 100 productive h, spread Mon–Wed."""
    ts = {"bo_forecast": [{"week": iso(W0), "items": 0, "sut_sec": 360}]}
    s = {**BO_S, "bo_opening_backlog": 900, "bo_tat_days": 3, "bo_default_sut_sec": 360}
    day = row(compute(inputs(bo_plan(), settings=s, timeseries=ts), grain="day"), "upper", "FTE Required @ Forecast Volume")
    # 100 / 3 = 33.33 h a day ÷ 0.7 ÷ 8 = 5.952 FTE on Mon, Tue, Wed; nothing on Thursday.
    assert [day[iso(W0 + i * DAY)] for i in range(4)] == pytest.approx([5.95, 5.95, 5.95, 0], abs=0.01)
    res = compute(inputs(bo_plan(), settings=s, timeseries=ts))
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == pytest.approx(100 / 0.7 / 40, abs=0.01)
    # No supply: the backlog stays.
    assert row(res, "fw", "Backlog (Items)")[iso(W1)] == pytest.approx(900)


def test_bo_erlang_model_solves_each_interval_of_the_operating_day():
    """160 items on a Tuesday, SUT 600 s, 8 operating hours, 30-min intervals, TAT 1 day."""
    tue = W0 + DAY  # (a lone Monday-dated row would be read as a weekly row)
    ts = {"bo_forecast": [{"date": iso(tue), "items": 160, "sut_sec": 600}]}
    s = {"util_bo": 0.85, "bo_capacity_model": "erlang", "bo_hours_per_day": 8, "bo_tat_days": 1, "target_sl": 0.8}
    res = compute(inputs(bo_plan(), settings=s, timeseries=ts), grain="day")
    # 160 / 16 intervals = 10 items per interval: A = 10 × 600 / 1800 = 3.33 Erlangs. The occupancy cap needs
    # ceil(3.33 / 0.85) = 4 agents, which already meet 80% within the TAT (8 h): 4 agents × 8 h = 32 h.
    assert required_agents(10, 600, 1800, 0.8, 8 * 3600, 0.85).agents == 4
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(tue)] == pytest.approx(32 / 0.7 / 8, abs=0.01)
    # Linear would give 160 × 600 / 3600 / 0.85 = 31.37 h: the integer staffing of a queue costs a little more.
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(tue)] > 31.37 / 0.7 / 8


def test_bo_backlog_carries_forward_against_supply_capacity():
    """10 FTE work 10 × 8 h × 0.7 × 0.9 × 3600 / 360 = 504 items a working day.
    W0 brings 3000 items (600 a day), W1 1000 (200 a day)."""
    ts = {"bo_forecast": [{"week": iso(W0), "items": 3000, "sut_sec": 360}, {"week": iso(W1), "items": 1000, "sut_sec": 360}]}
    p = bo_plan(meta={"fw_lower_options": ["queue"], "upper_options": ["req_queue"]})
    s = {**BO_S, "bo_tat_days": 1}
    res = compute(inputs(p, settings=s, timeseries=ts, roster=ROSTER10))
    # Closing backlog grows by 600 − 504 = 96 a day: 96, 192, 288, 384, 480 by Friday (480 over the weekend).
    # W1 Mon: 480 + 200 − 504 = 176; Tue: 176 + 200 < 504, so 0.
    assert row(res, "fw", "Backlog (Items)") == {"metric": "Backlog (Items)", iso(W0): 480, iso(W1): 0}
    assert row(res, "fw", "Queue (Items)")[iso(W1)] == 1480  # 480 opening + 1000 arrivals
    assert row(res, "fw", "Projected Items Worked (#)")[iso(W0)] == 2520  # 5 × 504
    assert row(res, "upper", "Projected Handling Capacity (#)")[iso(W0)] == 2520
    # Within TAT (same day): 504 + 408 + 312 + 216 + 120 = 1560 of 2520 worked = 61.9%.
    assert row(res, "upper", "Projected Service Level")[iso(W0)] == pytest.approx(61.9, abs=0.01)
    day = row(compute(inputs(p, settings=s, timeseries=ts, roster=ROSTER10), grain="day"), "fw", "Backlog (Items)")
    assert [day[iso(W0 + i * DAY)] for i in (0, 1, 4, 6, 7, 8)] == [96, 192, 480, 480, 176, 0]
    # FTE Required @ Queue adds the 480 carried items to W1: 480 × 0.1 h ÷ 0.9 ÷ 0.7 ÷ 40 = 1.905
    # on top of 1000 × 0.1 ÷ 0.9 ÷ 0.7 ÷ 40 = 3.968.
    assert row(res, "upper", "FTE Required @ Queue")[iso(W1)] == pytest.approx(5.87, abs=0.01)
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(W1)] == pytest.approx(3.97, abs=0.01)
    # The what-if "Apply backlog to next week" puts the carried backlog in the requirement.
    carried = compute(inputs(p, settings=s, timeseries=ts, roster=ROSTER10), whatif={"backlog_carryover": True})
    assert row(carried, "upper", "FTE Required @ Forecast Volume")[iso(W1)] == pytest.approx(5.87, abs=0.01)
    assert row(carried, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == pytest.approx(11.9, abs=0.01)
    # Without the grid options the extra rows stay hidden.
    plain = compute(inputs(bo_plan(), settings=s, timeseries=ts, roster=ROSTER10))
    assert not any(r["metric"] in ("Queue (Items)", "FTE Required @ Queue") for r in plain["tables"]["fw"] + plain["upper"])


def test_bo_measured_backlog_resets_the_projection(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: W0 + 2 * DAY)  # Wednesday of W0
    days = [W0 + i * DAY for i in range(5)]
    ts = {"bo_forecast": [{"date": iso(d), "items": 600, "sut_sec": 360} for d in days],
          "bo_actual": [{"date": iso(d), "items": 600, "sut_sec": 360, **({"backlog": 1000} if i == 2 else {})}
                        for i, d in enumerate(days[:3])]}
    res = compute(inputs(bo_plan(), settings=BO_S, timeseries=ts, roster=ROSTER10), grain="day")
    b = row(res, "fw", "Backlog (Items)")
    # Mon 96, Tue 192, Wed measured 1000, Thu 1000 + 600 − 504 = 1096.
    assert [b[iso(d)] for d in days[:4]] == [96, 192, 1000, 1096]


def test_outbound_linear_with_connect_rate_and_attempt_time():
    ts = {"ob_forecast": [{"week": iso(W0), "volume": 10000, "aht_sec": 300}]}
    p = plan(ptype="Volume Based", channel="Outbound")
    base = compute(inputs(p, settings={"util_ob": 0.8}, timeseries=ts))
    # Defaults (connect rate 100%): 10000 × 300 s ÷ 3600 ÷ 0.8 ÷ 0.7 ÷ 40 = 37.20 FTE, as before.
    assert row(base, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == pytest.approx(37.20, abs=0.01)
    s = {"util_ob": 0.8, "ob_connect_rate": 40, "ob_attempt_sec": 20}
    res = compute(inputs(p, settings=s, timeseries=ts))
    # Per attempt: 0.4 × 300 s talk + wrap + 0.6 × 20 s dialling = 132 s.
    # 10000 × 132 ÷ 3600 = 366.67 h ÷ 0.8 = 458.33 ÷ 0.7 = 654.76 ÷ 40 = 16.37 FTE.
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(W0)] == pytest.approx(16.37, abs=0.01)
    assert row(res, "fw", "Connected Contacts (#)")[iso(W0)] == 4000
    assert row(res, "fw", "Connect Rate %")[iso(W0)] == 40
    # A connect_rate column in the upload overrides the setting.
    ts2 = {"ob_forecast": [{"week": iso(W0), "volume": 10000, "aht_sec": 300, "connect_rate": 0.5}]}
    assert row(compute(inputs(p, settings=s, timeseries=ts2)), "fw", "Connected Contacts (#)")[iso(W0)] == 5000


def test_outbound_erlang_dialler_model():
    """1600 dials on a Tuesday, 50% connect, AHT 180 s, 8 dialling hours, abandon ≤ 3%."""
    tue = W0 + DAY
    ts = {"ob_forecast": [{"date": iso(tue), "volume": 1600, "aht_sec": 180}]}
    s = {"util_ob": 0.85, "ob_capacity_model": "erlang", "ob_connect_rate": 0.5, "ob_hours_per_day": 8, "ob_abandon_rate": 0.03}
    p = plan(ptype="Volume Based", channel="Outbound")
    res = compute(inputs(p, settings=s, timeseries=ts), grain="day")
    # 800 connects / 16 intervals = 50 per interval: A = 50 × 180 / 1800 = 5 Erlangs. 97% must reach an agent
    # within 2 s: Erlang C needs 11 agents (P(wait) 1.5%), 11 × 8 h = 88 h ÷ 0.7 ÷ 8 = 15.71 FTE.
    assert required_agents(50, 180, 1800, 0.97, 2, 0.85).agents == 11
    assert row(res, "upper", "FTE Required @ Forecast Volume")[iso(tue)] == pytest.approx(88 / 0.7 / 8, abs=0.01)
    assert row(res, "fw", "Occupancy")[iso(tue)] == pytest.approx(5 / 11 * 100, abs=0.01)
    # Interval uploads are solved per interval with the same dialler targets.
    ivl = {"ob_forecast": [{"date": iso(W0), "interval": "10:00", "volume": 100, "aht_sec": 180}]}
    iv = compute(inputs(p, settings=s, timeseries=ivl), grain="interval", interval_date=iso(W0))
    assert row(iv, "fw", "Agents Required (#)")["10:00"] == required_agents(50, 180, 1800, 0.97, 2, 0.85).agents


def test_new_model_settings_leave_voice_and_chat_alone():
    s = {"bo_capacity_model": "tat_window", "bo_opening_backlog": 500, "ob_capacity_model": "erlang", "ob_connect_rate": 0.3}
    for ch, kind in (("Voice", "voice"), ("Chat", "chat")):
        ts = {f"{kind}_forecast": [{"week": iso(W0), "volume": 1000, "aht_sec": 300}]}
        p = plan(ptype="Volume Based", channel=ch)
        a = compute(inputs(p, timeseries=ts))
        b = compute(inputs(p, settings=s, timeseries=ts), whatif={"backlog_carryover": True})
        assert a["upper"] == b["upper"] and a["tables"]["fw"] == b["tables"]["fw"]


def test_shrinkage_percent_rows_follow_the_hours_and_reach_the_plan():
    """RB10-6 (decision: % cells come from the hours): a row's percentages are worked out from
    its hours whatever came with it; a row with percentages only reaches the plan's Shrinkage
    table instead of being saved and charted but never used."""
    from app import domain
    rec = domain.normalize_shrink_weekly([{"week": iso(W0), "base_hours": 400, "ooo_hours": 40, "ino_hours": 20,
                                           "ooo_pct": "30%", "overall_pct": 90}])[0]
    assert rec["ooo_pct"] == pytest.approx(10) and rec["ino_pct"] == pytest.approx(5)
    assert rec["overall_pct"] == pytest.approx((1 - 0.9 * 0.95) * 100)
    shr = [{"week": iso(W0), "program": "Retail", "ooo_pct": 12, "ino_pct": 8}]
    res = compute(inputs(plan("Volume Based", weeks=1, channel="Voice"), shrinkage_weekly=shr))
    assert row(res, "shr", "OOO Shrinkage %")[iso(W0)] == pytest.approx(12)
    assert row(res, "shr", "Overall Shrinkage %")[iso(W0)] == pytest.approx((1 - 0.88 * 0.92) * 100)


def test_shrinkage_percent_strings_and_hours_precedence():
    """Review on #119: "12%" strings in %-only rows, and hours win within a period."""
    pct = [{"week": iso(W0), "program": "Retail", "ooo_pct": "12%", "ino_pct": "8%"}]
    res = compute(inputs(plan("Volume Based", weeks=1, channel="Voice"), shrinkage_weekly=pct))
    assert row(res, "shr", "OOO Shrinkage %")[iso(W0)] == pytest.approx(12)
    both = pct + [{"week": iso(W0), "program": "Retail", "base_hours": 400,
                   "ooo_hours": 20, "ino_hours": 0}]
    res = compute(inputs(plan("Volume Based", weeks=1, channel="Voice"), shrinkage_weekly=both))
    assert row(res, "shr", "OOO Shrinkage %")[iso(W0)] == pytest.approx(5)          # 20 / 400 h
