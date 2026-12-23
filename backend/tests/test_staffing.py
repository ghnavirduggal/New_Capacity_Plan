from datetime import date, datetime

import pytest

from app.staffing import ForecastParseError, build_plan, parse_forecast_csv, sample_forecast
from app.schemas import IntervalInput, PlanRequest, PlanSettings, SampleForecastRequest


def test_sample_forecast_totals_weekly_calls():
    rows = sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), weekly_calls=7000))
    assert len(rows) == 7 * 24  # 12 open hours x 2 intervals x 7 days
    assert sum(r.calls for r in rows) == pytest.approx(7000, rel=0.01)


def test_plan_rollups_and_fte():
    rows = sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), weekly_calls=10000))
    settings = PlanSettings(shrinkage=0.3, hours_per_fte_week=37.5, available_fte=40)
    plan = build_plan(PlanRequest(settings=settings, intervals=rows))

    assert len(plan.daily) == 7 and len(plan.weekly) == 1
    week = plan.weekly[0]
    assert week.week_start == date(2026, 1, 5)
    assert week.agent_hours == pytest.approx(sum(r.agents_required for r in plan.intervals) * 0.5)
    assert week.scheduled_hours == pytest.approx(week.agent_hours / 0.7)
    assert plan.summary.required_fte == pytest.approx(week.scheduled_hours / 37.5)
    assert plan.summary.gap_fte == pytest.approx(40 - plan.summary.required_fte)
    assert all(r.service_level >= 0.8 for r in plan.intervals if r.calls > 0)
    assert plan.summary.peak_agents == max(r.agents_required for r in plan.intervals)


def test_partial_week_scaled_to_weekly_equivalent():
    rows = [IntervalInput(start=datetime(2026, 1, 5, 9, 0), calls=100)]
    plan = build_plan(PlanRequest(settings=PlanSettings(shrinkage=0), intervals=rows))
    assert plan.summary.required_fte == pytest.approx(plan.summary.total_scheduled_hours * 7 / 37.5)


def test_duplicate_intervals_rejected():
    with pytest.raises(ValueError):
        PlanRequest(intervals=[IntervalInput(start=datetime(2026, 1, 5, 9), calls=1)] * 2)


def test_parse_csv_start_column():
    rows = parse_forecast_csv("Start,Calls,AHT\n2026-01-05 08:00,12,280\n2026-01-05 08:30,15,\n")
    assert [r.calls for r in rows] == [12, 15]
    assert rows[0].aht_seconds == 280 and rows[1].aht_seconds is None


def test_parse_csv_date_time_columns_and_bom():
    rows = parse_forecast_csv("﻿date,time,volume\n05/01/2026,08:00,3\n")
    assert rows[0].start == datetime(2026, 1, 5, 8, 0)


@pytest.mark.parametrize(
    "content,msg",
    [
        ("start,foo\n2026-01-05 08:00,1\n", "calls column"),
        ("calls\n1\n", "start"),
        ("start,calls\nnot-a-date,1\n", "Line 2"),
        ("start,calls\n2026-01-05 08:00,abc\n", "Line 2"),
        ("start,calls\n", "no data"),
    ],
)
def test_parse_csv_errors(content, msg):
    with pytest.raises(ForecastParseError, match=msg):
        parse_forecast_csv(content)


def test_sample_partial_week_gets_daily_share():
    one = sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), days=1, weekly_calls=7000))
    two_weeks = sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), days=14, weekly_calls=7000))
    assert sum(r.calls for r in one) == pytest.approx(7000 * 1.25 / 6.0, rel=0.01)
    assert sum(r.calls for r in two_weeks) == pytest.approx(14000, rel=0.01)


@pytest.mark.parametrize("step, selector", [(15, 30), (30, 30), (60, 30), (30, 15)])
def test_rows_are_sized_at_their_own_spacing(step, selector):
    """800 calls 09:00-17:00 at 300 s = 8.33 Erlangs all day: 12 agents at 80/20, 96 agent-hours,
    however far apart the rows are (RB8-3: 15-minute rows under a 30-minute selector gave 112 h and
    a peak of 7; hourly rows gave 84 h and a peak of 21)."""
    from datetime import timedelta
    start = datetime(2026, 1, 5, 9)
    n = 8 * 60 // step
    rows = [IntervalInput(start=start + timedelta(minutes=step * i), calls=800 / n, aht_seconds=300) for i in range(n)]
    plan = build_plan(PlanRequest(settings=PlanSettings(interval_minutes=selector, sl_target=0.8, sl_seconds=20,
                                                       max_occupancy=0.85, shrinkage=0.3), intervals=rows))
    assert plan.summary.peak_agents == 12
    assert plan.summary.total_agent_hours == pytest.approx(96.0)
    assert plan.settings.interval_minutes == step
    assert any("minutes apart" in n for n in plan.notes) == (step != selector)


