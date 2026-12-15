"""Regression tests for the round-3 calculation review (findings RB-1 … RB-17).

Every expectation is worked by hand in the comments. Engine tests call
``compute(PlanInputs(...))`` directly; router helpers are exercised as pure functions.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc import engine
from app.calc.engine import PlanInputs, compute
from app.routers import planning
from tests.test_api_db import ALICE, BOB, MON as API_MON, client, new_plan, upper  # noqa: F401  (client: DB fixture)

MON = dt.date(2030, 1, 7)   # a Monday, safely in the future
DAY = dt.timedelta(days=1)
W = [MON + dt.timedelta(weeks=i) for i in range(16)]
iso = lambda d: d.isoformat()  # noqa: E731


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(engine, "TODAY", lambda: dt.date(2030, 1, 1))


def plan(ptype="FTE Demand Based", weeks=4, channel="Back Office", **kw):
    p = {"plan_type": ptype, "start_week": iso(MON), "end_week": iso(MON + dt.timedelta(weeks=weeks - 1)),
         "channel": channel, "ft_weekly_hours": 40, "pt_weekly_hours": 20, "business_area": "Retail"}
    p.update(kw)
    return p


def inputs(p, settings=None, **kw):
    s = {"shrinkage_pct": 0.3, "bo_shrinkage_pct": 0.3, **(settings or {})}
    return PlanInputs(plan=p, settings_for=lambda d: s, **kw)


def row(res, table, metric):
    rows = res["upper"] if table == "upper" else res["tables"][table]
    return next(r for r in rows if r["metric"] == metric)


def agents(n, **extra):
    return [{"employee_id": f"e{i}", "role": "Agent", "production_start": "2029-01-01", **extra} for i in range(n)]


# ---- RB-9: Monte Carlo per week ----------------------------------------------------------

def test_rb9_monte_carlo_every_week_must_be_covered():
    # 12 weeks: 10 FTE required in W0-W5, 30 FTE in W6-W11; supply 25 every week; CV 10 %.
    # Lognormal multiplier m: sigma = sqrt(ln(1 + 0.1^2)) = 0.09975, mu = -sigma^2 / 2 = -0.004975.
    # The plan is covered only when m <= 25 / 30 = 0.8333 (the 30-FTE weeks bind):
    #   z = (ln 0.8333 - mu) / sigma = (-0.18232 + 0.004975) / 0.09975 = -1.778 -> P = 0.0377.
    # (The old horizon-average method said 0.99.) Peak-week P90 = 30 x exp(mu + 1.2816 sigma)
    #   = 30 x exp(0.12286) = 30 x 1.1307 = 33.92 FTE (old: 22.6).
    req = {iso(w): (10.0 if i < 6 else 30.0) for i, w in enumerate(W[:12])}
    sup = {iso(w): 25.0 for w in W[:12]}
    sim = planning.coverage_simulation(req, sup, 0.10, 4000, 7, MON)
    assert sim["coverage_prob"] == pytest.approx(0.0377, abs=0.012)
    assert sim["shortfall_prob"] == pytest.approx(1 - sim["coverage_prob"])
    assert sim["required_p90"] == pytest.approx(33.92, abs=0.5)
    assert sim["peak_week"] == iso(W[6]) and sim["supply"] == 25.0
    by = {x["week"]: x["coverage_prob"] for x in sim["coverage_by_week"]}
    assert by[iso(W[0])] == 1.0                                   # 25 / 10 = 2.5: never short
    assert by[iso(W[11])] == pytest.approx(sim["coverage_prob"])  # the binding weeks
    # Expected short weeks = 6 x (1 - 0.0377) = 5.77.
    assert sim["expected_short_weeks"] == pytest.approx(6 * (1 - sim["coverage_prob"]), abs=0.01)


def test_rb9_monte_carlo_skips_past_weeks_and_well_covered_plan_is_safe():
    # Supply 1.3 x requirement every week: short only if m > 1.3, z = (ln 1.3 + 0.004975) / 0.09975 = 2.68
    # -> P(short) = 0.0037, so coverage > 0.99. Past weeks (before the current week) are ignored, even short ones.
    req = {iso(w): 20.0 for w in W[:8]}
    sup = {iso(w): 26.0 for w in W[:8]}
    sup[iso(W[0])] = 0.0                       # a past week, hopelessly short
    sim = planning.coverage_simulation(req, sup, 0.10, 4000, 3, W[1])
    assert sim["weeks_considered"] == 7 and sim["first_week"] == iso(W[1])
    assert sim["coverage_prob"] > 0.99


def test_rb10_blank_cv_is_ten_percent_and_fraction_convention():
    assert planning._cv(None, {}) == (0.10, "default (10%)")
    assert planning._cv(None, {"cv": 0.12})[0] == pytest.approx(0.12)
    assert planning._cv(None, {"cv": 12})[0] == pytest.approx(0.12)   # > 1 read as a percentage


# ---- RB-6: monthly volume rows keep their grain ---------------------------------------------

def test_rb6_month_column_row_keeps_month_grain_on_ingest():
    from app import domain

    out = domain.normalize_timeseries("bo_forecast", [{"month": "2030-02-01", "items": 20000, "sut_sec": 360}])
    assert out == [{"date": "2030-02-01", "_grain": "month", "items": 20000.0, "sut_sec": 360.0}]
    days = domain.normalize_timeseries("voice_forecast", [{"date": "2030-02-01", "volume": 5}])
    assert days[0]["_grain"] == "day"
    # Month-start dates a month apart in a date column are monthly totals (Help: "month-start dates").
    months = domain.normalize_timeseries("voice_forecast", [{"date": "2030-02-01", "volume": 5}, {"date": "2030-03-01", "volume": 6}])
    assert [r["_grain"] for r in months] == ["month", "month"]


def test_rb6_merge_keeps_a_monthly_row_and_a_daily_row_on_the_same_date():
    from app import domain

    day = {"date": "2030-02-01", "_grain": "day", "items": 100.0}
    month = {"date": "2030-02-01", "_grain": "month", "items": 20000.0}
    assert len(domain.merge_timeseries([day], [month])) == 2
    # A stored row from before rows carried a grain is replaced by the new row for that date, as before.
    legacy = {"date": "2030-02-01", "items": 100.0}
    assert domain.merge_timeseries([legacy], [month]) == [month]
    # Same grain, same date: fields are updated in place.
    assert domain.merge_timeseries([day], [{**day, "items": 7.0}]) == [{**day, "items": 7.0}]


BO_S = {"util_bo": 0.85}


def test_rb6_single_month_row_spreads_over_the_months_working_days():
    # 20,000 items x 360 s / 3600 = 2,000 h / 0.85 = 2,352.94 productive h / 0.7 = 3,361.34 h.
    # February 2030 has 20 working weekdays (Fri 1st .. Thu 28th): 168.07 h a day.
    # Full February week: 5 x 168.07 / 40 = 21.01 FTE; week of Mon 28 Jan holds Fri 1 Feb only: 168.07 / 40 = 4.20.
    # (Before: 84.03 FTE in the week of 28 Jan and 0 in every February week.)
    ts = {"bo_forecast": [{"date": "2030-02-01", "_grain": "month", "items": 20000, "sut_sec": 360}]}
    res = compute(inputs(plan("Volume Based", weeks=9), BO_S, timeseries=ts))
    req = row(res, "upper", "FTE Required @ Forecast Volume")
    assert req["2030-01-28"] == pytest.approx(3361.34 / 20 / 40, abs=0.01)
    for wk in ("2030-02-04", "2030-02-11", "2030-02-18"):
        assert req[wk] == pytest.approx(3361.34 / 20 * 5 / 40, abs=0.01)
    assert req["2030-01-21"] == 0
    assert row(res, "fw", "Forecast")["2030-02-04"] == pytest.approx(5000)   # 20,000 / 20 days x 5


def test_rb6_daily_rows_mixed_with_monthly_rows():
    # W0 (7-11 Jan): 1,000 items a day -> 5,000 x 0.1 h / 0.85 / 0.7 / 40 = 21.01 FTE.
    # March 2030 has 21 weekdays: 20,000 items -> 3,361.34 h / 21 = 160.06 h a day; week of 4 Mar = 5 days
    # -> 800.32 / 40 = 20.01 FTE. February rows as above (21.01 a full week).
    rows = [{"date": iso(MON + i * DAY), "_grain": "day", "items": 1000, "sut_sec": 360} for i in range(5)]
    rows += [{"date": "2030-02-01", "_grain": "month", "items": 20000, "sut_sec": 360},
             {"date": "2030-03-01", "_grain": "month", "items": 20000, "sut_sec": 360}]
    res = compute(inputs(plan("Volume Based", weeks=9), BO_S, timeseries={"bo_forecast": rows}))
    req = row(res, "upper", "FTE Required @ Forecast Volume")
    assert req[iso(MON)] == pytest.approx(21.01, abs=0.01)
    assert req["2030-01-14"] == 0
    assert req["2030-02-11"] == pytest.approx(21.01, abs=0.01)
    assert req["2030-03-04"] == pytest.approx(3361.34 / 21 * 5 / 40, abs=0.01)
    assert res["meta"]["demand_grain"] == "day"


# ---- RB-5: billable columns read at their own grain -------------------------------------------

def test_rb5_daily_fte_rows_are_a_level_not_summed():
    # Five daily rows of 10 billable FTE (Mon-Fri W0): 10 FTE x 8 h a day = 80 h x 5 = 400 h = 10 FTE for the
    # week; with 30 % shrinkage FTE Required = 10 / 0.7 = 14.29 (before: 50 and 71.43).
    rows = [{"date": iso(MON + i * DAY), "_grain": "day", "billable_fte": 10} for i in range(5)]
    res = compute(inputs(plan("FTE Based", weeks=2), timeseries={"bo_forecast": rows}))
    assert row(res, "fw", "Billable FTE Required")[iso(MON)] == pytest.approx(10)
    assert row(res, "upper", "FTE Required (#)")[iso(MON)] == pytest.approx(14.29, abs=0.01)
    assert row(res, "upper", "FTE Required (#)")[iso(W[1])] == 0


def test_rb5_monthly_billable_hours_spread_over_the_month():
    # 1,600 billable hours for February 2030 (20 working days): 80 h a day.
    # Full Feb week: 400 h / 40 = 10 FTE; week of 28 Jan (Fri 1 Feb only) = 80 / 40 = 2 FTE.
    # Month view: January 0, February 1,600 / (20 days x 8 h) = 10 FTE (before: Jan 8.42, Feb 2.0).
    rows = [{"date": "2030-02-01", "_grain": "month", "billable_hours": 1600}]
    inp = inputs(plan("Billable Hours Based", weeks=9), timeseries={"bo_forecast": rows})
    wk = compute(inp)
    assert row(wk, "upper", "Billable FTE Required (#)")["2030-01-28"] == pytest.approx(2.0)
    assert row(wk, "upper", "Billable FTE Required (#)")["2030-02-11"] == pytest.approx(10.0)
    mo = compute(inp, grain="month")
    assert row(mo, "upper", "Billable FTE Required (#)")["2030-01-01"] == 0
    assert row(mo, "upper", "Billable FTE Required (#)")["2030-02-01"] == pytest.approx(10.0)
    assert row(mo, "fw", "Billable Hours")["2030-02-01"] == pytest.approx(1600)


# ---- RB-11 / RB-3: closed and open holidays -------------------------------------------------

HOL = MON + 2 * DAY   # Wednesday 9 Jan 2030


def _holiday_plan(**kw):
    # Weekly productive demand 10 FTE = 400 h every week; 30 % shrinkage; 15 agents.
    rows = [{"week": iso(w), "productive_fte": 10} for w in W[:4]]
    return inputs(plan(), demand_rows=rows, roster=agents(15), holidays={HOL}, **kw)


def test_rb11_closed_holiday_week_agrees_with_its_days():
    # Closed Wednesday: 400 h / 0.7 = 571.43 h worked on 4 days -> 142.86 h a day / 8 h = 17.86 FTE a day.
    # Week: 571.43 h / (40 h x 4 / 5 = 32 available h) = 17.86 FTE, Over/Under 15 - 17.86 = -2.86, the same
    # as every working day (before: 14.29 and +0.71). A week without a holiday is unchanged (14.29).
    inp = _holiday_plan()
    wk, day = compute(inp), compute(inp, grain="day")
    assert row(wk, "upper", "FTE Required (#)")[iso(MON)] == pytest.approx(17.86, abs=0.01)
    assert row(wk, "upper", "FTE Over/Under (#)")[iso(MON)] == pytest.approx(-2.86, abs=0.01)
    for i in (0, 1, 3, 4):
        assert row(day, "upper", "FTE Over/Under (#)")[iso(MON + i * DAY)] == pytest.approx(-2.86, abs=0.01)
    assert row(day, "upper", "FTE Required (#)")[iso(HOL)] == 0          # no demand on the closed day
    assert row(wk, "upper", "FTE Required (#)")[iso(W[1])] == pytest.approx(14.29, abs=0.01)
    # Month (plan days 7-31 Jan = 19 weekdays, one closed -> 18 x 8 = 144 available h): W0-W2 571.43 h each
    # + 4 of W3's 5 days (28-31 Jan) = 457.14 h -> 2,171.43 h / 144 h = 15.08 FTE.
    mo = compute(inp, grain="month")
    assert row(mo, "upper", "FTE Required (#)")["2030-01-01"] == pytest.approx(2171.43 / 144, abs=0.01)


def test_rb11_open_holiday_keeps_demand_and_staffing():
    # Open: the holiday only blocks leave placement; demand stays on Wednesday and the week is a normal week.
    inp = _holiday_plan(open_holidays={HOL})
    assert row(compute(inp), "upper", "FTE Required (#)")[iso(MON)] == pytest.approx(14.29, abs=0.01)
    assert row(compute(inp, grain="day"), "upper", "FTE Required (#)")[iso(HOL)] == pytest.approx(14.29, abs=0.01)


def test_rb3_fte_delta_adds_the_stated_fte_in_a_holiday_week():
    # +5 FTE what-if = 5 x 8 h on each of the 4 open days = 160 h / 32 available h = +5.00 FTE
    # (before: +4 because the week was divided by 40 h). Month: 5 x 8 h x 18 open days / 144 h = +5.00.
    base, plus = _holiday_plan(), _holiday_plan()
    for grain, p in (("week", iso(MON)), ("month", "2030-01-01")):
        b = row(compute(base, grain=grain), "upper", "FTE Required (#)")[p]
        w = row(compute(plus, grain=grain, whatif={"fte_delta": 5}), "upper", "FTE Required (#)")[p]
        assert w - b == pytest.approx(5.0, abs=0.01)


def test_rb11_holiday_flag_parsing_and_scope_precedence():
    from app.calc.loader import holiday_closed, holiday_sets
    from app.routers.data import _holiday_closed_flag

    assert _holiday_closed_flag({"date": "2030-01-01"}) is True                  # default: closed
    assert _holiday_closed_flag({"date": "2030-01-01", "status": "Open"}) is False
    assert _holiday_closed_flag({"date": "2030-01-01", "closed": "no"}) is False
    assert _holiday_closed_flag({"date": "2030-01-01", "closed": True}) is True
    assert _holiday_closed_flag({"date": "2030-01-01", "open": "yes"}) is False
    assert holiday_closed({"date": "2030-01-01"}) is True                         # stored before the flag
    assert holiday_closed({"date": "2030-01-01", "closed": False}) is False
    # Global says closed; the team's own list says open: the more specific scope wins.
    every, opened = holiday_sets([[{"date": "2030-12-25"}, {"date": "2030-12-26"}],
                                  [{"date": "2030-12-26", "closed": False}]])
    assert every == {dt.date(2030, 12, 25), dt.date(2030, 12, 26)} and opened == {dt.date(2030, 12, 26)}


# ---- RB-7 / RB-12 / RB-1: attrition --------------------------------------------------------

ATTR10 = {"planned_attrition_annual_pct": 520, "nesting_weeks": 0}   # 520 / 52 = 10 % a week (flat)


def test_rb7_roster_joiners_erode_from_their_production_start():
    # Class C1: 10 starters on W0, 4 training weeks, no nesting -> production from W4.
    # Flat 10 %/week from production: W4..W7 = 10, 9, 8.1, 7.29. The same 10 people on the roster linked
    # with class_ref C1 must give the same supply (before: 5.9, 5.31, 4.78, 4.3 = 10 x 0.9^5 at W4).
    cls = [{"class_reference": "C1", "grads_needed": 10, "training_start": iso(W[0]), "training_weeks": 4, "nesting_weeks": 0}]
    roster = [{"employee_id": f"n{i}", "role": "Agent", "class_ref": "C1"} for i in range(10)]
    p = plan(weeks=8)
    only_class = compute(inputs(p, ATTR10, classes=cls))
    linked = compute(inputs(p, ATTR10, classes=cls, roster=roster))
    for res in (only_class, linked):
        sup = row(res, "upper", "Projected Supply HC")
        assert [sup[iso(w)] for w in W[4:8]] == pytest.approx([10.0, 9.0, 8.1, 7.29], abs=0.01)
        assert row(res, "train", "In Training (#)")[iso(W[0])] == pytest.approx(10.0)


def test_rb12_planned_leavers_explain_the_headcount_drop_with_tactical_hc():
    # 20 agents, 10 %/week, Planned/Tactical HC typed 40 for W0. HC: 40, 36, 32.4, 29.16.
    # Leavers: W0 = 20 x 10 % = 2.0 (the natural headcount before W0's attrition), W1 = 40 x 10 % = 4.0,
    # W2 = 36 x 10 % = 3.6, W3 = 32.4 x 10 % = 3.24 (before: 1.8, 1.8, 1.62, 1.46).
    res = compute(inputs(plan(), ATTR10, roster=agents(20), overrides={"hc": {"Planned/Tactical HC (#)": {iso(W[0]): 40}}}))
    hc = row(res, "hc", "Planned/Tactical HC (#)")
    assert [hc[iso(w)] for w in W[:4]] == pytest.approx([40, 36, 32.4, 29.16], abs=0.01)
    lv = row(res, "attr", "Planned Attrition HC (#)")
    assert [lv[iso(w)] for w in W[:4]] == pytest.approx([2.0, 4.0, 3.6, 3.24], abs=0.01)
    assert hc[iso(W[1])] - hc[iso(W[2])] == pytest.approx(lv[iso(W[2])], abs=0.01)


def test_rb1_typed_leavers_drive_supply_and_sum_at_every_grain():
    # 20 agents, no default attrition; 2 leavers typed for each of W0-W3.
    # W0: 2 / 20 = 10 % -> 18; W1: 2 / 18 = 11.11 % -> 16; W2: 2 / 16 = 12.5 % -> 14; W3: 2 / 14 = 14.29 % -> 12.
    ov = {"attr": {"Planned Attrition HC (#)": {iso(w): 2 for w in W[:4]}}}
    inp = inputs(plan(), roster=agents(20), overrides=ov)
    res = compute(inp)
    sup = row(res, "upper", "Projected Supply HC")
    assert [sup[iso(w)] for w in W[:4]] == pytest.approx([18, 16, 14, 12], abs=0.01)   # before: 20 every week
    assert row(res, "attr", "Planned Attrition %")[iso(W[1])] == pytest.approx(11.11, abs=0.01)
    assert [row(res, "attr", "Planned Attrition HC (#)")[iso(w)] for w in W[:4]] == pytest.approx([2, 2, 2, 2], abs=0.01)
    # A flow is summed: the plan's 4 Mondays (7-28 Jan) are in January -> 8 leavers (before: the average, 2).
    assert row(compute(inp, grain="month"), "attr", "Planned Attrition HC (#)")["2030-01-01"] == pytest.approx(8.0)
    day = row(compute(inp, grain="day"), "attr", "Planned Attrition HC (#)")
    assert sum(day[iso(MON + i * DAY)] for i in range(7)) == pytest.approx(2.0)          # before: 14


# ---- RB-16: Blended budgets add up -----------------------------------------------------------

def test_rb16_blended_plan_sums_channel_budgets():
    # Voice budget 40 HC + Back Office budget 20 HC for W0 -> the Blended plan's budget is 60 (before: mean 30).
    rows = [{"week": iso(W[0]), "budget_headcount": 40}, {"week": iso(W[0]), "budget_headcount": 20}]
    p = plan("Volume Based", channel="Blended")
    res = compute(inputs(p, budget_rows=rows))
    assert row(res, "hc", "Budgeted HC (#)")[iso(W[0])] == pytest.approx(60)
    assert row(res, "bva", "Budgeted FTE (#)")[iso(W[0])] == pytest.approx(60)
    # Month: mean over the days that have budget rows (W0 only) = 60.
    assert row(compute(inputs(p, budget_rows=rows), grain="month"), "hc", "Budgeted HC (#)")["2030-01-01"] == pytest.approx(60)
    # A single-channel plan is unchanged.
    one = compute(inputs(plan("Volume Based", channel="Voice"), budget_rows=rows[:1]))
    assert row(one, "hc", "Budgeted HC (#)")[iso(W[0])] == pytest.approx(40)


# ---- RB-2: typed Tactical Forecast -------------------------------------------------------------

def test_rb2_typed_tactical_forecast_drives_the_vs_tactical_row():
    # Voice, 1,000 calls a day Mon-Fri at 300 s (daily rows -> linear workload, occupancy cap 0.85, 30 % shrinkage):
    # FTE @ Forecast = 5000 x 300 / 3600 = 416.67 h / 0.85 = 490.20 / 0.7 = 700.28 h / 40 = 17.51. Typed tactical
    # 8,000 for W0 -> FTE @ Tactical = 17.51 x 8000 / 5000 = 28.01; no supply, so Over/Under vs Tactical = -28.01
    # (before: blank).
    fc = [{"date": iso(MON + i * DAY), "_grain": "day", "volume": 1000, "aht_sec": 300} for i in range(5)]
    tac = [{"date": iso(MON + i * DAY), "_grain": "day", "volume": 1200, "aht_sec": 300} for i in range(5)]
    p = plan("Volume Based", channel="Voice", weeks=2)
    ov = {"fw": {"Tactical Forecast": {iso(W[0]): 8000}}}
    res = compute(inputs(p, settings={"daily_volume_sizing": "linear"},   # hand arithmetic below (RB5-7: Erlang is the default)
                         timeseries={"voice_forecast": fc, "voice_tactical": tac}, overrides=ov))
    assert row(res, "fw", "Tactical Forecast")[iso(W[0])] == pytest.approx(8000)       # typed wins over the 6,000 upload
    req = row(res, "upper", "FTE Required @ Forecast Volume")[iso(W[0])]
    assert req == pytest.approx(17.51, abs=0.01)
    assert row(res, "upper", "FTE Over/Under vs Tactical")[iso(W[0])] == pytest.approx(-req * 8000 / 5000, abs=0.01)


# ---- RB-15: shrinkage what-if moves a typed shrinkage week ---------------------------------------

def test_rb15_shrinkage_dial_applies_to_typed_shrinkage():
    # Billable FTE 10 in W0 and W1; Shrinkage typed 30 for W0 only (W1 uses Settings 30 %). Dial +10 points ->
    # both weeks 40 %: 10 / 0.6 = 16.67 FTE (before: W0 stayed at 10 / 0.7 = 14.29).
    ov = {"fw": {"Billable FTE Required": {iso(W[0]): 10, iso(W[1]): 10}, "Shrinkage": {iso(W[0]): 30}}}
    res = compute(inputs(plan("FTE Based", weeks=2), overrides=ov), whatif={"shrink_delta": 10})
    for w in W[:2]:
        assert row(res, "upper", "FTE Required (#)")[iso(w)] == pytest.approx(16.67, abs=0.01)
        assert row(res, "fw", "Shrinkage")[iso(w)] == pytest.approx(40)


# ---- RB-8: the hiring solver never starts a class in the past --------------------------------------

def test_rb8_no_class_start_before_today():
    # Today is Tuesday 1 Jan 2030; its week starts Monday 31 Dec 2029. 10 FTE short from week 4 (28 Jan) with
    # 2 training + 2 nesting weeks: the ideal start is Monday 31 Dec, already past, so week 4 cannot be covered
    # in time and the first class starts Monday 7 Jan for week 5 (before: a class on 31 Dec 2029).
    from app.calc.supply_model import HiringLimits, solve_hiring

    today_w = dt.date(2029, 12, 31)
    weeks = [iso(today_w + dt.timedelta(weeks=i)) for i in range(10)]
    short = [10.0 if i >= 4 else 0.0 for i in range(10)]
    out = solve_hiring(weeks, short, today_w, 2, 2, HiringLimits.of({}), lambda _s, _p, _w: 1.0, today=dt.date(2030, 1, 1))
    assert all(c["start_date"] >= "2030-01-01" for c in out["classes"])
    assert out["classes"][0]["start_date"] == "2030-01-07" and out["classes"][0]["grads_needed"] == 10
    assert out["too_soon"] == [weeks[4]]
    assert out["residual"][4] == pytest.approx(10.0) and max(out["residual"][5:]) < 0.01


# ---- RB-13: rebalancing week by week ----------------------------------------------------------------

def _mirror_rows():
    # Two Voice teams in one business area, 12 weeks, both need 50 FTE. A has 40 in weeks 0-5 and 60 in
    # weeks 6-11; B is the mirror image (60 then 40). Each is 10 short for 6 weeks while the other has 10 spare.
    rows = []
    for i, w in enumerate(W[:12]):
        for pid, name, sup in ((1, "A", 40 if i < 6 else 60), (2, "B", 60 if i < 6 else 40)):
            rows.append({"plan_id": pid, "plan_name": name, "ba": "Retail", "sba": name, "ch": "Voice", "site": "",
                         "date": iso(w), "required_fte": 50.0, "supply_fte": float(sup)})
    return rows


def test_rb13_scope_balance_and_moves_are_weekly():
    # Per scope: shortfall = 10 x 6 / 12 = 5.0 a week on average, surplus 5.0, gap 0, peak shortfall 10.
    # Each week one team is 10 short and the other lends 60 % (Max Lend) of its 10 spare = 6 FTE, worth
    # 6 x 85 % = 5.1 effective: pre-rebalance shortfall 10.0, hiring saved 5.1, post-rebalance 4.9.
    # Moves: A -> B in weeks 0-5 and B -> A in weeks 6-11: 6 FTE peak, 6 x 6 / 12 = 3.0 on average.
    # (Before: averages netted to 0 shortfall and no moves.)
    wf = planning.workforce_preview(_mirror_rows(), {})
    for b in wf["scope_balance"]:
        assert (b["shortfall_fte"], b["surplus_fte"], b["gap_fte"], b["peak_shortfall_fte"]) == (5.0, 5.0, 0.0, 10.0)
    org = wf["org_hiring"]
    assert org["estimated_shortfall_fte"] == pytest.approx(10.0)
    assert org["potential_hiring_saved_fte"] == pytest.approx(5.1)
    assert org["post_rebalance_shortfall_fte"] == pytest.approx(4.9)
    assert org["peak_shortfall_fte"] == pytest.approx(10.0)
    moves = {(m["from"], m["to"]): m for m in wf["rebalancing"]}
    assert set(moves) == {("A", "B"), ("B", "A")}
    for m in moves.values():
        assert (m["lend_fte"], m["peak_lend_fte"], m["weeks"], m["effective_fte"]) == (3.0, 6.0, 6, 2.55)
    # Locking team B (it may not lend): only weeks 6-11 are helped -> saved 6 x 5.1 / 12 = 2.55.
    locked = planning.workforce_preview(_mirror_rows(), {"lock_critical_teams": ["Retail|B|Voice"]})
    assert locked["org_hiring"]["potential_hiring_saved_fte"] == pytest.approx(2.55)
    assert [(m["from"], m["to"]) for m in locked["rebalancing"]] == [("A", "B")]


# ---- API: settings effective date snapped to Monday (RB-17), holiday closed/open flag (RB-11) ----------

HIER = {"scope_type": "hier", "business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"}


def test_rb17_settings_effective_date_snapped_to_monday(client):  # noqa: F811
    # Saved on Wednesday 9 Jan 2030 (or by a browser east/west of UTC on a Tuesday/Sunday): the version applies
    # from Monday 7 Jan, so the engine (which reads settings on Mondays) uses it for that whole week.
    r = client.post("/api/forecast/settings", headers=ALICE,
                    json={"scope": HIER, "settings": {"target_sl": 0.8}, "effective_date": "2030-01-09"})
    assert r.status_code == 200, r.text
    assert r.json()["effective_date"] == "2030-01-07"


def test_rb11_holiday_flag_saved_read_and_used_by_the_plan(client):  # noqa: F811
    mon = dt.date.fromisoformat(API_MON)
    wed, thu_next = mon + 2 * DAY, mon + dt.timedelta(days=10)
    rows = [{"date": iso(wed), "name": "Closed day"}, {"date": iso(thu_next), "name": "Open day", "status": "open"}]
    assert client.post("/api/forecast/holidays", headers=BOB, json={"scope": HIER, "rows": rows}).status_code == 403  # viewer
    saved = client.post("/api/forecast/holidays", headers=ALICE, json={"scope": HIER, "rows": rows})
    assert saved.status_code == 200, saved.text
    assert [h["closed"] for h in saved.json()["rows"]] == [True, False]
    q = "scope_type=hier&ba=Retail&sba=Cards&channel=Back%20Office&site=Glasgow"
    got = client.get(f"/api/forecast/holidays?{q}", headers=BOB).json()["rows"]          # viewers can read
    assert {h["date"]: h["closed"] for h in got} == {iso(wed): True, iso(thu_next): False}
    pid = new_plan(client, ALICE, name="holiday plan").json()["id"]
    d = client.post("/api/demand", headers=ALICE, json={
        "scope": {k: v for k, v in HIER.items() if k != "scope_type"},
        "rows": [{"week": iso(mon + dt.timedelta(weeks=i)), "total_fte": 50} for i in range(2)]})
    assert d.status_code == 200, d.text
    res = client.post("/api/planning/plan/detail/compute", headers=ALICE, json={"plan_id": pid}).json()
    req = upper(res, "FTE Required (#)")
    # Closed Wednesday: 50 FTE x 40 h = 2,000 h over 32 available hours = 62.5 FTE. Open Thursday: a normal week, 50.
    assert req[iso(mon)] == pytest.approx(62.5)
    assert req[iso(mon + dt.timedelta(weeks=1))] == pytest.approx(50)
