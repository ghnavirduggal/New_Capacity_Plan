"""Turns an interval forecast into a staffing and FTE plan."""

from __future__ import annotations

import csv
import io
import math
import re
from datetime import date, datetime, timedelta

from .calc.intervals import dominant_gap
from .calc.util import AmbiguousNumber, csv_delimiter, detect_date_order, detect_number_locale, parse_user_number
from .erlang import MAX_WALK, required_agents
from .schemas import (
    check_one_time_form,
    DailyResult,
    IntervalInput,
    IntervalResult,
    PlanRequest,
    PlanResponse,
    PlanSettings,
    PlanSummary,
    SampleForecastRequest,
    WeeklyResult,
)


def _weighted(values: list[tuple[float, float]]) -> float:
    """Weighted mean of (value, weight) pairs; 1.0 when there is no weight (no calls)."""
    total = sum(w for _, w in values)
    if total == 0:
        return 1.0
    return sum(v * w for v, w in values) / total


# Upper bound on the agent-steps one staffing request may cost (review RA5-1): about a
# second of CPU. A 91-day plan of 15-minute intervals averaging 500 agents is ~4.4 million.
WORK_BUDGET = 6_000_000


def _check_work(request: PlanRequest, interval_seconds: int) -> None:
    s = request.settings
    work = 0
    for item in request.intervals:
        a = item.calls * (item.aht_seconds or s.aht_seconds) / interval_seconds
        work += min(MAX_WALK, math.ceil(a / s.max_occupancy) + 1)
    if work > WORK_BUDGET:
        raise ValueError("This forecast is too large to calculate in one request "
                         f"(about {work:,} agent-intervals; the limit is {WORK_BUDGET:,}). "
                         "Split it into shorter periods.")


def data_interval_minutes(starts: list[datetime]) -> int | None:
    """The forecast rows' own interval length (calc.intervals.dominant_gap: the most common gap
    on the same day), when it is 15, 30 or 60 minutes (the lengths this calculator takes). None
    for a single row per day or other gaps."""
    by_day: dict[date, list[int]] = {}
    for st in starts:
        by_day.setdefault(st.date(), []).append(st.hour * 60 + st.minute)
    gap = dominant_gap(by_day.values())
    return gap if gap in (15, 30, 60) else None


