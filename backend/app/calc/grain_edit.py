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

from .util import month_start, week_name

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


def kind_of(table: str, metric: str, plan_type: str | None = None) -> str:
    # Training is hours in the week on a Billable Hours plan (a total), a % elsewhere (RB6-9).
    if (table, metric) == ("fw", "Training") and plan_type == "Billable Hours Based":
        return COUNT
    try:
        return METRIC_KIND[(table, metric)]
    except KeyError:
        raise GrainEditError(f"'{metric}' cannot be edited in this grid") from None


@dataclass
class Calendar:
    """The plan's days and which of them are worked (a weekday within the working days
    per week that is not a closed holiday)."""
    weeks: list[dt.date]
    workdays: frozenset[int]
    closed: set[dt.date]
    shift: int = 0                          # Span.shift: ``weeks`` are the weeks' names (Mondays)

    @property
    def days(self) -> list[dt.date]:
        return [d for w in self.weeks for d in self.week_days(w)]

    def is_work(self, d: dt.date) -> bool:
        return d.weekday() in self.workdays and d not in self.closed

    def week_days(self, w: dt.date) -> list[dt.date]:
        return [w + dt.timedelta(days=self.shift + i) for i in range(7)]

    def months(self) -> list[dt.date]:
        out: list[dt.date] = []
        for d in self.days:
            m = month_start(d)
            if m not in out:
                out.append(m)
        return out


def _r(v: float) -> float:
    return round(v + 0.0, DIGITS)


# Counts booked on a week's first day by the engine (leavers): a week belongs wholly to the
# month of that day, at Month grain as in the supply calculation (review RB5-1).
BOOK_ON_MONDAY = {("attr", "Planned Attrition HC (#)"), ("attr", "Planned Attrition %")}


def _spread(total: float, days: dict[dt.date, int]) -> dict[dt.date, float]:
    """``total`` split over weeks by working days, rounded; the rounding residue goes to the
    largest part so the weeks add up exactly."""
    rate = total / sum(days.values())
    part = {w: _r(rate * n) for w, n in days.items()}
    big = max(days, key=lambda w: (days[w], w))
    part[big] = _r(part[big] + (total - sum(part.values())))
    return part


def month_to_weeks(kind: str, cal: Calendar, edits: dict[dt.date, float],
                   current_week: dict[dt.date, float | None], book_on_monday: bool = False,
                   in_month: dict[tuple[dt.date, dt.date], float] | None = None) -> dict[dt.date, float]:
    """Weekly values after typing ``edits`` (month start -> value) at Month grain.
    Returns only the weeks that change. ``current_week`` holds each week's value now.

    Counts read back as typed (review RB5-1): a week that also falls in a month that was
    NOT edited keeps its value (so that month does not move) and its share in the edited
    month is taken off the total; the rest is split over the other weeks by working days.
    When a month has no such other week, or the total is below the kept shares, the older
    split (each week's working-day share of the total) is used for it."""
    for m in edits:
        if m not in cal.months():
            raise GrainEditError(f"{m.isoformat()} is not a month of this plan")
    # Working days of each (week, month) pair within the plan. Weeks
    # booked on their Monday count wholly in the Monday's month.
    wd: dict[tuple[dt.date, dt.date], int] = {}
    for w in cal.weeks:
        for d in cal.week_days(w):
            if cal.is_work(d):
                key = (w, month_start(cal.week_days(w)[0]) if book_on_monday else month_start(d))
                wd[key] = wd.get(key, 0) + 1
    out: dict[dt.date, float] = {}
    if kind == COUNT:
        months_of = {w: {m for (ww, m) in wd if ww == w} for w in cal.weeks}
        week_wd = {w: sum(wd[(w, m)] for m in months_of[w]) for w in cal.weeks}
        # Weeks shared with a month that was not edited.
        frozen = {w for w in cal.weeks if months_of[w] & set(edits) and months_of[w] - set(edits)}
        shown = None if book_on_monday else in_month
        shown_weeks = {w for w, _m in shown or {}}

        def _kept(w: dt.date, m: dt.date) -> float:
            # The part of a kept week that falls in month m: as the plan shows it (``in_month``,
            # from the day view: a tactical forecast keeps its daily shape, review RB6-4), else
            # by working days.
            if shown is not None and w in shown_weeks:
                return shown.get((w, m), 0.0)
            return (current_week.get(w) or 0.0) * wd[(w, m)] / week_wd[w]

        shares: dict[dt.date, float] = {}
        split: set[dt.date] = set()          # months that cannot read back exactly
        for m, total in edits.items():
            days = {w: wd[(w, m)] for w in cal.weeks if (w, m) in wd}
            if not days:
                raise GrainEditError(f"{m.strftime('%B %Y')} has no working days in this plan")
            rest = total - sum(_kept(w, m) for w in days if w in frozen)
            free = {w: n for w, n in days.items() if w not in frozen}
            if free and rest >= -1e-9:
                part = _spread(max(rest, 0.0), free)
            else:
                split.add(m)
                part = _spread(total, days)
            for w, v in part.items():
                shares[w] = shares.get(w, 0.0) + v
        for w in cal.weeks:
            if any(month_start(d) in split for d in cal.week_days(w)):
                other_wd = sum(wd[(w, m)] for m in months_of[w] if m not in edits)
                keep = (current_week.get(w) or 0.0) * other_wd / week_wd[w] if week_wd[w] else 0.0
                out[w] = _r(shares.get(w, 0.0) + keep)
            elif w in shares:
                out[w] = _r(shares[w])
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
               and any(cal.is_work(x) for x in cal.week_days(week_name(d, cal.shift)))]
        skipped.extend(sorted(bad))
        edits = {d: v for d, v in edits.items() if d not in bad}
    plan_days = set(cal.days)
    by_week: dict[dt.date, list[dt.date]] = {}
    for d in edits:
        if d not in plan_days:
            raise GrainEditError(f"{d.isoformat()} is not a day of this plan")
        by_week.setdefault(week_name(d, cal.shift), []).append(d)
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
        if cur_w is None:
            # A blank week is "not set", not 0 (review RB7-9): the typed day value(s) become
            # the week's value, as a Month edit of a blank month does (100 seats typed on
            # Monday read back as 100, not 100 / 5 days = 20).
            out[w] = _r(sum(edits[d] for d in days) / len(days))
            continue
        n = len(work) or 7
        base = cur_w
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
