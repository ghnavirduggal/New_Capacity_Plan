"""Editing planner inputs at Month and Day grain (RC-5): the spreading rules, checked
by hand on March/April 2027 with Good Friday (Fri 26 March) as a closed holiday.

Plan weeks (Mondays): 1, 8, 15, 22, 29 March and 5 April 2027; 5 working days a week.
Working days in March inside the plan: 5 + 5 + 5 + 4 (Good Friday closed) + 3 (Mon 29 -
Wed 31) = 22. The week of 29 March straddles: 3 working days in March, 2 in April
(Thu 1, Fri 2). April inside the plan: 2 + 5 = 7 working days.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.calc.engine import INPUT_METRICS
from app.calc.grain_edit import (
    COUNT,
    LEVEL,
    METRIC_KIND,
    Calendar,
    GrainEditError,
    days_to_weeks,
    month_to_weeks,
    parse_period,
)

D = dt.date
MAR, APR = D(2027, 3, 1), D(2027, 4, 1)
W1, W2, W3, W4, W5, W6 = (D(2027, 3, 1) + dt.timedelta(weeks=i) for i in range(6))
GOOD_FRIDAY = D(2027, 3, 26)
CAL = Calendar(weeks=[W1, W2, W3, W4, W5, W6], workdays=5, closed={GOOD_FRIDAY})


def test_every_editable_metric_is_classified_once():
    editable = {(t, m) for t, ms in INPUT_METRICS.items() for m in ms}
    assert set(METRIC_KIND) == editable
    assert set(METRIC_KIND.values()) == {LEVEL, COUNT}
    # Spot checks of the rule "month figure is a sum -> count, an average -> level".
    assert METRIC_KIND[("fw", "Overtime Hours (#)")] == COUNT
    assert METRIC_KIND[("fw", "Tactical Forecast")] == COUNT
    assert METRIC_KIND[("attr", "Planned Attrition HC (#)")] == COUNT
    assert METRIC_KIND[("attr", "Planned Attrition %")] == COUNT      # share leaving in the period
    assert METRIC_KIND[("hc", "Planned/Tactical HC (#)")] == LEVEL
    assert METRIC_KIND[("fw", "AHT/SUT")] == LEVEL
    assert METRIC_KIND[("shr", "Planned Shrinkage %")] == LEVEL


def test_month_total_is_split_by_working_days_and_adds_back_exactly():
    # March overtime 220 h over 22 working days = 10 h per working day:
    #   W1..W3: 5 days -> 50; W4: 4 days (Good Friday closed) -> 40; W5: 3 March days -> 30
    #   50 + 50 + 50 + 40 + 30 = 220. W5 keeps April's part of its current 100 h:
    #   100 x 2/5 = 40, so W5 = 30 + 40 = 70. W6 (all April) is untouched.
    cur = {W1: 0.0, W2: 0.0, W3: 0.0, W4: 0.0, W5: 100.0, W6: 100.0}
    out = month_to_weeks(COUNT, CAL, {MAR: 220.0}, cur)
    assert out == {W1: 50.0, W2: 50.0, W3: 50.0, W4: 40.0, W5: 70.0}
    in_march = out[W1] + out[W2] + out[W3] + out[W4] + (out[W5] - 40.0)
    assert in_march == pytest.approx(220.0, abs=1e-9)


def test_two_months_edited_together_fill_the_straddling_week_from_both():
    # March 220 (10/day) and April 70 over 7 April days (10/day):
    #   W5 = 3 x 10 + 2 x 10 = 50; W6 = 5 x 10 = 50.
    out = month_to_weeks(COUNT, CAL, {MAR: 220.0, APR: 70.0}, {})
    assert out[W5] == 50.0 and out[W6] == 50.0
    # Uneven totals: April 35 -> 5/day: W5 = 30 + 10 = 40, W6 = 25.
    out = month_to_weeks(COUNT, CAL, {MAR: 220.0, APR: 35.0}, {})
    assert (out[W5], out[W6]) == (40.0, 25.0)


def test_rounding_residue_keeps_the_month_total_exact():
    # 100 / 22 per day is not a round number: shares 22.727273 x3, 18.181818, 13.636364.
    out = month_to_weeks(COUNT, CAL, {MAR: 100.0}, {W5: 0.0})
    assert sum(out.values()) == pytest.approx(100.0, abs=1e-9)


def test_month_level_applies_to_every_week_and_blends_the_straddling_week():
    # Seats 12 in March: W1-W4 take 12. W5 has 3 March and 2 April working days and is at
    # 20 now: (3 x 12 + 2 x 20) / 5 = 76 / 5 = 15.2.
    cur = {w: 20.0 for w in CAL.weeks}
    out = month_to_weeks(LEVEL, CAL, {MAR: 12.0}, cur)
    assert out == {W1: 12.0, W2: 12.0, W3: 12.0, W4: 12.0, W5: 15.2}
    # March 12 and April 17 typed together: W5 = (36 + 34) / 5 = 14; W6 = 17.
    out = month_to_weeks(LEVEL, CAL, {MAR: 12.0, APR: 17.0}, cur)
    assert out[W5] == 14.0 and out[W6] == 17.0


def test_day_edit_of_a_count_changes_the_week_total_by_the_difference():
    # W4 overtime 40 h, Wed 24 March shows 10; typing 25 adds 15 -> 55. A Saturday (no
    # working day) can carry overtime too: +6 -> 61.
    cur_d = {D(2027, 3, 24): 10.0, D(2027, 3, 27): 0.0}
    out = days_to_weeks(COUNT, CAL, {D(2027, 3, 24): 25.0, D(2027, 3, 27): 6.0}, cur_d, {W4: 40.0})
    assert out == {W4: 61.0}


def test_day_edit_of_a_level_is_averaged_over_the_weeks_working_days():
    # W4 seats 12; working days Mon 22 - Thu 25 (Good Friday closed) = 4.
    # Tue 23 typed 16 (was 12): week = 12 + (16 - 12) / 4 = 13.
    out = days_to_weeks(LEVEL, CAL, {D(2027, 3, 23): 16.0}, {D(2027, 3, 23): 12.0}, {W4: 12.0})
    assert out == {W4: 13.0}
    # Same edit in a full week (W3, 5 working days): 12 + 4 / 5 = 12.8.
    out = days_to_weeks(LEVEL, CAL, {D(2027, 3, 16): 16.0}, {D(2027, 3, 16): 12.0}, {W3: 12.0})
    assert out == {W3: 12.8}
    with pytest.raises(GrainEditError, match="not a working day"):
        days_to_weeks(LEVEL, CAL, {GOOD_FRIDAY: 5.0}, {}, {W4: 12.0})


def test_periods_must_belong_to_the_plan_at_that_grain():
    assert parse_period("month", "2027-03-01", CAL) == MAR
    assert parse_period("week", "2027-03-08", CAL) == W2
    assert parse_period("day", "2027-03-10", CAL) == D(2027, 3, 10)
    for grain, bad in (("week", "2027-03-02"), ("week", "2027-04-12"), ("month", "2027-03-08"),
                       ("month", "2027-05-01"), ("day", "2027-04-12"), ("day", "x"), ("week", None)):
        with pytest.raises(GrainEditError):
            parse_period(grain, bad, CAL)