def build_plan(request: PlanRequest) -> PlanResponse:
    s: PlanSettings = request.settings
    notes: list[str] = []
    # Size each row as the time it covers: 15-minute rows read as 30-minute ones gave +17 % hours
    # and a peak of 7 agents instead of 12 (RB8-3; the plan engine does the same since #79).
    own = data_interval_minutes([i.start for i in request.intervals])
    if own and own != s.interval_minutes:
        notes.append(f"The forecast rows are {own} minutes apart, so they were sized as {own}-minute intervals "
                     f"(the page was set to {s.interval_minutes}).")
        s = s.model_copy(update={"interval_minutes": own})
    interval_seconds = s.interval_minutes * 60
    interval_hours = s.interval_minutes / 60
    _check_work(request, interval_seconds)

    results: list[IntervalResult] = []
    for item in sorted(request.intervals, key=lambda i: i.start):
        aht = item.aht_seconds or s.aht_seconds
        r = required_agents(
            calls=item.calls,
            aht_seconds=aht,
            interval_seconds=interval_seconds,
            sl_target=s.sl_target,
            sl_seconds=s.sl_seconds,
            max_occupancy=s.max_occupancy,
        )
        results.append(
            IntervalResult(
                start=item.start,
                calls=item.calls,
                aht_seconds=aht,
                workload_erlangs=r.traffic,
                agents_required=r.agents,
                agents_scheduled=r.agents / (1 - s.shrinkage),
                service_level=r.service_level,
                asa_seconds=r.asa_seconds,
                occupancy=r.occupancy,
            )
        )

    # ---- daily roll-up -------------------------------------------------
    by_day: dict[date, list[IntervalResult]] = {}
    for r in results:
        by_day.setdefault(r.start.date(), []).append(r)

    daily = [
        DailyResult(
            date=d,
            calls=sum(r.calls for r in rows),
            workload_hours=sum(r.workload_erlangs for r in rows) * interval_hours,
            agent_hours=sum(r.agents_required for r in rows) * interval_hours,
            scheduled_hours=sum(r.agents_scheduled for r in rows) * interval_hours,
            peak_agents=max(r.agents_required for r in rows),
            service_level=_weighted([(r.service_level, r.calls) for r in rows]),
        )
        for d, rows in by_day.items()
    ]

    # ---- weekly roll-up (weeks start Monday) ---------------------------
    by_week: dict[date, list[DailyResult]] = {}
    for d in daily:
        by_week.setdefault(d.date - timedelta(days=d.date.weekday()), []).append(d)

    weekly: list[WeeklyResult] = []
    for week_start, days in by_week.items():
        scheduled = sum(d.scheduled_hours for d in days)
        fte = scheduled / s.hours_per_fte_week
        weekly.append(
            WeeklyResult(
                week_start=week_start,
                days_covered=len(days),
                calls=sum(d.calls for d in days),
                agent_hours=sum(d.agent_hours for d in days),
                scheduled_hours=scheduled,
                required_fte=fte,
                available_fte=s.available_fte,
                gap_fte=None if s.available_fte is None else s.available_fte - fte,
            )
        )

    # ---- overall summary ----------------------------------------------
    total_calls = sum(r.calls for r in results)
    total_agent_hours = sum(d.agent_hours for d in daily)
    total_scheduled = sum(d.scheduled_hours for d in daily)
    peak = max(results, key=lambda r: r.agents_required)
    # Headline FTE is the peak full-week requirement. A day with no rows inside the upload's
    # own date range is a closed day (a Mon-Fri operation), not missing data (RB9-8): only an
    # upload shorter than a week is scaled to a 7-day equivalent, and it says so.
    full_weeks = [w for w in weekly if w.days_covered == 7]
    span_days = (daily[-1].date - daily[0].date).days + 1 if daily else 0
    # The operation's open weekdays are the ones the upload has rows for anywhere. A week cut
    # by the upload's start or end misses open weekdays: it is scaled up to them (review on
    # #107: Wednesday to the next Friday of a 7-day operation). A weekday never present is closed.
    open_weekdays = {d.date.weekday() for d in daily}
    if full_weeks:
        required_fte = max(w.required_fte for w in full_weeks)
    elif span_days >= 7:
        # A missing open weekday is filled with that weekday's average from the rest of the upload
        # (weekdays and weekends differ, so a plain day-count scale would overstate).
        by_wd: dict[int, list[float]] = {}
        for d in daily:
            by_wd.setdefault(d.date.weekday(), []).append(d.scheduled_hours)
        mean_wd = {wd: sum(v) / len(v) for wd, v in by_wd.items()}

        # Only open weekdays that fall BEFORE the first or AFTER the last uploaded date are cut off
        # by the upload's range and filled; a day missing inside the range (a holiday, an empty
        # day) stays as uploaded, also inside the first or last week (review on #107).
        first_d, last_d = daily[0].date, daily[-1].date

        def fill_days(w) -> list[int]:
            cut = [w.week_start + timedelta(days=i) for i in range(7)]
            return [d.weekday() for d in cut if (d < first_d or d > last_d) and d.weekday() in open_weekdays]

        def scaled(w) -> float:
            return (w.scheduled_hours + sum(mean_wd[wd] for wd in fill_days(w))) / s.hours_per_fte_week
        required_fte = max(scaled(w) for w in weekly)
        if len(open_weekdays) < 7:
            notes.append(f"This forecast has rows on {len(open_weekdays)} weekday(s); the headline is the busiest week, "
                         "with no work assumed on the other days.")
        if any(fill_days(w) for w in weekly):
            notes.append("Weeks cut off by the start or end of the forecast are scaled up to its working days.")
    else:
        open_days = max(s.open_days_per_week, len(daily))
        required_fte = total_scheduled / len(daily) * open_days / s.hours_per_fte_week
        notes.append(f"The forecast covers {span_days} day(s), less than a week: the headline scales them to a "
                     f"{open_days}-day week. Upload a full week for a weekly figure.")

    summary = PlanSummary(
        total_calls=total_calls,
        weighted_aht_seconds=_weighted([(r.aht_seconds, r.calls) for r in results])
        if total_calls
        else s.aht_seconds,
        total_agent_hours=total_agent_hours,
        total_scheduled_hours=total_scheduled,
        peak_agents=peak.agents_required,
        peak_interval=peak.start if peak.agents_required > 0 else None,
        service_level=_weighted([(r.service_level, r.calls) for r in results]),
        required_fte=required_fte,
        available_fte=s.available_fte,
        gap_fte=None if s.available_fte is None else s.available_fte - required_fte,
    )

    return PlanResponse(settings=s, summary=summary, intervals=results, daily=daily, weekly=weekly, notes=notes)


