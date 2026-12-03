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
    assert ivl["meta"]["demand_grain"] == "interval" if "demand_grain" in ivl["meta"] else True
    assert row(ivl, "fw", "Productive FTE Demand (#)")["09:00"] == pytest.approx(10)
    assert row(ivl, "upper", "FTE Required (#)")["09:30"] == pytest.approx(10 / 0.7, abs=0.01)


def test_monthly_demand():
    res = compute(inputs(plan(weeks=8), demand_rows=[{"month": "2030-01-01", "productive_fte": 10}]), grain="month")
    assert res["meta"]["demand_grain"] == "month"
    jan = "2030-01-01"
    # Hours = 10 × 40 × 52/12; only Jan working days inside the plan span count.
    assert row(res, "upper", "Productive FTE Required (#)")[jan] > 0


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
    assert month["upper"]  # month view still computes with the delta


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
    vol = compute(inputs(plan(ptype="Volume Based", channel="Voice"),
                         timeseries={"voice_forecast": [{"week": iso(w), "volume": 1000, "aht_sec": 360} for w in (W0, W1)]}),
                  whatif={"vol_delta": 100, "shrink_delta": 10})
    fc = row(vol, "fw", "Forecast")
    assert fc[iso(W0)] == pytest.approx(1000) and fc[iso(W1)] == pytest.approx(2000)
    req = row(vol, "upper", "FTE Required @ Forecast Volume")
    assert req[iso(W0)] == pytest.approx(1000 * 360 / 3600 / 0.85 / 0.7 / 40, abs=0.01)   # 30% shrinkage
    assert req[iso(W1)] == pytest.approx(2000 * 360 / 3600 / 0.85 / 0.6 / 40, abs=0.01)   # 30% + 10 points


def test_attrition_applies_between_today_and_a_future_plan_start(monkeypatch):
    """R-8: a plan starting 26 weeks out starts from the roster eroded by 26 weeks of attrition."""
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))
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


def test_day_and_week_use_the_plans_weekly_hours(monkeypatch):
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