def test_one_stray_gap_does_not_resize_every_row():
    """30-minute data with one extra row 15 minutes after another stays 30-minute (review on #92)."""
    from datetime import timedelta
    start = datetime(2026, 1, 5, 9)
    rows = [IntervalInput(start=start + timedelta(minutes=30 * i), calls=50, aht_seconds=300) for i in range(16)]
    rows.append(IntervalInput(start=start + timedelta(minutes=15), calls=1, aht_seconds=300))
    plan = build_plan(PlanRequest(settings=PlanSettings(interval_minutes=30), intervals=rows))
    assert plan.settings.interval_minutes == 30 and not any("minutes apart" in n for n in plan.notes)


def test_tied_gaps_do_not_depend_on_row_order():
    from datetime import timedelta
    day1 = [datetime(2026, 1, 5, 9) + timedelta(minutes=15 * i) for i in range(3)]      # two 15-min gaps
    day2 = [datetime(2026, 1, 6, 9) + timedelta(minutes=30 * i) for i in range(3)]      # two 30-min gaps
    from app.staffing import data_interval_minutes
    assert data_interval_minutes(day1 + day2) == data_interval_minutes(day2 + day1) == 30


def _mon_fri(weeks: int):
    rows = sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), days=7 * weeks, weekly_calls=7000))
    return [r for r in rows if r.start.weekday() < 5]          # a Monday-Friday operation


def test_staffing_headline_mon_fri_not_extrapolated():
    """RB9-8: two Mon-Fri weeks said 32.0 FTE (x 7/5) while the weekly table said 22.86."""
    plan = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5), intervals=_mon_fri(2)))
    assert all(w.days_covered == 5 for w in plan.weekly)
    assert plan.summary.required_fte == pytest.approx(max(w.required_fte for w in plan.weekly))
    assert any("weekday(s)" in n for n in plan.notes)


def test_staffing_headline_three_days_scaled_with_note():
    rows = [r for r in _mon_fri(1) if r.start.weekday() < 3]
    plan = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5), intervals=rows))
    scheduled = sum(d.scheduled_hours for d in plan.daily)
    assert plan.summary.required_fte == pytest.approx(scheduled / 3 * 7 / 37.5)
    assert any("less than a week" in n for n in plan.notes)



def test_staffing_partial_edge_weeks_of_a_7_day_operation_are_scaled():
    """Review on #107: Wednesday to the next Friday of a 7-day operation has no full week; each
    cut-off week is scaled to the 7 open weekdays instead of read as closed days."""
    rows = [r for r in sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), days=14, weekly_calls=7000))
            if date(2026, 1, 7) <= r.start.date() <= date(2026, 1, 16)]
    plan = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5), intervals=rows))
    full = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5),
                                  intervals=sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), weekly_calls=7000))))
    assert plan.summary.required_fte == pytest.approx(full.summary.required_fte, rel=0.01)
    assert any("scaled up" in n for n in plan.notes) and not any("weekday(s)" in n for n in plan.notes)



def test_staffing_interior_gap_is_not_filled():
    """Review on #107: a missing day inside the upload (a holiday) is never filled with an
    average, not even inside the first or last week. Two Monday-to-Sunday weeks, each with its
    Tuesday closed: nothing is cut off by the range, so nothing is added back."""
    week = sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), weekly_calls=7000))
    rows = [r for r in sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), days=14, weekly_calls=7000))
            if r.start.date() not in (date(2026, 1, 6), date(2026, 1, 13))]
    plan = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5), intervals=rows))
    full = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5), intervals=week)).summary.required_fte
    assert [w.days_covered for w in plan.weekly] == [6, 6]
    assert plan.summary.required_fte == pytest.approx(plan.weekly[0].scheduled_hours / 37.5)
    assert plan.summary.required_fte < full * 0.95                # filling the Tuesdays would give the full week
    assert not any("scaled up" in n for n in plan.notes)