# ---------------------------------------------------------------------------
# Forecast inputs
# ---------------------------------------------------------------------------

_START_COLS = ("start", "interval", "interval_start", "datetime", "timestamp")
_DATE_COLS = ("date", "day")
_TIME_COLS = ("time", "interval_time")
_CLOCK_RE = re.compile(r"(\d{1,2}:\d{2}(:\d{2})?)?")        # a time of day alone, or blank
_CALL_COLS = ("calls", "volume", "offered", "contacts", "calls_offered")
_AHT_COLS = ("aht", "aht_seconds", "aht_secs", "aht_sec", "handle_time")


class ForecastParseError(ValueError):
    pass


def _pick(headers: dict[str, str], options: tuple[str, ...]) -> str | None:
    for o in options:
        if o in headers:
            return headers[o]
    return None


def _parse_datetime(text: str, order: str = "dmy") -> datetime:
    text = text.strip()
    day = "%m/%d/%Y" if order == "mdy" else "%d/%m/%Y"
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", f"{day} %H:%M", f"{day} %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise ForecastParseError(f"Unrecognised date/time '{text}'") from exc


def parse_forecast_csv(content: str, default_order: str = "dmy") -> list[IntervalInput]:
    """Parse a CSV of interval volumes.

    Accepts either a single ``start`` column (``2026-01-05 08:30``) or separate
    ``date`` and ``time`` columns, plus a ``calls`` column and optional ``aht``
    (seconds). Header names are case-insensitive; common synonyms are accepted.
    Dates like 07/04/2026 are read in the order the file itself shows (a 13 or higher), else in
    ``default_order`` (the organisation's upload date order), as in every other upload.
    """
    # newline="": csv reads \r, \n and \r\n line ends itself. restval: a short row has blank cells.
    content = content.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(content, newline=""), restval="", delimiter=csv_delimiter(content.replace("\r", "\n")))
    try:
        return _parse_rows(reader, default_order)
    except csv.Error as exc:
        raise ForecastParseError(f"Line {reader.reader.line_num}: could not read the CSV ({exc})") from None


def _number(value: str, locale: str | None) -> float:
    """A decimal comma is read where the file writes its numbers that way ("12,5"), as in the volume uploads."""
    if locale != "comma":
        return float(value)
    try:
        got = parse_user_number(value, locale)
    except AmbiguousNumber as exc:
        raise ForecastParseError(str(exc)) from None
    if got is None:
        raise ForecastParseError("a value is blank")
    return got


