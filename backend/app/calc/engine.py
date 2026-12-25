"""Capacity plan calculation engine.

Pure functions: ``compute(inputs, grain, ...)`` turns a :class:`PlanInputs`
bundle into the grids the plan-detail page renders:

    upper   headline summary (requirement vs supply)
    fw      Forecast & Workload (demand inputs for the plan type)
    hc      Headcount         attr  Attrition      shr  Shrinkage
    train   Training lifecycle ratio TL/agent      seat Seat utilisation
    bva     Budget vs actual   nh    New hire

Every grid is a list of rows ``{"metric": <label>, <period id>: value, ...}``.
Period ids are ISO dates (week = Monday, month = 1st, day = date) or "HH:MM"
for the interval grain.

Method
------
Everything is modelled per **day**, then rolled up:

* Demand is converted to *hours* per day (productive and total, i.e. after
  shrinkage). FTE for any period = hours / paid hours per FTE in that period
  (day: FT weekly hours / working days; week: the plan's FT weekly hours; month: weekly
  daily hours × its working days). Coarser inputs (week/month) are spread evenly over the
  working days of the period, so totals are preserved at every grain.
* Supply is a daily headcount (FTE-weighted for part-timers) built from the
  plan roster, new-hire classes (training → nesting → production with
  throughput and nesting productivity), planned attrition for future weeks,
  actual leavers from the roster, tactical HC overrides and overtime. Period
  supply = average daily FTE over the period's working days.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from .intervals import dominant_gap
from . import roles as role_rules
from ..scope import name_key, row_in_scope
from ..erlang import average_speed_of_answer, erlang_a, required_agents, required_agents_a, service_level
from . import deflection as dfl
from .cost import CostSeries, plan_cost
from .supply_model import (
    LEAVE_KEYS,
    TENURE_KEY,
    Band,
    LeaveYear,
    band_for,
    calendar_configured,
    leave_configured,
    leave_year,
    leave_year_bounds,
    parse_bands,
    training_hours,
)
from .hours import DAY_KEYS, open_days, open_hours, opening_table, opens_at, validate_opening_hours
from .util import (
    HALF_DAY,
    canon_channel,
    channel_label_variants,
    class_dropped,
    detect_grain,
    channel_kind,
    daterange,
    days_in_month,
    frac,
    hhmm_minutes,
    monday,
    month_start,
    on_time_left,
    overall_shrinkage,
    pct_float,
    pick,
    plan_channels,
    r,
    to_date,
    to_float,
    to_hhmm,
    week_name,
    week_shift,
)

TODAY = dt.date.today

# ---------------------------------------------------------------------------
# Metric catalogues (labels the UI and home dashboard key on)
# ---------------------------------------------------------------------------

FW_SPEC = {
    "Volume Based": [
        "Forecast", "Tactical Forecast", "Actual Volume", "Budgeted AHT/SUT", "Forecast AHT/SUT",
        "Actual AHT/SUT", "Occupancy", "Overtime Hours (#)", "Backlog (Items)",
    ],
    "Billable Hours Based": ["Billable Hours", "AHT/SUT", "Shrinkage", "Training"],
    "FTE Based": ["Billable FTE Required", "Shrinkage", "Training"],
    "FTE Based Billable Transaction": ["Billable Txns", "AHT/SUT", "Efficiency", "Shrinkage"],
    "FTE Demand Based": [
        "Productive FTE Demand (#)", "Total FTE Demand (#)", "Planned Shrinkage %", "Implied Shrinkage %",
        "Productive Demand Hours (#)", "Total Demand Hours (#)", "Overtime Hours (#)",
    ],
}

UPPER_SPEC = {
    "Volume Based": [
        "FTE Required @ Forecast Volume", "FTE Required @ Actual Volume", "FTE Over/Under vs MTP", "FTE Over/Under vs Actual",
        "FTE Over/Under vs Tactical", "FTE Over/Under vs Budgeted", "Projected Supply HC",
        "Projected Handling Capacity (#)", "Projected Service Level",
    ],
    "Billable Hours Based": ["Billable FTE Required (#)", "Headcount Required With Shrinkage (#)", "FTE Over/Under (#)", "FTE Over/Under vs Actual", "Projected Supply HC"],
    "FTE Based": ["FTE Required (#)", "FTE Over/Under (#)", "FTE Over/Under vs Actual", "Projected Supply HC"],
    "FTE Based Billable Transaction": ["Billable Transactions", "FTE Required (#)", "FTE Over/Under (#)", "FTE Over/Under vs Actual", "Projected Supply HC"],
    "FTE Demand Based": [
        "FTE Required (#)", "Productive FTE Required (#)", "Projected Supply HC", "Projected Productive FTE (#)",
        "FTE Over/Under (#)", "FTE Over/Under vs Actual", "FTE Over/Under vs Budgeted", "Hiring Need (#)",
    ],
}

TABLE_SPEC = {
    "hc": ["Budgeted HC (#)", "Planned/Tactical HC (#)", "Actual Agent HC (#)", "SME Billable HC (#)", "Support HC (#)"],
    "attr": ["Planned Attrition HC (#)", "Actual Attrition HC (#)", "Planned Attrition %", "Actual Attrition %", "Variance vs Planned"],
    "shr": [
        "OOO Shrink Hours (#)", "In-Office Shrink Hours (#)", "OOO Shrinkage %", "In-Office Shrinkage %",
        "Overall Shrinkage %", "Planned Shrinkage %", "Variance vs Planned",
    ],
    "train": ["Training Start (#)", "Training End (#)", "Nesting Start (#)", "Nesting End (#)", "In Training (#)", "In Nesting (#)"],
    "ratio": ["Planned TL/Agent Ratio", "Actual TL/Agent Ratio", "Variance"],
    "seat": ["Seats Required (#)", "Seats Available (#)", "Seat Utilization %", "Variance vs Available"],
    "bva": ["Budgeted FTE (#)", "Actual FTE (#)", "Variance (#)"],
    "nh": ["Planned New Hire HC (#)", "Actual New Hire HC (#)", "Recruitment Achievement"],
}

# Metrics a planner may type into the grid (stored as overrides, week grain).
INPUT_METRICS = {
    "fw": {
        "Overtime Hours (#)", "Tactical Forecast", "Billable Hours", "AHT/SUT", "Shrinkage", "Training",
        "Billable FTE Required", "Billable Txns", "Efficiency", "Planned Shrinkage %",
    },
    "hc": {"Budgeted HC (#)", "Planned/Tactical HC (#)", "SME Billable HC (#)"},
    "attr": {"Planned Attrition HC (#)", "Planned Attrition %"},
    "shr": {"Planned Shrinkage %"},
    "ratio": {"Planned TL/Agent Ratio"},
    "seat": {"Seats Available (#)"},
    "bva": {"Budgeted FTE (#)"},
}

# Input rows measured in whole percent, whatever their name (RB10-7 / RC10-2): "12%" typed or
# pasted there is 12. The grid's Shrinkage and Efficiency rows carry no "%" in their names, so a
# rule on the name alone read "12%" as 0.12. Mirrored in frontend/lib/bulk-edit.ts; both are
# checked against tests/fixtures/percent_rows.json.
PERCENT_METRICS = frozenset({"Shrinkage", "Efficiency", "Planned Shrinkage %", "Planned Attrition %"})


def is_percent_metric(metric: str) -> bool:
    m = str(metric).strip()
    return m in PERCENT_METRICS or m.endswith("%") or "%)" in m


DEFAULT_SETTINGS: dict[str, Any] = {
    "interval_minutes": 30,
    "shrinkage_pct": 0.30,
    "target_sl": 0.80,
    "sl_seconds": 20,
    "occupancy_cap_voice": 0.85,
    "util_bo": 0.85,
    "util_ob": 0.85,
    "util_chat": 0.85,
    "chat_shrinkage_pct": 0.30,
    "ob_shrinkage_pct": 0.30,
    "bo_shrinkage_pct": 0.30,
    "chat_concurrency": 1.5,
    "bo_workdays_per_week": 5,
    # Back Office capacity model: "linear" (same-day workload, the default and the
    # behaviour before these controls existed), "tat_window" (work spread over the
    # turnaround window) or "erlang" (queueing per interval of the operating day).
    "bo_capacity_model": "linear",
    "bo_tat_days": 5,               # working days an item may wait (TAT target)
    "bo_hours_per_day": 8,          # back-office operating hours per day (Erlang model)
    "bo_opening_backlog": None,     # items waiting when the plan starts (None = not set)
    # Outbound: "linear" (workload / utilisation, default) or "erlang" (dialler model).
    "ob_capacity_model": "linear",
    # Upload dates that fit both readings (03/04/2027): day/month unless set (RB10-8).
    "upload_date_order": "dmy",
    "ob_connect_rate": 1.0,         # share of dial attempts that connect (1 = volume is connects)
    "ob_attempt_sec": 0.0,          # agent seconds per unconnected attempt (0 = predictive dialler)
    "ob_abandon_rate": 0.03,        # max share of connects abandoned (nuisance calls), Erlang model
    "ob_hours_per_day": 8,          # dialling hours per day (Erlang model)
    "workdays_per_week": 5,
    "nesting_weeks": 0,
    "nesting_productivity_pct": [],
    "throughput_train_pct": 100,
    "throughput_nest_pct": 100,
    "planned_attrition_annual_pct": None,  # annualised %; blank = the uploaded history, 0 = no leavers
    "people_per_desk": 1.0,         # shifts may share desks (Seats Required)
    "tl_agent_ratio": 15.0,         # agents per team leader
    "open_hours_per_day": 10.0,     # voice operating hours (service-level estimate)
    "default_aht_sec": 300.0,
}


@dataclass
class PlanInputs:
    plan: dict
    settings_for: Callable[[dt.date], dict]           # effective-dated settings resolver
    timeseries: dict[str, list[dict]] = field(default_factory=dict)  # "voice_forecast" -> rows
    demand_rows: list[dict] = field(default_factory=list)            # FTE demand (normalised)
    budget_rows: list[dict] = field(default_factory=list)
    shrinkage_weekly: list[dict] = field(default_factory=list)
    attrition_weekly: list[dict] = field(default_factory=list)
    roster: list[dict] = field(default_factory=list)                 # plan "emp" table
    schedule: list[dict] = field(default_factory=list)               # long roster (shifts)
    classes: list[dict] = field(default_factory=list)                # new-hire classes
    holidays: set[dt.date] = field(default_factory=set)
    # Holidays flagged "open" (the centre works): they only block leave placement. Every
    # other holiday is CLOSED: staff are paid but unavailable, and demand is not spread onto
    # it (review RB-11). Stored holidays without a flag are closed.
    open_holidays: set[dt.date] = field(default_factory=set)
    overrides: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)  # table -> metric -> week -> value
    # Cost settings (calc.cost.CostConfig); only set for callers allowed to see costs.
    cost: Any = None
    # The settings versions behind settings_for (kept so a baseline can freeze them).
    settings_keys: list[str] = field(default_factory=list)
    settings_versions: dict[str, list[dict]] = field(default_factory=dict)
    # Identity of settings_for when it is built from stored versions (loader, baselines):
    # lets calc.cache key results on content. None = not cacheable.
    settings_fp: str | None = None
    # Automation / self-service deflection initiatives in this plan's scope (calc.deflection
    # calc_view; every channel), and the forecast rows of channels whose deflected contacts
    # partly shift into one of this plan's channels (source channel -> rows). Empty = no change.
    deflection: list[dict] = field(default_factory=list)
    shift_rows: dict[str, list[dict]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------

@dataclass
class Span:
    """The plan's weeks (by their first day: spec 0011) and days."""
    weeks: list[dt.date]
    days: list[dt.date]
    shift: int = 0                       # days from a week's name (its Monday) to its first day

    @property
    def names(self) -> list[dt.date]:
        return [w - dt.timedelta(days=self.shift) for w in self.weeks]

    @staticmethod
    def of(plan: dict) -> "Span":
        shift = week_shift(plan)
        given, last = to_date(plan.get("start_week")), to_date(plan.get("end_week"))
        start = monday(given) if given else week_name(TODAY(), shift)
        end = monday(last or start + dt.timedelta(weeks=11))
        if end < start:
            start, end = end, start
        start, end = start + dt.timedelta(days=shift), end + dt.timedelta(days=shift)
        weeks = [start + dt.timedelta(weeks=i) for i in range((end - start).days // 7 + 1)]
        return Span(weeks, daterange(start, end + dt.timedelta(days=6)), shift)


def period_ids(span: Span, grain: str) -> list[str]:
    return list(dict.fromkeys(period_of(d, grain, span.shift) for d in span.days))


def default_aht(s: dict, channel: str | None) -> float:
    """Handling time (seconds) to use when the upload has none: Back Office has its own,
    usually much longer, standard unit time; other channels use the general default."""
    if canon_channel(channel or "") == "Back Office":
        bo = to_float(s.get("bo_default_sut_sec"))
        if bo and bo > 0:
            return float(bo)
    return to_float(s.get("default_aht_sec"), 300.0) or 300.0


@functools.lru_cache(maxsize=65536)
def period_of(d: dt.date, grain: str, shift: int = 0) -> str:
    """The first day of the period holding ``d``; ``shift``: Span.shift, for weeks."""
    if grain == "day":
        return d.isoformat()
    if grain == "month":
        return month_start(d).isoformat()
    return (week_name(d, shift) + dt.timedelta(days=shift)).isoformat()


def _shift_of(ids: list[str], grain: str) -> int:
    """The Span.shift of a list of week ids."""
    return week_shift({"week_start": dt.date.fromisoformat(ids[0]).weekday()}) if grain == "week" and ids else 0


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

def _once(fn):
    """A Ctx answer that depends on its arguments only: worked out once per calculation. The same
    few questions (this day's shrinkage, settings, week) are asked for every row of every table."""
    name = f"_once_{fn.__name__}"

    @functools.wraps(fn)
    def ask(self, *args):
        answers = self.__dict__.get(name)
        if answers is None:
            answers = self.__dict__[name] = {}
        try:
            return answers[args]
        except KeyError:
            answers[args] = out = fn(self, *args)
            return out
    return ask


class Ctx:
    def __init__(self, inputs: PlanInputs, whatif: dict | None, deflect: bool = True):
        self.inputs = inputs
        self.plan = inputs.plan
        self.ptype = self.plan.get("plan_type") or "Volume Based"
        self.span = Span.of(self.plan)
        self.shift = self.span.shift
        self.whatif = whatif or {}
        self.ft_hours = float(to_float(self.plan.get("ft_weekly_hours"), 40.0) or 40.0)
        self.pt_hours = float(to_float(self.plan.get("pt_weekly_hours"), 20.0) or 20.0)
        self.channels = plan_channels(self.plan.get("channel"))
        self.closed = set(inputs.holidays) - set(inputs.open_holidays or ())
        self._settings_cache: dict[dt.date, dict] = {}
        self._role_class: Callable[[Any], str] | None = None
        self._cal_cache: dict[dt.date, tuple[float, float] | None] = {}
        self._leave_cache: dict[tuple, LeaveYear] = {}
        self.today = TODAY()
        # What-if dials apply to the active (current) week and the future only,
        # never to past periods.
        self.whatif_from = self.week(self.today)
        # Deflection initiatives (calc.deflection). ``deflect=False`` gives the gross demand
        # (no initiative, no channel shift) that "FTE Saved by Deflection" is measured from.
        self.inits = [i for i in (inputs.deflection or []) if isinstance(i, dict)] if deflect else []
        self._defl_cache: dict[tuple, list[float]] = {}
        self.defl_channels = {i.get("channel") for i in self.inits} & set(self.channels)
        self.shift_targets = ({i.get("shift_channel") for i in self.inits
                               if (to_float(i.get("shift_pct"), 0.0) or 0.0) > 0 and i.get("channel") in (inputs.shift_rows or {})}
                              & set(self.channels)) if self.ptype == "Volume Based" else set()
        self.defl_active = bool(self.defl_channels or self.shift_targets)

    def _defl_rates(self, d: dt.date, channel: str) -> list[float]:
        """Rate of each initiative on ``channel`` (in self.inits order, 0 for other channels)
        on day ``d``. Never before the current week (actuals and past periods are untouched)."""
        key = (d, channel)
        hit = self._defl_cache.get(key)
        if hit is None:
            if not self.whatif_on(d):
                hit = [0.0] * len(self.inits)
            else:
                delta = self.wf("deflection_delta", d)
                hit = [dfl.rate_on(i, d, delta) if i.get("channel") == channel else 0.0 for i in self.inits]
            self._defl_cache[key] = hit
        return hit

    def deflection(self, d: dt.date, channel: str) -> float:
        """Combined deflection rate (0-1) of ``channel`` on day ``d``: 1 − Π(1 − rate_i)."""
        if channel not in self.defl_channels:
            return 0.0
        return dfl.combine(self._defl_rates(d, channel))

    def deflection_share(self, d: dt.date, channel: str) -> list[float]:
        """Each initiative's attributed share of ``channel``'s combined rate on day ``d``."""
        return dfl.attribute(self._defl_rates(d, channel))

    def whatif_on(self, d: dt.date) -> bool:
        return d >= self.whatif_from

    def wf(self, key: str, d: dt.date) -> float:
        """A numeric what-if dial's value on day ``d`` (0 before the active window)."""
        return (to_float(self.whatif.get(key), 0.0) or 0.0) if self.whatif_on(d) else 0.0

    @_once
    def vol_mult(self, d: dt.date) -> float:
        return max(1.0 + self.wf("vol_delta", d) / 100.0, 0.0)

    @_once
    def aht_mult(self, d: dt.date) -> float:
        return max(1.0 + self.wf("aht_delta", d) / 100.0, 0.0)

    @_once
    def week(self, d: dt.date) -> dt.date:
        """The first day of the business area's week that holds ``d``."""
        return self.named(week_name(d, self.shift))

    def named(self, w: dt.date) -> dt.date:
        """The first day of the week stored under a Monday (uploads, typed cells: spec 0011)."""
        return monday(w) + dt.timedelta(days=self.shift)

    def name(self, w: dt.date) -> dt.date:
        """The Monday a week (its first day) is stored under."""
        return w - dt.timedelta(days=self.shift)

    @_once
    def settings(self, d: dt.date) -> dict:
        wk = week_name(d, self.shift)
        if wk not in self._settings_cache:
            merged = dict(DEFAULT_SETTINGS)
            merged.update({k: v for k, v in (self.inputs.settings_for(wk) or {}).items() if v not in (None, "")})
            self._settings_cache[wk] = merged
        return self._settings_cache[wk]

    @_once
    def override(self, table: str, metric: str, week: dt.date) -> float | None:
        return to_float(((self.inputs.overrides.get(table) or {}).get(metric) or {}).get(self.name(week).isoformat()))

    # -- shrinkage --------------------------------------------------------
    @_once
    def shrink(self, d: dt.date, channel: str | None = None) -> float:
        s = self.settings(d)
        ov = self.override("shr", "Planned Shrinkage %", self.week(d))
        if ov is None:
            ov = self.override("fw", "Planned Shrinkage %", self.week(d))
        if ov is not None:
            # Grid overrides are typed as percentages (the row shows %): 1 means 1%.
            base = min(max(ov / 100.0, 0.0), 0.95)
        else:
            ch = channel or self.channels[0]
            key = {"Chat": "chat_shrinkage_pct", "Outbound": "ob_shrinkage_pct", "Back Office": "bo_shrinkage_pct"}.get(ch, "shrinkage_pct")
            base = frac(s.get(key, s.get("shrinkage_pct")), 0.3)
            cal = self.calendar(d)
            if cal is not None:
                # With a leave/training calendar the channel % is the "other" shrinkage
                # (breaks, sickness, coaching …); planned leave and training add to it.
                base += cal[0] + cal[1]
        delta = self.wf("shrink_delta", d) / 100.0
        return min(max(base + delta, 0.0), 0.95)

    def calendar(self, d: dt.date) -> tuple[float, float] | None:
        """(planned leave, training) shrinkage fractions for the week of ``d``, or None
        when no leave allowance or training events are configured for that week."""
        w = self.week(d)
        if w in self._cal_cache:
            return self._cal_cache[w]
        s = self.settings(w)
        out: tuple[float, float] | None = None
        if calendar_configured(s):
            wd = self.workdays()
            leave_days = 0.0
            if leave_configured(s):
                for i in range(7):
                    day = w + dt.timedelta(days=i)
                    leave_days += self._leave_year(s, day, wd).daily.get(day, 0.0)
            training = training_hours(s, w, wd, self.inputs.holidays) / self.ft_hours if self.ft_hours else 0.0
            out = (leave_days / len(wd), min(training, 1.0))
        self._cal_cache[w] = out
        return out

    def _leave_year(self, s: dict, day: dt.date, wd: int) -> LeaveYear:
        key = (leave_year_bounds(day, int(to_float(s.get("leave_year_start_month"), 1) or 1))[0],
               json.dumps({k: s.get(k) for k in LEAVE_KEYS}, sort_keys=True, default=str))
        if key not in self._leave_cache:
            self._leave_cache[key] = leave_year(s, day, wd, self.inputs.holidays)
        return self._leave_cache[key]

    def calendar_notes(self) -> list[tuple[str, str]]:
        """(topic, text): "leave" for the leave calendar, "calendar" for working days."""
        for w in self.span.weeks:
            self.calendar(w)
        topics: dict[str, str] = {}      # text -> topic, each text once
        for ly in self._leave_cache.values():
            for msg in ly.warnings:
                topics.setdefault(msg, "leave")
        # Working days per week are read from the plan's first week (review RB6-11): say so
        # when Settings change them inside the plan.
        for ch in dict.fromkeys(self.channels):
            used = self.workdays(ch)
            for w in self.span.weeks[1:]:
                n = open_days(self.settings(w), ch)
                if n != used:
                    a, b = (len(n), len(used)) if len(n) != len(used) else (_day_names(n), _day_names(used))
                    msg = (f"Working days per week change to {a} from the week of {w.isoformat()}; this plan uses "
                           f"{b} (its first week's value) throughout. Start a new plan from that week to use {a}.")
                    topics.setdefault(msg, "calendar")
                    break
        return [(topic, msg) for msg, topic in topics.items()]

    def days_in(self, grain: str) -> dict[str, list[dt.date]]:
        """The plan's days grouped by period at ``grain`` (worked out once per grain: a
        per-period scan of every day was quadratic at Day grain)."""
        cache = self.__dict__.setdefault("_days_in", {})
        if grain not in cache:
            out: dict[str, list[dt.date]] = {}
            for d in self.span.days:
                out.setdefault(period_of(d, grain, self.shift), []).append(d)
            cache[grain] = out
        return cache[grain]

    def level_days(self, days: list[dt.date]) -> list[dt.date]:
        """The days a level (FTE, headcount) of a period is averaged over: its open working days,
        the days the requirement is worked on (spec 0008). A period without one (a weekend, a week
        closed throughout) uses its working weekdays, else all its days."""
        wd = self.workdays()
        return ([d for d in days if self.is_workday(d, wd)] or [d for d in days if d.weekday() in wd] or list(days))

    def pay_days(self, days: list[dt.date]) -> list[dt.date]:
        """The days pay is spread over: the working weekdays, a closed holiday included (it is
        paid); all the days where there is none."""
        wd = self.workdays()
        return [d for d in days if d.weekday() in wd] or list(days)

    def actual_shrink(self, d: dt.date, channel: str | None = None) -> float | None:
        """The uploaded shrinkage (0 to 0.95) of a completed week, or None: not uploaded, or the
        week of ``d`` is not over."""
        cache = self.__dict__.setdefault("_actual_shrink", {})
        if channel not in cache:
            past = [w.isoformat() for w in self.span.weeks if w < self.week(self.today)]
            found = _uploaded_shrinkage(self, past, "week", [channel] if channel else self.channels)[-1] if past else {}
            cache[channel] = {p: min(max(v / 100.0, 0.0), 0.95) for p, v in found.items() if v is not None}
        return cache[channel].get(self.week(d).isoformat())

    def worked_shrink(self, d: dt.date, channel: str | None = None) -> float:
        """The shrinkage of the people there: actual in a completed week, otherwise planned."""
        real = self.actual_shrink(d, channel)
        return self.shrink(d, channel) if real is None else real

    @_once
    def workdays(self, channel: str | None = None) -> frozenset[int]:
        return open_days(self.settings(self.span.weeks[0]), channel or self.channels[0])

    def day_hours(self, d: dt.date) -> float:
        """Paid hours per FTE per day: the plan's FT weekly hours / working days per week,
        so day, week and month views agree."""
        return self.ft_hours / len(self.workdays())

    def is_workday(self, d: dt.date, workdays: frozenset[int]) -> bool:
        """A working weekday that is not a CLOSED holiday (an open holiday is worked)."""
        return d.weekday() in workdays and d not in self.closed

    @_once
    def avail_hours(self, period: str, grain: str) -> float:
        """Hours one FTE is available to work in the period: paid hours less closed
        holidays (paid but unavailable, like 100% shrinkage that day). Requirement and
        overtime FTE are hours / available hours, so a week with a closed holiday needs
        what its working days need (week = days, review RB-11). A day keeps its paid hours
        (a closed holiday has no demand unless uploaded for that date); a period whose
        working days are all closed falls back to paid hours."""
        if grain == "day":
            return self.paid_hours(period, grain)
        wd = self.workdays()
        if grain == "month":
            days = self.days_in("month").get(period, [])
        else:
            w = dt.date.fromisoformat(period)
            days = [w + dt.timedelta(days=i) for i in range(7)]
        work = [d for d in days if d.weekday() in wd]
        open_days = [d for d in work if d not in self.closed]
        if not open_days or len(open_days) == len(work):
            return self.paid_hours(period, grain)
        return self.ft_hours / len(wd) * len(open_days)

    def paid_hours(self, period: str, grain: str) -> float:
        """Paid hours one FTE provides in the period (within the plan span). Used to turn
        FTE inputs into hours; holidays are paid, so they count here (see avail_hours)."""
        if grain == "day":
            return self.day_hours(dt.date.fromisoformat(period))
        if grain == "month":
            # Same definition as a week: one FTE is paid ft_hours / workdays for
            # each working weekday (holidays still paid), so a flat weekly
            # requirement reads the same in every month.
            return self.month_paid_hours(self.days_in("month").get(period, []))
        return self.ft_hours

    def month_paid_hours(self, days: list[dt.date]) -> float:
        wd = self.workdays()
        n = sum(1 for d in days if d.weekday() in wd)
        return self.ft_hours / len(wd) * n if n else self.ft_hours * len(days) / 7.0


# ---------------------------------------------------------------------------
# Spreading coarse inputs onto days
# ---------------------------------------------------------------------------

def _day_names(days: frozenset[int]) -> str:
    return ", ".join(DAY_KEYS[d].title() for d in sorted(days))


def spread(ctx: Ctx, start: dt.date, grain: str, value: float, workdays: frozenset[int],
           by_hours: bool = False) -> dict[dt.date, float]:
    """Distribute a period total evenly across its working days; ``by_hours`` (contacts and
    items): in proportion to each day's opening hours, where the days differ (spec 0010)."""
    if grain == "day":
        return {start: value}
    if grain == "week":
        days = [start + dt.timedelta(days=i) for i in range(7)]
    else:  # month
        days = [start.replace(day=i + 1) for i in range(days_in_month(start))]
    work = [d for d in days if ctx.is_workday(d, workdays)] or days
    if by_hours and (table := opening_table(ctx.settings(start))):
        hours = {d: float(table[d.weekday()][1]) for d in work if d.weekday() in table}
        if hours:
            total = sum(hours.values())
            return {d: value * h / total for d, h in hours.items()}
    each = value / len(work)
    return {d: each for d in work}


# ---------------------------------------------------------------------------
# Demand
# ---------------------------------------------------------------------------

@dataclass
class Demand:
    prod_hours: dict[dt.date, float] = field(default_factory=dict)       # productive hours @ forecast
    # Outbound (Erlang dialler): agent hours spent on unconnected dials, part of prod_hours
    # but not of the capacity that answers connected calls (review RB6-2).
    ob_dial_hours: dict[dt.date, float] = field(default_factory=dict)
    total_hours: dict[dt.date, float] = field(default_factory=dict)      # incl. shrinkage
    # Productive hours per channel at the forecast and at the actual volume, and what the actual
    # upload gave: the past weeks' requirement on actuals is built from these (spec 0006).
    channel_prod: dict[str, dict[dt.date, float]] = field(default_factory=dict)
    actual_prod: dict[str, dict[dt.date, float]] = field(default_factory=dict)
    actual_weeks: dict[str, set[dt.date]] = field(default_factory=dict)       # channel -> weeks with an actual volume
    actual_vol_days: dict[str, set[dt.date]] = field(default_factory=dict)    # ... and the days its rows cover
    planned_aht_weeks: dict[str, set[dt.date]] = field(default_factory=dict)  # ... whose actual rows had no AHT
    tactical_total_hours: dict[dt.date, float] = field(default_factory=dict)
    budget_total_hours: dict[dt.date, float] = field(default_factory=dict)
    fw_day: dict[str, dict[dt.date, float]] = field(default_factory=dict)  # summed metrics
    fw_avg: dict[str, dict[dt.date, tuple[float, float]]] = field(default_factory=dict)  # weighted avgs (sum v*w, sum w)
    interval: dict[dt.date, dict[str, dict[str, float]]] = field(default_factory=dict)   # day -> hh:mm -> metrics
    ivl_minutes: dict[dt.date, int] = field(default_factory=dict)        # day -> finest interval length of its data (RB7-14)
    # A Voice/Chat channel sized from day totals (no interval rows): its per-interval queue on the
    # open day, so the interval view can show it (RC10-7). (day, channel) -> queue.
    day_queues: dict[tuple[dt.date, str], dict] = field(default_factory=dict)
    ivl_by_kind: dict[tuple[str, dt.date], int] = field(default_factory=dict)   # (channel kind, day) -> that channel's own
    warnings: list[str] = field(default_factory=list)
    grain_in: str = ""
    # Back Office queue inputs
    bo_model: str = "linear"
    actual_days: set = field(default_factory=set)                         # days covered by actual uploads
    measured_backlog: dict[dt.date, float] = field(default_factory=dict)  # closing backlog from actual uploads
    # Deflection (only filled when an initiative applies): the forecast before deflection and
    # the part removed, per day (contacts / transactions, or hours for hours- and FTE-based
    # plans), and contacts shifted in from another channel's deflection (part of the gross).
    defl_gross: dict[dt.date, float] = field(default_factory=dict)
    defl_cut: dict[dt.date, float] = field(default_factory=dict)
    shift_in: dict[dt.date, float] = field(default_factory=dict)

    def add(self, bucket: dict[dt.date, float], d: dt.date, v: float) -> None:
        bucket[d] = bucket.get(d, 0.0) + v

    def fw_sum(self, metric: str, d: dt.date, v: float) -> None:
        self.add(self.fw_day.setdefault(metric, {}), d, v)

    def fw_wavg(self, metric: str, d: dt.date, v: float, w: float) -> None:
        cur = self.fw_avg.setdefault(metric, {}).get(d, (0.0, 0.0))
        self.fw_avg[metric][d] = (cur[0] + v * w, cur[1] + w)


def _grain_hint(rows: list[dict]) -> str | None:
    """An explicit grain (``_grain``/``grain`` column) or the date column's name."""
    if not rows:
        return None
    first = rows[0]
    g = str(pick(first, "_grain", "grain", "granularity") or "").strip().lower()
    if g in ("interval", "day", "week", "month"):
        return g
    if pick(first, "interval", "time", "interval_start"):
        return "interval"
    if pick(first, "date", "day", "start_date") is None:
        if pick(first, "month") is not None:
            return "month"
        if pick(first, "week") is not None:
            return "week"
    return None


def _ts_rows(ctx: Ctx, channel: str, which: str) -> list[dict]:
    return ctx.inputs.timeseries.get(f"{channel_kind(channel)}_{which}") or []


GRAIN_ORDER = ("interval", "day", "week", "month")


def _rows_by_grain(rows: list[dict], shift: int = 0) -> tuple[str, list[tuple[dt.date, str | None, dict, str]]]:
    """Rows with their date, interval and OWN grain (review RB-6).

    Uploads store ``_grain`` per row (month column -> month, week -> week, interval,
    else day), so one dataset can mix daily and monthly rows. Rows stored before that
    (no ``_grain``) fall back to one grain guessed for the whole dataset. Returns the
    finest grain present (for the page's demand-grain note) and the rows. A week row's date is its
    week's first day (``shift``: Span.shift).
    """
    parsed = []
    for row in rows:
        d = to_date(pick(row, "date", "week", "month", "day", "start_date"))
        if d is None:
            continue
        parsed.append((d, to_hhmm(pick(row, "interval", "time", "interval_start", "start_time")), row))
    legacy = [p for p in parsed if str(p[2].get("_grain") or "") not in GRAIN_ORDER]
    fallback = (_grain_hint([p[2] for p in legacy]) or detect_grain([p[0] for p in legacy], any(p[1] for p in legacy))) \
        if legacy else "day"
    out = []
    for d, ivl, row in parsed:
        g = str(row.get("_grain") or "")
        if g not in GRAIN_ORDER:
            g = fallback
        if g == "interval" and not ivl:
            g = "day"
        if g == "week":
            d = monday(d) + dt.timedelta(days=shift)
        out.append((d, ivl, row, g))
    grains = {p[3] for p in out}
    grain = next((g for g in GRAIN_ORDER if g in grains), fallback)
    return grain, out


def _row_days(d: dt.date, grain: str) -> list[dt.date]:
    """Every day a row of this grain covers."""
    start = _period_start(d, grain)
    n = {"week": 7, "month": days_in_month(start)}.get(grain, 1)
    return [start + dt.timedelta(days=i) for i in range(n)]


def _finer_days(rows: list[tuple], *names: str) -> dict[str, set[dt.date]]:
    """Per grain, the days a finer row of the same upload already gives a figure for (``names``).

    Intervals roll up to their day, days to their week and month (owner decision), so a day, week
    or month total is used only for the days no finer row covers. Both used to be added up: a day
    with interval rows and its daily total counted twice."""
    out: dict[str, set[dt.date]] = {}
    seen: set[dt.date] = set()
    for g in GRAIN_ORDER:
        out[g] = set(seen)
        for d, _ivl, row, grain in rows:
            if grain != g or row.get("_shift_extra") or to_float(pick(row, *names)) is None:
                continue
            seen.update(_row_days(d, g))
    return out


def _own_days(row: dict, grain: str, finer: dict[str, set[dt.date]], per_day: dict[dt.date, float]) -> dict[dt.date, float]:
    """The part of a row's days that no finer row gives (rows worked out by the plan keep all theirs)."""
    skip = finer.get(grain)
    if not skip or row.get("_typed") is not None or row.get("_shift_extra"):
        return per_day
    return {d: v for d, v in per_day.items() if d not in skip}


# ---------------------------------------------------------------------------
# Back Office / Outbound capacity models
# ---------------------------------------------------------------------------

# Outbound Erlang: a connected call must reach an agent within this many seconds,
# otherwise the dialler drops it (a "nuisance"/abandoned call; UK Ofcom uses 2 s).
OB_ANSWER_SECONDS = 2.0


def _rate(value: Any, default: float) -> float:
    """A rate typed as 0.35, 35 or '35%' -> 0.35, clamped to [0, 1]. 1 means 100%."""
    f = to_float(value, None)
    if f is None:
        return default
    if f > 1.0:
        f /= 100.0
    return min(max(f, 0.0), 1.0)


# Stored value for the TAT model. The Settings page used to save "tat" on every
# save while the model did nothing, so a bare "tat" is read as Linear: plans keep
# the numbers they had until someone chooses TAT on the current Settings page.
BO_TAT_SETTING = "tat_window"


def bo_model(s: dict) -> str:
    m = str(s.get("bo_capacity_model") or "").strip().lower()
    return "tat" if m == BO_TAT_SETTING else "erlang" if m == "erlang" else "linear"


def ob_model(s: dict) -> str:
    return "erlang" if str(s.get("ob_capacity_model") or "").strip().lower() == "erlang" else "linear"


# Queue model for Voice and Chat (per channel; effective-dated like every setting):
# "erlang_c" (default, callers wait for ever) or "erlang_a" (callers hang up after a mean
# patience; staffing to the SL target and, if set, a maximum abandon rate).
QUEUE_MODEL_KEY = {"voice": "queue_model_voice", "chat": "queue_model_chat"}
PATIENCE_KEY = {"voice": "patience_sec_voice", "chat": "patience_sec_chat"}
MAX_ABANDON_KEY = {"voice": "max_abandon_rate_voice", "chat": "max_abandon_rate_chat"}
ABANDON_ROW = "Projected Abandon %"
ABANDON_REQ_ROW = "Abandon % at Required"


DAILY_SIZING_KEY = "daily_volume_sizing"
QUEUE_SETTING_KEYS = (*QUEUE_MODEL_KEY.values(), *PATIENCE_KEY.values(), *MAX_ABANDON_KEY.values(), DAILY_SIZING_KEY)


def daily_volume_sizing(s: dict) -> str:
    """How Voice/Chat volume given per day, week or month is sized (review RB5-7): "erlang"
    (default: queueing per interval of the open day) or "linear" (workload ÷ occupancy,
    for long-range capacity where the occupancy is set deliberately)."""
    return "linear" if str(s.get(DAILY_SIZING_KEY) or "").strip().lower() == "linear" else "erlang"


def validate_queue_settings(s: dict) -> list[str]:
    """Reasons a Settings save of the queue-model fields is refused (empty = valid)."""
    problems: list[str] = []
    sizing = s.get(DAILY_SIZING_KEY)
    if sizing not in (None, "") and str(sizing).strip().lower() not in ("erlang", "linear"):
        problems.append("daily_volume_sizing must be 'erlang' or 'linear'")
    for kind, label in (("voice", "Voice"), ("chat", "Chat")):
        model = s.get(QUEUE_MODEL_KEY[kind])
        if model not in (None, "") and str(model).strip().lower() not in ("erlang_c", "erlang_a"):
            problems.append(f"{label} queue model must be 'erlang_c' or 'erlang_a'")
        raw = s.get(PATIENCE_KEY[kind])
        patience = to_float(raw)
        if raw not in (None, "") and (patience is None or not 0 < patience <= 86_400):
            problems.append(f"{label} mean customer patience must be more than 0 and at most 86400 seconds")
        elif str(model or "").strip().lower() == "erlang_a" and patience is None:
            problems.append(f"{label} uses Erlang A: set the mean customer patience (seconds, more than 0)")
        raw = s.get(MAX_ABANDON_KEY[kind])
        ab = to_float(raw)
        if raw not in (None, "") and (ab is None or not 0 < ab < 1):
            problems.append(f"{label} max abandon rate must be a fraction between 0 and 1 (e.g. 0.05 for 5%), or empty")
    return problems


# Range checks for every ordinary setting (review RC6-5: any value was stored, so 150 %
# shrinkage typed in the form saved as 1.5 % and a negative interval length gave a negative
# requirement). key -> (low, high, kind); kind "frac" = a fraction (0.30 for 30 %), "int" =
# whole number, "num" = number, "choice" = one of the listed values.
_FRACTION_MSG = "a fraction (send 0.30 for 30%)"
GENERAL_SETTING_RULES: dict[str, tuple] = {
    **{k: (0.0, 0.99, "frac", "at least 0 and below 1") for k in
       ("shrinkage_pct", "chat_shrinkage_pct", "ob_shrinkage_pct", "bo_shrinkage_pct")},
    **{k: (0.0, 1.0, "frac_open", "more than 0 and below 1") for k in ("target_sl", "ob_abandon_rate")},
    **{k: (0.0, 1.0, "frac_pos", "more than 0 and at most 1") for k in
       ("occupancy_cap_voice", "util_bo", "util_ob", "util_chat", "ob_connect_rate")},
    **{k: (0.0, 1.0, "frac", "from 0 to 1") for k in ("cross_skill_efficiency_pct", "max_lend_pct")},
    "people_per_desk": (1, 10, "num", "from 1 to 10 people"),
    "interval_minutes": ((5, 10, 15, 30, 60), None, "choice", "5, 10, 15, 30 or 60 minutes"),
    "sl_seconds": (1, 3600, "num", "1-3600 seconds"),
    "ob_attempt_sec": (0, 3600, "num", "0-3600 seconds"),
    **{k: (1, 86_400, "num", "1-86400 seconds") for k in ("default_aht_sec", "bo_default_sut_sec")},
    **{k: (0.0, 24.0, "num_pos", "more than 0 and at most 24 hours") for k in
       ("open_hours_per_day", "bo_hours_per_day", "ob_hours_per_day")},
    **{k: (1, 7, "int", "a whole number of days from 1 to 7") for k in ("workdays_per_week", "bo_workdays_per_week")},
    # The engine works a TAT of at most 60 working days (tat_window); longer was accepted and
    # silently capped (RB11-11, decision: the rule says 60).
    "bo_tat_days": (1, 60, "num", "1-60 working days"),
    "bo_opening_backlog": (0, 1e9, "num", "0 or more"),
    "chat_concurrency": (1, 10, "num", "1-10"),
    **{k: (0, 52, "int", "a whole number of weeks from 0 to 52") for k in ("nesting_weeks", "sda_weeks")},
    # 0 % would mean nobody ever reaches production; read as "not set" before RB12-8, so refused.
    **{k: (0, 100, "num_pos", "more than 0 and at most 100 (%)") for k in ("throughput_train_pct", "throughput_nest_pct")},
    # Annualised: replaced leavers mean contact centres can exceed 100 % a year.
    "planned_attrition_annual_pct": (0, 500, "num", "0-500 (% a year)"),
    "tl_agent_ratio": (1, 200, "num", "1-200 agents per team leader"),
    **{k: (0, 100, "num", "0-100 (%)") for k in ("alert_achievement_pct", "dq_reconcile_tolerance_pct")},
    **{k: (0, 1e6, "num", "0 or more") for k in ("alert_shortfall_fte", "alert_budget_variance_pct", "dq_outlier_pct")},
    "dq_outlier_z": (0.0, 1000.0, "num_pos", "more than 0"),
    "alert_stale_days": (1, 3650, "int", "a whole number of days, 1 or more"),
    **{k: (0, 3650, "int", "a whole number, 0 or more") for k in
       ("dq_stale_days_actual", "dq_stale_days_forecast", "dq_outlier_min_history")},
    **{k: (1, 100, "int", "a whole number of years from 1 to 100") for k in ("dq_max_years_ahead", "dq_max_years_back")},
    "bo_capacity_model": (("linear", "tat_window", "erlang"), None, "choice", "linear, tat_window or erlang"),
    "ob_capacity_model": (("linear", "erlang"), None, "choice", "linear or erlang"),
    "upload_date_order": (("dmy", "mdy"), None, "choice", "dmy (day/month) or mdy (month/day)"),
}
CURVE_RULES = {"nesting_productivity_pct": (0, 100), "sda_productivity_pct": (0, 100),
               "nesting_aht_uplift_pct": (0, 500), "sda_aht_uplift_pct": (0, 500)}


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    f = to_float(v)
    return None if f is None or math.isnan(f) or math.isinf(f) else f


def validate_general_settings(s: dict) -> list[str]:
    """Reasons a Settings save is refused for the ordinary settings in ``s`` (empty = valid).
    Only the keys present are checked; empty values clear a key and are always allowed."""
    problems: list[str] = []
    for key, (lo, hi, kind, what) in GENERAL_SETTING_RULES.items():
        if key not in s or s[key] in (None, ""):
            continue
        raw = s[key]
        if kind == "choice":
            ok = (str(raw).strip().lower() in lo) if isinstance(lo[0], str) else (_num(raw) in lo)
            if not ok:
                problems.append(f"{key} must be {what}")
            continue
        f = _num(raw)
        if f is None:
            problems.append(f"{key} must be a number ({what})")
            continue
        if kind.startswith("frac") and f >= 1 and not (kind != "frac_open" and hi >= 1 and f == 1):
            problems.append(f"{key} must be {_FRACTION_MSG}: {what}")
            continue
        bad = (f < lo or f > hi or (kind in ("frac_open", "frac_pos", "num_pos") and f <= lo)
               or (kind == "frac_open" and f >= hi) or (kind == "int" and f != int(f)))
        if bad:
            problems.append(f"{key} must be {what}")
    for key, (lo, hi) in CURVE_RULES.items():
        raw = s.get(key)
        if raw in (None, ""):
            continue
        vals = raw if isinstance(raw, list) else None
        if vals is None or len(vals) > 52 or any(_num(v) is None or not lo <= _num(v) <= hi for v in vals):
            problems.append(f"{key} must be a list of at most 52 numbers from {lo} to {hi}")
    problems += validate_opening_hours(s.get("opening_hours"))
    teams = s.get("lock_critical_teams")
    if teams not in (None, "") and (not isinstance(teams, list) or len(teams) > 500
                                    or any(not isinstance(t, str) or len(t) > 200 for t in teams)):
        problems.append("lock_critical_teams must be a list of team names")
    return problems


def erlang_a_params(s: dict, kind: str) -> tuple[float, float | None] | None:
    """(mean patience seconds, max abandon rate or None) when the channel uses Erlang A,
    else None (Erlang C). Erlang A without a positive patience falls back to Erlang C
    (Settings refuses to save that)."""
    if kind not in QUEUE_MODEL_KEY or str(s.get(QUEUE_MODEL_KEY[kind]) or "").strip().lower() != "erlang_a":
        return None
    patience = to_float(s.get(PATIENCE_KEY[kind]))
    if patience is None or not patience > 0 or math.isinf(patience):
        return None
    ab = to_float(s.get(MAX_ABANDON_KEY[kind]))
    if ab is not None and ab > 1.0:
        ab /= 100.0          # typed as a percentage
    return float(patience), (ab if ab is not None and 0.0 < ab < 1.0 else None)


def tat_window(s: dict) -> int:
    """TAT in whole working days (at least 1: the same day)."""
    days = to_float(s.get("bo_tat_days"), 5.0)
    return min(max(int(math.floor(days if days is not None else 5.0)), 1), 60)


def opening_backlog(s: dict) -> float | None:
    v = to_float(s.get("bo_opening_backlog"))
    return max(v, 0.0) if v is not None else None


def _plan_option(plan: dict, key: str, value: str) -> bool:
    """Plan-level grid options ("Upper/Lower Grid: Include" on the Planning page)."""
    meta = plan.get("meta") if isinstance(plan.get("meta"), dict) else {}
    hier = plan.get("hierarchy_json") if isinstance(plan.get("hierarchy_json"), dict) else {}
    for src in (plan.get(key), meta.get(key), hier.get(key)):
        if isinstance(src, list) and value in src:
            return True
    return False


def _working_window(ctx: Ctx, start: dt.date, n: int, workdays: frozenset[int]) -> list[dt.date]:
    """The first ``n`` working days on or after ``start``."""
    out: list[dt.date] = []
    d = start
    for _ in range(n * 7 + 60):
        if ctx.is_workday(d, workdays):
            out.append(d)
            if len(out) == n:
                break
        d += dt.timedelta(days=1)
    return out or [start]


def _erlang_day(items: float, aht: float, ivl_min: int, open_hours: float, sl_target: float,
                sl_seconds: float, occ_cap: float) -> tuple[float, float, float]:
    """Agent-hours for a day whose ``items`` arrive evenly over ``open_hours``.

    Items per interval = items / (open_hours x 60 / interval); Erlang C gives the
    agents needed in each interval (SL target and occupancy cap), so the day needs
    agents x open_hours productive hours. Returns (hours, occupancy, service level).
    """
    if items <= 0 or aht <= 0:
        return 0.0, 0.0, 1.0
    open_hours = max(open_hours, ivl_min / 60.0)
    per_ivl = items / (open_hours * 60.0 / ivl_min)
    res = required_agents(per_ivl, aht, ivl_min * 60, min(max(sl_target, 0.01), 0.999), max(sl_seconds, 0.0),
                          min(max(occ_cap, 0.05), 1.0))
    return res.agents * open_hours, res.occupancy, res.service_level


def _ob_params(s: dict, row: dict) -> tuple[float, float]:
    """(connect rate, agent seconds per unconnected attempt) for an outbound row."""
    cr = _rate(pick(row, "connect_rate", "connect_pct", "connect rate"), _rate(s.get("ob_connect_rate"), 1.0))
    return cr, max(to_float(s.get("ob_attempt_sec"), 0.0) or 0.0, 0.0)


def _bo_model_hours(ctx: Ctx, dem: Demand, held: dict[str, dict[dt.date, float]], channel: str, workdays: frozenset[int]) -> None:
    """Back Office TAT model and opening backlog: turn same-day workload into the
    hours the plan needs each day, then add them to the demand (with shrinkage).

    TAT: each day's workload may be worked over the TAT window (the first N working
    days from its arrival), so it is spread evenly over that window and nothing is
    older than the TAT when it is done. Arrival days before the plan start use the
    uploaded data; where there is none (and no opening backlog is set) they are
    assumed to run like the same weekday of the plan's first week (RB11-7), so the plan does not start with an
    artificial dip. An opening backlog is cleared evenly over the first TAT window.
    """
    span = ctx.span.days
    first, last = span[0], span[-1]
    s0 = ctx.settings(first)
    model = bo_model(s0)
    opening = opening_backlog(s0)
    open_hours = 0.0
    if opening:
        sut = dem.fw_avg.get("Forecast AHT/SUT", {})
        wk = [v for d, v in sut.items() if first <= d < first + dt.timedelta(days=7)]
        den = sum(v[1] for v in wk)
        sut_sec = sum(v[0] for v in wk) / den if den else default_aht(s0, channel)
        util = max(frac(s0.get("util_bo"), 0.85), 0.05)
        open_hours = opening * sut_sec / 3600.0 / util
    first_wd = _working_window(ctx, first, 1, workdays)[0]
    backlog_win = _working_window(ctx, first, tat_window(s0), workdays) if open_hours else []
    for which, hours in held.items():
        if not hours and not open_hours:
            continue
        # The opening backlog is real work, but it belongs in the actual (or tactical)
        # requirement only when that series covers the backlog window (RB12-7: an empty series
        # got 8.4 FTE of backlog, a tactical gap built from nothing).
        with_backlog = bool(open_hours) and (which == "forecast" or any(d in hours for d in backlog_win))
        if not hours and not with_backlog:
            continue
        if model == "tat":
            out: dict[dt.date, float] = {}
            n_max = tat_window(s0)
            arrivals = dict(hours)
            if opening is None and hours:
                # Days before the plan arrive like the SAME WEEKDAY of the plan's first week
                # (RB11-7: they all copied the first day, so a Monday peak was copied onto every
                # pre-plan day and week 1 needed 12.5 % more than the same week later).
                # Only days with data: a first-week workday without data falls back to the first
                # day's workload rather than becoming a dip of zeros (review on #127).
                first_week = {d.weekday(): hours[d] for d in (first + dt.timedelta(days=k) for k in range(7))
                              if d <= last and d in hours and ctx.is_workday(d, workdays)}
                for i in range(1, n_max * 7 + 1):
                    d = first - dt.timedelta(days=i)
                    if d not in arrivals and ctx.is_workday(d, workdays):
                        arrivals[d] = first_week.get(d.weekday(), hours.get(first_wd, 0.0))
            for a, h in arrivals.items():
                if a > last or not h:
                    continue
                win = _working_window(ctx, a, tat_window(ctx.settings(a)), workdays)
                for d in win:
                    if first <= d <= last:
                        out[d] = out.get(d, 0.0) + h / len(win)
            hours = out
        else:
            hours = {d: h for d, h in hours.items() if first <= d <= last}
        if with_backlog:
            win = backlog_win
            for d in win:
                if d <= last:
                    hours[d] = hours.get(d, 0.0) + open_hours / len(win)
        for d, h in hours.items():
            total = h / (1 - ctx.shrink(d, channel))
            if which == "forecast":
                dem.add(dem.prod_hours, d, h)
                dem.add(dem.total_hours, d, total)
            elif which == "actual":
                dem.add(dem.actual_prod.setdefault(channel, {}), d, h)
            else:
                dem.add(dem.tactical_total_hours, d, total)


def _period_end(start: dt.date, grain: str) -> dt.date:
    if grain == "week":
        return start + dt.timedelta(days=6)
    if grain == "month":
        return start.replace(day=days_in_month(start))
    return start


def _queue_required(calls: float, aht: float, ivl_sec: float, sl: float, sl_sec: float, occ: float, qa):
    """Agents for one interval's queue: Erlang A when set (``qa``: patience, max abandon), else C."""
    if qa is not None:
        return required_agents_a(calls, aht, ivl_sec, sl, sl_sec, qa[0], qa[1], occ, with_asa=False)   # ASA is not shown
    return required_agents(calls, aht, ivl_sec, sl, sl_sec, occ)


def _period_start(d: dt.date, grain: str) -> dt.date:
    return month_start(d) if grain == "month" else d     # a week row carries its first day already


VOLUME_KEYS = ("volume", "items", "calls", "vol", "txns", "transactions", "attempts", "dials")
PROD_FTE_KEYS = ("productive_fte", "productive", "prod_fte")
TOTAL_FTE_KEYS = ("total_fte", "total", "fte_incl_shrinkage")
AHT_KEYS = ("aht_sec", "sut_sec", "aht", "sut", "avg_aht")


def _shift_in_volumes(ctx: Ctx, target: str) -> dict[tuple[dt.date, str | None], list[float]]:
    """Contacts moving into ``target`` from other channels' deflection, per (day, interval):
    [contacts, contacts with a given handling time, their contacts x seconds].

    Source volume is the source channel's uploaded forecast for this plan's scope (spread to
    days like any forecast); each initiative shifting into ``target`` contributes its
    attributed share of the source's combined deflection x its shift %. Nothing before the
    current week (the rates are 0 there)."""
    out: dict[tuple[dt.date, str | None], list[float]] = {}
    span = set(ctx.span.days)
    for idx, init in enumerate(ctx.inits):
        share_pct = to_float(init.get("shift_pct"), 0.0) or 0.0
        src = init.get("channel")
        if init.get("shift_channel") != target or share_pct <= 0 or src not in ctx.inputs.shift_rows:
            continue
        aht_s = to_float(init.get("shift_aht_sec"))
        _g, rows = _rows_by_grain(ctx.inputs.shift_rows.get(src) or [], ctx.shift)
        workdays = ctx.workdays(src)
        finer = _finer_days(rows, *VOLUME_KEYS)
        for d, ivl, row, grain in rows:
            vol = to_float(pick(row, *VOLUME_KEYS), 0.0) or 0.0
            if not vol:
                continue
            start = _period_start(d, grain)
            days = spread(ctx, start, "day" if grain == "interval" else grain, vol, workdays, by_hours=True)
            for day, v in _own_days(row, grain, finer, days).items():
                if day not in span:
                    continue
                part = ctx.deflection_share(day, src)[idx]
                if part <= 0:
                    continue
                moved = v * part * share_pct / 100.0
                slot = out.setdefault((day, ivl if grain == "interval" else None), [0.0, 0.0, 0.0])
                slot[0] += moved
                if aht_s:
                    slot[1] += moved
                    slot[2] += moved * aht_s
    return out


def _merge_shift_rows(ctx: Ctx, rows: list[dict], shift: dict[tuple[dt.date, str | None], list[float]],
                      channel: str) -> list[dict]:
    """The target channel's forecast rows with shifted-in contacts added (rows are copied,
    never changed in place). Each shifted contact goes to the row covering its day: the same
    interval, else the day's intervals (in proportion to their volume), else the day, week or
    month row; days with no row get a new day row. Shifted contacts take the row's own AHT
    unless the initiative gives a handling time, which is then volume-weighted in. The added
    contacts are kept in ``_shift_in`` so they can be shown separately."""
    if not shift:
        return rows
    _g, parsed = _rows_by_grain(rows, ctx.shift)
    out = [dict(r) for r in rows]
    pos = {id(r): i for i, r in enumerate(rows)}
    by_ivl: dict[tuple[dt.date, str], int] = {}
    day_ivls: dict[dt.date, list[int]] = {}
    by_day: dict[dt.date, int] = {}
    by_week: dict[dt.date, int] = {}
    by_month: dict[dt.date, int] = {}
    for d, ivl, row, grain in parsed:
        i = pos[id(row)]
        if to_float(pick(row, *VOLUME_KEYS)) is None:
            continue                              # a billable-only row holds no contacts
        if grain == "interval" and ivl:
            by_ivl.setdefault((d, ivl), i)
            day_ivls.setdefault(d, []).append(i)
        elif grain == "day":
            by_day.setdefault(d, i)
        elif grain == "week":
            by_week.setdefault(d, i)
        else:
            by_month.setdefault(month_start(d), i)

    def add(i: int, v: float, v_given: float, sec_given: float) -> None:
        r = out[i]
        k = next((x for x in VOLUME_KEYS if x in r), "volume")
        cur = to_float(r.get(k), 0.0) or 0.0
        if v_given > 0:
            ak = next((a for a in AHT_KEYS if a in r), "aht_sec")
            own = to_float(r.get(ak))
            if own is None:
                d = to_date(pick(r, "date", "week", "month", "day", "start_date")) or ctx.span.days[0]
                own = default_aht(ctx.settings(d), channel)
            r[ak] = ((cur + v - v_given) * own + sec_given) / (cur + v)
        r[k] = cur + v
        r["_shift_in"] = (to_float(r.get("_shift_in"), 0.0) or 0.0) + v

    extra: dict[dt.date, list[float]] = {}
    for (day, ivl), (v, vg, sg) in sorted(shift.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        if ivl and (day, ivl) in by_ivl:
            add(by_ivl[(day, ivl)], v, vg, sg)
        elif day in day_ivls:
            idxs = day_ivls[day]
            vols = [to_float(pick(out[i], *VOLUME_KEYS), 0.0) or 0.0 for i in idxs]
            tot = sum(vols)
            for i, w in zip(idxs, vols):
                f = (w / tot) if tot > 0 else 1.0 / len(idxs)
                add(i, v * f, vg * f, sg * f)
        elif day in by_day:
            add(by_day[day], v, vg, sg)
        else:
            # A week or month row is spread over all its working days, so adding to it would
            # move contacts into days before the shift started, past days included (review
            # RB5-3). Those days get their own day row instead (added to the covering
            # row's share, ``_shift_extra``), with the covering row's AHT so the handling time is unchanged.
            cover = by_week.get(ctx.week(day), by_month.get(month_start(day)))
            e = extra.setdefault(day, [0.0, 0.0, 0.0, None])
            e[0] += v
            e[1] += vg
            e[2] += sg
            if cover is not None and e[3] is None:
                e[3] = to_float(pick(rows[cover], *AHT_KEYS))
    for day, (v, vg, sg, own) in sorted(extra.items()):
        row: dict[str, Any] = {"date": day.isoformat(), "volume": v, "_grain": "day", "_shift_in": v, "_shift_extra": True}
        base = own if own is not None else default_aht(ctx.settings(day), channel)
        if vg > 0:
            row["aht_sec"] = ((v - vg) * base + sg) / v
        elif own is not None:
            row["aht_sec"] = own
        out.append(row)
    return out


INTERVAL_LENGTHS = (5, 10, 15, 30, 60)


def interval_spacing(rows: list[tuple], odd: dict[dt.date, int] | None = None) -> dict[dt.date, int]:
    """The interval length of each day's interval rows, from their own spacing (review RB7-14):
    the most common gap between consecutive interval starts (intervals.dominant_gap, RB9-3),
    when it is one of 5, 10, 15, 30 or 60 minutes, decided once for the whole upload (a day may
    be finer, never coarser; RB10-10). Without a file length, a day with a single row has no
    entry (Settings apply), and a day whose spacing is some other length goes in ``odd`` so it can
    be reported rather than silently sized at the Settings length.
    15-minute rows used to be sized as if each held 30 minutes of calls (+14 % FTE)."""
    starts: dict[dt.date, set[int]] = {}
    for d, ivl, _row, grain in rows:
        if grain == "interval" and ivl and ":" in str(ivl):
            h, m = str(ivl).split(":", 1)[:2]
            try:
                starts.setdefault(d, set()).add(int(h) * 60 + int(m[:2]))
            except ValueError:
                continue
    # One length per upload (RB10-10, decision): the file's most common gap over all its days.
    # A day may be finer than the file, never coarser: a quiet day whose empty slots were left
    # out (every other 15-minute row missing) is still 15-minute data, not 30 (it was sized +33 %).
    # A day with a single row takes the file's length too.
    file_gap = dominant_gap(starts.values())
    file_gap = file_gap if file_gap in INTERVAL_LENGTHS else None
    out: dict[dt.date, int] = {}
    for d, mins in starts.items():
        gap = dominant_gap([mins])
        if gap in INTERVAL_LENGTHS:
            out[d] = min(gap, file_gap) if file_gap else gap
            continue
        # A day spaced at a length the plan does not take (20, 45 minutes) is still reported
        # (review on #118), and sized at the file's length when there is one.
        if gap is not None and odd is not None:
            odd[d] = gap
        if file_gap:
            out[d] = file_gap
    return out


def interval_length(ctx: Ctx, day: dt.date, spacing: dict[dt.date, int] | None = None) -> int:
    """Minutes one interval row covers: its data's own spacing (interval_spacing), else the
    Settings interval length. Every reader of interval rows goes through here (RB7-14, RB8-1):
    15-minute FTE-demand rows used to be sized as 30-minute ones (twice the FTE)."""
    if spacing and spacing.get(day):
        return int(spacing[day])
    return int(to_float(ctx.settings(day).get("interval_minutes"), 30) or 30)  # guard: notional interval


def _note_spacing(ctx: Ctx, dem: Demand, channel: str, spacing: dict[dt.date, int],
                  odd: dict[dt.date, int] | None = None) -> None:
    """Record the data's interval length and say when it differs from Settings (RB7-14), or
    when it is a length the engine does not take (RB9-3: 20-minute rows were sized silently)."""
    if odd:
        setting = int(to_float(ctx.settings(ctx.span.days[0]).get("interval_minutes"), 30) or 30)  # guard: notional interval
        file_len = sorted({spacing[d] for d in odd if d in spacing})
        used = (f"the file's own length ({file_len[0]} minutes) was used for those days" if file_len
                else f"Settings ({setting}) were used for those days")
        msg = (f"{channel} interval rows are every {', '.join(map(str, sorted(set(odd.values()))))} minutes, which is not "
               f"an interval length the plan takes (5, 10, 15, 30 or 60); {used}.")
        if msg not in dem.warnings:
            dem.warnings.append(msg)
    if not spacing:
        return
    kind = channel_kind(channel)
    for d, m in spacing.items():
        # The interval view lays out the finest grid so every channel's rows show; sizing and
        # the service level use each channel's own length (Voice 15 + Chat 30 on one day).
        dem.ivl_minutes[d] = min(m, dem.ivl_minutes.get(d, m))
        dem.ivl_by_kind[(kind, d)] = min(m, dem.ivl_by_kind.get((kind, d), m))
    setting = int(to_float(ctx.settings(ctx.span.days[0]).get("interval_minutes"), 30) or 30)  # guard: notional interval
    seen = sorted({m for m in spacing.values() if m != setting})
    if seen:
        msg = (f"{channel} interval data is every {', '.join(map(str, seen))} minutes; Settings say {setting}. "
               "The data's own spacing is used.")
        if msg not in dem.warnings:
            dem.warnings.append(msg)


def _volume_demand(ctx: Ctx, dem: Demand) -> None:
    span_days = set(ctx.span.days)
    s_plan = ctx.settings(ctx.span.days[0])
    # Weeks with a typed "Tactical Forecast": the typed volume replaces the tactical upload.
    typed_tac = {w: v for w in ctx.span.weeks if (v := ctx.override("fw", "Tactical Forecast", w)) is not None}
    # A typed volume is the plan's total: each channel takes its share of that week's forecast.
    fc_weeks = {ch: _forecast_week_volumes(ctx, ch) for ch in ctx.channels} if typed_tac else {}

    def typed_share(ch: str, w: dt.date) -> float:
        total = sum(fc_weeks[c].get(w, 0.0) for c in ctx.channels)
        if total <= 0:
            return 1.0 if ch == ctx.channels[0] else 0.0
        return fc_weeks[ch].get(w, 0.0) / total
    for channel in ctx.channels:
        workdays = ctx.workdays(channel)
        kind = channel_kind(channel)
        # This channel's share of the forecast requirement, volume and AHT (budget sizing).
        prod_before = dict(dem.prod_hours)
        before = (dict(dem.total_hours), dict(dem.fw_day.get("Forecast", {})),
                  dict(dem.fw_avg.get("Forecast AHT/SUT", {})))
        # Back Office: the TAT model and an opening backlog need whole-plan (and
        # pre-plan) daily workload before it becomes the requirement.
        bo_mode = bo_model(s_plan) if kind == "bo" else "linear"
        bo_reroute = kind == "bo" and (bo_mode == "tat" or opening_backlog(s_plan) is not None)
        held: dict[str, dict[dt.date, float]] = {"forecast": {}, "actual": {}, "tactical": {}}
        if kind == "bo":
            dem.bo_model = bo_mode
        # Deflection: the forecast (never actuals or tactical) loses the channel's combined
        # deflection rate from the current week on; contacts shifted in from another channel's
        # deflection are added to the forecast rows first (they are part of the gross).
        deflected = channel in ctx.defl_channels
        fc_rows: list[tuple] = []
        fc_spacing: dict[dt.date, int] = {}
        # A typed Tactical Forecast and a budget volume are sized exactly like an uploaded volume
        # (RB10-1, RB10-9): they become rows shaped like this channel's forecast (its intervals,
        # else its days, else spread over the week like a weekly upload) and go through the same
        # per-row sizing below. Queues are not linear, so scaling the forecast's hours made the
        # same volume need a different FTE depending on the forecast.
        for which in ("forecast", "actual", "tactical", "budget"):
            if which == "budget":
                if bo_reroute:
                    continue                      # TAT / backlog model: _budget_hours below
                rows = _alt_volume_rows(ctx, dem, channel, before, fc_rows, _budget_weeks(ctx, channel), False)
                finer = {}
                if not rows:
                    continue
            else:
                raw_rows = _ts_rows(ctx, channel, which)
                ds_grain, rows = _rows_by_grain(raw_rows, ctx.shift)
                if which == "forecast" and rows:
                    dem.grain_in = dem.grain_in or ds_grain
                if which == "forecast" and channel in ctx.shift_targets:
                    _g, rows = _rows_by_grain(_merge_shift_rows(ctx, raw_rows, _shift_in_volumes(ctx, channel), channel), ctx.shift)
                if which == "forecast":
                    fc_rows = rows
                finer = _finer_days(rows, *VOLUME_KEYS)
                if which == "tactical" and typed_tac:
                    typed_ch = {w: (v * typed_share(channel, w), None) for w, v in typed_tac.items()}
                    rows = rows + _alt_volume_rows(ctx, dem, channel, before, fc_rows, typed_ch, True)
            track = which == "forecast" and ctx.defl_active
            odd: dict[dt.date, int] = {}
            # The interval length belongs to an upload (RB11-1): rows copied from the forecast (a
            # budget, a typed Tactical Forecast) keep the forecast's length, and an uploaded
            # tactical file keeps its own; neither is re-derived from a mix or a subset (a sparse
            # budget week was sized at 30 minutes, +20 %; typing one week resized another).
            spacing = interval_spacing([r for r in rows if not r[2].get("_typed") and which != "budget"], odd)
            if which == "forecast":
                fc_spacing = spacing
                _note_spacing(ctx, dem, channel, spacing, odd)
            for d, ivl, row, grain in rows:
                start = _period_start(d, grain)
                vol = to_float(pick(row, *VOLUME_KEYS), 0.0) or 0.0
                aht = to_float(pick(row, *AHT_KEYS), None)
                s = ctx.settings(start)
                if which == "actual" and pick(row, *VOLUME_KEYS) is not None:
                    covered = _row_days(d, grain)
                    weeks = {ctx.week(x) for x in covered}
                    dem.actual_vol_days.setdefault(channel, set()).update(covered)
                    dem.actual_weeks.setdefault(channel, set()).update(weeks)
                    if aht is None:
                        # An actual volume without its AHT: the planned AHT of the same week(s).
                        dem.planned_aht_weeks.setdefault(channel, set()).update(weeks)
                        aht = _planned_aht(ctx, dem, before[2], weeks)
                if aht is None:
                    aht = default_aht(s, channel)
                # What-if multipliers per day (past days keep the uploaded figures).
                # Budgets are what was budgeted: no what-if dials (like actuals).
                vm = (lambda _d: 1.0) if which in ("actual", "budget") else ctx.vol_mult  # noqa: E731
                if which == "forecast" and deflected:
                    vm = lambda _d: ctx.vol_mult(_d) * (1.0 - ctx.deflection(_d, channel))  # noqa: E731
                am = (lambda _d: 1.0) if which in ("actual", "budget") else ctx.aht_mult  # noqa: E731
                shr = ctx.shrink(start, channel)
                g = "day" if grain == "interval" else grain
                raw_days = _own_days(row, grain, finer, spread(ctx, start, g, vol, workdays, by_hours=True))
                vol_days = {d_: v * vm(d_) for d_, v in raw_days.items()}
                if track:
                    # Gross (what-if volume dial included) vs net, and the shifted-in part.
                    sh = to_float(row.get("_shift_in"), 0.0) or 0.0
                    for d_, v in raw_days.items():
                        if d_ in span_days:
                            gross = v * ctx.vol_mult(d_)
                            dem.add(dem.defl_gross, d_, gross)
                            dem.add(dem.defl_cut, d_, gross - vol_days[d_])
                            if sh:
                                dem.add(dem.shift_in, d_, gross * sh / vol if vol else 0.0)
                if kind == "bo" and which == "actual":
                    measured = to_float(pick(row, "backlog", "backlog_items", "closing_backlog"))
                    if measured is not None:
                        dem.measured_backlog[_period_end(start, g)] = max(measured, 0.0)
                    dem.actual_days.update(vol_days)
                # Outbound: volume is dial attempts; only connected ones reach an agent.
                cr, attempt_sec = _ob_params(s, row) if kind == "ob" else (1.0, 0.0)
                ob_erlang = kind == "ob" and ob_model(s) == "erlang"
                occ_day: dict[dt.date, float] = {}
                if grain == "interval" and ivl and (kind in ("voice", "chat") or ob_erlang):
                    gross_ivl = vol * ctx.vol_mult(start)
                    vol, aht = vol * vm(start), aht * am(start)
                    if start not in span_days:
                        continue
                    ivl_min = interval_length(ctx, start, fc_spacing if (which == "budget" or row.get("_typed")) else spacing)
                    eff_aht = aht / (float(to_float(s.get("chat_concurrency"), 1.5) or 1.5) if kind == "chat" else 1.0)
                    if kind == "ob":
                        occ = frac(s.get("util_ob"), 0.85)
                        sl_t = 1.0 - min(max(_rate(s.get("ob_abandon_rate"), 0.03), 0.001), 0.5)
                        sl_sec = OB_ANSWER_SECONDS
                    else:
                        occ = frac(s.get("occupancy_cap_voice" if kind == "voice" else "util_chat"), 0.85)
                        sl_t = frac(s.get("target_sl"), 0.8) or 0.8
                        sl_sec = float(to_float(s.get("sl_seconds"), 20) or 20)
                    qa = erlang_a_params(s, kind)
                    res = _queue_required(vol * cr, max(eff_aht, 1.0), ivl_min * 60, sl_t, sl_sec, max(occ, 0.05), qa)
                    hours = res.agents * ivl_min / 60.0
                    dial_agents = 0.0
                    if kind == "ob":
                        dial_h = vol * (1 - cr) * attempt_sec / 3600.0 / max(occ, 0.05)
                        hours += dial_h
                        # Agents busy dialling unconnected attempts in this interval (review RB7-13:
                        # the day and week views counted them, the interval grid did not).
                        dial_agents = dial_h / (ivl_min / 60.0)
                        if which == "forecast" and start in span_days:
                            dem.add(dem.ob_dial_hours, start, dial_h)
                    if which == "forecast":
                        slot = dem.interval.setdefault(start, {}).setdefault(ivl, {})
                        slot["Forecast"] = slot.get("Forecast", 0.0) + vol
                        if track:
                            slot["Gross Forecast Volume"] = slot.get("Gross Forecast Volume", 0.0) + gross_ivl
                            slot["Deflected Volume (#)"] = slot.get("Deflected Volume (#)", 0.0) + gross_ivl - vol
                        slot["Forecast AHT/SUT"] = aht
                        slot["Agents Required (#)"] = slot.get("Agents Required (#)", 0.0) + res.agents + dial_agents
                        slot["FTE Required (#)"] = slot.get("FTE Required (#)", 0.0) + (res.agents + dial_agents) / (1 - shr)
                        if dial_agents:
                            slot["_dial_agents"] = slot.get("_dial_agents", 0.0) + dial_agents
                        slot["Occupancy"] = res.occupancy * 100
                        slot["SL at Required Staffing"] = res.service_level * 100
                        # Kept for the SL at scheduled staffing (interval view); not shown.
                        slot["_traffic"] = slot.get("_traffic", 0.0) + res.traffic
                        slot["_aht"] = max(eff_aht, 1.0)
                        slot["_sl_seconds"] = sl_sec
                        if qa is not None:
                            # Erlang A: callers' patience, and the abandon rate at the required staffing.
                            slot["_patience"] = qa[0]
                            slot[ABANDON_REQ_ROW] = res.prob_abandon * 100
                        # Each channel's own queue (R4-9): a multi-channel plan's interval view
                        # reports queue metrics per channel instead of the last channel's.
                        slot.setdefault("_queues", {})[canon_channel(channel)] = {
                            "volume": vol, "gross": gross_ivl if track else vol,
                            "contacts": vol * cr, "agents": res.agents, "traffic": res.traffic,
                            "aht": max(eff_aht, 1.0), "aht_shown": aht, "sl_seconds": sl_sec, "sl_req": res.service_level,
                            "occupancy": res.occupancy, "patience": qa[0] if qa is not None else None,
                            "ab_req": res.prob_abandon if qa is not None else None, "minutes": ivl_min,
                            "dial": dial_agents, "fte": (res.agents + dial_agents) / (1 - shr)}
                    per_day = {start: hours}
                    occ_used = res.occupancy if vol else 0.0
                    vm = am = lambda _d: 1.0  # noqa: E731  (already applied)
                elif (kind == "bo" and bo_mode == "erlang") or ob_erlang:
                    # Queueing per interval of the operating day, solved day by day
                    # (Erlang is not linear, so the volume is spread to days first).
                    ivl_min = int(to_float(s.get("interval_minutes"), 30) or 30)  # guard: notional interval (no interval rows)
                    per_day = {}
                    for d_, v in vol_days.items():
                        sd = ctx.settings(d_)
                        a_ = aht * am(d_)
                        if kind == "bo":
                            open_h = open_hours(sd, "Back Office", d_.weekday())
                            occ = frac(sd.get("util_bo"), 0.85)
                            # Service target: the TAT, counted in operating hours.
                            h, o, _sl = _erlang_day(v, a_, ivl_min, open_h, frac(sd.get("target_sl"), 0.8) or 0.8,
                                                    tat_window(sd) * open_h * 3600.0, occ)
                        else:
                            open_h = open_hours(sd, "Outbound", d_.weekday())
                            occ = frac(sd.get("util_ob"), 0.85)
                            ab = min(max(_rate(sd.get("ob_abandon_rate"), 0.03), 0.001), 0.5)
                            h, o, _sl = _erlang_day(v * cr, a_, ivl_min, open_h, 1.0 - ab, OB_ANSWER_SECONDS, occ)
                            dial_h = v * (1 - cr) * attempt_sec / 3600.0 / max(occ, 0.05)
                            h += dial_h
                            if which == "forecast" and d_ in span_days:
                                dem.add(dem.ob_dial_hours, d_, dial_h)
                        per_day[d_] = h
                        occ_day[d_] = o
                    occ_used = frac(s.get("util_bo" if kind == "bo" else "util_ob"), 0.85)
                elif kind in ("voice", "chat") and daily_volume_sizing(s) == "erlang":
                    # Daily, weekly or monthly volume (review RB5-7): queueing per interval of
                    # the open day, solved day by day with the same Erlang (C, or A where set)
                    # as interval volume and as the Projected Service Level row. Workload ÷
                    # occupancy assumed an 85% occupancy that small queues cannot reach at
                    # their service target (300 calls a day needed 8.3 FTE, not 4.9). Flat
                    # arrivals over the day are a lower bound: interval volume stays more exact.
                    util_key = "occupancy_cap_voice" if kind == "voice" else "util_chat"
                    per_day = {}
                    for d_, v in vol_days.items():
                        sd = ctx.settings(d_)
                        a_ = aht * am(d_) / (float(to_float(sd.get("chat_concurrency"), 1.5) or 1.5) if kind == "chat" else 1.0)
                        if v <= 0 or a_ <= 0:
                            per_day[d_] = 0.0
                            continue
                        ivl_min = int(to_float(sd.get("interval_minutes"), 30) or 30)  # guard: notional interval (no interval rows)
                        open_h = max(open_hours(sd, "Voice", d_.weekday()), ivl_min / 60.0)
                        occ = max(frac(sd.get(util_key), 0.85), 0.05)
                        sl_t = min(max(frac(sd.get("target_sl"), 0.8) or 0.8, 0.01), 0.999)
                        sl_sec = max(float(to_float(sd.get("sl_seconds"), 20) or 20), 0.0)
                        per_ivl = v / (open_h * 60.0 / ivl_min)
                        qa = erlang_a_params(sd, kind)
                        res = _queue_required(per_ivl, max(a_, 1.0), ivl_min * 60, sl_t, sl_sec, occ, qa)
                        per_day[d_] = res.agents * open_h
                        occ_day[d_] = res.occupancy
                        if which == "forecast" and d_ in span_days:
                            # The same queue in each interval of the open day (RC10-7).
                            dq_ = dem.day_queues.setdefault((d_, canon_channel(channel)), {
                                "contacts": 0.0, "gross": 0.0, "agents": 0.0, "traffic": 0.0, "fte": 0.0, "minutes": ivl_min,
                                # Whole slots plus the part of the last one (RB12-12: 7.5 open hours
                                # at 60-min intervals were laid into round(7.5) = 8 slots: +6.7 %).
                                "slots": max(math.ceil(open_h * 60.0 / ivl_min - 1e-9), 1),
                                "exact": open_h * 60.0 / ivl_min, "aht": max(a_, 1.0),
                                # The AHT the channel's own row shows (before chat concurrency), for
                                # a blended slot's weighted AHT (review on #127).
                                "aht_shown": aht * am(d_),
                                "sl_seconds": sl_sec, "occupancy": res.occupancy, "sl_req": res.service_level,
                                "patience": qa[0] if qa is not None else None,
                                "ab_req": res.prob_abandon if qa is not None else None})
                            dq_["contacts"] += per_ivl
                            dq_["gross"] += per_ivl / (1.0 - ctx.deflection(d_, channel)) if deflected else per_ivl
                            dq_["agents"] += res.agents
                            dq_["traffic"] += res.traffic
                            dq_["fte"] += res.agents / (1 - ctx.shrink(d_, channel))
                    occ_used = max(frac(s.get(util_key), 0.85), 0.05)
                else:
                    util_key = {"voice": "occupancy_cap_voice", "chat": "util_chat", "ob": "util_ob"}.get(kind, "util_bo")
                    util = max(frac(s.get(util_key), 0.85), 0.05)
                    eff_aht = aht / (float(to_float(s.get("chat_concurrency"), 1.5) or 1.5) if kind == "chat" else 1.0)
                    # Outbound: connected calls take talk + wrap (AHT); unconnected attempts
                    # take the dial time per attempt (0 for a predictive dialler).
                    work_sec = (cr * eff_aht + (1 - cr) * attempt_sec) if kind == "ob" else eff_aht
                    hours = vol * work_sec / 3600.0 / util
                    per_day = {d_: h * vm(d_) * am(d_)
                               for d_, h in _own_days(row, grain, finer, spread(ctx, start, g, hours, workdays, by_hours=True)).items()}
                    if g == "month":
                        # Each day's own occupancy / utilisation setting (RB6-1).
                        per_day = {d_: h * util / max(frac(ctx.settings(d_).get(util_key), 0.85), 0.05)
                                   for d_, h in per_day.items()}
                    occ_used = util
                if which == "tactical" and typed_tac and not row.get("_typed"):
                    per_day = {d_: h for d_, h in per_day.items() if ctx.week(d_) not in typed_tac}
                    vol_days = {d_: v for d_, v in vol_days.items() if ctx.week(d_) not in typed_tac}
                for day, h in per_day.items():
                    if bo_reroute:
                        # The TAT model needs pre-plan days too; added to the demand below.
                        held[which][day] = held[which].get(day, 0.0) + h
                    if day not in span_days:
                        continue
                    # A monthly row spans several weeks: each day uses its own week's
                    # shrinkage (typed, leave calendar, what-if), not the 1st's (RB6-1).
                    total = h / (1 - (ctx.shrink(day, channel) if g == "month" else shr))
                    w_ = vol_days.get(day, 0.0)
                    if which == "forecast":
                        if not bo_reroute:
                            dem.add(dem.prod_hours, day, h)
                            dem.add(dem.total_hours, day, total)
                        dem.fw_wavg("Forecast AHT/SUT", day, aht * am(day), w_)
                        dem.fw_wavg("Occupancy", day, occ_day.get(day, occ_used) * 100, w_)
                        if kind == "ob":
                            dem.fw_wavg("Connect Rate %", day, cr * 100, w_)
                    elif which == "actual":
                        if not bo_reroute:
                            dem.add(dem.actual_prod.setdefault(channel, {}), day, h)
                        dem.fw_wavg("Actual AHT/SUT", day, aht, w_)
                    elif which == "budget":
                        dem.add(dem.budget_total_hours, day, total)
                    elif not bo_reroute:
                        dem.add(dem.tactical_total_hours, day, total)
                for day, v in vol_days.items():
                    if day in span_days and which != "budget":
                        dem.fw_sum({"forecast": "Forecast", "actual": "Actual Volume", "tactical": "Tactical Forecast"}[which], day, v)
                        if kind == "ob" and which == "forecast":
                            dem.fw_sum("Connected Contacts (#)", day, v * cr)
        if bo_reroute:
            _bo_model_hours(ctx, dem, held, channel, workdays)
            _budget_hours(ctx, dem, channel, kind, workdays, before)
        dem.channel_prod[channel] = {d: h - prod_before.get(d, 0.0) for d, h in dem.prod_hours.items()}
        _budget_aht_row(ctx, dem, channel)


def _planned_aht(ctx: Ctx, dem: Demand, before: dict, weeks: set[dt.date]) -> float | None:
    """This channel's volume-weighted forecast AHT over ``weeks`` (``before``: the row as it was
    before the channel was added), or None without a forecast there."""
    num = den = 0.0
    for d, (vw, w) in dem.fw_avg.get("Forecast AHT/SUT", {}).items():
        if ctx.week(d) in weeks:
            was = before.get(d, (0.0, 0.0))
            num, den = num + vw - was[0], den + w - was[1]
    return num / den if den > 1e-9 else None


SOME_DAYS = "volume on some days"


def _actual_requirement(ctx: Ctx, dem: Demand) -> tuple[dict[dt.date, float], dict[dt.date, set[str]], set[dt.date]]:
    """Hours needed per day for what really happened, and which figures were planned (spec 0006).

    A completed week: actual volume x actual AHT / (1 - actual shrinkage), per channel; a figure
    that was never uploaded is the planned one, named under its week. In a week uploaded in part,
    a day the plan has work on but no actual row covers is as planned; those days are the third
    result. The week in progress and later weeks are the plan's own requirement."""
    this_week = ctx.week(ctx.today)
    hours = {d: h for d, h in dem.total_hours.items() if ctx.week(d) >= this_week}
    planned: dict[dt.date, set[str]] = {}
    days_as_planned: set[dt.date] = set()
    volume_plan = ctx.ptype == "Volume Based"
    past = [w for w in ctx.span.weeks if w < this_week]
    if not past:
        return hours, planned, days_as_planned
    for channel in ctx.channels if volume_plan else [None]:
        for w in past:
            missing = planned.setdefault(w, set())
            real = ctx.actual_shrink(w, channel)
            if real is None:
                missing.add("shrinkage")
            if not volume_plan:
                prod = dem.prod_hours
            elif w in dem.actual_weeks.get(channel, ()):
                prod = dem.actual_prod.get(channel, {})
                as_planned = dem.channel_prod.get(channel, {})
                gaps = {d for d in (w + dt.timedelta(days=i) for i in range(7))
                        if as_planned.get(d) and d not in dem.actual_vol_days.get(channel, ())}
                if gaps:
                    # The larger: back-office work carried over from an uploaded day may be there too.
                    prod = {**prod, **{d: max(prod.get(d, 0.0), as_planned[d]) for d in gaps}}
                    missing.add(SOME_DAYS)
                    days_as_planned |= gaps
                if w in dem.planned_aht_weeks.get(channel, ()):
                    missing.add("AHT")
            else:
                prod = dem.channel_prod.get(channel, {})
                missing.add("volume")
            for i in range(7):
                d = w + dt.timedelta(days=i)
                if real is None and not volume_plan:
                    hours[d] = dem.total_hours.get(d, 0.0)
                elif prod.get(d):
                    dem.add(hours, d, prod[d] / (1 - (ctx.shrink(d, channel) if real is None else real)))
    return hours, {w: m for w, m in planned.items() if m}, days_as_planned


def _forecast_week_volumes(ctx: Ctx, channel: str) -> dict[dt.date, float]:
    """This channel's uploaded forecast volume per week (each row spread at its own grain)."""
    out: dict[dt.date, float] = {}
    workdays = ctx.workdays(channel)
    rows = _rows_by_grain(_ts_rows(ctx, channel, "forecast"), ctx.shift)[1]
    finer = _finer_days(rows, *VOLUME_KEYS)
    for d, _ivl, row, grain in rows:
        start = _period_start(d, grain)
        vol = to_float(pick(row, *VOLUME_KEYS), 0.0) or 0.0
        for d_, v in _own_days(row, grain, finer, spread(ctx, start, "day" if grain == "interval" else grain, vol, workdays, by_hours=True)).items():
            out[ctx.week(d_)] = out.get(ctx.week(d_), 0.0) + v
    # Contacts shifted in from other channels' deflection are part of this channel's forecast
    # too (review on #115).
    if channel in ctx.shift_targets:
        for (d_, _ivl), vals in _shift_in_volumes(ctx, channel).items():
            out[ctx.week(d_)] = out.get(ctx.week(d_), 0.0) + vals[0]
    return out


def _budget_weeks(ctx: Ctx, channel: str) -> dict[dt.date, tuple[float | None, float | None]]:
    """Budget volume and AHT per week for this channel (None where not given)."""
    rows = _channel_rows(ctx, channel)
    # Untagged rows of a multi-channel plan can't say which channel a volume is for.
    use_vol = len(ctx.channels) == 1 or all(r.get("_channel") for r in rows)
    weeks: dict[dt.date, list[tuple[float | None, float | None]]] = {}
    for brow in rows:
        w = to_date(pick(brow, "week"))
        if not w:
            continue
        aht_b = to_float(pick(brow, "budget_aht_sec", "budget_sut_sec"))
        vol_b = to_float(pick(brow, "budget_volume")) if use_vol else None
        weeks.setdefault(ctx.named(w), []).append((vol_b, aht_b if aht_b and aht_b > 0 else None))
    out = {}
    for w, entries in weeks.items():
        vols = [v for v, _a in entries if v is not None]
        ahts = [a for _v, a in entries if a is not None]
        if vols or ahts:
            out[w] = (sum(vols) if vols else None, sum(ahts) / len(ahts) if ahts else None)
    return out


def _budget_aht_row(ctx: Ctx, dem: Demand, channel: str) -> None:
    for w, (_v, aht_b) in _budget_weeks(ctx, channel).items():
        if aht_b:
            for i in range(7):
                dem.fw_wavg("Budgeted AHT/SUT", w + dt.timedelta(days=i), aht_b, 1.0)


def _alt_volume_rows(ctx: Ctx, dem: Demand, channel: str, before: tuple[dict, dict, dict], fc_rows: list[tuple],
                     weeks: dict[dt.date, tuple[float | None, float | None]], typed: bool) -> list[tuple]:
    """Rows for another volume of the same channel (a budget, a typed Tactical Forecast), shaped
    like the forecast so they are sized exactly as an upload of that volume would be (RB10-1,
    RB10-9): the week's forecast interval rows scaled to the volume; its other days as day rows
    in the forecast's day shape; a week with no forecast as one weekly row, spread over the
    working days like a weekly upload. ``(volume, aht)`` per week: a volume of None keeps the
    forecast volume (a budget AHT alone); an AHT of None keeps the forecast's."""
    _h0, vol0, aht0 = before
    f_vol = dem.fw_day.get("Forecast", {})
    f_aht = dem.fw_avg.get("Forecast AHT/SUT", {})
    out: list[tuple] = []
    for w, (vol, aht) in weeks.items():
        if w not in ctx.span.weeks:
            continue
        days = [w + dt.timedelta(days=i) for i in range(7)]
        ivl_rows = [(d, ivl, row) for d, ivl, row, g in fc_rows if g == "interval" and ivl and ctx.week(d) == w]
        ivl_days = {d for d, _i, _r in ivl_rows}
        # Forecast volume before the what-if dial and deflection, like the interval rows (raw
        # forecast rows): the new rows get their own dial; a budget or tactical is not deflected
        # (review on #115).
        defl = channel in ctx.defl_channels
        day_v = {d: max((f_vol.get(d, 0.0) - vol0.get(d, 0.0))
                        / max(ctx.vol_mult(d) * ((1.0 - ctx.deflection(d, channel)) if defl else 1.0), 1e-9), 0.0)
                 for d in days if d not in ivl_days}

        def day_aht(d: dt.date) -> float | None:
            a, b = f_aht.get(d, (0.0, 0.0)), aht0.get(d, (0.0, 0.0))
            wt = a[1] - b[1]
            return (a[0] - b[0]) / wt / max(ctx.aht_mult(d), 1e-9) if wt > 1e-12 else None

        week_v = sum(to_float(pick(r, *VOLUME_KEYS), 0.0) or 0.0 for _d, _i, r in ivl_rows) + sum(day_v.values())
        if vol is None and week_v <= 0:
            continue
        if week_v <= 0:
            if vol > 0:
                out.append((w, None, {"volume": vol, "aht_sec": aht, "_typed": typed}, "week"))
            continue
        scale = 1.0 if vol is None else max(vol, 0.0) / week_v
        for d, ivl, row in ivl_rows:
            v = (to_float(pick(row, *VOLUME_KEYS), 0.0) or 0.0) * scale
            new = {k: x for k, x in row.items() if k != "_shift_in"}
            new.update({"volume": v, "_typed": typed})
            if aht:
                new["aht_sec"] = aht
            out.append((d, ivl, new, "interval"))
        for d, v in day_v.items():
            if v > 0:
                out.append((d, None, {"volume": v * scale, "aht_sec": aht or day_aht(d), "_typed": typed}, "day"))
    return out


def _channel_rows(ctx: Ctx, channel: str) -> list[dict]:
    """This channel's budget rows. Rows the loader tagged with another channel are left
    out; untagged rows (older baselines) count for every channel."""
    return [r for r in ctx.inputs.budget_rows if r.get("_channel") in (None, channel)]


def _budget_hours(ctx: Ctx, dem: Demand, channel: str, kind: str, workdays: frozenset[int],
                  before: tuple[dict, dict, dict]) -> None:
    """The requirement at budget for the Back Office TAT / opening-backlog model only (its
    workload is not sized row by row): budget volume x budget AHT (review RB7-8). Every other
    model sizes its budget as rows, exactly like an upload (_alt_volume_rows, RB10-1).

    A budget week with a volume is sized with the forecast's own workload per contact for
    that channel and week (same occupancy, shrinkage, model and day shape), scaled to the
    budget volume and, where given, the budget AHT. With no forecast that week it is sized
    linearly (volume x AHT / occupancy / (1 - shrinkage)), spread over the working days.
    A budget week with no volume keeps the forecast volume at the budget AHT."""
    hrs0, vol0, aht0 = before
    span_days = set(ctx.span.days)
    f_hours = dem.total_hours
    f_vol = dem.fw_day.get("Forecast", {})
    f_aht = dem.fw_avg.get("Forecast AHT/SUT", {})
    for w, (vol_b, aht_b) in _budget_weeks(ctx, channel).items():
        days = [w + dt.timedelta(days=i) for i in range(7)]
        ch_h = {d: f_hours.get(d, 0.0) - hrs0.get(d, 0.0) for d in days}
        ch_v = {d: f_vol.get(d, 0.0) - vol0.get(d, 0.0) for d in days}

        def ch_aht(d: dt.date) -> float | None:
            a, b = f_aht.get(d, (0.0, 0.0)), aht0.get(d, (0.0, 0.0))
            wt = a[1] - b[1]
            return (a[0] - b[0]) / wt if wt > 1e-12 else None

        week_h = sum(ch_h.values())
        week_v = sum(ch_v.values())
        if vol_b is None:
            for d in days:
                fa = ch_aht(d)
                if d in span_days and ch_h[d] > 0 and fa:
                    dem.add(dem.budget_total_hours, d, ch_h[d] * aht_b / fa)
            continue
        if week_h > 1e-9 and week_v > 1e-9:
            scale = vol_b / week_v
            for d in days:
                if d in span_days and ch_h[d] > 0:
                    fa = ch_aht(d)
                    dem.add(dem.budget_total_hours, d,
                            ch_h[d] * scale * ((aht_b / fa) if (aht_b and fa) else 1.0))
            continue
        s = ctx.settings(w)
        aht = aht_b or default_aht(s, channel)
        if kind == "chat":
            aht /= float(to_float(s.get("chat_concurrency"), 1.5) or 1.5)
        if kind == "ob":
            cr, attempt_sec = _ob_params(s, {})
            aht = cr * aht + (1 - cr) * attempt_sec
        util_key = {"voice": "occupancy_cap_voice", "chat": "util_chat", "ob": "util_ob"}.get(kind, "util_bo")
        util = max(frac(s.get(util_key), 0.85), 0.05)
        hours = vol_b * aht / 3600.0 / util
        for d, h in spread(ctx, w, "week", hours, workdays, by_hours=True).items():
            if d in span_days:
                dem.add(dem.budget_total_hours, d, h / (1 - ctx.shrink(d, channel)))


def _fte_input_demand(ctx: Ctx, dem: Demand) -> None:
    """Billable Hours / FTE Based / FTE Billable Transaction: weekly planner inputs, or
    the billable columns of the volume upload read at each row's own grain (RB-5).

    Uploaded hours and transactions are flows: a week or month row is spread over its
    working days and days are summed. FTE is a level: a row is converted to hours with
    the paid hours of its own period (day: FT hours / working days; week: FT hours;
    month: paid hours of the month; interval: the interval's length), then spread, so
    five daily rows of 10 FTE are 10 FTE for the week, not 50. A typed weekly value
    replaces the upload for that week and is spread evenly over its working days.

    Deflection (multi-channel plans, R4-12): each channel's initiatives remove their
    share of that channel's part of the work. A channel's part in a week is its share of
    the uploaded billable hours / FTE / transactions that week; with no upload for the
    week (typed values only) the channels share the work equally. One channel: all of it.
    """
    workdays = ctx.workdays()
    by_channel: dict[str, dict[dt.date, float]] = {}
    if ctx.ptype == "Billable Hours Based":
        daily = _billable_daily(ctx, ("billable_hours", "hours", "volume"), "flow", by_channel)
    elif ctx.ptype == "FTE Based":
        daily = _billable_daily(ctx, ("billable_fte", "fte", "fte_required"), "fte", by_channel)
    else:
        daily = _billable_daily(ctx, ("billable_txns", "txns", "transactions", "items", "volume"), "flow", by_channel)
    for w in ctx.span.weeks:
        s = ctx.settings(w)
        wk = [w + dt.timedelta(days=i) for i in range(7)]
        shr_ov = ctx.override("fw", "Shrinkage", w)
        # Typed as a percentage, like every other % row in the grid (1 means 1%); the
        # what-if shrinkage dial moves a typed week too (review RB-15).
        if shr_ov is not None:
            shr = min(max(shr_ov / 100.0 + ctx.wf("shrink_delta", w) / 100.0, 0.0), 0.95)
        else:
            shr = ctx.shrink(w)
        training = to_float(ctx.override("fw", "Training", w), 0.0) or 0.0
        data = {d: daily[d] for d in wk if d in daily}
        if ctx.ptype == "Billable Hours Based":
            hours = to_float(ctx.override("fw", "Billable Hours", w), None)
            per_day = spread(ctx, w, "week", hours, workdays) if hours is not None else data
            for d, h in per_day.items():   # a flow: kept per day, summed at any grain
                dem.fw_sum("Billable Hours", d, h)
        elif ctx.ptype == "FTE Based":
            fte = to_float(ctx.override("fw", "Billable FTE Required", w), None)
            per_day = spread(ctx, w, "week", fte * ctx.ft_hours, workdays) if fte is not None else data
            dem.fw_day.setdefault("Billable FTE Required", {})[w] = sum(per_day.values()) / ctx.ft_hours
        else:  # FTE Based Billable Transaction
            txns = to_float(ctx.override("fw", "Billable Txns", w), None)
            per_txn = spread(ctx, w, "week", txns, workdays) if txns is not None else data
            sut = to_float(ctx.override("fw", "AHT/SUT", w), None) or default_aht(s, ctx.channels[0] if ctx.channels else "")
            eff_raw = to_float(ctx.override("fw", "Efficiency", w), 85.0) or 85.0
            eff = min(max(eff_raw / 100.0 if eff_raw > 1.5 else eff_raw, 0.05), 1.5)
            per_day = {d: v * sut / 3600.0 / max(eff, 0.05) for d, v in per_txn.items()}
            for d, v in per_txn.items():
                dem.fw_sum("Billable Txns", d, v)
            dem.fw_day.setdefault("AHT/SUT", {})[w] = sut
            dem.fw_day.setdefault("Efficiency", {})[w] = eff * 100
        mult = ctx.vol_mult(w) * ctx.aht_mult(w)
        extra = training * ctx.ft_hours if ctx.ptype != "Billable Hours Based" else training
        per_day = {d: h * mult for d, h in per_day.items()}
        if ctx.defl_active:
            # Deflection removes its share of the billable work (typed training is kept):
            # each channel's rate applied to that channel's part of the week's work.
            shares = _channel_shares(ctx.channels, by_channel, wk)
            rate = lambda d_: sum(sh * ctx.deflection(d_, c) for c, sh in shares.items())  # noqa: E731
            gross_pd = per_day
            per_day = {d: h * (1.0 - rate(d)) for d, h in gross_pd.items()}
            for d, h in gross_pd.items():
                if ctx.ptype == "FTE Based Billable Transaction":
                    g_ = per_txn.get(d, 0.0) * ctx.vol_mult(w)
                    dem.add(dem.defl_gross, d, g_)
                    dem.add(dem.defl_cut, d, g_ * rate(d))
                else:
                    # Billable hours as typed; FTE Based as total FTE (incl. shrinkage) hours.
                    gross_f = 1.0 / (1 - shr) if ctx.ptype == "FTE Based" else 1.0
                    dem.add(dem.defl_gross, d, h * gross_f)
                    dem.add(dem.defl_cut, d, (h - per_day[d]) * gross_f)
        for d, h in spread(ctx, w, "week", extra, workdays).items():
            per_day[d] = per_day.get(d, 0.0) + h
        dem.fw_day.setdefault("Shrinkage", {})[w] = shr * 100
        if ctx.ptype == "Billable Hours Based":
            # Training on a Billable Hours plan is hours in the week (a flow): kept per day
            # and summed at any grain, like Billable Hours (review RB6-9).
            for d, h in spread(ctx, w, "week", training, workdays).items():
                dem.fw_sum("Training", d, h)
        else:
            dem.fw_day.setdefault("Training", {})[w] = training
        for d, h in per_day.items():
            if not h:
                continue
            dem.add(dem.prod_hours, d, h)
            dem.add(dem.total_hours, d, h / (1 - shr))


def _channel_shares(channels: list[str], by_channel: dict[str, dict[dt.date, float]],
                    days: list[dt.date]) -> dict[str, float]:
    """Each channel's share of a week's billable work: its share of the uploaded work in
    ``days``, else an equal split (also when nothing was uploaded for the week)."""
    if len(channels) == 1:
        return {channels[0]: 1.0}
    tot = {c: sum(max(by_channel.get(c, {}).get(d, 0.0), 0.0) for d in days) for c in channels}
    total = sum(tot.values())
    if total <= 0:
        return {c: 1.0 / len(channels) for c in channels}
    return {c: v / total for c, v in tot.items()}


def _billable_daily(ctx: Ctx, names: tuple[str, ...], kind: str,
                    by_channel: dict[str, dict[dt.date, float]] | None = None) -> dict[dt.date, float]:
    """Billable column of the forecast upload as a per-day series at each row's grain.
    ``kind`` "flow" (hours, transactions: spread and summed) or "fte" (a level: FTE x
    paid hours of the row's period, returned as hours). ``by_channel`` (optional)
    receives the same series per channel. The first of ``names`` is the billable column itself;
    the others stand in for it only on days no row gives it."""
    out: dict[dt.date, float] = {}
    for channel in ctx.channels:
        workdays = ctx.workdays(channel)
        _g, rows = _rows_by_grain(_ts_rows(ctx, channel, "forecast"), ctx.shift)
        finer, finer_own = _finer_days(rows, *names), _finer_days(rows, names[0])
        own_days = {x for d, _i, row, g in rows if to_float(pick(row, names[0])) is not None for x in _row_days(d, g)}
        spacing = interval_spacing(rows) if kind == "fte" else {}
        for d, _ivl, row, grain in rows:
            v = to_float(pick(row, *names))
            if v is None:
                continue
            start = _period_start(d, grain)
            if kind == "fte":
                if grain == "interval":
                    v *= interval_length(ctx, start, spacing) / 60.0  # the row's own spacing (RB8-1)
                elif grain == "day":
                    v *= ctx.day_hours(start)
                elif grain == "week":
                    v *= ctx.ft_hours
                else:
                    v *= ctx.month_paid_hours([start.replace(day=i + 1) for i in range(days_in_month(start))])
            own = to_float(pick(row, names[0])) is not None
            per_day = spread(ctx, start, "day" if grain == "interval" else grain, v, workdays)
            for day, x in _own_days(row, grain, finer_own if own else finer, per_day).items():
                if not own and day in own_days:
                    continue
                out[day] = out.get(day, 0.0) + x
                if by_channel is not None:
                    mine = by_channel.setdefault(channel, {})
                    mine[day] = mine.get(day, 0.0) + x
    return out


def _fte_demand(ctx: Ctx, dem: Demand) -> None:
    """FTE Demand Based: the forecasting team shares FTE demand at any grain.

    Each row carries productive FTE and/or total FTE (incl. shrinkage); the
    missing one is derived with the planned shrinkage for that date. Values
    are converted to hours with the paid hours of the row's grain, then spread
    to days, so the plan can be viewed at the input grain or any coarser one.
    """
    rows = ctx.inputs.demand_rows
    # Handling time scales the workload behind the FTE (FTE = items x time per item),
    # so an AHT/SUT what-if moves the FTE demand in proportion (per day, active window only).
    mult = lambda d_: ctx.vol_mult(d_) * ctx.aht_mult(d_)  # noqa: E731
    # Each channel's upload is read at its own grain, row by row (RB8-6: a blended plan with
    # Voice by interval and Back Office by week used the first row's grain for every row), and
    # interval rows at their own spacing (RB8-1).
    by_channel: dict[str, list[dict]] = {}
    for row in rows:
        by_channel.setdefault(canon_channel(pick(row, "channel") or ctx.channels[0]), []).append(row)
    parsed: list[tuple[dt.date, str | None, dict, str, dict[dt.date, int], dict[str, set[dt.date]]]] = []
    grains: set[str] = set()
    for channel_name, group in by_channel.items():
        _g, prow = _rows_by_grain(group, ctx.shift)
        odd: dict[dt.date, int] = {}
        spacing = interval_spacing(prow, odd)
        _note_spacing(ctx, dem, channel_name, spacing, odd)
        grains.update(p[3] for p in prow)
        finer = _finer_days(prow, *PROD_FTE_KEYS, *TOTAL_FTE_KEYS)
        parsed.extend((d, ivl, row, g, spacing, finer) for d, ivl, row, g in prow)
    dem.grain_in = next((g for g in GRAIN_ORDER if g in grains), dem.grain_in)
    span_days = set(ctx.span.days)
    for d, ivl, row, grain, spacing, finer in parsed:
        start = _period_start(d, grain)
        channel = canon_channel(pick(row, "channel") or ctx.channels[0])
        shr = ctx.shrink(start, channel)
        prod = to_float(pick(row, *PROD_FTE_KEYS))
        total = to_float(pick(row, *TOTAL_FTE_KEYS))
        if row.get("_shrink_source") != "file":
            # Only one figure came from the forecasting team: derive the other
            # with this plan's (effective-dated) shrinkage from Settings.
            if row.get("_given") == "total":
                prod = None
            elif row.get("_given") == "productive":
                total = None
        if prod is None and total is None:
            continue
        derived = "prod" if prod is None else ("total" if total is None else None)
        if prod is None:
            prod = total * (1 - shr)
        if total is None:
            total = prod / (1 - shr)
        # Deflection removes its share of the FTE demand (productive and total alike).
        keep = (lambda _d: 1.0 - ctx.deflection(_d, channel)) if channel in ctx.defl_channels else None  # noqa: E731
        gross_total = total
        if grain == "interval":
            k0 = keep(start) if keep else 1.0
            gross_total = total * mult(start)
            prod, total = prod * mult(start) * k0, total * mult(start) * k0
            factor = interval_length(ctx, start, spacing) / 60.0
            if ivl and start in span_days:
                slot = dem.interval.setdefault(start, {}).setdefault(ivl, {})
                slot["Productive FTE Demand (#)"] = slot.get("Productive FTE Demand (#)", 0.0) + prod
                slot["Total FTE Demand (#)"] = slot.get("Total FTE Demand (#)", 0.0) + total
                slot["FTE Required (#)"] = slot.get("FTE Required (#)", 0.0) + total
                slot["Planned Shrinkage %"] = shr * 100
                if ctx.defl_active:
                    slot["Deflected FTE Demand (#)"] = slot.get("Deflected FTE Demand (#)", 0.0) + gross_total - total
                # This channel's own levels and length, so a coarser channel's row is shown in every
                # slot of a finer grid it covers (RB10-5).
                lv = slot.setdefault("_levels", {}).setdefault(channel, {"minutes": interval_length(ctx, start, spacing)})
                for row_, v_ in (("Productive FTE Demand (#)", prod), ("Total FTE Demand (#)", total),
                                 ("FTE Required (#)", total), ("Deflected FTE Demand (#)", gross_total - total)):
                    lv[row_] = lv.get(row_, 0.0) + v_
            g = "day"
        elif grain == "day":
            factor = ctx.day_hours(start)
            g = "day"
        elif grain == "week":
            factor = ctx.ft_hours
            g = "week"
        else:
            # Monthly FTE x paid hours of the whole month (see Ctx.paid_hours).
            factor = ctx.month_paid_hours([start.replace(day=i + 1) for i in range(days_in_month(start))])
            g = "month"
        workdays = ctx.workdays(channel)
        m = (lambda _d: 1.0) if grain == "interval" else mult  # noqa: E731  (interval: applied above)
        if keep is not None and grain != "interval":
            m = lambda _d: mult(_d) * keep(_d)  # noqa: E731
        prod_days = _own_days(row, grain, finer, spread(ctx, start, g, prod * factor, workdays))
        total_days = _own_days(row, grain, finer, spread(ctx, start, g, total * factor, workdays))
        if g == "month" and derived:
            # The figure the team did not give is derived day by day with that day's
            # shrinkage, not the 1st's (RB6-1).
            if derived == "total":
                total_days = {d_: h / (1 - ctx.shrink(d_, channel)) for d_, h in prod_days.items()}
            else:
                prod_days = {d_: h * (1 - ctx.shrink(d_, channel)) for d_, h in total_days.items()}
        for day, h in prod_days.items():
            if day in span_days:
                dem.add(dem.prod_hours, day, h * m(day))
        for day, h in total_days.items():
            if day in span_days:
                dem.add(dem.total_hours, day, h * m(day))
        if ctx.defl_active:
            # Gross total FTE demand as hours (what-if dials included) and the part removed.
            gm = (lambda _d: 1.0) if grain == "interval" else mult  # noqa: E731
            gross_days = total_days if grain != "interval" else {start: gross_total * factor}
            for day, h in gross_days.items():
                if day in span_days:
                    gross = h * gm(day)
                    dem.add(dem.defl_gross, day, gross)
                    dem.add(dem.defl_cut, day, gross - total_days[day] * m(day))
    _apply_fte_delta(ctx, dem)
    # Budget requirement from the budget dataset (headcount) is handled in supply/bva.


def _apply_fte_delta(ctx: Ctx, dem: Demand) -> None:
    """What-if: add (or remove) a flat number of FTE to the demand in every period.

    The delta is total FTE (including shrinkage). It is added as paid hours on each
    working day, so it shows as the same +/- FTE at day, week and month grain; the day's
    intervals are scaled by the same share, so they still add up to the day."""
    delta = to_float(ctx.whatif.get("fte_delta"), 0.0) or 0.0
    if not delta:
        return
    workdays = ctx.workdays(ctx.channels[0] if ctx.channels else None)
    for d in ctx.span.days:
        if not ctx.is_workday(d, workdays) or not ctx.whatif_on(d):
            continue
        hours = delta * ctx.day_hours(d)
        shr = ctx.shrink(d)
        before = dem.total_hours.get(d, 0.0), dem.prod_hours.get(d, 0.0)
        dem.total_hours[d] = max(before[0] + hours, 0.0)
        dem.prod_hours[d] = max(before[1] + hours * (1 - shr), 0.0)
        total, prod = (now / was if was > 0 else 1.0 for now, was in zip((dem.total_hours[d], dem.prod_hours[d]), before))
        for slot in dem.interval.get(d, {}).values():
            for levels in (slot, *(slot.get("_levels") or {}).values()):
                for metric, share in (("Total FTE Demand (#)", total), ("FTE Required (#)", total), ("Productive FTE Demand (#)", prod)):
                    if metric in levels:
                        levels[metric] *= share


def build_demand(ctx: Ctx) -> Demand:
    dem = Demand()
    if ctx.ptype == "Volume Based":
        _volume_demand(ctx, dem)
    elif ctx.ptype == "FTE Demand Based":
        _fte_demand(ctx, dem)
    else:
        _fte_input_demand(ctx, dem)
    return dem


# ---------------------------------------------------------------------------
# Supply
# ---------------------------------------------------------------------------

@dataclass
class Supply:
    production: dict[dt.date, float] = field(default_factory=dict)    # FTE in production (after attrition)
    leaver_warnings: list[str] = field(default_factory=list)          # typed leavers above headcount (RC11-5)
    nesting: dict[dt.date, float] = field(default_factory=dict)       # FTE in nesting (headcount)
    nesting_eff: dict[dt.date, float] = field(default_factory=dict)   # productivity-weighted nesting FTE
    sda_loss: dict[dt.date, float] = field(default_factory=dict)      # FTE lost to the SDA (phase 2) ramp-up
    training: dict[dt.date, float] = field(default_factory=dict)
    actual_hc: dict[dt.date, float] = field(default_factory=dict)     # roster agents in production (past)
    tl_count: dict[dt.date, float] = field(default_factory=dict)
    support_count: dict[dt.date, float] = field(default_factory=dict)  # trainers, QA, WFM... (RB11-3)
    sme: dict[dt.date, float] = field(default_factory=dict)
    leavers: dict[dt.date, float] = field(default_factory=dict)       # actual (roster)
    planned_leavers: dict[dt.date, float] = field(default_factory=dict)
    planned_attr_pct: dict[dt.date, float] = field(default_factory=dict)  # by week
    tenure_on: bool = False                                            # tenure-band attrition in use
    leavers_by_band: dict[str, dict[dt.date, float]] = field(default_factory=dict)  # band label -> Monday -> FTE
    hc_no_attr: dict[dt.date, float] = field(default_factory=dict)    # production + nesting before any planned attrition
    production_natural: dict[dt.date, float] = field(default_factory=dict)  # production before tactical HC overrides
    events: dict[str, dict[dt.date, float]] = field(default_factory=dict)  # train/nest start/end, nh


# People starting training (roster new hires and class starts): priced at the cost per hire.
HIRES_EVENT = "_hires"


class Survival(dict):
    """Day (or Monday) -> share of a cohort still there, 0 after a 100 % week.

    ``parts[d]`` = (product of the weekly factors that are not 0, number of 100 % weeks) up to
    ``d``. A cohort that joins production after a 100 % week is not wiped out with the people
    who left in it (review RB12-10): ``survival_between`` divides products and compares the
    counts, where a plain ratio of cumulative products was 0/0."""

    def __init__(self):
        super().__init__()
        self.parts: dict[dt.date, tuple[float, int]] = {}

    def put(self, d: dt.date, parts: tuple[float, int]) -> None:
        self.parts[d] = parts
        self[d] = 0.0 if parts[1] else parts[0]


def survival_step(parts: tuple[float, int], factor: float) -> tuple[float, int]:
    """Apply one week's factor (1 - attrition rate)."""
    p, z = parts
    return (p, z + 1) if factor <= 1e-12 else (p * factor, z)


def survival_between(start: tuple[float, int] | None, end: tuple[float, int] | None) -> float:
    """Share of the people there at ``start`` still there at ``end`` (``start`` None: since
    the beginning). 0 when a 100 % week falls between the two."""
    if end is None:
        return 1.0 if start is None else 0.0 if start[1] else 1.0
    if start is None:
        return 0.0 if end[1] else end[0]
    if end[1] > start[1]:
        return 0.0
    return end[0] / start[0] if start[0] > 0 else 0.0


def class_throughput(s: dict, has_nesting: bool) -> tuple[float, float]:
    """(training pass rate, nesting retention) as fractions for a class starting under
    settings ``s``. Throughput covers ALL losses before production; attrition (flat or
    by tenure band) applies from the production start. Shared by the engine and the
    hiring solver so the two can never disagree."""
    tp_train = min(max((to_float(s.get("throughput_train_pct"), 100.0) or 100.0) / 100.0, 0.0), 1.0)
    tp_nest = min(max((to_float(s.get("throughput_nest_pct"), 100.0) or 100.0) / 100.0, 0.0), 1.0)
    return tp_train, (tp_nest if has_nesting else 1.0)


_TEAM_FIELDS = ("biz_area", "sub_biz_area", "lob", "site")
_CHANNEL_KEYS = {name_key(c) for c in ("Voice", "Chat", "Back Office", "Outbound", "Blended")}


def _role(row: dict) -> str:
    return str(pick(row, "role", "position", "job_role") or "agent").strip().lower()


def _agent_leaver(cls: str, term: dt.date, prod_s: dt.date | None) -> bool:
    """A termination counted in Actual Attrition: an agent or SME who left on or after the
    production start (RB12-2)."""
    return role_rules.is_agent(cls) and not (prod_s and term < prod_s)


def role_class_of(ctx: Ctx, row: dict) -> str:
    """agent | sme | team_leader | support, by whole words and the tenant's Role mapping
    (calc.roles, RB11-3)."""
    if ctx._role_class is None:
        ctx._role_class = role_rules.classifier_at(ctx.settings, ctx.span.days[0], ctx.today)
    return ctx._role_class(_role(row))


def _fte_weight(ctx: Ctx, row: dict, emp_type: Any = None) -> float:
    hours = to_float(pick(row, "ftpt_hours", "weekly_hours", "hours"))
    if hours is not None:
        # A typed 0 (a zero-hours contract, or someone not scheduled) is 0 FTE, not a
        # full-timer; a blank falls back to FT / PT below (review round 5).
        return min(max(hours, 0.0) / ctx.ft_hours, 1.5)
    # The first value that reads as FT or PT, by whole words (RB11-4: "Permanent" or
    # "Probation" started with "p" and halved the agent). Not recognised: full-time.
    values = (emp_type,) if emp_type is not None else (pick(row, "ftpt_status"), pick(row, "ft_pt"), pick(row, "emp_type"))
    for v in values:
        c = role_rules.ftpt_class(v)
        if c is not None:
            return ctx.pt_hours / ctx.ft_hours if c == "pt" else 1.0
    return 1.0


def _curve_value(curve: Any, idx: int, default: float) -> float | None:
    if isinstance(curve, list) and curve:
        return to_float(curve[min(idx, len(curve) - 1)], default)
    return None


def _ramp_productivity(ctx: Ctx, d: dt.date, phase_start: dt.date, phase: str) -> float:
    """Share of a full-time-equivalent's output an agent gives in a ramp-up week.

    Settings hold, per week of the phase, a productivity % (of the agent's own
    FT or PT hours: the caller has already applied the FT/PT weighting) and an
    AHT uplift %. Handling each item slower is the same as producing less, so
    output = productivity / (1 + uplift). Nesting with no weekly values set
    counts at 50%; SDA with none set counts at 100%.
    """
    s = ctx.settings(d)
    idx = max((d - phase_start).days // 7, 0)
    prod = _curve_value(s.get(f"{phase}_productivity_pct"), idx, 100.0)
    if prod is None:
        prod = 50.0 if phase == "nesting" else 100.0
    uplift = _curve_value(s.get(f"{phase}_aht_uplift_pct"), idx, 0.0) or 0.0
    eff = (prod / 100.0) / max(1.0 + uplift / 100.0, 0.01)
    return min(max(eff, 0.0), 1.0)


def _nesting_productivity(ctx: Ctx, d: dt.date, nest_start: dt.date) -> float:
    return _ramp_productivity(ctx, d, nest_start, "nesting")


def _sda_loss(ctx: Ctx, d: dt.date, prod_start: dt.date | None) -> float:
    """Fraction of output still missing in the SDA weeks after production starts."""
    if prod_start is None or d < prod_start:
        return 0.0
    weeks = to_float(ctx.settings(prod_start).get("sda_weeks"), 0.0) or 0.0
    if weeks <= 0 or d >= prod_start + dt.timedelta(weeks=weeks):
        return 0.0
    return 1.0 - _ramp_productivity(ctx, d, prod_start, "sda")


def _event(sup: Supply, name: str, d: dt.date | None, n: float) -> None:
    if d is None:
        return
    bucket = sup.events.setdefault(name, {})
    bucket[d] = bucket.get(d, 0.0) + n


def _recorded_training_pass(joined: float, dropouts: float, tp_train: float, training_over: bool) -> float:
    """Share of the people still in a class (joined - early drop-outs) who finish training,
    once HR results are recorded (review RB7-7). Early drop-outs are the training losses so
    far: they REPLACE the expected training loss (joined x (1 - training throughput)) rather
    than add to it. 20 joined, 5 dropped, 80 % throughput: the expected 4 losses are already
    exceeded, so all 15 graduate; 2 dropped: 2 more are still expected, 16 graduate. Once
    training is over, the people who stayed are the graduates."""
    stayed = joined - dropouts
    if stayed <= 0:
        return tp_train
    if training_over:
        return 1.0
    still_expected = max(joined * (1.0 - tp_train) - dropouts, 0.0)
    return max(stayed - still_expected, 0.0) / stayed


def _class_dates(ctx: Ctx, c: dict):
    """(training start, training end, nesting start, nesting end, production start) for a
    class: domain.class_dates with the Settings nesting weeks as the default."""
    from ..domain import class_dates

    tr_s = to_date(c.get("training_start"))
    if tr_s is None:
        return None
    return class_dates(c, to_float(ctx.settings(tr_s).get("nesting_weeks"), 0.0) or 0.0)


class AttritionModel:
    """Planned attrition rates for future weeks.

    Flat (the default): one weekly % per week from, in priority order, the plan's
    "Planned Attrition %" (typed per week), the settings "planned_attrition_annual_pct"
    (annualised, ÷ 52) or the recent average of the uploaded attrition history.

    Tenure bands (when Settings › Tenure attrition has rates for the week): each cohort
    leaves at the rate of the band its tenure falls in that week; a week the planner
    typed a "Planned Attrition %" for still uses that flat figure. The what-if
    attrition dial adds its points to every band.
    """

    def __init__(self, ctx: "Ctx", typed_rates: dict[dt.date, float] | None = None):
        self.ctx = ctx
        # Weekly % derived from a typed "Planned Attrition HC (#)" (leavers ÷ headcount
        # before that week's attrition), filled in by build_supply (review RB-1).
        self.typed_rates = dict(typed_rates or {})
        self.hist_default = history_attrition_weekly(ctx.inputs.attrition_weekly)
        self._bands: dict[dt.date, list[Band]] = {}
        self._curves: dict[dt.date | None, dict[dt.date, float]] = {}
        self.today = ctx.today
        self.tenure_on = any(self.bands(w) for w in ctx.span.weeks)

    def bands(self, w: dt.date) -> list[Band]:
        w = self.ctx.week(w)
        if w not in self._bands:
            self._bands[w] = parse_bands(self.ctx.settings(w).get(TENURE_KEY))
        return self._bands[w]

    def _base_flat(self, w: dt.date) -> float:
        annual = to_float(self.ctx.settings(w).get("planned_attrition_annual_pct"))
        return annual / 52.0 if annual is not None else (self.hist_default or 0.0)

    def typed(self, w: dt.date) -> bool:
        """The planner typed this week's attrition (a % or a number of leavers)."""
        return self.ctx.override("attr", "Planned Attrition %", w) is not None or self.ctx.week(w) in self.typed_rates

    def flat_rate(self, w: dt.date) -> float:
        ov = self.ctx.override("attr", "Planned Attrition %", w)
        if ov is None and self.ctx.week(w) in self.typed_rates:
            ov = self.typed_rates[self.ctx.week(w)]
        pct = ov if ov is not None else self._base_flat(w)
        return max(pct + self.ctx.wf("attr_delta", w), 0.0)

    def rate(self, w: dt.date, hire: dt.date | None) -> float:
        """Weekly % leaving in week ``w`` for a cohort hired in the week of ``hire``
        (None = tenure unknown, treated as the longest-serving band)."""
        if self.typed(w) or not self.bands(w):
            return self.flat_rate(w)
        b = band_for(self.bands(w), self.tenure_week(w, hire))
        return max((b.weekly_pct if b else 0.0) + self.ctx.wf("attr_delta", w), 0.0)

    def tenure_week(self, w: dt.date, hire: dt.date | None) -> float:
        return 10.0 ** 6 if hire is None else (self.ctx.week(w) - self.ctx.week(hire)).days / 7.0

    def label_for(self, w: dt.date, hire: dt.date | None) -> str:
        if self.typed(w) or not self.bands(w):
            return "Flat rate"
        b = band_for(self.bands(w), self.tenure_week(w, hire))
        return b.label if b else "Flat rate"

    def survival(self, hire: dt.date | None) -> "Survival":
        """Share of a cohort still there in each week (keyed by its first day).

        Attrition is applied on each Monday after today (the current week is never
        eroded) and after the cohort's hire week: week k of tenure (k = 1, 2, …) uses the
        band containing k weeks, so with 0–3 months at 3%/week a class keeps 0.97^13 of
        its people after 13 weeks.
        """
        hm = self.ctx.week(hire) if hire else None
        if hm in self._curves:
            return self._curves[hm]
        span = self.ctx.span
        curve = Survival()
        f = (1.0, 0)
        m = self.ctx.week(self.today) + dt.timedelta(weeks=1)
        last = span.weeks[-1] if span.weeks else m
        while m <= last:
            if hm is None or m > hm:
                f = survival_step(f, max(1.0 - self.rate(m, hm) / 100.0, 0.0))
            curve.put(m, f)
            m += dt.timedelta(weeks=1)
        self._curves[hm] = curve
        return curve


# Set by the equivalence test to run the original per-agent, per-day roster loop.
USE_REFERENCE_ROSTER_LOOP = False


class _DayBuckets:
    """Per-day accumulators as lists (index = day of the plan) that become the Supply
    dicts afterwards. ``acc[i] += v`` is exactly ``bucket[d] = bucket.get(d, 0.0) + v``
    (0.0 + v == v), and rows are still added in roster order, so every day's total is the
    same float as the dict version's (review RC-3)."""

    __slots__ = ("vals", "seen")

    def __init__(self, n: int):
        self.vals = [0.0] * n
        self.seen = bytearray(n)

    def into(self, bucket: dict[dt.date, float], days: list[dt.date]) -> None:
        vals, seen = self.vals, self.seen
        for i, d in enumerate(days):
            if seen[i]:
                bucket[d] = bucket.get(d, 0.0) + vals[i] if d in bucket else vals[i]


def _in_plan(ctx: "Ctx", row: dict, changed: list[str], prefix: str = "") -> bool:
    """Is the row's team (or, with ``prefix``, its old team) this plan's? Only the fields the move
    changed are compared; a blank one, or a LOB that is not a channel name, says nothing."""
    plan = ctx.plan
    for f in changed:
        value = name_key(row.get(prefix + f))
        if f == "lob":
            wanted = {name_key(canon_channel(c)) for c in ctx.channels}
            value = name_key(canon_channel(value)) if value else ""
            if value not in _CHANNEL_KEYS:
                continue
        else:
            wanted = {name_key(plan.get({"biz_area": "business_area", "sub_biz_area": "sub_business_area"}.get(f, f)))}
        if value and wanted != {""} and value not in wanted:
            return False
    return True


def _roster_periods(ctx: "Ctx", roster: list[dict]) -> list[tuple[dict, dt.date | None, dt.date | None]]:
    """Each roster row with the days it holds for (from, until; None: no limit), spec 0006.

    A temporary transfer or promotion keeps the old team or role in ``old_*``. From the effective
    date to the day before the return or stop date the new one holds; on every other day the old
    one, so the agent is back from the return date. Days spent in a team outside this plan are
    left out (when neither or both teams are this plan's, the agent is counted throughout)."""
    out: list[tuple[dict, dt.date | None, dt.date | None]] = []
    for row in roster:
        moved_team = any(row.get("old_" + f) for f in _TEAM_FIELDS)
        old_role = str(row.get("old_role") or "").strip()
        if not moved_team and not old_role:
            out.append((row, None, None))
            continue
        away, back = to_date(row.get("transfer_date")), to_date(row.get("transfer_return_date"))
        up, down = to_date(row.get("promotion_date")), to_date(row.get("promotion_stop_date"))
        moved_team, old_role = moved_team and away is not None, old_role if up else ""
        changed = [f for f in _TEAM_FIELDS if name_key(row.get("old_" + f)) != name_key(row.get(f))]
        here_new, here_old = _in_plan(ctx, row, changed), _in_plan(ctx, row, changed, "old_")
        if here_new == here_old:
            here_new = here_old = True
        old_class = {f: row.get("old_" + f) for f in ("class_ref", "training_start")
                     if (row.get("old_" + f) or "") != (row.get(f) or "")}
        cuts = sorted({d for d in ((away, back) if moved_team else ()) + ((up, down) if old_role else ()) if d})
        for a, b in zip([None, *cuts], [*cuts, None]):
            at = a or dt.date.min
            is_away = moved_team and away <= at and not (back and at >= back)
            if moved_team and not (here_new if is_away else here_old):
                continue
            part = dict(row)
            if moved_team and not is_away:
                part.update(old_class)
            if old_role and not (up <= at and not (down and at >= down)):
                part["role"] = old_role
            out.append((part, a, b))
    return out


def _roster_agent(ctx: "Ctx", sup: "Supply", row: dict, class_by_ref: dict, since: dt.date | None, until: dt.date | None) -> tuple:
    """One roster row as both supply loops read it; its leaver and hire events are booked in the
    days it holds for (``since`` to the day before ``until``, _roster_periods)."""
    weight = _fte_weight(ctx, row)
    status = str(pick(row, "current_status", "work_status", "status") or "").strip().lower()
    term = to_date(pick(row, "terminate_date", "termination_date", "exit_date"))
    loa = to_date(pick(row, "loa_date"))
    back = to_date(pick(row, "back_from_loa_date"))
    phases = tuple(to_date(pick(row, k)) for k in ("training_start", "training_end", "nesting_start", "nesting_end", "production_start"))
    # Agents linked to a new-hire class take any dates the roster row lacks
    # from that class, so they ramp up through training and nesting.
    cls = class_by_ref.get(str(pick(row, "class_ref", "class_reference") or "").strip().lower())
    if cls and not (phases[0] or phases[2] or phases[4]):
        phases = _class_dates(ctx, cls) or phases
        if phases[3] is None:       # a class with no nesting: its people train until production
            phases = (*phases[:2], None, None, phases[4])
    tr_s, tr_e, ne_s, ne_e, prod_s = phases
    # Days between two phases count as the ramp-up, like the class's own (owner decision; they
    # counted as full supply): after training as nesting, and until production as the last phase.
    ne_from = min(ne_s, tr_e + dt.timedelta(days=1)) if (ne_s and tr_s and tr_e) else ne_s
    if prod_s and ne_s:
        ne_e = None
    elif prod_s:
        tr_e = None
    cls = role_class_of(ctx, row)
    # Actual attrition and new hires count production staff only (RB12-2): team leaders and
    # support are not in the headcount it is divided by, and a leaver who left before the
    # production start is a training loss, not attrition (decision: as Planned Attrition %).
    # The terminate date is the first day not worked, so a leaver belongs to the days before it:
    # one who leaves on the date of a move left the team they were in until then.
    if term and not (since and term <= since) and not (until and term > until) and _agent_leaver(cls, term, prod_s) and ctx.span.days[0] <= term <= ctx.span.days[-1]:
        sup.leavers[term] = sup.leavers.get(term, 0.0) + weight
    if tr_s and not (since and tr_s < since) and not (until and tr_s >= until) and role_rules.is_agent(cls):
        _event(sup, "Actual New Hire HC (#)", tr_s, 1)
        _event(sup, HIRES_EVENT, tr_s, 1)
    inactive = any(k in status for k in ("terminated", "resigned", "exited", "inactive")) and not term
    return (weight, term, loa, back, tr_s, tr_e, ne_s, ne_from, ne_e, prod_s, cls == role_rules.TEAM_LEADER, cls == role_rules.SME,
            cls == role_rules.SUPPORT, inactive)


def _roster_flat(ctx: "Ctx", sup: "Supply", roster: list[dict], class_by_ref: dict, survival: "Survival",
                 pre_plan: "Survival | None" = None) -> None:
    """The plan roster's contribution to supply with flat attrition (tenure bands off):
    the same rules as the reference loop in _build_supply, with every per-agent constant
    (phase boundaries, SDA window, attrition base) worked out once per agent instead of on
    every day, and days addressed by index. ~5x faster on a 5,000-agent, 156-week plan;
    the equivalence test checks the results are identical."""
    import bisect

    days = ctx.span.days
    n = len(days)
    today = ctx.today
    surv = [survival[d] for d in days]
    surv_parts = [survival.parts[d] for d in days]
    b_tl, b_sme, b_train, b_nest, b_nest_eff, b_hc0, b_act, b_prod, b_sda, b_support = (_DayBuckets(n) for _ in range(10))
    today_r = bisect.bisect_right(days, today)          # i < today_r  <=>  d <= today

    def lo(x: dt.date | None) -> int:                   # i >= lo(x)  <=>  d >= x
        return bisect.bisect_left(days, x) if x is not None else 0

    def hi(x: dt.date) -> int:                          # i < hi(x)   <=>  d <= x
        return bisect.bisect_right(days, x)

    groups: dict[tuple, int] = {}
    for row, since, until in _roster_periods(ctx, roster):
        (weight, term, loa, back, tr_s, tr_e, ne_s, ne_from, ne_e, prod_s,
         is_tl, is_sme, is_support, inactive_status) = _roster_agent(ctx, sup, row, class_by_ref, since, until)
        if inactive_status or not n:
            continue
        # Survival when the agent's production starts (the plan's or the pre-plan days').
        flat_base = (survival.parts.get(prod_s) or (pre_plan.parts.get(prod_s) if pre_plan is not None else None)) \
            if prod_s else None
        first_day = tr_s or ne_s or prod_s
        start = max(lo(first_day), lo(since))
        stop = min(lo(term) if term else n, lo(until) if until else n)      # d >= term is excluded
        loa_a = lo(loa) if loa else n
        loa_b = lo(back) if (loa and back is not None) else n
        tr_a = lo(tr_s) if tr_s else n
        tr_b = hi(tr_e) if tr_e is not None else n
        ne_a = lo(ne_from) if ne_from else n
        ne_b = hi(ne_e) if ne_e is not None else n
        pr_a = lo(prod_s) if prod_s else n
        sda_a = sda_b = 0
        if prod_s:
            weeks = to_float(ctx.settings(prod_s).get("sda_weeks"), 0.0) or 0.0
            if weeks > 0:
                sda_a, sda_b = pr_a, lo(prod_s + dt.timedelta(weeks=weeks))
        # Agents with the same phase boundaries, weight and role give exactly the same days:
        # they are added once with their count (performance pass: a 1,000-agent roster is
        # mostly a few dozen such groups).
        key = (start, stop, loa_a, loa_b, is_tl, is_sme, is_support, weight, tr_a, tr_b, ne_a, ne_b, ne_s, pr_a, prod_s,
               flat_base, sda_a, sda_b)
        groups[key] = groups.get(key, 0) + 1
    for (start, stop, loa_a, loa_b, is_tl, is_sme, is_support, weight, tr_a, tr_b, ne_a, ne_b, ne_s, pr_a, prod_s,
         flat_base, sda_a, sda_b), count in groups.items():
        heads = float(count)          # agents in the group (TL count)
        wsum = weight * count         # their FTE
        for i in range(start, stop):
            if loa_a <= i < loa_b:
                continue
            if is_tl:
                b_tl.vals[i] += heads
                b_tl.seen[i] = 1
                continue
            if is_support:                # trainers, QA, WFM...: counted, not production supply
                b_support.vals[i] += heads
                b_support.seen[i] = 1
                continue
            if is_sme:
                b_sme.vals[i] += wsum
                b_sme.seen[i] = 1
            if tr_a <= i < tr_b and i < ne_a and i < pr_a:
                b_train.vals[i] += wsum * 1.0
                b_train.seen[i] = 1
                continue
            if ne_a <= i < ne_b and not i >= pr_a:
                b_nest.vals[i] += wsum * 1.0
                b_nest.seen[i] = 1
                b_nest_eff.vals[i] += wsum * 1.0 * _nesting_productivity(ctx, days[i], ne_s)
                b_nest_eff.seen[i] = 1
                b_hc0.vals[i] += wsum
                b_hc0.seen[i] = 1
                continue
            if i < today_r:
                b_act.vals[i] += wsum
                b_act.seen[i] = 1
            if flat_base:
                k = survival_between(flat_base, surv_parts[i]) if i >= pr_a else 1.0
            else:
                k = surv[i]
            b_prod.vals[i] += wsum * k
            b_prod.seen[i] = 1
            b_hc0.vals[i] += wsum
            b_hc0.seen[i] = 1
            if sda_a <= i < sda_b:
                loss = 1.0 - _ramp_productivity(ctx, days[i], prod_s, "sda")
                if loss:
                    b_sda.vals[i] += wsum * k * loss
                    b_sda.seen[i] = 1
    for acc, bucket in ((b_tl, sup.tl_count), (b_support, sup.support_count), (b_sme, sup.sme), (b_train, sup.training), (b_nest, sup.nesting),
                        (b_nest_eff, sup.nesting_eff), (b_hc0, sup.hc_no_attr), (b_act, sup.actual_hc),
                        (b_prod, sup.production), (b_sda, sup.sda_loss)):
        acc.into(bucket, days)


def build_supply(ctx: Ctx) -> Supply:
    """Supply, with typed "Planned Attrition HC (#)" leavers driving it (review RB-1).

    A typed number of leavers for a future week (with no typed %) becomes that week's
    rate = leavers ÷ headcount in production just before the week's attrition. Weeks are
    resolved in date order, each with the headcount that the earlier weeks' leavers left.
    """
    typed = {}
    for w in ctx.span.weeks:
        v = ctx.override("attr", "Planned Attrition HC (#)", w)
        if v is not None and w > ctx.today and ctx.override("attr", "Planned Attrition %", w) is None:
            typed[w] = max(v, 0.0)
    rates: dict[dt.date, float] = {}
    capped: list[tuple[dt.date, float, float]] = []
    sup = _build_supply(ctx, rates)
    for w in sorted(typed):
        before = sup.production.get(w - dt.timedelta(days=1), 0.0)
        if w == ctx.span.days[0]:   # the plan's first day: undo this Monday's attrition
            r0 = sup.planned_attr_pct.get(w, 0.0) / 100.0
            before = sup.production.get(w, 0.0) / (1 - r0) if r0 < 1 else 0.0
        rates[w] = min(typed[w] / before * 100.0, 100.0) if before > 1e-9 else 0.0
        if typed[w] > before + 0.005 or (typed[w] > 0 and typed[w] >= before - 0.005):
            # Saved as typed, applied up to the headcount, and said (RC11-5, decision: save and
            # warn): the grid showed a different number than typed, without a word.
            capped.append((w, typed[w], max(before, 0.0)))
        sup = _build_supply(ctx, rates)
    sup.leaver_warnings = [
        (f"Planned Attrition HC (#) for the week of {w.isoformat()}: {t:g} leavers typed, but only "
         f"{b:.1f} people are in production then, so {b:.1f} are applied." if t > b + 0.005 else
         f"Planned Attrition HC (#) for the week of {w.isoformat()}: all {b:.1f} people in production then leave.")
        + " People who reach production later (classes, joiners) and a typed Tactical HC are not affected."
        for w, t, b in capped]
    return sup


def _build_supply(ctx: Ctx, typed_rates: dict[dt.date, float]) -> Supply:
    sup = Supply()
    days = ctx.span.days
    today = ctx.today
    roster = ctx.inputs.roster or []
    roster_classes = {str(pick(r, "class_ref", "class_reference") or "").strip().lower() for r in roster} - {""}
    class_by_ref = {str(c.get("class_reference") or "").strip().lower(): c for c in ctx.inputs.classes}
    class_by_ref.pop("", None)

    # Weekly attrition % applied to future weeks (see AttritionModel).
    model = AttritionModel(ctx, typed_rates)
    sup.tenure_on = model.tenure_on
    for w in ctx.span.weeks:
        sup.planned_attr_pct[w] = model.flat_rate(w)

    # Cumulative survival factor for future days (planned attrition applies after today).
    # For a plan that starts in the future, the roster also erodes over the weeks
    # between today and the plan start.
    # A 100 % week is kept apart (Survival.parts), so people who join production after it
    # are not wiped out with those who left in it (review RB12-10).
    survival = Survival()
    # Days between today and the plan start, too (review RB6-7): a class or joiner whose
    # production starts there erodes from that production start, not from today, so its
    # supply does not depend on the date the plan happens to start.
    pre_plan = Survival()
    f = (1.0, 0)
    if days:
        d = today + dt.timedelta(days=1)
        while d < days[0]:
            if d == ctx.week(d):
                f = survival_step(f, max(1.0 - model.flat_rate(d) / 100.0, 0.0))
            pre_plan.put(d, f)
            d += dt.timedelta(days=1)
    for d in days:
        w = ctx.week(d)
        if d > today and d == ctx.week(d):
            f = survival_step(f, max(1.0 - sup.planned_attr_pct.get(w, 0.0) / 100.0, 0.0))
        survival.put(d, f)

    # Tenure attrition: every cohort (roster agent by hire date, new-hire class by its
    # training start) erodes at the rate of its own tenure band (tenure counted from
    # hire), from its PRODUCTION start: losses in training and nesting are what the
    # throughput % covers, so they are not counted twice (review R2-10).
    tenure = model.tenure_on
    hc_before: dict[dt.date, float] = {}

    def cohort(hire: dt.date | None):
        """(survival of the cohort on day d since ``start`` (None: since its hire), record
        leavers for ``base`` people counted from ``start`` on day d)."""
        curve = model.survival(hire)

        def parts(d: dt.date | None) -> tuple[float, int] | None:
            return None if d is None else curve.parts.get(ctx.week(d), (1.0, 0))

        def surv(d: dt.date, start: dt.date | None = None) -> float:
            return survival_between(parts(start), parts(d))

        def leave(d: dt.date, base: float, start: dt.date | None = None) -> None:
            # Leavers are booked on the Monday the week's attrition is applied.
            if d != ctx.week(d) or d not in curve or base <= 0:
                return
            prev = surv(d - dt.timedelta(weeks=1), start)
            hc_before[d] = hc_before.get(d, 0.0) + base * prev
            gone = base * (prev - surv(d, start))
            if gone <= 0:
                return
            label = model.label_for(d, hire)
            bucket = sup.leavers_by_band.setdefault(label, {})
            bucket[d] = bucket.get(d, 0.0) + gone

        return surv, leave

    def add(bucket: dict[dt.date, float], d: dt.date, v: float) -> None:
        bucket[d] = bucket.get(d, 0.0) + v

    # --- plan roster -------------------------------------------------------
    if not tenure and not USE_REFERENCE_ROSTER_LOOP:
        _roster_flat(ctx, sup, roster, class_by_ref, survival, pre_plan)
    else:
        # Reference loop (tenure bands need each cohort's own curve and leavers).
        for row, since, until in _roster_periods(ctx, roster):
            (weight, term, loa, back, tr_s, tr_e, ne_s, ne_from, ne_e, prod_s,
             is_tl, is_sme, is_support, inactive_status) = _roster_agent(ctx, sup, row, class_by_ref, since, until)
            from_prod = None   # tenure: an agent still ramping up erodes from its production start
            if tenure:
                hire = to_date(pick(row, "hire_date", "date_of_joining", "doj", "joining_date")) or tr_s or ne_s or prod_s
                surv, leave = cohort(hire)
                from_prod = prod_s
            else:
                # Flat: an agent who joins during the plan (production start inside it) erodes
                # from that production start, like a class (review RB-7), not from the plan start.
                flat_base = (survival.parts.get(prod_s) or pre_plan.parts.get(prod_s)) if prod_s else None
                if flat_base:
                    surv = (lambda d, b=flat_base: survival_between(b, survival.parts[d]) if d >= prod_s else 1.0)  # type: ignore[misc]
                else:
                    surv = (lambda d: survival[d])
                leave = None
            for d in days:
                if inactive_status or (term and d >= term) or (since and d < since) or (until and d >= until):
                    continue
                first_day = tr_s or ne_s or prod_s
                if first_day and d < first_day:
                    continue  # not yet joined
                if loa and d >= loa and (back is None or d < back):
                    continue
                if is_tl:
                    add(sup.tl_count, d, 1)
                    continue
                if is_support:
                    add(sup.support_count, d, 1)
                    continue
                if is_sme:
                    add(sup.sme, d, weight)
                # Attrition erodes agents in production only (flat and tenure alike) when the
                # production start is known; tenure without one erodes every phase.
                ramping = bool(prod_s and d < prod_s)
                if tenure and from_prod is not None:
                    k = 1.0 if ramping else surv(d, from_prod)
                    if leave and not ramping and ctx.week(d) > ctx.week(prod_s):
                        leave(d, weight, from_prod)
                else:
                    k = surv(d) if tenure else 1.0
                    if leave:
                        leave(d, weight)
                if tr_s and d >= tr_s and (tr_e is None or d <= tr_e) and not (ne_from and d >= ne_from) \
                        and not (prod_s and d >= prod_s):
                    add(sup.training, d, weight * k)
                    continue
                if ne_from and d >= ne_from and (ne_e is None or d <= ne_e) and not (prod_s and d >= prod_s):
                    add(sup.nesting, d, weight * k)
                    add(sup.nesting_eff, d, weight * k * _nesting_productivity(ctx, d, ne_s))
                    add(sup.hc_no_attr, d, weight)
                    continue
                if d <= today:
                    add(sup.actual_hc, d, weight)
                k = surv(d, from_prod) if (tenure and from_prod is not None) else surv(d)
                add(sup.production, d, weight * k)
                add(sup.hc_no_attr, d, weight)
                loss = _sda_loss(ctx, d, prod_s)
                if loss:
                    add(sup.sda_loss, d, weight * k * loss)

    # --- new-hire classes ----------------------------------------------------
    for c in ctx.inputs.classes:
        if class_dropped(c):
            continue
        planned = to_float(c.get("grads_needed"), 0.0) or 0.0
        ref = str(c.get("class_reference") or "").strip().lower()
        if ref and ref in roster_classes:
            # Its people are on the plan roster, which gives the supply and the actual hires; what
            # was planned still counts, or Recruitment Achievement goes blank.
            _event(sup, "Planned New Hire HC (#)", to_date(c.get("training_start")), planned)
            continue
        joined = to_float(c.get("_joined"))
        # Hiring results from HR replace the planned graduates once recorded.
        n = max(joined - (to_float(c.get("_early_dropouts"), 0.0) or 0.0), 0.0) if joined is not None else planned
        tr_s = to_date(c.get("training_start"))
        if tr_s is None:
            continue
        if joined is not None:
            _event(sup, "Actual New Hire HC (#)", to_date(c.get("_join_date")) or tr_s, joined)
        # Cost per hire is spent on everyone hired, early drop-outs included (R2-13);
        # supply and trainee pay use the people who stayed (n).
        hired = joined if joined is not None else planned
        if hired > 0:
            _event(sup, HIRES_EVENT, tr_s, hired)
        if n <= 0:
            if planned > 0:
                _event(sup, "Planned New Hire HC (#)", tr_s, planned)
            continue
        weight = _fte_weight(ctx, {}, c.get("emp_type")) * n
        s = ctx.settings(tr_s)
        tr_s, tr_e, ne_s, ne_e, prod_s = _class_dates(ctx, c)  # type: ignore[misc]
        tp_train, tp_nest = class_throughput(s, bool(ne_e))
        if joined is not None:
            tp_train = _recorded_training_pass(joined, joined - n, tp_train, tr_e < TODAY())
        _event(sup, "Planned New Hire HC (#)", tr_s, planned)
        _event(sup, "Training Start (#)", tr_s, n)
        _event(sup, "Training End (#)", max(tr_e, tr_s), n * tp_train)
        if ne_e:
            _event(sup, "Nesting Start (#)", ne_s, n * tp_train)
            _event(sup, "Nesting End (#)", ne_e, n * tp_train * tp_nest)
        surv, leave = cohort(tr_s) if tenure else ((lambda d, start=None: 1.0), None)
        # Tenure months count from the class start (band choice); the erosion starts at
        # production: survival is counted from the production start.
        flat_from = (survival.parts.get(prod_s) or pre_plan.parts.get(prod_s)) if not tenure else None
        for d in days:
            if d < tr_s:
                continue
            if d <= tr_e:
                add(sup.training, d, weight)
            elif ne_e and d <= ne_e:
                add(sup.nesting, d, weight * tp_train)
                add(sup.nesting_eff, d, weight * tp_train * _nesting_productivity(ctx, d, ne_s))
                add(sup.hc_no_attr, d, weight * tp_train)
            elif d < prod_s:
                # Waiting for a typed production start: still ramping up (owner decision).
                base = weight * tp_train * tp_nest
                if ne_e:
                    add(sup.nesting, d, base)
                    add(sup.nesting_eff, d, base * _nesting_productivity(ctx, d, ne_s))
                    add(sup.hc_no_attr, d, base)
                else:
                    add(sup.training, d, base)
            else:
                base = weight * tp_train * tp_nest
                if tenure:
                    if leave and ctx.week(d) > ctx.week(prod_s):
                        leave(d, base, prod_s)
                    prod_fte = base * surv(d, prod_s)
                else:
                    prod_fte = base * survival_between(flat_from, survival.parts[d])
                add(sup.production, d, prod_fte)
                add(sup.hc_no_attr, d, base)
                loss = _sda_loss(ctx, d, prod_s)
                if loss:
                    add(sup.sda_loss, d, prod_fte * loss)

    # --- planned leavers (future) --------------------------------------------
    if tenure:
        # Sum of every cohort's leavers; the effective weekly % is leavers ÷ headcount
        # before that week's attrition, and the aggregate curve re-bases tactical HC.
        f = (1.0, 0)
        for d in days:
            if d > today and d == ctx.week(d):
                gone = sum(b.get(d, 0.0) for b in sup.leavers_by_band.values())
                sup.planned_leavers[d] = gone
                if hc_before.get(d):
                    sup.planned_attr_pct[d] = gone / hc_before[d] * 100.0
                else:
                    sup.planned_attr_pct[d] = model.rate(d, None)
                f = survival_step(f, max(1.0 - sup.planned_attr_pct[d] / 100.0, 0.0))
            survival.put(d, f)
    sup.production_natural = dict(sup.production)

    # --- tactical HC overrides: re-base the projection from that week on -----
    # The uplift (or cut) attrites from the override week on, like the rest of the roster.
    # A typed Tactical HC re-bases the level from its week whatever happened before (RB12-10).
    carry, anchor = 0.0, None
    carry_add: dict[dt.date, float] = {}
    for w in ctx.span.weeks:
        ov = ctx.override("hc", "Planned/Tactical HC (#)", w)
        week = ctx.level_days([w + dt.timedelta(days=i) for i in range(7)])   # as the row is averaged
        natural = sum(sup.production.get(d, 0.0) + sup.nesting.get(d, 0.0) for d in week) / len(week)
        if ov is not None:
            carry, anchor = ov - natural, survival.parts.get(w)
        if carry:
            for i in range(7):
                d = w + dt.timedelta(days=i)
                if d in survival:
                    add_c = carry * survival_between(anchor, survival.parts[d])
                    carry_add[d] = add_c
                    sup.production[d] = max(sup.production.get(d, 0.0) + add_c, 0.0)

    # --- planned leavers (future), after the tactical HC re-base (review RB-12) -----------
    # Leavers explain the headcount movement: HC(w-1) - HC(w) = leavers(w) when nobody
    # joins. Flat: leavers = production on the Sunday before x the week's rate (on the plan's
    # first Monday, the headcount before that Monday's attrition). Tenure: each cohort's
    # leavers (above) plus the tactical uplift's share.
    for d in days:
        if not (d > today and d == ctx.week(d)):
            continue
        prev = d - dt.timedelta(days=1)
        rate = sup.planned_attr_pct.get(d, 0.0) / 100.0
        if tenure:
            if prev in survival and carry_add.get(prev):
                sup.planned_leavers[d] = sup.planned_leavers.get(d, 0.0) + \
                    carry_add[prev] * max(1.0 - survival_between(survival.parts[prev], survival.parts[d]), 0.0)
            continue
        if d != days[0]:
            before = sup.production.get(prev, 0.0)
        else:
            before = sup.production_natural.get(d, 0.0) / (1 - rate) if rate < 1 else 0.0
        sup.planned_leavers[d] = before * rate
    return sup


# ---------------------------------------------------------------------------
# Back Office queue (backlog) projection
# ---------------------------------------------------------------------------

@dataclass
class BoQueue:
    opening: dict[dt.date, float] = field(default_factory=dict)     # items waiting at the start of the day
    arrivals: dict[dt.date, float] = field(default_factory=dict)
    capacity: dict[dt.date, float] = field(default_factory=dict)    # items the supply can work
    worked: dict[dt.date, float] = field(default_factory=dict)
    within_tat: dict[dt.date, float] = field(default_factory=dict)  # items worked within the TAT
    closing: dict[dt.date, float] = field(default_factory=dict)     # backlog at the end of the day
    carry_prod_hours: dict[dt.date, float] = field(default_factory=dict)   # backlog carried into a week
    carry_total_hours: dict[dt.date, float] = field(default_factory=dict)


def _bo_queue(ctx: Ctx, dem: Demand, sup: Supply, ot_day: dict[dt.date, float]) -> BoQueue | None:
    """Day-by-day backlog for a Back Office volume plan.

    closing backlog = opening backlog + arrivals - worked, where
      arrivals = actual items on past days that have actuals, else forecast items
                 (what-if volume dial included);
      worked   = min(opening + arrivals, capacity), oldest items first;
      capacity = supply FTE x paid hours per day x (1 - shrinkage) x utilisation
                 x 3600 / SUT, on working days only (a completed week: its actual shrinkage).
    A measured backlog in the actual upload ("backlog" column) resets the
    projection on that day. Items worked no later than TAT working days after they
    arrived count as within TAT (the Back Office service level).

    Carry-over (what-if "Apply backlog to next week", and the "FTE Required @ Queue"
    row): at each week start, the backlog the plan did not expect to still be
    waiting (closing backlog minus the work the capacity model deliberately leaves
    for later, e.g. within the TAT window) is added as extra workload, spread over
    that week's working days.
    """
    if ctx.ptype != "Volume Based" or ctx.channels != ["Back Office"]:
        return None
    channel = "Back Office"
    workdays = ctx.workdays(channel)
    days = ctx.span.days
    s0 = ctx.settings(days[0])
    fc = dem.fw_day.get("Forecast", {})
    ac = dem.fw_day.get("Actual Volume", {})
    f_sut = dem.fw_avg.get("Forecast AHT/SUT", {})
    a_sut = dem.fw_avg.get("Actual AHT/SUT", {})

    def sut_of(d: dt.date, actual: bool) -> float:
        for src in ((a_sut, f_sut) if actual else (f_sut,)):
            v = src.get(d)
            if v and v[1]:
                return v[0] / v[1]
        return default_aht(ctx.settings(d), channel)

    q = BoQueue()
    queue: list[list[float]] = []   # FIFO cohorts: [working-day index due from, items]
    opening = opening_backlog(s0) or 0.0
    plan_window = tat_window(s0) if dem.bo_model == "tat" else 1
    planned: dict[dt.date, float] = {}   # work the capacity model schedules for each day
    if opening:
        queue.append([1, opening])
        win = _working_window(ctx, days[0], tat_window(s0), workdays)
        for d in win:
            planned[d] = planned.get(d, 0.0) + opening / len(win)
    k = 0
    for d in days:
        s = ctx.settings(d)
        actual = d <= ctx.today and d in dem.actual_days
        arr = (ac if actual else fc).get(d, 0.0)
        sut = max(sut_of(d, actual), 1.0)
        work = ctx.is_workday(d, workdays)
        if work:
            k += 1
        q.opening[d] = sum(c[1] for c in queue)
        q.arrivals[d] = arr
        if arr > 0:
            queue.append([k if work else k + 1, arr])
            n = plan_window if dem.bo_model == "tat" else 1
            win = _working_window(ctx, d, n, workdays)
            for x in win:
                planned[x] = planned.get(x, 0.0) + arr / len(win)
        cap = 0.0
        if work:
            fte = max(sup.production.get(d, 0.0) - sup.sda_loss.get(d, 0.0), 0.0) + sup.nesting_eff.get(d, 0.0)
            fte += ot_day.get(d, 0.0) / ctx.day_hours(d)
            util = max(frac(s.get("util_bo"), 0.85), 0.05)
            cap = fte * ctx.day_hours(d) * (1 - ctx.worked_shrink(d, channel)) * util * 3600.0 / sut
        q.capacity[d] = cap
        left, done, ok = cap, 0.0, 0.0
        n_tat = tat_window(s)
        while queue and left > 1e-9:
            take = min(queue[0][1], left)
            if k <= queue[0][0] + n_tat - 1:
                ok += take
            queue[0][1] -= take
            left -= take
            done += take
            if queue[0][1] <= 1e-9:
                queue.pop(0)
        q.worked[d] = done
        q.within_tat[d] = ok
        if d <= ctx.today and d in dem.measured_backlog:
            queue = [[k + 1, dem.measured_backlog[d]]] if dem.measured_backlog[d] else []
        q.closing[d] = sum(c[1] for c in queue)

    # Carry-over: backlog at a week start beyond what the model planned to leave for later.
    cum_arr, cum_plan = opening, 0.0
    for w in ctx.span.weeks:
        prev = w - dt.timedelta(days=1)
        if prev in q.closing:
            expected = max(cum_arr - cum_plan, 0.0)
            carry = max(q.closing[prev] - expected, 0.0)
            if carry > 1e-9:
                s = ctx.settings(w)
                util = max(frac(s.get("util_bo"), 0.85), 0.05)
                win = [w + dt.timedelta(days=i) for i in range(7) if ctx.is_workday(w + dt.timedelta(days=i), workdays)]
                win = [x for x in win if x in q.closing] or [w]
                sut = max(sut_of(win[0], False), 1.0)
                prod = carry * sut / 3600.0 / util
                for x in win:
                    q.carry_prod_hours[x] = prod / len(win)
                    q.carry_total_hours[x] = prod / len(win) / (1 - ctx.shrink(x, channel))
        for i in range(7):
            x = w + dt.timedelta(days=i)
            cum_arr += q.arrivals.get(x, 0.0)
            cum_plan += planned.get(x, 0.0)
    return q


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------

def _sum(bucket: dict[dt.date, float], ids: list[str], grain: str) -> dict[str, float]:
    out = {i: 0.0 for i in ids}
    shift = _shift_of(ids, grain)
    for d, v in bucket.items():
        p = period_of(d, grain, shift)
        if p in out:
            out[p] += v
    return out


def _so_far(values: dict[str, float], today: dt.date) -> dict[str, float | None]:
    """An actual count: blank, not 0, in a period that has not started. A count already known
    there (a leaver with a future last day) stays."""
    return {p: v if v or _is_past(p, today) else None for p, v in values.items()}


def period_days(ctx: Ctx, grain: str) -> dict[str, list[str]]:
    """The first and last day the plan covers in each period: a level (FTE, HC) of a period is
    the plan's average over those days, so combining plans weights each by its own days
    (RB11-6: a plan covering 4 days of January added its full level to the month)."""
    return {p: [ds[0].isoformat(), ds[-1].isoformat()] for p, ds in ctx.days_in(grain).items()}


def _mean(bucket: dict[dt.date, float], ctx: Ctx, ids: list[str], grain: str, upto: dt.date | None = None,
          paid: bool = False) -> dict[str, float]:
    """Average over each period's working days (``Ctx.level_days``); with ``upto``, over those up
    to then only (the period in progress gives the average so far, a completed period is
    unchanged). ``paid``: over its ``Ctx.pay_days``, for cost."""
    days_in = ctx.days_in(grain)
    out = {}
    for i in ids:
        ds = [d for d in days_in.get(i, []) if upto is None or d <= upto]
        ds = ctx.pay_days(ds) if paid else ctx.level_days(ds)
        out[i] = sum(bucket.get(d, 0.0) for d in ds) / len(ds) if ds else 0.0
    return out


def _wavg(bucket: dict[dt.date, tuple[float, float]], ids: list[str], grain: str) -> dict[str, float | None]:
    num = {i: 0.0 for i in ids}
    den = {i: 0.0 for i in ids}
    shift = _shift_of(ids, grain)
    for d, (vw, w) in bucket.items():
        p = period_of(d, grain, shift)
        if p in num:
            num[p] += vw
            den[p] += w
    return {i: (num[i] / den[i] if den[i] else None) for i in ids}


def _fte(hours: dict[str, float], ctx: Ctx, grain: str) -> dict[str, float]:
    return {p: h / ctx.avail_hours(p, grain) for p, h in hours.items()}


def _row(metric: str, values: dict[str, Any], ids: list[str], digits: int = 2) -> dict:
    row: dict[str, Any] = {"metric": metric}
    for i in ids:
        v = values.get(i)
        row[i] = r(v, digits) if isinstance(v, (int, float)) else v
    return row


def _grid(spec: list[str], data: dict[str, dict[str, Any]], ids: list[str]) -> list[dict]:
    return [_row(m, data.get(m, {}), ids) for m in spec]


def _level_with_overrides(ctx: Ctx, grain: str,
                          base: Callable[[dt.date, str], float | None], *layers: tuple[str, str],
                          paid: bool = False) -> dict[str, float]:
    """A level (headcount, ratio, seats) at the requested grain: the mean over each period's
    working days (``paid``: its ``Ctx.pay_days``, for cost) of the typed week value for that day's week (first of ``layers`` that has one) or
    else ``base(day, period)``. Days with neither are left out. A typed week therefore
    counts for its own days only: one typed week no longer becomes the whole month
    (review RB5-8). At week grain this is the typed value itself."""
    tot: dict[str, float] = {}
    cnt: dict[str, int] = {}
    for d, p in [(d, p) for p, ds in ctx.days_in(grain).items() for d in (ctx.pay_days(ds) if paid else ctx.level_days(ds))]:
        w = ctx.week(d)
        v = None
        for table, metric in layers:
            v = ctx.override(table, metric, w)
            if v is not None:
                break
        if v is None:
            v = base(d, p)
        if v is None:
            continue
        tot[p] = tot.get(p, 0.0) + v
        cnt[p] = cnt.get(p, 0) + 1
    return {p: tot[p] / cnt[p] for p in tot}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def compute(inputs: PlanInputs, grain: str = "week", whatif: dict | None = None, interval_date: str | None = None) -> dict:
    grain = grain if grain in ("day", "week", "month", "interval") else "week"
    ctx = Ctx(inputs, whatif)
    dem = build_demand(ctx)
    sup = build_supply(ctx)
    # With deflection, the same demand without any initiative (or channel shift) is the gross
    # that "FTE Saved by Deflection" is measured from (Erlang is not linear, so recomputed).
    gross_dem = build_demand(Ctx(inputs, whatif, deflect=False)) if ctx.defl_active else None
    if grain == "interval":
        return _interval_view(ctx, dem, interval_date, gross_dem)

    ids = period_ids(ctx.span, grain)
    ptype = ctx.ptype

    # Overtime adds supply: OT hours / paid hours.
    ot_week = {w: ctx.override("fw", "Overtime Hours (#)", w) or 0.0 for w in ctx.span.weeks}
    ot_day: dict[dt.date, float] = {}
    for w, h in ot_week.items():
        if h:
            for d, v in spread(ctx, w, "week", h, ctx.workdays()).items():
                ot_day[d] = ot_day.get(d, 0.0) + v
    ot_hours = _sum(ot_day, ids, grain)
    ot_fte = {p: ot_hours[p] / ctx.avail_hours(p, grain) for p in ids}

    # Back Office backlog projection; "Apply backlog to next week" adds the carried
    # backlog to the requirement from the active week on.
    bq = _bo_queue(ctx, dem, sup, ot_day)
    total_hours, prod_hours = dem.total_hours, dem.prod_hours
    if bq and ctx.whatif.get("backlog_carryover") is True:
        total_hours, prod_hours = dict(total_hours), dict(prod_hours)
        for d, h in bq.carry_total_hours.items():
            if ctx.whatif_on(d):
                total_hours[d] = total_hours.get(d, 0.0) + h
                prod_hours[d] = prod_hours.get(d, 0.0) + bq.carry_prod_hours[d]

    # ---- requirement ------------------------------------------------------
    req_total = _fte(_sum(total_hours, ids, grain), ctx, grain)
    req_prod = _fte(_sum(prod_hours, ids, grain), ctx, grain)
    req_tactical = _fte(_sum(dem.tactical_total_hours, ids, grain), ctx, grain)
    req_budget = _fte(_sum(dem.budget_total_hours, ids, grain), ctx, grain)

    production = _mean(sup.production, ctx, ids, grain)
    nesting = _mean(sup.nesting, ctx, ids, grain)
    nesting_eff = _mean(sup.nesting_eff, ctx, ids, grain)
    training = _mean(sup.training, ctx, ids, grain)
    sda_loss = _mean(sup.sda_loss, ctx, ids, grain)
    supply = {p: max(production[p] - sda_loss[p], 0.0) + nesting_eff[p] + ot_fte[p] for p in ids}
    planned_hc = {p: production[p] + nesting[p] for p in ids}

    # ---- budget ------------------------------------------------------------
    # A multi-channel (Blended) plan gets one budget row per channel for a week: the plan's
    # budget is their SUM (review RB-16); the mean then only runs over the days of a period.
    bud_week: dict[dt.date, float] = {}
    for brow in inputs.budget_rows:
        w = to_date(pick(brow, "week"))
        hc = to_float(pick(brow, "budget_headcount", "budget_fte", "headcount"))
        if w and hc is not None:
            bud_week[ctx.named(w)] = bud_week.get(ctx.named(w), 0.0) + hc
    def bud_base(d: dt.date, _p: str) -> float | None:
        return bud_week.get(ctx.week(d))

    budget_hc = _level_with_overrides(ctx, grain, bud_base, ("hc", "Budgeted HC (#)"))
    budget_fte = _level_with_overrides(ctx, grain, bud_base, ("bva", "Budgeted FTE (#)"), ("hc", "Budgeted HC (#)"))

    # ---- FW grid -------------------------------------------------------------
    fw: dict[str, dict[str, Any]] = {}
    for metric, bucket in dem.fw_day.items():
        if ptype == "Volume Based" or metric in ("Billable Hours", "Billable Txns") or (
                metric == "Training" and ptype == "Billable Hours Based"):
            fw[metric] = _sum(bucket, ids, grain)   # day-keyed flows
        else:
            fw[metric] = _from_weekly(ctx, bucket, ids, grain)
    for metric, bucket in dem.fw_avg.items():
        fw[metric] = _wavg(bucket, ids, grain)
    if "Actual Volume" in fw:       # blank where nothing was uploaded; an uploaded 0 stays 0
        uploaded = _sum(dict.fromkeys(dem.fw_day["Actual Volume"], 1.0), ids, grain)
        fw["Actual Volume"] = {p: v if uploaded[p] else None for p, v in fw["Actual Volume"].items()}
    fw["Overtime Hours (#)"] = ot_hours
    if ptype == "FTE Demand Based":
        prod_h = _sum(dem.prod_hours, ids, grain)
        tot_h = _sum(dem.total_hours, ids, grain)
        fw["Productive FTE Demand (#)"] = req_prod
        fw["Total FTE Demand (#)"] = req_total
        fw["Productive Demand Hours (#)"] = prod_h
        fw["Total Demand Hours (#)"] = tot_h
        planned_shr: dict[str, float] = {}
        for p in ids:
            ds = ctx.level_days(ctx.days_in(grain).get(p, []))
            planned_shr[p] = sum(ctx.shrink(d) for d in ds) / len(ds) * 100 if ds else 0.0
        fw["Planned Shrinkage %"] = planned_shr
        fw["Implied Shrinkage %"] = {p: ((1 - prod_h[p] / tot_h[p]) * 100 if tot_h[p] else None) for p in ids}
    fw_spec = list(FW_SPEC.get(ptype, FW_SPEC["Volume Based"]))
    if bq:
        last_day = {p: max(ctx.days_in(grain)[p]) for p in ids}
        first_day = {p: min(ctx.days_in(grain)[p]) for p in ids}
        fw["Backlog (Items)"] = {p: bq.closing[last_day[p]] for p in ids}
        if _plan_option(ctx.plan, "fw_lower_options", "queue"):
            arrivals = _sum(bq.arrivals, ids, grain)
            fw["Queue (Items)"] = {p: bq.opening[first_day[p]] + arrivals[p] for p in ids}
            fw["Projected Items Worked (#)"] = _sum(bq.worked, ids, grain)
            fw_spec[fw_spec.index("Backlog (Items)") + 1:fw_spec.index("Backlog (Items)") + 1] = [
                "Queue (Items)", "Projected Items Worked (#)"]
    if ptype == "Volume Based" and "Outbound" in ctx.channels:
        fw_spec[fw_spec.index("Forecast") + 1:fw_spec.index("Forecast") + 1] = ["Connect Rate %", "Connected Contacts (#)"]
    fte_saved: dict[str, float] | None = None
    if gross_dem is not None:
        defl_rows, fte_saved = _deflection_fw(ctx, dem, gross_dem, ids, grain)
        fw.update(defl_rows)
        at = fw_spec.index("Forecast") + 1 if "Forecast" in fw_spec else 1
        fw_spec[at:at] = list(defl_rows)
    fw_rows = _grid(fw_spec, fw, ids)

    # ---- upper ---------------------------------------------------------------
    up: dict[str, dict[str, Any]] = {}
    over = {p: supply[p] - req_total[p] for p in ids}
    # Completed weeks on actuals (spec 0006). A month in progress is its past weeks on actuals and
    # the rest as planned; a period with no completed week has no actual figure.
    actual_hours, planned_weeks, planned_days = _actual_requirement(ctx, dem)
    req_real = _fte(_sum(actual_hours, ids, grain), ctx, grain)
    this_week = ctx.week(ctx.today)
    has_past = {p for p, ds in ctx.days_in(grain).items() if any(ctx.week(d) < this_week for d in ds)}
    up["FTE Over/Under vs Actual"] = {p: supply[p] - req_real[p] if p in has_past else None for p in ids}
    planned_used = {p: sorted(used) for p in ids if (used := set().union(
        *(planned_weeks.get(w, set()) for w in {ctx.week(d) for d in ctx.days_in(grain).get(p, [])})))}
    if grain == "day":      # the day itself is known: planned, or on its actuals
        for p, used in list(planned_used.items()):
            if SOME_DAYS in used:
                is_gap = dt.date.fromisoformat(p) in planned_days
                planned_used[p] = sorted({*used} - {SOME_DAYS} | ({"volume"} if is_gap else set()))
        planned_used = {p: used for p, used in planned_used.items() if used}
    if ptype == "Volume Based":
        up["FTE Required @ Forecast Volume"] = req_total
        up["FTE Required @ Actual Volume"] = {p: req_real[p] if p in has_past else None for p in ids}
        up["FTE Over/Under vs MTP"] = over
        up["FTE Over/Under vs Tactical"] = {p: (supply[p] - req_tactical[p]) if req_tactical[p] else None for p in ids}
        bud_req = {p: (req_budget[p] or budget_fte.get(p) or 0.0) for p in ids}
        up["FTE Over/Under vs Budgeted"] = {p: (supply[p] - bud_req[p]) if bud_req[p] else None for p in ids}
        up["Projected Supply HC"] = supply
        if bq:
            # Back Office: items the supply can work, and the share of worked items
            # done within the TAT (the back-office service level).
            cap = _sum(bq.capacity, ids, grain)
            worked = _sum(bq.worked, ids, grain)
            ok = _sum(bq.within_tat, ids, grain)
            sl = {p: (ok[p] / worked[p] * 100.0) if worked[p] > 1e-9 else None for p in ids}
            queue_req = _fte(_sum({d: dem.total_hours.get(d, 0.0) + bq.carry_total_hours.get(d, 0.0)
                                   for d in set(dem.total_hours) | set(bq.carry_total_hours)}, ids, grain), ctx, grain)
            up["FTE Required @ Queue"] = queue_req
        else:
            cap = _handling_capacity(ctx, dem, supply, ids, grain)
            # One service level per supply (review RB-14): Erlang per interval (or per day
            # for daily volume) at the projected supply, shaped by the forecast. Outbound on
            # the linear dialler model and multi-channel plans have no inbound service level.
            sl = {p: None for p in ids}
        up["Projected Handling Capacity (#)"] = cap
        up["Projected Service Level"] = sl
        sl_supply = _sl_at_supply(ctx, dem, sup, ot_day, ids, grain)
        if sl_supply:
            up.update(sl_supply)
    elif ptype == "Billable Hours Based":
        up["Billable FTE Required (#)"] = req_prod
        up["Headcount Required With Shrinkage (#)"] = req_total
        up["FTE Over/Under (#)"] = over
        up["Projected Supply HC"] = supply
    elif ptype == "FTE Based":
        up["FTE Required (#)"] = req_total
        up["FTE Over/Under (#)"] = over
        up["Projected Supply HC"] = supply
    elif ptype == "FTE Based Billable Transaction":
        up["Billable Transactions"] = fw.get("Billable Txns", {})
        up["FTE Required (#)"] = req_total
        up["FTE Over/Under (#)"] = over
        up["Projected Supply HC"] = supply
    else:  # FTE Demand Based
        lv = {p: ctx.level_days(ds) for p, ds in ctx.days_in(grain).items()}
        shr_p = {p: sum(ctx.worked_shrink(d) for d in ds) / len(ds) for p, ds in lv.items()}
        up["FTE Required (#)"] = req_total
        up["Productive FTE Required (#)"] = req_prod
        up["Projected Supply HC"] = supply
        up["Projected Productive FTE (#)"] = {p: supply[p] * (1 - shr_p.get(p, 0.0)) for p in ids}
        up["FTE Over/Under (#)"] = over
        up["FTE Over/Under vs Budgeted"] = {p: (supply[p] - budget_fte[p]) if p in budget_fte else None for p in ids}
        up["Hiring Need (#)"] = {p: max(0.0, -over[p]) for p in ids}
    upper_spec = list(UPPER_SPEC[ptype])
    if fte_saved is not None:
        up[FTE_SAVED_ROW] = fte_saved
        req_row = next(m for m in DEFL_REQ_ROWS if m in upper_spec)
        upper_spec.insert(upper_spec.index(req_row) + 1, FTE_SAVED_ROW)
    if SL_SUPPLY_ROWS[0] in up:
        at = upper_spec.index("Projected Service Level") + 1
        upper_spec[at:at] = SL_SUPPLY_ROWS + ([ABANDON_ROW, ABANDON_REQ_ROW] if ABANDON_ROW in up else [])
    if "FTE Required @ Queue" in up and _plan_option(ctx.plan, "upper_options", "req_queue"):
        upper_spec.insert(upper_spec.index("FTE Required @ Actual Volume") + 1, "FTE Required @ Queue")
    upper_rows = _grid(upper_spec, up, ids)

    # ---- headcount -------------------------------------------------------------
    # Roster agents in production, averaged over the days elapsed so far in the
    # period in progress (actuals only exist up to today).
    actual_hc = _mean(sup.actual_hc, ctx, ids, grain, ctx.today)
    sme = _level_with_overrides(ctx, grain, lambda d, _p: sup.sme.get(d, 0.0), ("hc", "SME Billable HC (#)"))
    hc_rows = _grid(TABLE_SPEC["hc"], {
        "Budgeted HC (#)": budget_hc,
        "Planned/Tactical HC (#)": planned_hc,
        "Actual Agent HC (#)": {p: actual_hc[p] if _is_past(p, ctx.today) else None for p in ids},
        "SME Billable HC (#)": sme,
        # Roster support roles (trainer, QA, WFM...): counted, never production supply (RB11-3).
        "Support HC (#)": _mean(sup.support_count, ctx, ids, grain),
    }, ids)

    # ---- attrition ---------------------------------------------------------------
    # Leavers are a flow: summed at every grain (a typed number drives supply in future weeks,
    # see build_supply, so the computed figure equals it there).
    typed_past = {w: v for w in ctx.span.weeks if w <= ctx.today
                  and (v := ctx.override("attr", "Planned Attrition HC (#)", w)) is not None}
    leaver_days = dict(sup.planned_leavers)
    for w, v in typed_past.items():
        leaver_days[w] = v
    planned_leavers = _sum(leaver_days, ids, grain)
    actual_leavers = _sum(sup.leavers, ids, grain)
    # A week's attrition % is applied on its Monday, like its leavers (review RB5-1): a
    # month shows the weeks whose Monday falls in it, so the % and the leavers rows agree
    # and a month typed at Month grain reads back as typed.
    planned_pct = {p: 0.0 for p in ids}
    for w in ctx.span.weeks:
        p = period_of(w, grain, ctx.shift)
        if p in planned_pct:
            planned_pct[p] += sup.planned_attr_pct.get(w, 0.0)
    avg_hc = _mean({d: sup.production.get(d, 0.0) + sup.nesting.get(d, 0.0) for d in ctx.span.days}, ctx, ids, grain)
    actual_pct = {p: (actual_leavers[p] / avg_hc[p] * 100.0) if avg_hc[p] and _is_past(p, ctx.today) else None for p in ids}
    attr_data: dict[str, dict[str, Any]] = {
        "Planned Attrition HC (#)": planned_leavers,
        "Actual Attrition HC (#)": _so_far(actual_leavers, ctx.today),
        "Planned Attrition %": planned_pct,
        "Actual Attrition %": actual_pct,
        "Variance vs Planned": {p: (actual_pct[p] - planned_pct[p]) if actual_pct[p] is not None else None for p in ids},
    }
    attr_spec = list(TABLE_SPEC["attr"])
    if sup.tenure_on:
        # Leavers by tenure band, and headcount (production + nesting) with and without
        # planned attrition, so the effect of the tenure curve is visible.
        order = [b.label for b in AttritionModel(ctx).bands(ctx.span.weeks[0])] if ctx.span.weeks else []
        labels = sorted(sup.leavers_by_band, key=lambda x: (order.index(x) if x in order else len(order), x))
        for lbl in labels:
            name = f"Leavers {lbl} tenure (#)" if lbl != "Flat rate" else "Leavers at flat rate (#)"
            attr_data[name] = _sum(sup.leavers_by_band[lbl], ids, grain)
            attr_spec.append(name)
        before = _mean(sup.hc_no_attr, ctx, ids, grain)
        natural = _mean({d: sup.production_natural.get(d, 0.0) + sup.nesting.get(d, 0.0) for d in ctx.span.days}, ctx, ids, grain)
        attr_data["HC Before Planned Attrition (#)"] = before
        attr_data["HC After Tenure Attrition (#)"] = natural
        attr_spec += ["HC Before Planned Attrition (#)", "HC After Tenure Attrition (#)"]
    attr_rows = _grid(attr_spec, attr_data, ids)

    # ---- shrinkage -----------------------------------------------------------------
    shr_data = _shrinkage_table(ctx, ids, grain)
    shr_spec = list(TABLE_SPEC["shr"])
    if "Planned Leave %" in shr_data:
        # Components of the planned figure, shown right under it.
        at = shr_spec.index("Planned Shrinkage %") + 1
        shr_spec[at:at] = CALENDAR_SHR_ROWS
    shr_rows = _grid(shr_spec, shr_data, ids)

    # ---- training / new hire ---------------------------------------------------------
    train = {k: _sum(sup.events.get(k, {}), ids, grain) for k in TABLE_SPEC["train"][:4]}
    train["In Training (#)"] = training
    train["In Nesting (#)"] = nesting
    train_rows = _grid(TABLE_SPEC["train"], train, ids)
    nh_plan = _sum(sup.events.get("Planned New Hire HC (#)", {}), ids, grain)
    nh_act = _sum(sup.events.get("Actual New Hire HC (#)", {}), ids, grain)
    nh_rows = _grid(TABLE_SPEC["nh"], {
        "Planned New Hire HC (#)": nh_plan,
        "Actual New Hire HC (#)": _so_far(nh_act, ctx.today),
        "Recruitment Achievement": {p: (nh_act[p] / nh_plan[p] * 100.0) if nh_plan[p] else None for p in ids},
    }, ids)

    # ---- ratios / seats / budget vs actual ------------------------------------------------
    tl = _mean(sup.tl_count, ctx, ids, grain)
    planned_ratio = _level_with_overrides(
        ctx, grain, lambda d, _p: float(to_float(ctx.settings(d).get("tl_agent_ratio"), 15.0) or 15.0),
        ("ratio", "Planned TL/Agent Ratio"))
    actual_ratio = {p: (planned_hc[p] / tl[p]) if tl[p] else None for p in ids}
    ratio_rows = _grid(TABLE_SPEC["ratio"], {
        "Planned TL/Agent Ratio": planned_ratio,
        "Actual TL/Agent Ratio": actual_ratio,
        "Variance": {p: (actual_ratio[p] - planned_ratio[p]) if actual_ratio[p] is not None else None for p in ids},
    }, ids)
    share = _level_with_overrides(ctx, grain, lambda d, _p: max(to_float(ctx.settings(d).get("people_per_desk"), 1.0) or 1.0, 1.0))
    seats_req = {p: (planned_hc[p] + training[p] + (tl[p] or planned_hc[p] / max(planned_ratio[p], 1.0))) / share[p] for p in ids}
    # Seats have no base value: the mean over the days of the weeks that were typed.
    seats_av = _level_with_overrides(ctx, grain, lambda _d, _p: None, ("seat", "Seats Available (#)"))
    seat_rows = _grid(TABLE_SPEC["seat"], {
        "Seats Required (#)": seats_req,
        "Seats Available (#)": seats_av,
        "Seat Utilization %": {p: (seats_req[p] / seats_av[p] * 100.0) if seats_av.get(p) else None for p in ids},
        "Variance vs Available": {p: (seats_av[p] - seats_req[p]) if p in seats_av else None for p in ids},
    }, ids)
    actual_fte = {p: (actual_hc[p] if _is_past(p, ctx.today) else None) for p in ids}
    bva_rows = _grid(TABLE_SPEC["bva"], {
        "Budgeted FTE (#)": budget_fte,
        "Actual FTE (#)": actual_fte,
        "Variance (#)": {p: (actual_fte[p] - budget_fte[p]) if actual_fte[p] is not None and p in budget_fte else None for p in ids},
    }, ids)

    # Each note carries its topic, so the page shows it where it applies (RC12-6: demand and
    # working-day notes were shown only on the Shrinkage tab, as "Leave calendar warnings").
    notes = (ctx.calendar_notes() + [("demand", m) for m in dem.warnings]
             + [("leavers", m) for m in sup.leaver_warnings])
    out = {
        "grain": grain,
        "upper": upper_rows,
        "tables": {
            "fw": fw_rows, "hc": hc_rows, "attr": attr_rows, "shr": shr_rows, "train": train_rows,
            "ratio": ratio_rows, "seat": seat_rows, "bva": bva_rows, "nh": nh_rows,
        },
        "meta": {"demand_grain": dem.grain_in or None, "periods": ids, "plan_type": ptype,
                 "tenure_attrition": sup.tenure_on, "warnings": [m for _t, m in notes], "warning_topics": [t for t, _m in notes],
                 "period_days": period_days(ctx, grain), "workdays": sorted(ctx.workdays()),
                 # Past periods whose "vs Actual" figure uses planned volume, AHT or shrinkage.
                 "planned_used": planned_used},
    }
    queue = _queue_model_meta(ctx)
    if queue:
        # Only present when Erlang A is on, so plans on Erlang C return exactly what they did.
        out["meta"]["queue_model"] = queue
    if inputs.cost is not None:
        # The FTE gap is netted within each week (the plan's unit) and costed on every
        # working day of that week, so day, week and month totals agree (review R2-2).
        wids = period_ids(ctx.span, "week")
        req_w = req_total if grain == "week" else _fte(_sum(total_hours, wids, "week"), ctx, "week")
        sup_w = supply if grain == "week" else _week_supply(ctx, sup, ot_day, wids)
        gap_week = {dt.date.fromisoformat(w): max(req_w.get(w, 0.0) - sup_w.get(w, 0.0), 0.0) for w in wids}
        saved_week = None
        if gross_dem is not None:
            # Like the gap: the week's FTE saved, costed on every working day of that week.
            saved_h = _sum(_saved_hours(dem, gross_dem), wids, "week")
            saved_week = {dt.date.fromisoformat(w): saved_h[w] / ctx.avail_hours(w, "week") for w in wids}
        # Averaged over the same days the pay is spread over, so days add up to weeks and months.
        budget_paid = _level_with_overrides(ctx, grain, bud_base, ("bva", "Budgeted FTE (#)"), ("hc", "Budgeted HC (#)"),
                                            paid=True)
        actual_paid = _mean(sup.actual_hc, ctx, ids, grain, ctx.today, paid=True)
        out["cost"] = plan_cost(inputs.cost, CostSeries(
            days=ctx.span.days, workdays=ctx.workdays(), period_of=lambda d: period_of(d, grain, ctx.shift), week_of=ctx.week,
            ids=ids, ft_hours=ctx.ft_hours,
            production=sup.production,
            trainees={d: sup.training.get(d, 0.0) + sup.nesting.get(d, 0.0) for d in ctx.span.days},
            hires=sup.events.get(HIRES_EVENT, {}), ot_hours=ot_day,
            budget_fte=budget_paid, actual_fte={p: actual_paid[p] if _is_past(p, ctx.today) else None for p in ids}, gap_week=gap_week, saved_week=saved_week, today=ctx.today))
    if grain == "week" and ctx.shift:
        out = _by_week_name(out, {w: ctx.name(dt.date.fromisoformat(w)).isoformat() for w in ids})
    return out


def _by_week_name(value: Any, names: dict[str, str]) -> Any:
    """A result with its week columns under the weeks' names (their Mondays), as every page, saved
    cell and roll-up knows them; dates in texts and period_days stay the real days (spec 0011)."""
    if isinstance(value, dict):
        return {names.get(k, k): ([names[w] for w in v] if k == "periods" else _by_week_name(v, names)) for k, v in value.items()}
    if isinstance(value, list):
        return [_by_week_name(v, names) for v in value]
    return value


DEFL_FW_ROWS = {
    "volume": ("Gross Forecast Volume", "Deflected Volume (#)", "Net Forecast Volume"),
    "hours": ("Gross Billable Hours", "Deflected Billable Hours (#)", "Net Billable Hours"),
    "fte": ("Gross FTE Demand (#)", "Deflected FTE Demand (#)", "Net FTE Demand (#)"),
}
DEFL_PCT_ROW = "Deflection %"
SHIFT_IN_ROW = "Channel Shift In (#)"
FTE_SAVED_ROW = "FTE Saved by Deflection"
DEFL_REQ_ROWS = ("FTE Required @ Forecast Volume", "Headcount Required With Shrinkage (#)", "FTE Required (#)")


def _defl_unit(ptype: str) -> str:
    if ptype in ("Volume Based", "FTE Based Billable Transaction"):
        return "volume"
    return "hours" if ptype == "Billable Hours Based" else "fte"


def _saved_hours(dem: Demand, gross_dem: Demand) -> dict[dt.date, float]:
    """Requirement hours (incl. shrinkage) the deflection removes per day: gross - net."""
    return {d: gross_dem.total_hours.get(d, 0.0) - dem.total_hours.get(d, 0.0)
            for d in set(gross_dem.total_hours) | set(dem.total_hours)}


def _deflection_fw(ctx: Ctx, dem: Demand, gross_dem: Demand, ids: list[str], grain: str) -> tuple[dict, dict[str, float]]:
    """Deflection rows of the Forecast & Workload grid and the FTE saved per period.

    Gross = forecast before deflection (with the what-if volume dial and any contacts shifted
    in from another channel), Deflected = the part the initiatives remove, Net = Gross -
    Deflected (what the requirement uses). FTE Saved = requirement at the gross demand -
    requirement now; negative where shifted-in work adds more than this plan deflects."""
    unit = _defl_unit(ctx.ptype)
    labels = DEFL_FW_ROWS[unit]
    if unit == "fte":
        gross = _fte(_sum(dem.defl_gross, ids, grain), ctx, grain)
        cut = _fte(_sum(dem.defl_cut, ids, grain), ctx, grain)
    else:
        gross = _sum(dem.defl_gross, ids, grain)
        cut = _sum(dem.defl_cut, ids, grain)
    rows: dict[str, dict[str, Any]] = {
        labels[0]: gross,
        labels[1]: cut,
        labels[2]: {p: gross[p] - cut[p] for p in ids},
        DEFL_PCT_ROW: {p: (cut[p] / gross[p] * 100.0) if gross[p] > 1e-9 else None for p in ids},
    }
    if dem.shift_in:
        rows[SHIFT_IN_ROW] = _sum(dem.shift_in, ids, grain)
    saved = _fte(_sum(_saved_hours(dem, gross_dem), ids, grain), ctx, grain)
    return rows, saved


def _week_supply(ctx: Ctx, sup: Supply, ot_day: dict[dt.date, float], wids: list[str]) -> dict[str, float]:
    """Projected supply FTE per week (as the week grain computes it)."""
    ot_hours = _sum(ot_day, wids, "week")
    production = _mean(sup.production, ctx, wids, "week")
    nesting_eff = _mean(sup.nesting_eff, ctx, wids, "week")
    sda_loss = _mean(sup.sda_loss, ctx, wids, "week")
    return {p: max(production[p] - sda_loss[p], 0.0) + nesting_eff[p] + ot_hours[p] / ctx.avail_hours(p, "week") for p in wids}


def _pdate(p: str) -> dt.date:
    return dt.date.fromisoformat(p)


def _is_past(p: str, today: dt.date) -> bool:
    return _pdate(p) <= today


def _from_weekly(ctx: Ctx, bucket: dict[dt.date, float], ids: list[str], grain: str) -> dict[str, float]:
    """Weekly-keyed planner inputs shown at another grain: a month is the average over its working
    days, as a value typed for a month is spread (over all its days when none is worked)."""
    if grain == "week":
        return {w.isoformat(): v for w, v in bucket.items() if w.isoformat() in ids}
    acc: dict[str, list[float]] = {}
    worked: dict[str, list[float]] = {}
    workdays = ctx.workdays()
    for w, v in bucket.items():
        for i in range(7):
            d = w + dt.timedelta(days=i)
            p = period_of(d, grain)
            if p in ids:
                acc.setdefault(p, []).append(v)
                if ctx.is_workday(d, workdays):
                    worked.setdefault(p, []).append(v)
    return {p: sum(v) / len(v) for p, v in {**acc, **worked}.items()}


def history_attrition_weekly(rows: list[dict]) -> float | None:
    """Default weekly attrition from uploaded history: the average annual rate of the last 8
    WEEKS (each week's rows averaged first, so a file with several sub business areas or
    channels per week does not shorten the window), as a weekly percentage. The loader passes
    only the plan's own business area's rows (review RB7-1)."""
    by_week: dict[str, list[float]] = {}
    for a in rows:
        v = to_float(pick(a, "attrition_pct", "attr_pct"))
        if v is not None:
            by_week.setdefault(str(pick(a, "week", "date") or ""), []).append(v)
    if not by_week:
        return None
    last = [sum(v) / len(v) for _, v in sorted(by_week.items())[-8:]]
    return sum(last) / len(last) / 52.0


def shrinkage_rows_for(plan: dict, channels: list[str], rows: list[dict]) -> list[dict]:
    """Uploaded weekly shrinkage rows of this plan's business area (app.scope.row_in_scope):
    the row's business area must be the plan's; a blank or "All" sub business area or channel
    is business-area-wide. Rows of other business areas, rows naming no business area and
    business areas that merely contain the plan's name ("Retail" vs "Retail Banking") are
    never used (review RB7-2)."""
    names = [v for ch in channels for v in channel_label_variants(ch)]
    out = []
    for row in rows:
        program = str(pick(row, "program", "business_area", "ba") or "")
        ba, _, sba_in_program = program.partition("|")   # "Retail|Cards" names both
        sba = row.get("sub_business_area") or sba_in_program
        if row_in_scope(plan, ba, sba, row.get("channel"), None, channels=names):
            out.append(row)
    return out


def _uploaded_shrinkage(ctx: Ctx, ids: list[str], grain: str, channels: list[str]) -> tuple[dict, dict, dict, dict, dict]:
    """The uploaded (actual) shrinkage of ``channels``: out-of-office and in-office hours, their
    percentages and the overall percentage; None where nothing was uploaded."""
    ooo_h = {p: 0.0 for p in ids}
    ino_h = {p: 0.0 for p in ids}
    base_h = {p: 0.0 for p in ids}
    ttw_h = {p: 0.0 for p in ids}   # back office: in-office % is over time-to-work hours
    # Rows with percentages only (no hours): averaged where a period has no hours at all (RB10-6:
    # they were saved and charted on the Shrinkage page but never reached a plan). Where a period
    # has hours, the hours win: a percentage cannot be weighted against them (review on #119).
    pct_only: dict[str, list[tuple[float | None, float | None, float | None]]] = {p: [] for p in ids}
    for row in shrinkage_rows_for(ctx.plan, channels, ctx.inputs.shrinkage_weekly):
        w = to_date(pick(row, "week", "date"))
        if not w:
            continue
        days = [ctx.named(w) + dt.timedelta(days=i) for i in range(7)] if grain == "day" else [ctx.named(w)]
        base = to_float(pick(row, "base_hours", "scheduled_hours", "paid_hours"), 0.0) or 0.0
        if not base:
            po, pi = pct_float(pick(row, "ooo_pct")), pct_float(pick(row, "ino_pct"))
            # The parts say the whole; a file with only an overall % (or one part) keeps it.
            whole = overall_shrinkage(po, pi)
            if po is None or pi is None:
                given = pct_float(pick(row, "overall_pct"))
                whole = whole if given is None else given
            if whole is not None:
                for d_ in days:
                    pd_ = period_of(d_, grain, ctx.shift)
                    if pd_ in pct_only:
                        pct_only[pd_].append((po, pi, whole))
            continue
        ooo = to_float(pick(row, "ooo_hours", "ooo_hrs"), 0.0) or 0.0
        ino = to_float(pick(row, "ino_hours", "in_office_hours", "ino_hrs"), 0.0) or 0.0
        ttw = to_float(pick(row, "ttw_hours"), 0.0) or 0.0
        for d_ in days:
            p = period_of(d_, grain, ctx.shift)
            if p in base_h:
                ooo_h[p] += ooo / len(days)
                ino_h[p] += ino / len(days)
                base_h[p] += base / len(days)
                ttw_h[p] += ttw / len(days)
    ooo_pct = {p: (ooo_h[p] / base_h[p] * 100.0) if base_h[p] else None for p in ids}
    left = {p: on_time_left(channels[0], ttw_h[p], base_h[p]) for p in ids}
    ino_den = {p: ttw_h[p] if left[p] else base_h[p] for p in ids}
    ino_pct = {p: (ino_h[p] / ino_den[p] * 100.0) if ino_den[p] else None for p in ids}

    def avg(vals: list[float | None]) -> float | None:
        vs = [v for v in vals if v is not None]
        return sum(vs) / len(vs) if vs else None

    overall = {p: overall_shrinkage(ooo_pct[p], ino_pct[p], left[p]) for p in ids}
    for p in ids:
        if not base_h[p] and pct_only[p]:
            ooo_pct[p], ino_pct[p], overall[p] = (avg([row[k] for row in pct_only[p]]) for k in range(3))
    return ooo_h, ino_h, ooo_pct, ino_pct, overall


def _shrinkage_table(ctx: Ctx, ids: list[str], grain: str) -> dict[str, dict[str, Any]]:
    ooo_h, ino_h, ooo_pct, ino_pct, overall = _uploaded_shrinkage(ctx, ids, grain, ctx.channels)
    planned: dict[str, float] = {}
    leave: dict[str, float] = {}
    training: dict[str, float] = {}
    days_of = ctx.days_in(grain)
    for p in ids:
        ds = ctx.level_days(days_of.get(p, []))
        planned[p] = (sum(ctx.shrink(d) for d in ds) / len(ds) * 100.0) if ds else 0.0
        cals = [ctx.calendar(d) or (0.0, 0.0) for d in ds]
        leave[p] = (sum(c[0] for c in cals) / len(ds) * 100.0) if ds else 0.0
        training[p] = (sum(c[1] for c in cals) / len(ds) * 100.0) if ds else 0.0
    # Hours only where shrinkage was uploaded, like the percentages.
    known = {p for p in ids if ooo_h[p] or ino_h[p] or overall[p] is not None}
    out: dict[str, dict[str, Any]] = {
        "OOO Shrink Hours (#)": {p: ooo_h[p] if p in known else None for p in ids},
        "In-Office Shrink Hours (#)": {p: ino_h[p] if p in known else None for p in ids},
        "OOO Shrinkage %": ooo_pct,
        "In-Office Shrinkage %": ino_pct,
        "Overall Shrinkage %": overall,
        "Planned Shrinkage %": planned,
        "Variance vs Planned": {p: (overall[p] - planned[p]) if overall[p] is not None else None for p in ids},
    }
    if any(ctx.calendar(w) is not None for w in ctx.span.weeks):
        out["Planned Leave %"] = leave
        out["Training %"] = training
        out["Other Shrinkage %"] = {p: max(planned[p] - leave[p] - training[p], 0.0) for p in ids}
    return out


CALENDAR_SHR_ROWS = ["Planned Leave %", "Training %", "Other Shrinkage %"]


def _handling_capacity(ctx: Ctx, dem: Demand, supply: dict[str, float], ids: list[str], grain: str):
    """Contacts the projected supply can handle (Volume Based, every channel but a
    Back Office-only plan, whose capacity comes from the backlog queue).

    Productive agent-hours available = supply × paid hours × (1 − shrinkage); capacity =
    available hours × utilisation × 3600 ÷ work seconds per contact, with the SAME work
    content and utilisation the requirement uses, so a plan staffed exactly to its
    linear requirement shows capacity = forecast:

    * Voice: AHT, occupancy cap;
    * Chat: AHT ÷ chat concurrency, chat utilisation;
    * Outbound: per dial attempt, connect rate × AHT + (1 − connect rate) × seconds per
      unconnected attempt, outbound utilisation (capacity is in attempts, like the forecast).

    A multi-channel (Blended) plan mixes units (calls and items), so it has no single
    capacity figure (blank).
    """
    cap: dict[str, float | None] = {p: None for p in ids}
    if len(ctx.channels) != 1:
        return cap
    channel = ctx.channels[0]
    kind = channel_kind(channel)
    aht = _wavg(dem.fw_avg.get("Forecast AHT/SUT", {}), ids, grain)
    past = [w.isoformat() for w in ctx.span.weeks if w < ctx.week(ctx.today)]
    real_aht = _wavg(dem.fw_avg.get("Actual AHT/SUT", {}), past, "week")
    connect = _wavg(dem.fw_avg.get("Connect Rate %", {}), ids, grain)
    wd = ctx.workdays(channel)
    hours = {p: ctx.avail_hours(p, grain) for p in ids}

    def handled(d: dt.date, p: str) -> float:
        """Contacts the period's supply handles at day ``d``'s Settings, shrinkage and AHT (a
        completed week: its actual shrinkage and AHT, where uploaded)."""
        s, a = ctx.settings(d), real_aht.get(ctx.week(d).isoformat()) or aht[p]
        if kind == "chat":
            util = frac(s.get("util_chat"), 0.85)
            work = a / float(to_float(s.get("chat_concurrency"), 1.5) or 1.5)
        elif kind == "ob":
            util = frac(s.get("util_ob"), 0.85)
            cr = (connect.get(p) if connect.get(p) is not None else 100.0) / 100.0
            work = cr * a + (1 - cr) * max(to_float(s.get("ob_attempt_sec"), 0.0) or 0.0, 0.0)
        else:
            util = frac(s.get("occupancy_cap_voice"), 0.85)
            work = a
        return supply[p] * hours[p] * (1 - ctx.worked_shrink(d, channel)) * max(util, 0.05) * 3600.0 / max(work, 1e-9)

    days_in = ctx.days_in(grain)
    for p in ids:
        if not aht.get(p):
            continue
        ds = [d for d in days_in[p] if ctx.is_workday(d, wd)] or days_in[p]
        cap[p] = sum(handled(d, p) for d in ds) / len(ds)
    return cap


# Rows that go with "Projected Service Level" (review RB-14: one service-level row; the
# former "SL @ Projected Supply %" row became "Projected Service Level" itself).
SL_ROW = "Projected Service Level"
SL_SUPPLY_ROWS = ["Projected ASA (s)", "Projected SL Gap vs Target (pts)"]


def _sl_channel(ctx: Ctx) -> str | None:
    """Channel kind the staff-to-target service level applies to: a single-channel
    Volume Based Voice or Chat plan, or Outbound on the Erlang dialler model.
    Back Office already reports its service level as % within TAT."""
    if ctx.ptype != "Volume Based" or len(ctx.channels) != 1:
        return None
    kind = channel_kind(ctx.channels[0])
    if kind in ("voice", "chat"):
        return kind
    if kind == "ob" and ob_model(ctx.settings(ctx.span.days[0])) == "erlang":
        return kind
    return None


def _split_agents(agents: float) -> tuple[int, float]:
    """Whole agents and the fraction above them (a fraction under 1e-9 counts as none)."""
    a = max(agents, 0.0)
    n = int(math.floor(a + 1e-9))
    f = a - n
    return n, (f if 1e-9 < f < 1 else 0.0)


def _lerp(lo: float, hi: float, f: float) -> float:
    return lo + f * (hi - lo)


def _erlang_at(agents: float, traffic: float, aht: float, sl_sec: float) -> tuple[float, float]:
    """(service level, ASA seconds) for a fractional number of agents. 30.4 agents in an
    interval is 30 agents all interval plus one for 40% of it, so the result is
    interpolated between 30 and 31 whole agents (review RB5-6; flooring made the service
    level a staircase that ignored up to one agent per interval). ASA stays infinite
    (shown blank) while the lower whole number cannot keep up with the calls."""
    n, f = _split_agents(agents)
    sl0, asa0 = service_level(n, traffic, aht, sl_sec), average_speed_of_answer(n, traffic, aht)
    if not f:
        return sl0, asa0
    sl1, asa1 = service_level(n + 1, traffic, aht, sl_sec), average_speed_of_answer(n + 1, traffic, aht)
    asa = _lerp(asa0, asa1, f) if math.isfinite(asa0) and math.isfinite(asa1) else math.inf
    return _lerp(sl0, sl1, f), asa


def _queue_model_meta(ctx: Ctx) -> list[dict] | None:
    """Erlang A settings in force for the plan's Voice/Chat channels (for the plan's note):
    one entry per channel and distinct setting, with the first week it applies from."""
    if ctx.ptype != "Volume Based":
        return None
    out: list[dict] = []
    for channel in ctx.channels:
        kind = channel_kind(channel)
        if kind not in QUEUE_MODEL_KEY:
            continue
        last = None
        for w in ctx.span.weeks:
            qa = erlang_a_params(ctx.settings(w), kind)
            if qa != last and qa is not None:
                out.append({"channel": canon_channel(channel), "model": "erlang_a", "from_week": w.isoformat(),
                            "patience_sec": qa[0], "max_abandon_pct": None if qa[1] is None else qa[1] * 100})
            last = qa
    return out or None


def _erlang_a_at(agents: float, traffic: float, aht: float, sl_sec: float, patience: float,
                 with_asa: bool = True) -> tuple[float, float, float]:
    """Erlang A (service level, ASA seconds of answered callers, abandon rate) for a
    fractional number of agents (interpolated between whole agents, as for Erlang C). ASA is NaN
    with ``with_asa=False`` (skips its integral where the caller does not use it)."""
    n, f = _split_agents(agents)
    r = erlang_a(n, traffic, aht, patience, sl_sec, with_asa=with_asa)
    if not f:
        return r.service_level, r.asa_seconds, r.prob_abandon
    # Interpolated between the whole-agent values, as for Erlang C (review RB5-6).
    q = erlang_a(n + 1, traffic, aht, patience, sl_sec, with_asa=with_asa)
    asa = (_lerp(r.asa_seconds, q.asa_seconds, f) if math.isfinite(r.asa_seconds) and math.isfinite(q.asa_seconds)
           else q.asa_seconds if with_asa else r.asa_seconds)
    return _lerp(r.service_level, q.service_level, f), asa, _lerp(r.prob_abandon, q.prob_abandon, f)


def _sl_at_supply(ctx: Ctx, dem: Demand, sup: Supply, ot_day: dict[dt.date, float], ids: list[str],
                  grain: str) -> dict[str, dict[str, Any]] | None:
    """Service level and ASA the projected supply gives ("staff to target" in reverse).

    1. Productive agent-hours per week = sum over its days of
       (supply FTE x FT weekly hours / working days + overtime hours) x (1 - shrinkage),
       the same hours the "Projected Supply HC" row stands for.
    2. They are scheduled to the forecast's shape: each day of the week gets a share in
       proportion to its required productive hours, and within a day with interval
       demand, each interval in proportion to its required agents.
    3. Erlang C per interval (or, for daily/weekly/monthly volume, per day with the
       contacts spread evenly over the open hours) gives SL and ASA; periods are
       contact-weighted averages. ASA is blank when any contacts face an unstable
       queue (fewer agents than the workload).
    4. Where the channel's queue model is Erlang A (callers hang up after a mean
       patience), Erlang A replaces Erlang C in step 3: SL = answered within the
       threshold / offered, ASA = mean wait of answered callers, and two more rows give
       the abandon rate at the projected supply and at the required staffing.
    """
    kind = _sl_channel(ctx)
    if kind is None:
        return None
    days = ctx.span.days
    agent_h: dict[dt.date, float] = {}
    for w in ctx.span.weeks:
        wk = [w + dt.timedelta(days=i) for i in range(7)]
        hours = 0.0
        # Closed holidays are paid but not worked: the week's hours shrink with them.
        avail = ctx.avail_hours(w.isoformat(), "week")
        staffed = ctx.level_days(wk)
        for d in wk:
            base = 0.0 if d not in staffed else max(sup.production.get(d, 0.0) - sup.sda_loss.get(d, 0.0), 0.0) + sup.nesting_eff.get(d, 0.0)
            hours += (base * avail / len(staffed) + ot_day.get(d, 0.0)) * (1 - ctx.worked_shrink(d))
        need = {d: dem.prod_hours.get(d, 0.0) for d in wk}
        tot = sum(need.values())
        for d in wk:
            agent_h[d] = hours * need[d] / tot if tot > 0 else 0.0
            if kind == "ob":
                # Time on unconnected dials answers no connected call (RB6-2).
                agent_h[d] = max(agent_h[d] - dem.ob_dial_hours.get(d, 0.0), 0.0)
    num_sl = {p: 0.0 for p in ids}
    num_asa = {p: 0.0 for p in ids}
    num_tgt = {p: 0.0 for p in ids}
    wsum = {p: 0.0 for p in ids}
    unstable = {p: False for p in ids}
    # Erlang A only: abandon rate at the projected supply and at the required staffing
    # (contact-weighted like the service level; ``ab_w`` = contacts under Erlang A).
    num_ab = {p: 0.0 for p in ids}
    num_ab_req = {p: 0.0 for p in ids}
    ab_w = {p: 0.0 for p in ids}
    any_a = False
    fc = dem.fw_day.get("Connected Contacts (#)" if kind == "ob" else "Forecast", {})
    aht_day = dem.fw_avg.get("Forecast AHT/SUT", {})
    for d in days:
        p = period_of(d, grain, ctx.shift)
        if p not in wsum:
            continue
        s = ctx.settings(d)
        # This channel kind's own spacing, else Settings: never another channel's (review on #94).
        ivl_min = interval_length(ctx, d, {d: dem.ivl_by_kind[(kind, d)]} if (kind, d) in dem.ivl_by_kind else None)
        if kind == "ob":
            target = 1.0 - min(max(_rate(s.get("ob_abandon_rate"), 0.03), 0.001), 0.5)
            sl_sec = OB_ANSWER_SECONDS
        else:
            target = frac(s.get("target_sl"), 0.8) or 0.8
            sl_sec = float(to_float(s.get("sl_seconds"), 20) or 20)
        qa = erlang_a_params(s, kind)
        # (contacts, agents, traffic, aht, agents required)
        points: list[tuple[float, float, float, float, float]] = []
        slots = {i: v for i, v in (dem.interval.get(d) or {}).items() if v.get("_traffic")}
        if slots:
            # Agents answering contacts: dialling agents (outbound) are already out of agent_h.
            answering = {i: max(v.get("Agents Required (#)", 0.0) - v.get("_dial_agents", 0.0), 0.0) for i, v in slots.items()}
            req = sum(answering.values())
            for i, v in slots.items():
                agents = agent_h.get(d, 0.0) * (answering[i] / req if req else 0.0) / (ivl_min / 60.0)
                contacts = v["_traffic"] * ivl_min * 60.0 / v["_aht"]
                points.append((contacts, agents, v["_traffic"], v["_aht"], answering[i]))
            sl_sec = next(iter(slots.values())).get("_sl_seconds", sl_sec)
        else:
            vol = fc.get(d, 0.0)
            vw = aht_day.get(d)
            if vol <= 0 or not vw or not vw[1]:
                continue
            aht = vw[0] / vw[1]
            if kind == "chat":
                aht /= float(to_float(s.get("chat_concurrency"), 1.5) or 1.5)
            aht = max(aht, 1.0)
            open_h = open_hours(s, "Outbound" if kind == "ob" else "Voice", d.weekday())
            n_ivl = max(open_h * 60.0 / ivl_min, 1.0)
            traffic = vol / n_ivl * aht / (ivl_min * 60.0)
            points.append((vol, agent_h.get(d, 0.0) / max(open_h, 1e-9), traffic, aht,
                           max(dem.prod_hours.get(d, 0.0) - dem.ob_dial_hours.get(d, 0.0), 0.0) / max(open_h, 1e-9)))
        for contacts, agents, traffic, aht, agents_req in points:
            if contacts <= 0:
                continue
            if qa is not None:
                any_a = True
                sl_v, asa_v, ab_v = _erlang_a_at(agents, traffic, aht, sl_sec, qa[0])
                num_ab[p] += contacts * ab_v
                num_ab_req[p] += contacts * _erlang_a_at(agents_req, traffic, aht, sl_sec, qa[0], with_asa=False)[2]
                ab_w[p] += contacts
            else:
                sl_v, asa_v = _erlang_at(agents, traffic, aht, sl_sec)
            wsum[p] += contacts
            num_sl[p] += contacts * sl_v
            num_tgt[p] += contacts * target
            if math.isinf(asa_v):
                unstable[p] = True
            else:
                num_asa[p] += contacts * asa_v
    sl = {p: (num_sl[p] / wsum[p] * 100.0) if wsum[p] else None for p in ids}
    out = {
        SL_ROW: sl,
        SL_SUPPLY_ROWS[0]: {p: (num_asa[p] / wsum[p]) if wsum[p] and not unstable[p] else None for p in ids},
        SL_SUPPLY_ROWS[1]: {p: (sl[p] - num_tgt[p] / wsum[p] * 100.0) if wsum[p] else None for p in ids},
    }
    if any_a:
        # Periods (or the parts of them) still on Erlang C have no abandonment to report.
        out[ABANDON_ROW] = {p: (num_ab[p] / ab_w[p] * 100.0) if ab_w[p] else None for p in ids}
        out[ABANDON_REQ_ROW] = {p: (num_ab_req[p] / ab_w[p] * 100.0) if ab_w[p] else None for p in ids}
    return out


# Level rows of an interval slot (agents, FTE, traffic): they apply in each slot a coarser row
# covers, while its contacts are split between them (RB9-4, RB10-4).
_LEVEL_ROWS = ("Productive FTE Demand (#)", "Total FTE Demand (#)", "FTE Required (#)", "Deflected FTE Demand (#)")


def _weighted_slot_aht(slots: dict[str, dict]) -> dict[str, dict]:
    """A slot's Forecast AHT/SUT over all its channels, contact-weighted (RC11-6: a blended
    slot added the channels' Forecast but showed one channel's AHT, 300 s against 438.5 s)."""
    for v in slots.values():
        # The AHT each channel shows on its own row (as typed, before chat concurrency).
        qs = [(float(q.get("volume") or 0.0), q.get("aht_shown", q.get("aht")))
              for q in (v.get("_queues") or {}).values() if isinstance(q, dict)]
        qs = [(vol, float(a)) for vol, a in qs if a is not None]
        w = sum(vol for vol, _ in qs)
        if len(qs) > 1 and w > 0:
            v["Forecast AHT/SUT"] = sum(vol * a for vol, a in qs) / w
    return slots


def _add_day_queues(ctx: Ctx, dem: Demand, day: dt.date) -> dict[str, dict]:
    """The day's interval slots plus every Voice/Chat channel sized from day totals (no interval
    rows that day), as the same queue in each interval of its open day, starting with the day's
    first interval of data (its opening time, else 08:00, when there is none): RC10-7, a blended plan's daily Chat was
    left out of the interval view without a word, half the day's requirement."""
    slots = {k: {**v, "_queues": dict(v.get("_queues") or {})} for k, v in dem.interval.get(day, {}).items()}
    have = {ch for v in slots.values() for ch in (v.get("_queues") or {})}
    first = min(slots) if slots else opens_at(ctx.settings(day), day.weekday())
    h0, m0 = (int(x) for x in first.split(":")[:2])
    for (d, ch), q in dem.day_queues.items():
        if d != day or ch in have or q["agents"] <= 0:
            continue
        n, mins = int(q["slots"]), int(q["minutes"])
        # The whole open day fits before midnight: a late first slot moves the block earlier
        # (RB11-12: starting at 18:00 cut a 10-hour day at midnight, 600 of 840 contacts).
        start = max(min(h0 * 60 + m0, 24 * 60 - n * mins), 0)
        exact = float(q.get("exact") or n)
        for k in range(n):
            tm = start + k * mins
            if tm >= 24 * 60:
                break
            # The last slot of a day that is not a whole number of intervals carries its part, so
            # the slots add up to the day (RB12-12).
            f = min(max(exact - k, 0.0), 1.0) if k == n - 1 else 1.0
            key = f"{tm // 60:02d}:{tm % 60:02d}"
            slot = slots.setdefault(key, {"_queues": {}})
            slot.setdefault("_queues", {})[ch] = {"volume": q["contacts"] * f, "gross": q["gross"] * f,
                                                  "contacts": q["contacts"] * f,
                                                  "agents": q["agents"] * f, "traffic": q["traffic"] * f, "aht": q["aht"],
                                                  "aht_shown": q.get("aht_shown", q["aht"]),
                                                  "sl_seconds": q["sl_seconds"], "sl_req": q["sl_req"],
                                                  # The part of the interval it covers, so a finer grid
                                                  # spreads it only over that part (review on #143).
                                                  "occupancy": q["occupancy"], "minutes": max(int(round(mins * f)), 1),
                                                  "fte": q["fte"] * f,
                                                  "patience": q.get("patience"), "ab_req": q.get("ab_req")}
            slot["Forecast"] = slot.get("Forecast", 0.0) + q["contacts"] * f
            if ctx.defl_active:
                slot["Gross Forecast Volume"] = slot.get("Gross Forecast Volume", 0.0) + q["gross"] * f
                slot["Deflected Volume (#)"] = slot.get("Deflected Volume (#)", 0.0) + (q["gross"] - q["contacts"]) * f
            slot["Agents Required (#)"] = slot.get("Agents Required (#)", 0.0) + q["agents"] * f
            slot["FTE Required (#)"] = slot.get("FTE Required (#)", 0.0) + q["fte"] * f
            slot["_traffic"] = slot.get("_traffic", 0.0) + q["traffic"] * f
            if q.get("patience") is not None:
                slot.setdefault("_patience", q["patience"])
                slot.setdefault(ABANDON_REQ_ROW, q["ab_req"] * 100)
            slot.setdefault("Occupancy", q["occupancy"] * 100)
            slot.setdefault("SL at Required Staffing", q["sl_req"] * 100)
            slot.setdefault("_aht", q["aht"])
            slot.setdefault("_sl_seconds", q["sl_seconds"])
            slot.setdefault("Forecast AHT/SUT", q.get("aht_shown", q["aht"]))   # as typed, like every row
    return slots


def _spread_coarse_queues(slots: dict[str, dict], grid: int) -> dict[str, dict]:
    """The interval view lays out the finest grid of the day (e.g. Voice every 15 minutes); a
    coarser channel's row (Chat every 30) covers several of its slots. Its levels (agents, FTE,
    traffic, an FTE-demand plan's FTE) apply in each slot it spans and its counts (contacts,
    gross and deflected volume) are split between them (RB9-4: Chat counted only in its start
    slot, so the requirement saw-toothed 14.29 / 8.57; RB10-4/RB10-5: gross volume, deflection
    and FTE-demand plans too)."""
    def coarse(v: dict) -> bool:
        return any(int(q.get("minutes", grid)) > grid
                   for q in list((v.get("_queues") or {}).values()) + list((v.get("_levels") or {}).values()))

    if not slots or not any(coarse(v) for v in slots.values()):
        return slots
    out = {k: {**v, "_queues": dict(v.get("_queues") or {}), "_levels": dict(v.get("_levels") or {})}
           for k, v in slots.items()}

    def later(start: str, n: int) -> list[str]:
        h, m = (int(x) for x in start.split(":")[:2])
        keys = []
        for k in range(1, n):
            tm = h * 60 + m + k * grid
            if tm < 24 * 60:
                keys.append(f"{tm // 60:02d}:{tm % 60:02d}")
        return keys

    for start, vals in slots.items():
        for ch, q in (vals.get("_queues") or {}).items():
            n = int(q.get("minutes", grid)) // grid
            if n <= 1:
                continue
            agents = float(q.get("agents") or 0.0)
            # This channel's own FTE (its own shrinkage), not the blended slot's.
            fte = float(q["fte"]) if q.get("fte") is not None else agents
            dial = float(q.get("dial") or 0.0)      # agents on unconnected dials (outbound)
            vol = float(q.get("volume", q.get("contacts")) or 0.0)
            gross = float(q.get("gross", vol) or 0.0)
            share = {"Forecast": vol, "Gross Forecast Volume": gross, "Deflected Volume (#)": gross - vol}
            sub = {**q, "contacts": float(q.get("contacts") or 0.0) / n, "volume": vol / n, "gross": gross / n}
            out[start]["_queues"][ch] = sub
            for row, total in share.items():
                if row in out[start]:
                    out[start][row] -= total * (n - 1) / n
            for key in later(start, n):
                slot = out.setdefault(key, {"_queues": {}, "_levels": {}})
                slot.setdefault("_queues", {})[ch] = sub
                slot["Agents Required (#)"] = slot.get("Agents Required (#)", 0.0) + agents + dial
                if dial:
                    slot["_dial_agents"] = slot.get("_dial_agents", 0.0) + dial
                slot["FTE Required (#)"] = slot.get("FTE Required (#)", 0.0) + fte
                slot["_traffic"] = slot.get("_traffic", 0.0) + float(q.get("traffic") or 0.0)
                for row, total in share.items():
                    if row in vals:
                        slot[row] = slot.get(row, 0.0) + total / n
                for row in ("Occupancy", "SL at Required Staffing", "_aht", "_sl_seconds", "Forecast AHT/SUT"):
                    if row not in slot and row in vals:
                        slot[row] = vals[row]
        for ch, lv in (vals.get("_levels") or {}).items():
            n = int(lv.get("minutes", grid)) // grid
            if n <= 1:
                continue
            for key in later(start, n):
                slot = out.setdefault(key, {"_queues": {}, "_levels": {}})
                slot.setdefault("_levels", {})[ch] = lv
                for row in _LEVEL_ROWS:
                    if row in lv and row in vals:
                        slot[row] = slot.get(row, 0.0) + lv[row]
                if "Planned Shrinkage %" in vals and "Planned Shrinkage %" not in slot:
                    slot["Planned Shrinkage %"] = vals["Planned Shrinkage %"]
    return out


def _interval_grid(ctx: Ctx, dem: Demand, day: dt.date) -> int:
    """Minutes per column of the interval view: the finest grid every channel's rows fall on
    (hourly rows from 08:30 need half hours; Voice every 10 and Chat every 15 minutes need 5).
    Each channel counts with its most common start, so one stray row does not split the grid
    (RB9-3)."""
    base = interval_length(ctx, day, dem.ivl_minutes)
    starts: dict[str, Counter] = {}
    for key, v in dem.interval.get(day, {}).items():
        for ch, q in [*(v.get("_queues") or {}).items(), *(v.get("_levels") or {}).items()]:
            n = int(q["minutes"])
            starts.setdefault(ch, Counter())[(n, hhmm_minutes(key) % n)] += 1
    parts = [m for c in starts.values() for m in c.most_common(1)[0][0]]
    parts += [int(q["minutes"]) for (d, _ch), q in dem.day_queues.items() if d == day]
    grid = math.gcd(base, *parts)
    return grid if grid >= 5 else base


def _interval_view(ctx: Ctx, dem: Demand, interval_date: str | None, gross_dem: Demand | None = None) -> dict:
    day = to_date(interval_date) or ctx.span.days[0]
    ivl_min = _interval_grid(ctx, dem, day)
    ids = [f"{(m // 60):02d}:{(m % 60):02d}" for m in range(0, 24 * 60, ivl_min)]
    slots = _weighted_slot_aht(_spread_coarse_queues(_add_day_queues(ctx, dem, day), ivl_min))
    # Scheduled agents per interval from the shift roster, if one is loaded.
    scheduled = _scheduled_agents(ctx, day, ids, ivl_min)
    shr = ctx.worked_shrink(day)      # of the scheduled agents
    metrics: dict[str, dict[str, Any]] = {}
    for ivl, vals in slots.items():
        for k, v in vals.items():
            metrics.setdefault(k, {})[ivl] = v
    multi_queue = ctx.ptype != "FTE Demand Based" and any(len(v.get("_queues") or {}) > 1 for v in slots.values())
    if ctx.ptype == "FTE Demand Based":
        fw_spec = ["Productive FTE Demand (#)", "Total FTE Demand (#)", "Planned Shrinkage %"]
        req = metrics.get("Total FTE Demand (#)", {})
        upper_spec = ["FTE Required (#)", "Productive FTE Required (#)", "Scheduled Agents (#)", "Scheduled Productive Agents (#)", "FTE Over/Under (#)"]
        up = {
            "FTE Required (#)": req,
            "Productive FTE Required (#)": metrics.get("Productive FTE Demand (#)", {}),
        }
        prod_req = metrics.get("Productive FTE Demand (#)", {})
    else:
        fw_spec = ["Forecast", "Forecast AHT/SUT", "Agents Required (#)", "Occupancy"]
        req = metrics.get("FTE Required (#)", {})
        # Projected SL is the SL the scheduled agents deliver; without a schedule only
        # the SL at the required staffing is known (always at or above target).
        sl_row = "Projected Service Level" if scheduled is not None else "SL at Required Staffing"
        upper_spec = ["FTE Required (#)", "Agents Required (#)", "Scheduled Agents (#)", "Scheduled Productive Agents (#)", "FTE Over/Under (#)", sl_row]
        up = {"FTE Required (#)": req, "Agents Required (#)": metrics.get("Agents Required (#)", {}),
              "SL at Required Staffing": metrics.get("SL at Required Staffing", {})}
        prod_req = metrics.get("Agents Required (#)", {})
        erlang_a_on = any("_patience" in v for v in slots.values())
        if multi_queue:
            _multi_queue_rows(slots, metrics, scheduled, shr, upper_spec, up)
        elif scheduled is not None:
            up["Projected Service Level"] = {
                # Outbound: agents dialling unconnected attempts cannot answer connected ones (RB7-13).
                i: _erlang_at(max(scheduled.get(i, 0.0) * (1 - shr) - v.get("_dial_agents", 0.0), 0.0), v["_traffic"], v["_aht"],
                              v["_sl_seconds"])[0] * 100
                for i, v in slots.items() if "_traffic" in v and "_patience" not in v}
        if erlang_a_on and not multi_queue:
            # Erlang A: the abandon rate at the required staffing, and (with a schedule) the
            # service level and abandon rate the scheduled agents give.
            up[ABANDON_REQ_ROW] = metrics.get(ABANDON_REQ_ROW, {})
            if scheduled is not None:
                up[ABANDON_ROW] = {}
                for i, v in slots.items():
                    if "_patience" in v:
                        sl_v, _asa, ab_v = _erlang_a_at(scheduled.get(i, 0.0) * (1 - shr), v["_traffic"], v["_aht"],
                                                        v["_sl_seconds"], v["_patience"], with_asa=False)
                        up["Projected Service Level"][i] = sl_v * 100
                        up[ABANDON_ROW][i] = ab_v * 100
                upper_spec.append(ABANDON_ROW)
            upper_spec.append(ABANDON_REQ_ROW)
    if gross_dem is not None:
        # Deflection: what the initiatives remove in each interval, and the FTE that saves.
        cut_row = "Deflected FTE Demand (#)" if ctx.ptype == "FTE Demand Based" else "Deflected Volume (#)"
        fw_spec.insert(1, cut_row)
        # The gross grid is spread like the net one, so both compare slot by slot (RB10-4).
        g_slots = _spread_coarse_queues(_add_day_queues(ctx, gross_dem, day), ivl_min)
        up[FTE_SAVED_ROW] = {i: (g_slots.get(i, {}).get("FTE Required (#)", 0.0) - slots.get(i, {}).get("FTE Required (#)", 0.0))
                             for i in set(g_slots) | set(slots)}
        upper_spec.insert(1, FTE_SAVED_ROW)
    if scheduled is not None:
        up["Scheduled Agents (#)"] = scheduled
        up["Scheduled Productive Agents (#)"] = {i: v * (1 - shr) for i, v in scheduled.items()}
        up["FTE Over/Under (#)"] = {i: (scheduled.get(i, 0.0) * (1 - shr) - (prod_req.get(i) or 0.0)) for i in ids if i in prod_req or scheduled.get(i)}
    fw_rows = _grid(fw_spec, metrics, ids)
    upper_rows = _grid(upper_spec, up, ids)
    empty = {k: _grid(TABLE_SPEC[k], {}, ids) for k in TABLE_SPEC}
    multi_meta = {}
    if multi_queue:
        multi_meta = {"queue_note": ("Several channels: service level and occupancy combine the channels' own queues "
                                     "(weighted by contacts and agents); abandon rates are per channel.")}
    return {
        "grain": "interval",
        "upper": upper_rows,
        "tables": {"fw": fw_rows, **empty},
        "meta": {"demand_grain": dem.grain_in or None, "periods": ids, "interval_date": day.isoformat(),
                 "has_interval_demand": bool(slots), "has_schedule": scheduled is not None, "plan_type": ctx.ptype,
                 # The requirement always comes from interval demand (the uploaded interval FTE
                 # demand, or interval volume for volume plans); the shift schedule only adds
                 # scheduled agents (supply) for comparison.
                 "requirement_source": (("interval_fte_demand" if ctx.ptype == "FTE Demand Based" else "interval_volume")
                                        if slots else None),
                 **multi_meta,
                 "interval_days": sorted(d.isoformat() for d, v in dem.interval.items() if v)},
    }


def _multi_queue_rows(slots: dict, metrics: dict, scheduled: dict | None, shr: float, upper_spec: list[str],
                      up: dict) -> None:
    """Interval view of a plan with several queued channels (R4-9). Each channel keeps its
    own queue: SL at Required Staffing and Projected Service Level are the channels'
    service levels weighted by their contacts, Occupancy is answered workload over all
    agents, and abandon rates are shown per Erlang A channel ("Abandon % at Required —
    Voice"); channels on Erlang C have no abandonment modelled. Scheduled agents are
    shared between the channels in proportion to their required agents."""
    sl_req: dict[str, float] = {}
    occ: dict[str, float] = {}
    ab_req: dict[str, dict[str, float]] = {}
    proj_sl: dict[str, float] = {}
    proj_ab: dict[str, dict[str, float]] = {}
    for i, v in slots.items():
        queues = v.get("_queues") or {}
        if not queues:
            continue
        contacts = sum(q["contacts"] for q in queues.values())
        agents = sum(q["agents"] for q in queues.values())
        if contacts > 0:
            sl_req[i] = sum(q["contacts"] * q["sl_req"] for q in queues.values()) / contacts * 100
        if agents > 0:
            occ[i] = sum(q["occupancy"] * q["agents"] for q in queues.values()) / agents * 100
        for ch, q in queues.items():
            if q["ab_req"] is not None:
                ab_req.setdefault(ch, {})[i] = q["ab_req"] * 100
        if scheduled is not None:
            have = scheduled.get(i, 0.0) * (1 - shr)
            num = 0.0
            for ch, q in queues.items():
                share = have * (q["agents"] / agents if agents else 1.0 / len(queues))
                if q["patience"] is not None:
                    sl_v, _asa, ab_v = _erlang_a_at(share, q["traffic"], q["aht"], q["sl_seconds"], q["patience"],
                                                    with_asa=False)
                    proj_ab.setdefault(ch, {})[i] = ab_v * 100
                else:
                    sl_v = _erlang_at(share, q["traffic"], q["aht"], q["sl_seconds"])[0]   # interpolated (RB5-6)
                num += q["contacts"] * sl_v
            if contacts > 0:
                proj_sl[i] = num / contacts * 100
    metrics["Occupancy"] = occ
    up["SL at Required Staffing"] = sl_req
    if scheduled is not None:
        up["Projected Service Level"] = proj_sl
    for ch in sorted(ab_req):
        name = f"{ABANDON_REQ_ROW} — {ch}"
        up[name] = ab_req[ch]
        upper_spec.append(name)
    for ch in sorted(proj_ab):
        name = f"{ABANDON_ROW} — {ch}"
        up[name] = proj_ab[ch]
        upper_spec.append(name)


def _scheduled_agents(ctx: Ctx, day: dt.date, ids: list[str], ivl_min: int) -> dict[str, float] | None:
    """Agents on shift per interval: the day's shifts plus the previous day's shifts
    that run past midnight. A shift covering part of an interval counts pro rata."""
    prev = day - dt.timedelta(days=1)
    rows = [(r_, 0 if d_ == day else -24 * 60) for r_ in ctx.inputs.schedule
            if (d_ := to_date(pick(r_, "date"))) in (day, prev)]
    if not any(off == 0 for _, off in rows) and not any(_overnight(r_) for r_, _ in rows):
        return None
    out = {i: 0.0 for i in ids}
    for row, offset in rows:
        span = _shift_minutes(row)
        if span is None:
            continue
        start, end = span[0] + offset, span[1] + offset
        for i in ids:
            m = hhmm_minutes(i)
            overlap = min(end, m + ivl_min) - max(start, m)
            if overlap > 0:
                out[i] += overlap / ivl_min
    return out


def _shift_minutes(row: dict) -> tuple[int, int] | None:
    """(start, end) minutes from the shift date's midnight; end > 24h for overnight shifts."""
    entry = str(pick(row, "entry", "shift") or "").strip()
    if "-" not in entry:
        return None
    sides = entry.split("-", 1)
    a, b = (to_hhmm(x) for x in sides)
    if not a or not b:
        return None
    start, end = hhmm_minutes(a), hhmm_minutes(b)
    marked = [bool(HALF_DAY.search(x)) for x in sides]
    if marked[0] != marked[1]:
        # One side has no AM or PM ("9:00-5:00 PM", "10:00 PM-6:00"): take the half of the day
        # that makes a shift of 12 hours at most. 13:00 and later say their half themselves.
        if not marked[0] and 60 <= start < 780 and (end - start) % 1440 not in range(1, 721):
            start = (start + 720) % 1440
        elif not marked[1] and 60 <= end < 780 and (end - start) % 1440 not in range(1, 721):
            end = (end + 720) % 1440
    if end <= start:
        end += 24 * 60
    return start, end


def _overnight(row: dict) -> bool:
    span = _shift_minutes(row)
    return span is not None and span[1] > 24 * 60
