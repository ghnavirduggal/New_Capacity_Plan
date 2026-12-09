"""Editing planner inputs at Month and Day grain (review RC-5).

Planner inputs are stored per week (``input_<table>``: metric -> week Monday -> value);
the engine only ever reads weekly values. A value typed at another grain is turned
into weekly values here, with one rule per kind of metric:

* **level** (a rate or a state: %, AHT, FTE, headcount, ratio, seats): the value holds
  for every day. Month edit: each week wholly in the month takes the value; a week that
  straddles two months takes the working-day-weighted blend of the months' values (the
  other month's days keep the week's current value unless that month is edited too).
  Day edit: the week's value is the average over its working days, so it moves by the
  change on the edited day divided by the week's working days (the other days keep
  their current value).
* **count** (a total over the period: volume, hours, leavers, attrition share): Month
  edit: the month total is split over its weeks in proportion to the week's working
  days inside that month (closed holidays excluded), so the in-month shares add back to
  exactly the typed total; a straddling week keeps the other month's part of its current
  value (that part split by working days too). Day edit: the week total changes by the
  difference between the typed and the current day value.

A metric is a count when its month figure is the sum of its weeks and a level when it is
an average; ``METRIC_KIND`` lists every editable metric (engine.INPUT_METRICS) once.
"Planned Attrition %" is the share of people leaving *in the period* (a month's % is the
sum of its weeks'), so it is a count, not a level.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Iterable

from .util import month_start

LEVEL = "level"
COUNT = "count"

METRIC_KIND: dict[tuple[str, str], str] = {
    ("fw", "Overtime Hours (#)"): COUNT,
    ("fw", "Tactical Forecast"): COUNT,
    ("fw", "Billable Hours"): COUNT,
    ("fw", "Billable Txns"): COUNT,
    ("fw", "AHT/SUT"): LEVEL,
    ("fw", "Shrinkage"): LEVEL,
    ("fw", "Training"): LEVEL,
    ("fw", "Billable FTE Required"): LEVEL,
    ("fw", "Efficiency"): LEVEL,
    ("fw", "Planned Shrinkage %"): LEVEL,
    ("hc", "Budgeted HC (#)"): LEVEL,
    ("hc", "Planned/Tactical HC (#)"): LEVEL,
    ("hc", "SME Billable HC (#)"): LEVEL,
    ("attr", "Planned Attrition HC (#)"): COUNT,
    ("attr", "Planned Attrition %"): COUNT,
    ("shr", "Planned Shrinkage %"): LEVEL,
    ("ratio", "Planned TL/Agent Ratio"): LEVEL,
    ("seat", "Seats Available (#)"): LEVEL,
    ("bva", "Budgeted FTE (#)"): LEVEL,
}

DIGITS = 6


class GrainEditError(ValueError):
    """An edit that cannot be applied (reported to the caller as a 422)."""


def kind_of(table: str, metric: str) -> str:
    try:
        return METRIC_KIND[(table, metric)]
    except KeyError:
        raise GrainEditError(f"'{metric}' cannot be edited in this grid") from None


@dataclass
class Calendar:
    """The plan's days and which of them are worked (a weekday within the working days
    per week that is not a closed holiday)."""
    weeks: list[dt.date]
    workdays: int
    closed: set[dt.date]

    @property
    def days(self) -> list[dt.date]:
        return [w + dt.timedelta(days=i) for w in self.weeks for i in range(7)]

    def is_work(self, d: dt.date) -> bool:
        return d.weekday() < self.workdays and d not in self.closed

    def week_days(self, w: dt.date) -> list[dt.date]:
        return [w + dt.timedelta(days=i) for i in range(7)]

    def months(self) -> list[dt.date]:
        out: list[dt.date] = []
        for d in self.days:
            m = month_start(d)
            if m not in out:
                out.append(m)
        return out


def _r(v: float) -> float:
    return round(v + 0.0, DIGITS)


def month_to_weeks(kind: str, cal: Calendar, edits: dict[dt.date, float],
                   current_week: dict[dt.date, float | None]) -> dict[dt.date, float]:
    """Weekly values after typing ``edits`` (month start -> value) at Month grain.
    Returns only the weeks that change. ``current_week`` holds each week's value now."""
    for m in edits:
        if m not in cal.months():
            raise GrainEditError(f"{m.isoformat()} is not a month of this plan")
    # Working days of each (week, month) pair, and of each month within the plan.
    wd: dict[tuple[dt.date, dt.date], int] = {}
    month_wd: dict[dt.date, int] = {}
    for w in cal.weeks:
        for d in cal.week_days(w):
            if cal.is_work(d):
                key = (w, month_start(d))
                wd[key] = wd.get(key, 0) + 1
                month_wd[month_start(d)] = month_wd.get(month_start(d), 0) + 1
    out: dict[dt.date, float] = {}
    if kind == COUNT:
        shares: dict[dt.date, float] = {}
        for m, total in edits.items():
            n = month_wd.get(m, 0)
            if n == 0:
                raise GrainEditError(f"{m.strftime('%B %Y')} has no working days in this plan")
            weeks = [w for w in cal.weeks if wd.get((w, m))]
            part = {w: _r(total * wd[(w, m)] / n) for w in weeks}
            # Rounding residue goes to the largest share so the weeks add up exactly.
            big = max(weeks, key=lambda w: (wd[(w, m)], w))
            part[big] = _r(part[big] + (total - sum(part.values())))
            for w, v in part.items():
                shares[w] = shares.get(w, 0.0) + v
        touched = [w for w in cal.weeks if any(month_start(d) in edits for d in cal.week_days(w))]
        for w in touched:
            share = shares.get(w, 0.0)
            week_wd = sum(c for (ww, _m), c in wd.items() if ww == w)
            other_wd = sum(c for (ww, mm), c in wd.items() if ww == w and mm not in edits)
            cur = current_week.get(w) or 0.0
            keep = cur * other_wd / week_wd if week_wd else 0.0
            out[w] = _r(share + keep)
        return out
    for w in cal.weeks:
        parts = {mm: c for (ww, mm), c in wd.items() if ww == w}
        if not parts:   # a week with no working day at all: weigh its calendar days
            for d in cal.week_days(w):
                parts[month_start(d)] = parts.get(month_start(d), 0) + 1
        if not any(m in edits for m in parts):
            continue
        cur = current_week.get(w)
        num = den = 0.0
        for m, c in parts.items():
            if m in edits:
                num += edits[m] * c
                den += c
            elif cur is not None:
                num += cur * c
                den += c
        out[w] = _r(num / den)
    return out