def _parse_rows(reader: csv.DictReader, default_order: str) -> list[IntervalInput]:
    if not reader.fieldnames:
        raise ForecastParseError("CSV has no header row")
    headers = {h.strip().lower().replace(" ", "_"): h for h in reader.fieldnames if h}

    start_col = _pick(headers, _START_COLS)
    date_col = _pick(headers, _DATE_COLS)
    time_col = _pick(headers, _TIME_COLS)
    calls_col = _pick(headers, _CALL_COLS)
    aht_col = _pick(headers, _AHT_COLS)
    if calls_col is None:
        raise ForecastParseError(f"Missing a calls column (one of: {', '.join(_CALL_COLS)})")
    if start_col is None and not (date_col and time_col):
        raise ForecastParseError("Need a 'start' column, or both 'date' and 'time' columns")

    lines = [(reader.line_num, row) for row in reader]      # the file's own line: blank lines count
    if date_col and start_col and all(_CLOCK_RE.fullmatch((row.get(start_col) or "").strip()) for _n, row in lines):
        start_col, time_col = None, start_col               # date + interval columns, as in the volume uploads
    days = [(row.get(start_col or date_col) or "").strip().split(" ")[0] for _n, row in lines]
    order = detect_date_order(days) or default_order
    if order == "conflict":
        raise ForecastParseError("some dates are day first and others month first; write them all one way")
    locale = detect_number_locale(row.get(c) for _n, row in lines for c in (calls_col, aht_col) if c)
    if locale == "mixed":
        raise ForecastParseError("some numbers have a decimal comma and others a decimal point; write them all one way")
    out: list[IntervalInput] = []
    for line_no, row in lines:
        row.pop(None, None)                     # cells past the last header
        if not any((v or "").strip() for v in row.values()):
            continue
        try:
            if start_col:
                stamp = _parse_datetime(row[start_col], order)
            else:
                day, time = row[date_col].strip(), row[time_col].strip()
                if not day or not time:         # a date alone would read as midnight
                    raise ForecastParseError("the date or time is blank")
                stamp = _parse_datetime(f"{day} {time}", order)
            calls = _number(row[calls_col], locale)
            aht_raw = (row.get(aht_col) or "").strip() if aht_col else ""
            aht = _number(aht_raw, locale) if aht_raw else None
            out.append(IntervalInput(start=stamp, calls=calls, aht_seconds=aht))
        except ForecastParseError as exc:
            raise ForecastParseError(f"Line {line_no}: {exc}") from exc
        except (ValueError, TypeError, KeyError) as exc:
            raise ForecastParseError(f"Line {line_no}: could not read values ({exc})") from exc

    if not out:
        raise ForecastParseError("CSV contains no data rows")
    try:
        check_one_time_form([r.start for r in out])     # said at upload, not at Calculate (RD12-3)
    except ValueError as exc:
        raise ForecastParseError(str(exc)) from None
    return out


# Relative daily volume, Monday..Sunday.
_DAY_WEIGHTS = (1.25, 1.10, 1.05, 1.00, 0.95, 0.45, 0.20)


def _intraday_shape(hour: float) -> float:
    """Two-peak curve: mid-morning and early-afternoon."""
    return 0.25 + math.exp(-((hour - 10.5) ** 2) / 4) + 0.8 * math.exp(-((hour - 14.5) ** 2) / 5)


def sample_forecast(req: SampleForecastRequest) -> list[IntervalInput]:
    """Generate a realistic-looking demo forecast."""
    step = timedelta(minutes=req.interval_minutes)
    days = [req.start_date + timedelta(days=i) for i in range(req.days)]
    per_day_slots: list[list[datetime]] = []
    for d in days:
        t = datetime.combine(d, datetime.min.time()) + timedelta(hours=req.open_hour)
        end = datetime.combine(d, datetime.min.time()) + timedelta(hours=req.close_hour)
        slots = []
        while t < end:
            slots.append(t)
            t += step
        per_day_slots.append(slots)

    # weekly_calls is spread over a full Mon–Sun profile, so partial or
    # multi-week ranges get each day's normal share.
    day_share_total = sum(_DAY_WEIGHTS)
    out: list[IntervalInput] = []
    for d, slots in zip(days, per_day_slots):
        day_calls = req.weekly_calls * _DAY_WEIGHTS[d.weekday()] / day_share_total
        mid = req.interval_minutes / 120  # half an interval, in hours
        shapes = [_intraday_shape(s.hour + s.minute / 60 + mid) for s in slots]
        total = sum(shapes)
        for slot, shape in zip(slots, shapes):
            out.append(
                IntervalInput(
                    start=slot,
                    calls=round(day_calls * shape / total, 1),
                    aht_seconds=req.aht_seconds,
                )
            )
    return out