def test_staffing_cut_off_edge_and_interior_hole_together():
    """Review on #107: an upload from a Wednesday to a Friday two weeks later (no full week):
    the cut-off Mon-Tue and Sat-Sun are filled, the closed second Friday inside the range is not."""
    rows = [r for r in sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), days=21, weekly_calls=7000))
            if date(2026, 1, 7) <= r.start.date() <= date(2026, 1, 23) and r.start.date() != date(2026, 1, 16)]
    plan = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5), intervals=rows))
    full = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5),
                                  intervals=sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), weekly_calls=7000))))
    assert [w.days_covered for w in plan.weekly] == [5, 6, 5]
    assert plan.summary.required_fte == pytest.approx(full.summary.required_fte, rel=0.01)       # edges filled
    assert plan.summary.required_fte > max(w.scheduled_hours for w in plan.weekly) / 37.5 * 1.05   # not as uploaded
    assert any("scaled up" in n for n in plan.notes)


def test_staffing_note_only_when_something_was_filled():
    """Open days Mon/Wed/Fri, upload Monday to Friday of the next week: nothing open is cut off."""
    rows = [r for r in sample_forecast(SampleForecastRequest(start_date=date(2026, 1, 5), days=14, weekly_calls=7000))
            if r.start.weekday() in (0, 2, 4) and r.start.date() <= date(2026, 1, 16)]
    plan = build_plan(PlanRequest(settings=PlanSettings(hours_per_fte_week=37.5), intervals=rows))
    assert not any("scaled up" in n for n in plan.notes)



def test_mixed_offsets_422():
    """RD12-3: naive and UTC-offset interval times in one request could not be sorted: 500.
    They are refused (422 through the API), at upload as well as at Calculate."""
    from pydantic import ValidationError

    naive = IntervalInput(start=datetime(2030, 1, 7, 9, 0), calls=10, aht_seconds=300)
    aware = IntervalInput(start=datetime.fromisoformat("2030-01-07T09:30:00+01:00"), calls=10, aht_seconds=300)
    with pytest.raises(ValidationError, match="UTC offset"):
        PlanRequest(intervals=[naive, aware], settings=PlanSettings())
    aware2 = IntervalInput(start=datetime.fromisoformat("2030-01-07T09:00:00+01:00"), calls=10, aht_seconds=300)
    PlanRequest(intervals=[aware2, aware], settings=PlanSettings())          # all with an offset: fine
    with pytest.raises(ForecastParseError, match="UTC offset"):
        parse_forecast_csv("start,calls,aht_seconds\n2030-01-07T09:00:00,10,300\n2030-01-07T09:30:00+01:00,10,300\n")


@pytest.mark.parametrize(
    "content,msg",
    [
        ("calls,date,time\n10,2026-01-05\n", "Line 2: the date or time is blank"),       # short row
        ("calls,start\n10\n", "Line 2"),
        ("start,calls\n,,5\n", "no data"),                                                # blank cells, one extra
        ("start,calls\n2026-01-05 08:30," + "1" * 140_000 + "\n", "Line 2: could not read the CSV"),
        ("start," + "x" * 140_000 + "\n", "Line 1: could not read the CSV"),
        # A blank time was read as midnight (B03-V1).
        ("date,time,calls\n2026-01-05,,10\n2026-01-05,08:30,12\n", "Line 2: the date or time is blank"),
        ("date,time,calls\n2026-01-05,08:00,10\n,08:30,12\n", "Line 3: the date or time is blank"),
        # Blank lines count in the line number (B03-V2).
        ("start,calls\n2026-01-05 08:30,10\n\n2026-01-05 09:00,x\n", "Line 4"),
    ],
)
def test_malformed_csv_is_refused_with_its_line(content, msg):
    with pytest.raises(ForecastParseError) as e:              # the route answers 422; others were a 500 (B03-16)
        parse_forecast_csv(content)
    assert msg in str(e.value)


def test_csv_with_cr_line_ends_and_extra_cells_is_read():
    assert [r.calls for r in parse_forecast_csv("start,calls\r2026-01-05 08:30,10\r2026-01-05 09:00,11\r")] == [10, 11]
    assert [r.calls for r in parse_forecast_csv("start,calls\r\n2026-01-05 08:30,10,5\r\n")] == [10]
    assert parse_forecast_csv("start,calls\n2026-01-05,10\n")[0].start == datetime(2026, 1, 5)   # a date-only start