def days_to_weeks(kind: str, cal: Calendar, edits: dict[dt.date, float], current_day: dict[dt.date, float | None],
                  current_week: dict[dt.date, float | None], skipped: list[dt.date] | None = None) -> dict[dt.date, float]:
    """Weekly values after typing ``edits`` (date -> value) at Day grain. A rate typed on
    a non-working day is refused, or, when ``skipped`` is given, left out and listed
    there so the other cells of the save still apply (RC5-11)."""
    if skipped is not None and kind != COUNT:
        days = set(cal.days)
        bad = [d for d in edits if d in days and not cal.is_work(d)
               and any(cal.is_work(x) for x in cal.week_days(d - dt.timedelta(days=d.weekday())))]
        skipped.extend(sorted(bad))
        edits = {d: v for d, v in edits.items() if d not in bad}
    plan_days = set(cal.days)
    by_week: dict[dt.date, list[dt.date]] = {}
    for d in edits:
        if d not in plan_days:
            raise GrainEditError(f"{d.isoformat()} is not a day of this plan")
        by_week.setdefault(d - dt.timedelta(days=d.weekday()), []).append(d)
    out: dict[dt.date, float] = {}
    for w, days in by_week.items():
        cur_w = current_week.get(w)
        if kind == COUNT:
            delta = sum(edits[d] - (current_day.get(d) or 0.0) for d in days)
            out[w] = _r((cur_w or 0.0) + delta)
            continue
        work = [d for d in cal.week_days(w) if cal.is_work(d)]
        for d in days:
            if work and d not in work:
                raise GrainEditError(f"{d.isoformat()} is not a working day: rates are set for working days only")
        n = len(work) or 7
        base = cur_w if cur_w is not None else 0.0
        delta = sum(edits[d] - (current_day.get(d) if current_day.get(d) is not None else base) for d in days)
        out[w] = _r(base + delta / n)
    return out


def non_working_days(cal: Calendar) -> list[str]:
    """Plan days that are not worked (outside the working days per week, or a closed
    holiday) in a week that has working days: rate rows cannot be typed there."""
    out = []
    for w in cal.weeks:
        days = cal.week_days(w)
        if any(cal.is_work(d) for d in days):
            out.extend(d.isoformat() for d in days if not cal.is_work(d))
    return out


def parse_period(grain: str, value: object, cal: Calendar) -> dt.date:
    """A column id at ``grain`` that belongs to the plan, else GrainEditError."""
    try:
        d = dt.date.fromisoformat(str(value)[:10]) if len(str(value)) == 10 else None
    except ValueError:
        d = None
    ok: Iterable[dt.date]
    if grain == "week":
        ok = cal.weeks
    elif grain == "month":
        ok = cal.months()
    else:
        ok = cal.days
    if d is None or d not in set(ok):
        raise GrainEditError(f"'{value}' is not a {grain} of this plan")
    return d
