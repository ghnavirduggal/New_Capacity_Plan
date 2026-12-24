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
CAL = Calendar(weeks=[W1, W2, W3, W4, W5, W6], workdays=frozenset(range(5)), closed={GOOD_FRIDAY})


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


def test_month_total_reads_back_and_the_untouched_month_does_not_move():
    # March overtime 220 h; W5 (3 March + 2 April working days) is at 100 h and April is not
    # edited, so W5 keeps its 100 h (April keeps its 40 h) and its March part, 100 x 3/5 = 60,
    # is taken off: 160 h over the 19 working days of W1..W4 (Good Friday closed) = 8.42 h/day
    # (review RB5-1: the old split rewrote W5 and moved 12 h of the typed March into April).
    cur = {W1: 0.0, W2: 0.0, W3: 0.0, W4: 0.0, W5: 100.0, W6: 100.0}
    out = month_to_weeks(COUNT, CAL, {MAR: 220.0}, cur)
    assert W5 not in out and W6 not in out
    assert out[W1] == out[W2] == pytest.approx(160 / 19 * 5, abs=1e-4)
    assert out[W4] == pytest.approx(160 / 19 * 4, abs=1e-4)
    # As the month view shows it: each week spread evenly over its working days.
    shown = out[W1] + out[W2] + out[W3] + out[W4] + cur[W5] * 3 / 5
    assert shown == pytest.approx(220.0, abs=1e-6)


def test_month_without_a_free_week_falls_back_to_the_split():
    # A typed total below the kept part of the straddling week cannot read back exactly:
    # the working-day split is used (W5 gets March's share plus its April part).
    cur = {W1: 0.0, W2: 0.0, W3: 0.0, W4: 0.0, W5: 100.0, W6: 100.0}
    out = month_to_weeks(COUNT, CAL, {MAR: 22.0}, cur)
    assert W5 in out and sum(v for w, v in out.items() if w != W5) + (out[W5] - 40.0) == pytest.approx(22.0, abs=1e-6)


def test_attrition_weeks_belong_to_their_mondays_month():
    # Leavers are booked on Mondays: W5 (Monday 29 March) is wholly March for attrition, so
    # typing April cannot touch it.
    out = month_to_weeks(COUNT, CAL, {APR: 5.0}, {W5: 1.0, W6: 0.0}, book_on_monday=True)
    assert W5 not in out and out[W6] == pytest.approx(5.0)


def test_two_months_edited_together_fill_the_straddling_week_from_both():
    # March 220 (10/day) and April 70 over 7 April days (10/day):
    #   W5 = 3 x 10 + 2 x 10 = 50; W6 = 5 x 10 = 50.
    out = month_to_weeks(COUNT, CAL, {MAR: 220.0, APR: 70.0}, {})
    assert out[W5] == 50.0 and out[W6] == 50.0
    # Uneven totals: April 35 -> 5/day: W5 = 30 + 10 = 40, W6 = 25.
    out = month_to_weeks(COUNT, CAL, {MAR: 220.0, APR: 35.0}, {})
    assert (out[W5], out[W6]) == (40.0, 25.0)


def test_rounding_residue_keeps_the_month_total_exact():
    # W5 keeps its stored 0, so 100 is spread over the 19 working days of W1-W4, which is not a
    # round number: 26.315789 x3, 21.052632 (the last decimals are adjusted to add to 100).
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


def test_a_month_that_cannot_be_exact_does_not_spoil_the_others_of_the_save():
    # Plan from Mon 28 Dec 2026, 100 a week. December has only the week it shares with January
    # (not edited), so it can never read back exactly; March can. Typed in one save, March read
    # back 971.83 and April moved from 440 to 468.17.
    weeks = [D(2026, 12, 28) + dt.timedelta(weeks=i) for i in range(18)]
    cal = Calendar(weeks=weeks, workdays=frozenset(range(5)), closed=set())
    cur = {w: 100.0 for w in weeks}
    dec = D(2026, 12, 1)

    def shown(vals, month):
        return sum(vals[w] / 5 for w in weeks for d in cal.week_days(w)
                   if cal.is_work(d) and d.replace(day=1) == month)

    out = month_to_weeks(COUNT, cal, {dec: 50.0, MAR: 1000.0}, cur)
    after = {**cur, **out}
    assert shown(after, MAR) == pytest.approx(1000.0, abs=1e-3)
    assert shown(after, APR) == pytest.approx(shown(cur, APR), abs=1e-6) == pytest.approx(440.0)
    # Each month gets what it gets when typed alone.
    assert out == {**month_to_weeks(COUNT, cal, {dec: 50.0}, cur), **month_to_weeks(COUNT, cal, {MAR: 1000.0}, cur)}
