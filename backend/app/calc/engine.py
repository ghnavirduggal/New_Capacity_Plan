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
  hours × days/7). Coarser inputs (week/month) are spread evenly over the
  working days of the period, so totals are preserved at every grain.
* Supply is a daily headcount (FTE-weighted for part-timers) built from the
  plan roster, new-hire classes (training → nesting → production with
  throughput and nesting productivity), planned attrition for future weeks,
  actual leavers from the roster, tactical HC overrides and overtime. Period
  supply = average daily FTE in the period.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Any, Callable

from ..erlang import required_agents, service_level
from .util import (
    canon_channel,
    detect_grain,
    channel_kind,
    daterange,
    days_in_month,
    frac,
    hhmm_minutes,
    monday,
    month_start,
    pick,
    plan_channels,
    r,
    to_date,
    to_float,
    to_hhmm,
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
        "FTE Required @ Forecast Volume", "FTE Required @ Actual Volume", "FTE Over/Under vs MTP",
        "FTE Over/Under vs Tactical", "FTE Over/Under vs Budgeted", "Projected Supply HC",
        "Projected Handling Capacity (#)", "Projected Service Level",
    ],
    "Billable Hours Based": ["Billable FTE Required (#)", "Headcount Required With Shrinkage (#)", "FTE Over/Under (#)", "Projected Supply HC"],
    "FTE Based": ["FTE Required (#)", "FTE Over/Under (#)", "Projected Supply HC"],
    "FTE Based Billable Transaction": ["Billable Transactions", "FTE Required (#)", "FTE Over/Under (#)", "Projected Supply HC"],
    "FTE Demand Based": [
        "FTE Required (#)", "Productive FTE Required (#)", "Projected Supply HC", "Projected Productive FTE (#)",
        "FTE Over/Under (#)", "FTE Over/Under vs Budgeted", "Hiring Need (#)",
    ],
}

TABLE_SPEC = {
    "hc": ["Budgeted HC (#)", "Planned/Tactical HC (#)", "Actual Agent HC (#)", "SME Billable HC (#)"],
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

DEFAULT_SETTINGS: dict[str, Any] = {
    "interval_minutes": 30,
    "hours_per_fte": None,          # not used for FTE: a day is plan FT weekly hours / working days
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
    "bo_hours_per_day": 8,
    "workdays_per_week": 5,
    "nesting_weeks": 0,
    "nesting_productivity_pct": [],
    "throughput_train_pct": 100,
    "throughput_nest_pct": 100,
    "planned_attrition_annual_pct": 0.0,  # annualised %, used when no plan override / history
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
    overrides: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)  # table -> metric -> week -> value


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------

@dataclass
class Span:
    weeks: list[dt.date]
    days: list[dt.date]

    @staticmethod
    def of(plan: dict) -> "Span":
        start = monday(to_date(plan.get("start_week")) or TODAY())
        end = monday(to_date(plan.get("end_week")) or start + dt.timedelta(weeks=11))
        if end < start:
            start, end = end, start
        weeks = [start + dt.timedelta(weeks=i) for i in range((end - start).days // 7 + 1)]
        return Span(weeks, daterange(start, end + dt.timedelta(days=6)))


def period_ids(span: Span, grain: str) -> list[str]:
    if grain == "day":
        return [d.isoformat() for d in span.days]
    if grain == "month":
        seen: list[str] = []
        for d in span.days:
            m = month_start(d).isoformat()
            if m not in seen:
                seen.append(m)
        return seen
    return [w.isoformat() for w in span.weeks]


def default_aht(s: dict, channel: str | None) -> float:
    """Handling time (seconds) to use when the upload has none: Back Office has its own,
    usually much longer, standard unit time; other channels use the general default."""
    if canon_channel(channel or "") == "Back Office":
        bo = to_float(s.get("bo_default_sut_sec"))
        if bo and bo > 0:
            return float(bo)
    return to_float(s.get("default_aht_sec"), 300.0) or 300.0


def period_of(d: dt.date, grain: str) -> str:
    if grain == "day":
        return d.isoformat()
    if grain == "month":
        return month_start(d).isoformat()
    return monday(d).isoformat()


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

class Ctx:
    def __init__(self, inputs: PlanInputs, whatif: dict | None):
        self.inputs = inputs
        self.plan = inputs.plan
        self.ptype = self.plan.get("plan_type") or "Volume Based"
        self.span = Span.of(self.plan)
        self.whatif = whatif or {}
        self.ft_hours = float(to_float(self.plan.get("ft_weekly_hours"), 40.0) or 40.0)
        self.pt_hours = float(to_float(self.plan.get("pt_weekly_hours"), 20.0) or 20.0)
        self.channels = plan_channels(self.plan.get("channel"))
        self._settings_cache: dict[dt.date, dict] = {}
        self.today = TODAY()
        # What-if dials apply to the active (current) week and the future only,
        # never to past periods.
        self.whatif_from = monday(self.today)

    def whatif_on(self, d: dt.date) -> bool:
        return d >= self.whatif_from

    def wf(self, key: str, d: dt.date) -> float:
        """A numeric what-if dial's value on day ``d`` (0 before the active window)."""
        return (to_float(self.whatif.get(key), 0.0) or 0.0) if self.whatif_on(d) else 0.0

    def vol_mult(self, d: dt.date) -> float:
        return max(1.0 + self.wf("vol_delta", d) / 100.0, 0.0)

    def aht_mult(self, d: dt.date) -> float:
        return max(1.0 + self.wf("aht_delta", d) / 100.0, 0.0)

    def settings(self, d: dt.date) -> dict:
        wk = monday(d)
        if wk not in self._settings_cache:
            merged = dict(DEFAULT_SETTINGS)
            merged.update({k: v for k, v in (self.inputs.settings_for(wk) or {}).items() if v not in (None, "")})
            self._settings_cache[wk] = merged
        return self._settings_cache[wk]

    def override(self, table: str, metric: str, week: dt.date) -> float | None:
        return to_float(((self.inputs.overrides.get(table) or {}).get(metric) or {}).get(week.isoformat()))

    # -- shrinkage --------------------------------------------------------
    def shrink(self, d: dt.date, channel: str | None = None) -> float:
        s = self.settings(d)
        ov = self.override("shr", "Planned Shrinkage %", monday(d))
        if ov is None:
            ov = self.override("fw", "Planned Shrinkage %", monday(d))
        if ov is not None:
            # Grid overrides are typed as percentages (the row shows %): 1 means 1%.
            base = min(max(ov / 100.0, 0.0), 0.95)
        else:
            ch = channel or self.channels[0]
            key = {"Chat": "chat_shrinkage_pct", "Outbound": "ob_shrinkage_pct", "Back Office": "bo_shrinkage_pct"}.get(ch, "shrinkage_pct")
            base = frac(s.get(key, s.get("shrinkage_pct")), 0.3)
        delta = self.wf("shrink_delta", d) / 100.0
        return min(max(base + delta, 0.0), 0.95)

    def workdays(self, channel: str | None = None) -> int:
        s = self.settings(self.span.weeks[0])
        key = "bo_workdays_per_week" if (channel or self.channels[0]) == "Back Office" else "workdays_per_week"
        n = int(to_float(s.get(key), 5) or 5)
        return min(max(n, 1), 7)

    def day_hours(self, d: dt.date) -> float:
        """Paid hours per FTE per day: the plan's FT weekly hours / working days per week,
        so day, week and month views agree (Settings 'hours_per_fte' is not used)."""
        return self.ft_hours / self.workdays()

    def is_workday(self, d: dt.date, workdays: int) -> bool:
        return d.weekday() < workdays and d not in self.inputs.holidays

    def paid_hours(self, period: str, grain: str) -> float:
        """Paid hours one FTE provides in the period (within the plan span)."""
        if grain == "day":
            return self.day_hours(dt.date.fromisoformat(period))
        if grain == "month":
            # Same definition as a week: one FTE is paid ft_hours / workdays for
            # each working weekday (holidays still paid), so a flat weekly
            # requirement reads the same in every month.
            m = dt.date.fromisoformat(period)
            return self.month_paid_hours([d for d in self.span.days if month_start(d) == m])
        return self.ft_hours

    def month_paid_hours(self, days: list[dt.date]) -> float:
        wd = self.workdays()
        n = sum(1 for d in days if d.weekday() < wd)
        return self.ft_hours / wd * n if n else self.ft_hours * len(days) / 7.0


# ---------------------------------------------------------------------------
# Spreading coarse inputs onto days
# ---------------------------------------------------------------------------

def spread(ctx: Ctx, start: dt.date, grain: str, value: float, workdays: int) -> dict[dt.date, float]:
    """Distribute a period total evenly across its working days."""
    if grain == "day":
        return {start: value}
    if grain == "week":
        days = [start + dt.timedelta(days=i) for i in range(7)]
    else:  # month
        days = [start.replace(day=i + 1) for i in range(days_in_month(start))]
    work = [d for d in days if ctx.is_workday(d, workdays)] or days
    each = value / len(work)
    return {d: each for d in work}


# ---------------------------------------------------------------------------
# Demand
# ---------------------------------------------------------------------------

@dataclass
class Demand:
    prod_hours: dict[dt.date, float] = field(default_factory=dict)       # productive hours @ forecast
    total_hours: dict[dt.date, float] = field(default_factory=dict)      # incl. shrinkage
    actual_total_hours: dict[dt.date, float] = field(default_factory=dict)
    tactical_total_hours: dict[dt.date, float] = field(default_factory=dict)
    budget_total_hours: dict[dt.date, float] = field(default_factory=dict)
    fw_day: dict[str, dict[dt.date, float]] = field(default_factory=dict)  # summed metrics
    fw_avg: dict[str, dict[dt.date, tuple[float, float]]] = field(default_factory=dict)  # weighted avgs (sum v*w, sum w)
    interval: dict[dt.date, dict[str, dict[str, float]]] = field(default_factory=dict)   # day -> hh:mm -> metrics
    grain_in: str = ""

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


def _rows_by_grain(rows: list[dict]) -> tuple[str, list[tuple[dt.date, str | None, dict]]]:
    parsed = []
    for row in rows:
        d = to_date(pick(row, "date", "week", "month", "day", "start_date"))
        if d is None:
            continue
        parsed.append((d, to_hhmm(pick(row, "interval", "time", "interval_start", "start_time")), row))
    grain = _grain_hint(rows) or detect_grain([p[0] for p in parsed], any(p[1] for p in parsed))
    return grain, parsed


def _volume_demand(ctx: Ctx, dem: Demand) -> None:
    span_days = set(ctx.span.days)
    for channel in ctx.channels:
        workdays = ctx.workdays(channel)
        kind = channel_kind(channel)
        for which in ("forecast", "actual", "tactical"):
            grain, rows = _rows_by_grain(_ts_rows(ctx, channel, which))
            if which == "forecast" and rows:
                dem.grain_in = dem.grain_in or grain
            for d, ivl, row in rows:
                start = d if grain in ("day", "interval") else (monday(d) if grain == "week" else month_start(d))
                vol = to_float(pick(row, "volume", "items", "calls", "vol", "txns", "transactions"), 0.0) or 0.0
                aht = to_float(pick(row, "aht_sec", "sut_sec", "aht", "sut", "avg_aht"), None)
                s = ctx.settings(start)
                if aht is None:
                    aht = default_aht(s, channel)
                # What-if multipliers per day (past days keep the uploaded figures).
                vm = (lambda _d: 1.0) if which == "actual" else ctx.vol_mult  # noqa: E731
                am = (lambda _d: 1.0) if which == "actual" else ctx.aht_mult  # noqa: E731
                shr = ctx.shrink(start, channel)
                if grain == "interval" and kind in ("voice", "chat") and ivl:
                    vol, aht = vol * vm(start), aht * am(start)
                    if start not in span_days:
                        continue
                    ivl_min = int(to_float(s.get("interval_minutes"), 30) or 30)
                    eff_aht = aht / (float(to_float(s.get("chat_concurrency"), 1.5) or 1.5) if kind == "chat" else 1.0)
                    occ = frac(s.get("occupancy_cap_voice" if kind == "voice" else "util_chat"), 0.85)
                    res = required_agents(vol, max(eff_aht, 1.0), ivl_min * 60, frac(s.get("target_sl"), 0.8) or 0.8,
                                          float(to_float(s.get("sl_seconds"), 20) or 20), max(occ, 0.05))
                    hours = res.agents * ivl_min / 60.0
                    if which == "forecast":
                        slot = dem.interval.setdefault(start, {}).setdefault(ivl, {})
                        slot["Forecast"] = slot.get("Forecast", 0.0) + vol
                        slot["Forecast AHT/SUT"] = aht
                        slot["Agents Required (#)"] = slot.get("Agents Required (#)", 0.0) + res.agents
                        slot["FTE Required (#)"] = slot.get("FTE Required (#)", 0.0) + res.agents / (1 - shr)
                        slot["Occupancy"] = res.occupancy * 100
                        slot["SL at Required Staffing"] = res.service_level * 100
                        # Kept for the SL at scheduled staffing (interval view); not shown.
                        slot["_traffic"] = slot.get("_traffic", 0.0) + res.traffic
                        slot["_aht"] = max(eff_aht, 1.0)
                        slot["_sl_seconds"] = float(to_float(s.get("sl_seconds"), 20) or 20)
                    per_day = {start: hours}
                    occ_used = res.occupancy if vol else 0.0
                    vm = am = lambda _d: 1.0  # noqa: E731  (already applied)
                else:
                    util_key = {"voice": "occupancy_cap_voice", "chat": "util_chat", "ob": "util_ob"}.get(kind, "util_bo")
                    util = max(frac(s.get(util_key), 0.85), 0.05)
                    eff_aht = aht / (float(to_float(s.get("chat_concurrency"), 1.5) or 1.5) if kind == "chat" else 1.0)
                    hours = vol * eff_aht / 3600.0 / util
                    per_day = {d_: h * vm(d_) * am(d_) for d_, h in
                               spread(ctx, start, "day" if grain == "interval" else grain, hours, workdays).items()}
                    occ_used = util
                vol_days = {d_: v * vm(d_) for d_, v in spread(ctx, start, "day" if grain == "interval" else grain, vol, workdays).items()}
                for day, h in per_day.items():
                    if day not in span_days:
                        continue
                    total = h / (1 - shr)
                    if which == "forecast":
                        dem.add(dem.prod_hours, day, h)
                        dem.add(dem.total_hours, day, total)
                        dem.fw_wavg("Forecast AHT/SUT", day, aht * am(day), vol_days.get(day, 0.0))
                        dem.fw_wavg("Occupancy", day, occ_used * 100, vol_days.get(day, 0.0))
                    elif which == "actual":
                        dem.add(dem.actual_total_hours, day, total)
                        dem.fw_wavg("Actual AHT/SUT", day, aht, vol_days.get(day, 0.0))
                    else:
                        dem.add(dem.tactical_total_hours, day, total)
                for day, v in vol_days.items():
                    if day in span_days:
                        dem.fw_sum({"forecast": "Forecast", "actual": "Actual Volume", "tactical": "Tactical Forecast"}[which], day, v)
        # Budget requirement: budgeted AHT × forecast volume (workload method).
        for brow in ctx.inputs.budget_rows:
            w = to_date(pick(brow, "week"))
            aht_b = to_float(pick(brow, "budget_aht_sec", "budget_sut_sec"))
            if w and aht_b:
                for i in range(7):
                    dem.fw_wavg("Budgeted AHT/SUT", w + dt.timedelta(days=i), aht_b, 1.0)
    # Budget-volume requirement = forecast hours rescaled by budget AHT / forecast AHT.
    for d, hours in dem.total_hours.items():
        f = dem.fw_avg.get("Forecast AHT/SUT", {}).get(d)
        b = dem.fw_avg.get("Budgeted AHT/SUT", {}).get(d)
        if f and b and f[1] and b[1]:
            dem.budget_total_hours[d] = hours * (b[0] / b[1]) / (f[0] / f[1])


def _fte_input_demand(ctx: Ctx, dem: Demand) -> None:
    """Billable Hours / FTE Based / FTE Billable Transaction: weekly planner inputs."""
    for w in ctx.span.weeks:
        s = ctx.settings(w)
        shr_ov = ctx.override("fw", "Shrinkage", w)
        # Typed as a percentage, like every other % row in the grid (1 means 1%).
        shr = min(max(shr_ov / 100.0, 0.0), 0.95) if shr_ov is not None else ctx.shrink(w)
        training = to_float(ctx.override("fw", "Training", w), 0.0) or 0.0
        weekly_prod_hours = 0.0
        if ctx.ptype == "Billable Hours Based":
            hours = to_float(ctx.override("fw", "Billable Hours", w), None)
            if hours is None:
                hours = _weekly_ts_sum(ctx, w, ("billable_hours", "hours", "volume"))
            weekly_prod_hours = hours or 0.0
            dem.fw_day.setdefault("Billable Hours", {})[w] = weekly_prod_hours
        elif ctx.ptype == "FTE Based":
            fte = to_float(ctx.override("fw", "Billable FTE Required", w), None)
            if fte is None:
                fte = _weekly_ts_sum(ctx, w, ("billable_fte", "fte", "fte_required"))
            weekly_prod_hours = (fte or 0.0) * ctx.ft_hours
            dem.fw_day.setdefault("Billable FTE Required", {})[w] = fte or 0.0
        else:  # FTE Based Billable Transaction
            txns = to_float(ctx.override("fw", "Billable Txns", w), None)
            if txns is None:
                txns = _weekly_ts_sum(ctx, w, ("billable_txns", "txns", "transactions", "items", "volume"))
            sut = to_float(ctx.override("fw", "AHT/SUT", w), None) or default_aht(s, ctx.channels[0] if ctx.channels else "")
            eff_raw = to_float(ctx.override("fw", "Efficiency", w), 85.0) or 85.0
            eff = min(max(eff_raw / 100.0 if eff_raw > 1.5 else eff_raw, 0.05), 1.5)
            weekly_prod_hours = (txns or 0.0) * sut / 3600.0 / max(eff, 0.05)
            dem.fw_day.setdefault("Billable Txns", {})[w] = txns or 0.0
            dem.fw_day.setdefault("AHT/SUT", {})[w] = sut
            dem.fw_day.setdefault("Efficiency", {})[w] = eff * 100
        weekly_prod_hours *= ctx.vol_mult(w) * ctx.aht_mult(w)
        weekly_prod_hours += training * ctx.ft_hours if ctx.ptype != "Billable Hours Based" else training
        dem.fw_day.setdefault("Shrinkage", {})[w] = shr * 100
        dem.fw_day.setdefault("Training", {})[w] = training
        for d, h in spread(ctx, w, "week", weekly_prod_hours, ctx.workdays()).items():
            dem.add(dem.prod_hours, d, h)
            dem.add(dem.total_hours, d, h / (1 - shr))


def _weekly_ts_sum(ctx: Ctx, w: dt.date, names: tuple[str, ...]) -> float | None:
    total, found = 0.0, False
    for channel in ctx.channels:
        grain, rows = _rows_by_grain(_ts_rows(ctx, channel, "forecast"))
        for d, _ivl, row in rows:
            if monday(d) != w:
                continue
            v = to_float(pick(row, *names))
            if v is not None:
                total += v
                found = True
    return total if found else None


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
    parsed = []
    for row in rows:
        d = to_date(pick(row, "date", "week", "month", "start_date"))
        if d is None:
            continue
        parsed.append((d, to_hhmm(pick(row, "interval", "time", "interval_start")), row))
    grain = str(rows[0].get("_grain") or "") if rows else ""
    if grain not in ("interval", "day", "week", "month"):
        grain = _grain_hint(rows) or detect_grain([p[0] for p in parsed], any(p[1] for p in parsed))
    dem.grain_in = grain
    span_days = set(ctx.span.days)
    for d, ivl, row in parsed:
        start = d if grain in ("day", "interval") else (monday(d) if grain == "week" else month_start(d))
        channel = canon_channel(pick(row, "channel") or ctx.channels[0])
        s = ctx.settings(start)
        shr = ctx.shrink(start, channel)
        prod = to_float(pick(row, "productive_fte", "productive", "prod_fte"))
        total = to_float(pick(row, "total_fte", "total", "fte_incl_shrinkage"))
        if row.get("_shrink_source") != "file":
            # Only one figure came from the forecasting team: derive the other
            # with this plan's (effective-dated) shrinkage from Settings.
            if row.get("_given") == "total":
                prod = None
            elif row.get("_given") == "productive":
                total = None
        if prod is None and total is None:
            continue
        if prod is None:
            prod = total * (1 - shr)
        if total is None:
            total = prod / (1 - shr)
        if grain == "interval":
            prod, total = prod * mult(start), total * mult(start)
            ivl_min = int(to_float(s.get("interval_minutes"), 30) or 30)
            factor = ivl_min / 60.0
            if ivl and start in span_days:
                slot = dem.interval.setdefault(start, {}).setdefault(ivl, {})
                slot["Productive FTE Demand (#)"] = slot.get("Productive FTE Demand (#)", 0.0) + prod
                slot["Total FTE Demand (#)"] = slot.get("Total FTE Demand (#)", 0.0) + total
                slot["FTE Required (#)"] = slot.get("FTE Required (#)", 0.0) + total
                slot["Planned Shrinkage %"] = shr * 100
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
        for day, h in spread(ctx, start, g, prod * factor, workdays).items():
            if day in span_days:
                dem.add(dem.prod_hours, day, h * m(day))
        for day, h in spread(ctx, start, g, total * factor, workdays).items():
            if day in span_days:
                dem.add(dem.total_hours, day, h * m(day))
    _apply_fte_delta(ctx, dem)
    # Budget requirement from the budget dataset (headcount) is handled in supply/bva.


def _apply_fte_delta(ctx: Ctx, dem: Demand) -> None:
    """What-if: add (or remove) a flat number of FTE to the demand in every period.

    The delta is total FTE (including shrinkage). It is added as paid hours on each
    working day, so it shows as the same +/- FTE at day, week and month grain."""
    delta = to_float(ctx.whatif.get("fte_delta"), 0.0) or 0.0
    if not delta:
        return
    workdays = ctx.workdays(ctx.channels[0] if ctx.channels else None)
    for d in ctx.span.days:
        if not ctx.is_workday(d, workdays) or not ctx.whatif_on(d):
            continue
        hours = delta * ctx.day_hours(d)
        shr = ctx.shrink(d)
        dem.total_hours[d] = max(dem.total_hours.get(d, 0.0) + hours, 0.0)
        dem.prod_hours[d] = max(dem.prod_hours.get(d, 0.0) + hours * (1 - shr), 0.0)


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
    nesting: dict[dt.date, float] = field(default_factory=dict)       # FTE in nesting (headcount)
    nesting_eff: dict[dt.date, float] = field(default_factory=dict)   # productivity-weighted nesting FTE
    sda_loss: dict[dt.date, float] = field(default_factory=dict)      # FTE lost to the SDA (phase 2) ramp-up
    training: dict[dt.date, float] = field(default_factory=dict)
    actual_hc: dict[dt.date, float] = field(default_factory=dict)     # roster agents in production (past)
    tl_count: dict[dt.date, float] = field(default_factory=dict)
    sme: dict[dt.date, float] = field(default_factory=dict)
    leavers: dict[dt.date, float] = field(default_factory=dict)       # actual (roster)
    planned_leavers: dict[dt.date, float] = field(default_factory=dict)
    planned_attr_pct: dict[dt.date, float] = field(default_factory=dict)  # by week
    events: dict[str, dict[dt.date, float]] = field(default_factory=dict)  # train/nest start/end, nh


def _role(row: dict) -> str:
    return str(pick(row, "role", "position", "job_role") or "agent").strip().lower()


def _fte_weight(ctx: Ctx, row: dict, emp_type: Any = None) -> float:
    status = str(emp_type or pick(row, "ftpt_status", "emp_type", "ft_pt") or "").strip().lower()
    hours = to_float(pick(row, "ftpt_hours", "weekly_hours", "hours"))
    if hours and hours > 0:
        return min(hours / ctx.ft_hours, 1.5)
    if status.startswith("p"):
        return ctx.pt_hours / ctx.ft_hours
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


def _class_dates(ctx: Ctx, c: dict):
    """(training start, training end, nesting start, nesting end, production start) for a class."""
    tr_s = to_date(c.get("training_start"))
    if tr_s is None:
        return None
    s = ctx.settings(tr_s)
    tr_w = to_float(c.get("training_weeks"), None)
    ne_w = to_float(c.get("nesting_weeks"), None)
    tr_e = to_date(c.get("training_end")) or (tr_s + dt.timedelta(weeks=tr_w or 0, days=-1) if tr_w else tr_s)
    ne_s = to_date(c.get("nesting_start")) or (tr_e + dt.timedelta(days=1))
    ne_weeks = ne_w if ne_w is not None else to_float(s.get("nesting_weeks"), 0.0) or 0.0
    ne_e = to_date(c.get("nesting_end")) or (ne_s + dt.timedelta(weeks=ne_weeks, days=-1) if ne_weeks else None)
    prod_s = to_date(c.get("production_start")) or ((ne_e + dt.timedelta(days=1)) if ne_e else ne_s)
    return tr_s, tr_e, ne_s, ne_e, prod_s


def build_supply(ctx: Ctx) -> Supply:
    sup = Supply()
    days = ctx.span.days
    today = ctx.today
    roster = ctx.inputs.roster or []
    roster_classes = {str(pick(r, "class_ref", "class_reference") or "").strip().lower() for r in roster} - {""}
    class_by_ref = {str(c.get("class_reference") or "").strip().lower(): c for c in ctx.inputs.classes}
    class_by_ref.pop("", None)

    # Weekly attrition % applied to future weeks. Sources, in priority order:
    # the plan's "Planned Attrition %" (weekly, per week), the settings
    # "planned_attrition_annual_pct" (annualised), or the recent average of the
    # uploaded attrition history (annualised, as produced by the upload page).
    hist = [to_float(pick(a, "attrition_pct", "attr_pct")) for a in ctx.inputs.attrition_weekly]
    hist = [h for h in hist if h is not None]
    hist_default = (sum(hist[-8:]) / len(hist[-8:]) / 52.0) if hist else None

    def weekly_attr(w: dt.date) -> float:
        ov = ctx.override("attr", "Planned Attrition %", w)
        if ov is not None:
            pct = ov
        else:
            annual = to_float(ctx.settings(w).get("planned_attrition_annual_pct"))
            pct = (annual / 52.0) if annual else (hist_default or 0.0)
        return max(pct + ctx.wf("attr_delta", w), 0.0)

    for w in ctx.span.weeks:
        sup.planned_attr_pct[w] = weekly_attr(w)

    # Cumulative survival factor for future days (planned attrition applies after today).
    # For a plan that starts in the future, the roster also erodes over the weeks
    # between today and the plan start.
    survival: dict[dt.date, float] = {}
    f = 1.0
    if days:
        w = monday(today) + dt.timedelta(weeks=1)
        while w < days[0]:
            f *= max(1.0 - weekly_attr(w) / 100.0, 0.0)
            w += dt.timedelta(weeks=1)
    for d in days:
        w = monday(d)
        if d > today and d.weekday() == 0:
            f *= max(1.0 - sup.planned_attr_pct.get(w, 0.0) / 100.0, 0.0)
        survival[d] = f

    def add(bucket: dict[dt.date, float], d: dt.date, v: float) -> None:
        bucket[d] = bucket.get(d, 0.0) + v

    # --- plan roster -------------------------------------------------------
    for row in roster:
        role = _role(row)
        weight = _fte_weight(ctx, row)
        status = str(pick(row, "current_status", "work_status", "status") or "").strip().lower()
        term = to_date(pick(row, "terminate_date", "termination_date", "exit_date"))
        loa = to_date(pick(row, "loa_date"))
        back = to_date(pick(row, "back_from_loa_date"))
        tr_s = to_date(pick(row, "training_start"))
        tr_e = to_date(pick(row, "training_end"))
        ne_s = to_date(pick(row, "nesting_start"))
        ne_e = to_date(pick(row, "nesting_end"))
        prod_s = to_date(pick(row, "production_start"))
        # Agents linked to a new-hire class take any dates the roster row lacks
        # from that class, so they ramp up through training and nesting.
        cls = class_by_ref.get(str(pick(row, "class_ref", "class_reference") or "").strip().lower())
        if cls and not (tr_s or ne_s or prod_s):
            cd = _class_dates(ctx, cls)
            if cd:
                tr_s, tr_e, ne_s, ne_e, prod_s = cd
        if term:
            if term in survival or ctx.span.days[0] <= term <= ctx.span.days[-1]:
                add(sup.leavers, term, weight)
        if tr_s:
            _event(sup, "Actual New Hire HC (#)", tr_s, 1)
        is_tl = any(k in role for k in ("team leader", "team lead", "tl", "manager", "supervisor"))
        is_sme = "sme" in role
        inactive_status = any(k in status for k in ("terminated", "resigned", "exited", "inactive")) and not term
        for d in days:
            if inactive_status or (term and d >= term):
                continue
            first_day = tr_s or ne_s or prod_s
            if first_day and d < first_day:
                continue  # not yet joined
            if loa and d >= loa and (back is None or d < back):
                continue
            if is_tl:
                add(sup.tl_count, d, 1)
                continue
            if is_sme:
                add(sup.sme, d, weight)
            if tr_s and d >= tr_s and (tr_e is None or d <= tr_e) and not (ne_s and d >= ne_s):
                add(sup.training, d, weight)
                continue
            if ne_s and d >= ne_s and (ne_e is None or d <= ne_e) and not (prod_s and d >= prod_s):
                add(sup.nesting, d, weight)
                add(sup.nesting_eff, d, weight * _nesting_productivity(ctx, d, ne_s))
                continue
            if d <= today:
                add(sup.actual_hc, d, weight)
            add(sup.production, d, weight * survival[d])
            loss = _sda_loss(ctx, d, prod_s)
            if loss:
                add(sup.sda_loss, d, weight * survival[d] * loss)

    # --- new-hire classes ----------------------------------------------------
    for c in ctx.inputs.classes:
        status = str(c.get("status") or "").strip().lower()
        if status in {"cancelled", "canceled", "closed"}:
            continue
        ref = str(c.get("class_reference") or "").strip().lower()
        if ref and ref in roster_classes:
            continue  # agents already on the plan roster
        planned = to_float(c.get("grads_needed"), 0.0) or 0.0
        joined = to_float(c.get("_joined"))
        # Hiring results from HR replace the planned graduates once recorded.
        n = max(joined - (to_float(c.get("_early_dropouts"), 0.0) or 0.0), 0.0) if joined is not None else planned
        tr_s = to_date(c.get("training_start"))
        if tr_s is None:
            continue
        if joined is not None:
            _event(sup, "Actual New Hire HC (#)", to_date(c.get("_join_date")) or tr_s, joined)
        if n <= 0:
            if planned > 0:
                _event(sup, "Planned New Hire HC (#)", tr_s, planned)
            continue
        weight = _fte_weight(ctx, {}, c.get("emp_type")) * n
        s = ctx.settings(tr_s)
        tr_s, tr_e, ne_s, ne_e, prod_s = _class_dates(ctx, c)  # type: ignore[misc]
        tp_train = min(max((to_float(s.get("throughput_train_pct"), 100.0) or 100.0) / 100.0, 0.0), 1.0)
        tp_nest = min(max((to_float(s.get("throughput_nest_pct"), 100.0) or 100.0) / 100.0, 0.0), 1.0)
        _event(sup, "Planned New Hire HC (#)", tr_s, planned)
        _event(sup, "Training Start (#)", tr_s, n)
        _event(sup, "Training End (#)", tr_e, n * tp_train)
        if ne_e:
            _event(sup, "Nesting Start (#)", ne_s, n * tp_train)
            _event(sup, "Nesting End (#)", ne_e, n * tp_train * tp_nest)
        for d in days:
            if d < tr_s:
                continue
            if d <= tr_e:
                add(sup.training, d, weight)
            elif ne_e and d <= ne_e:
                add(sup.nesting, d, weight * tp_train)
                add(sup.nesting_eff, d, weight * tp_train * _nesting_productivity(ctx, d, ne_s))
            elif d >= prod_s:
                prod_fte = weight * tp_train * (tp_nest if ne_e else 1.0) * survival[d] / max(survival.get(prod_s, 1.0), 1e-9)
                add(sup.production, d, prod_fte)
                loss = _sda_loss(ctx, d, prod_s)
                if loss:
                    add(sup.sda_loss, d, prod_fte * loss)

    # --- planned leavers (future) --------------------------------------------
    for d in days:
        if d > today and d.weekday() == 0:
            w = monday(d)
            prev = sup.production.get(d - dt.timedelta(days=1), sup.production.get(d, 0.0))
            sup.planned_leavers[d] = prev * sup.planned_attr_pct.get(w, 0.0) / 100.0

    # --- tactical HC overrides: re-base the projection from that week on -----
    # The uplift (or cut) attrites from the override week on, like the rest of the roster.
    carry, anchor = 0.0, 1.0
    for w in ctx.span.weeks:
        ov = ctx.override("hc", "Planned/Tactical HC (#)", w)
        natural = sum(sup.production.get(w + dt.timedelta(days=i), 0.0) + sup.nesting.get(w + dt.timedelta(days=i), 0.0) for i in range(7)) / 7
        if ov is not None:
            carry, anchor = ov - natural, survival.get(w, 1.0)
        if carry:
            for i in range(7):
                d = w + dt.timedelta(days=i)
                if d in survival:
                    sup.production[d] = max(sup.production.get(d, 0.0) + carry * survival[d] / max(anchor, 1e-9), 0.0)
    return sup


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------

def _sum(bucket: dict[dt.date, float], ids: list[str], grain: str) -> dict[str, float]:
    out = {i: 0.0 for i in ids}
    for d, v in bucket.items():
        p = period_of(d, grain)
        if p in out:
            out[p] += v
    return out


def _mean(bucket: dict[dt.date, float], ctx: Ctx, ids: list[str], grain: str) -> dict[str, float]:
    tot = {i: 0.0 for i in ids}
    cnt = {i: 0 for i in ids}
    for d in ctx.span.days:
        p = period_of(d, grain)
        if p in tot:
            tot[p] += bucket.get(d, 0.0)
            cnt[p] += 1
    return {i: (tot[i] / cnt[i] if cnt[i] else 0.0) for i in ids}


def _mean_upto(bucket: dict[dt.date, float], ctx: Ctx, ids: list[str], grain: str, upto: dt.date) -> dict[str, float]:
    """Average over the period's days up to ``upto`` only: for the period in progress this
    is the average so far (a completed period gives the same as :func:`_mean`)."""
    tot = {i: 0.0 for i in ids}
    cnt = {i: 0 for i in ids}
    for d in ctx.span.days:
        if d > upto:
            break
        p = period_of(d, grain)
        if p in tot:
            tot[p] += bucket.get(d, 0.0)
            cnt[p] += 1
    return {i: (tot[i] / cnt[i] if cnt[i] else 0.0) for i in ids}


def _wavg(bucket: dict[dt.date, tuple[float, float]], ids: list[str], grain: str) -> dict[str, float | None]:
    num = {i: 0.0 for i in ids}
    den = {i: 0.0 for i in ids}
    for d, (vw, w) in bucket.items():
        p = period_of(d, grain)
        if p in num:
            num[p] += vw
            den[p] += w
    return {i: (num[i] / den[i] if den[i] else None) for i in ids}


def _fte(hours: dict[str, float], ctx: Ctx, grain: str) -> dict[str, float]:
    return {p: h / ctx.paid_hours(p, grain) for p, h in hours.items()}


def _row(metric: str, values: dict[str, Any], ids: list[str], digits: int = 2) -> dict:
    row: dict[str, Any] = {"metric": metric}
    for i in ids:
        v = values.get(i)
        row[i] = r(v, digits) if isinstance(v, (int, float)) else (v if v is not None else None)
    return row


def _grid(spec: list[str], data: dict[str, dict[str, Any]], ids: list[str]) -> list[dict]:
    return [_row(m, data.get(m, {}), ids) for m in spec]


def _week_override_series(ctx: Ctx, table: str, metric: str, ids: list[str], grain: str) -> dict[str, float]:
    """Week-level overrides expressed at the requested grain (mean of weeks touched)."""
    vals: dict[str, list[float]] = {}
    for w in ctx.span.weeks:
        v = ctx.override(table, metric, w)
        if v is None:
            continue
        for i in range(7):
            p = period_of(w + dt.timedelta(days=i), grain)
            vals.setdefault(p, []).append(v)
    return {p: sum(v) / len(v) for p, v in vals.items() if p in ids}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def compute(inputs: PlanInputs, grain: str = "week", whatif: dict | None = None, interval_date: str | None = None) -> dict:
    grain = grain if grain in ("day", "week", "month", "interval") else "week"
    ctx = Ctx(inputs, whatif)
    dem = build_demand(ctx)
    sup = build_supply(ctx)
    if grain == "interval":
        return _interval_view(ctx, dem, sup, interval_date)

    ids = period_ids(ctx.span, grain)
    ptype = ctx.ptype

    # ---- requirement ------------------------------------------------------
    req_total = _fte(_sum(dem.total_hours, ids, grain), ctx, grain)
    req_prod = _fte(_sum(dem.prod_hours, ids, grain), ctx, grain)
    req_actual = _fte(_sum(dem.actual_total_hours, ids, grain), ctx, grain)
    req_tactical = _fte(_sum(dem.tactical_total_hours, ids, grain), ctx, grain)
    req_budget = _fte(_sum(dem.budget_total_hours, ids, grain), ctx, grain)

    # Overtime adds supply: OT hours / paid hours.
    ot_week = {w: ctx.override("fw", "Overtime Hours (#)", w) or 0.0 for w in ctx.span.weeks}
    ot_day: dict[dt.date, float] = {}
    for w, h in ot_week.items():
        if h:
            for d, v in spread(ctx, w, "week", h, ctx.workdays()).items():
                ot_day[d] = ot_day.get(d, 0.0) + v
    ot_hours = _sum(ot_day, ids, grain)
    ot_fte = {p: ot_hours[p] / ctx.paid_hours(p, grain) for p in ids}

    production = _mean(sup.production, ctx, ids, grain)
    nesting = _mean(sup.nesting, ctx, ids, grain)
    nesting_eff = _mean(sup.nesting_eff, ctx, ids, grain)
    training = _mean(sup.training, ctx, ids, grain)
    sda_loss = _mean(sup.sda_loss, ctx, ids, grain)
    supply = {p: max(production[p] - sda_loss[p], 0.0) + nesting_eff[p] + ot_fte[p] for p in ids}
    planned_hc = {p: production[p] + nesting[p] for p in ids}

    # ---- budget ------------------------------------------------------------
    budget_hc: dict[str, float] = {}
    bud_vals: dict[str, list[float]] = {}
    for brow in inputs.budget_rows:
        w = to_date(pick(brow, "week"))
        hc = to_float(pick(brow, "budget_headcount", "budget_fte", "headcount"))
        if w and hc is not None:
            for i in range(7):
                p = period_of(monday(w) + dt.timedelta(days=i), grain)
                bud_vals.setdefault(p, []).append(hc)
    budget_hc = {p: sum(v) / len(v) for p, v in bud_vals.items() if p in ids}
    budget_hc.update(_week_override_series(ctx, "hc", "Budgeted HC (#)", ids, grain))
    budget_fte = dict(budget_hc)
    budget_fte.update(_week_override_series(ctx, "bva", "Budgeted FTE (#)", ids, grain))

    # ---- FW grid -------------------------------------------------------------
    fw: dict[str, dict[str, Any]] = {}
    for metric, bucket in dem.fw_day.items():
        if ptype == "Volume Based" or metric in ("Billable Hours", "Billable Txns"):
            fw[metric] = _sum(bucket, ids, grain) if ptype == "Volume Based" else _from_weekly(bucket, ids, grain, how="sum")
        else:
            fw[metric] = _from_weekly(bucket, ids, grain, how="mean")
    for metric, bucket in dem.fw_avg.items():
        fw[metric] = _wavg(bucket, ids, grain)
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
            ds = [d for d in ctx.span.days if period_of(d, grain) == p]
            planned_shr[p] = sum(ctx.shrink(d) for d in ds) / len(ds) * 100 if ds else 0.0
        fw["Planned Shrinkage %"] = planned_shr
        fw["Implied Shrinkage %"] = {p: ((1 - prod_h[p] / tot_h[p]) * 100 if tot_h[p] else None) for p in ids}
    fw_rows = _grid(FW_SPEC.get(ptype, FW_SPEC["Volume Based"]), fw, ids)

    # ---- upper ---------------------------------------------------------------
    up: dict[str, dict[str, Any]] = {}
    over = {p: supply[p] - req_total[p] for p in ids}
    if ptype == "Volume Based":
        up["FTE Required @ Forecast Volume"] = req_total
        up["FTE Required @ Actual Volume"] = req_actual
        up["FTE Over/Under vs MTP"] = over
        up["FTE Over/Under vs Tactical"] = {p: (supply[p] - req_tactical[p]) if req_tactical[p] else None for p in ids}
        bud_req = {p: (req_budget[p] or budget_fte.get(p) or 0.0) for p in ids}
        up["FTE Over/Under vs Budgeted"] = {p: (supply[p] - bud_req[p]) if bud_req[p] else None for p in ids}
        up["Projected Supply HC"] = supply
        cap, sl = _voice_capacity(ctx, dem, supply, ids, grain)
        up["Projected Handling Capacity (#)"] = cap
        up["Projected Service Level"] = sl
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
        shr_p = fw.get("Planned Shrinkage %", {})
        up["FTE Required (#)"] = req_total
        up["Productive FTE Required (#)"] = req_prod
        up["Projected Supply HC"] = supply
        up["Projected Productive FTE (#)"] = {p: supply[p] * (1 - (shr_p.get(p) or 0.0) / 100.0) for p in ids}
        up["FTE Over/Under (#)"] = over
        up["FTE Over/Under vs Budgeted"] = {p: (supply[p] - budget_fte[p]) if p in budget_fte else None for p in ids}
        up["Hiring Need (#)"] = {p: max(-over[p], 0.0) for p in ids}
    upper_rows = _grid(UPPER_SPEC[ptype], up, ids)

    # ---- headcount -------------------------------------------------------------
    # Roster agents in production, averaged over the days elapsed so far in the
    # period in progress (actuals only exist up to today).
    actual_hc = _mean_upto(sup.actual_hc, ctx, ids, grain, ctx.today)
    sme = _mean(sup.sme, ctx, ids, grain)
    sme.update(_week_override_series(ctx, "hc", "SME Billable HC (#)", ids, grain))
    hc_rows = _grid(TABLE_SPEC["hc"], {
        "Budgeted HC (#)": budget_hc,
        "Planned/Tactical HC (#)": planned_hc,
        "Actual Agent HC (#)": {p: actual_hc[p] if _is_past(p, grain, ctx.today) else None for p in ids},
        "SME Billable HC (#)": sme,
    }, ids)

    # ---- attrition ---------------------------------------------------------------
    planned_leavers = _sum(sup.planned_leavers, ids, grain)
    planned_leavers.update(_week_override_series(ctx, "attr", "Planned Attrition HC (#)", ids, grain))
    actual_leavers = _sum(sup.leavers, ids, grain)
    planned_pct = {p: 0.0 for p in ids}
    cnt = {p: 0 for p in ids}
    for d in ctx.span.days:
        p = period_of(d, grain)
        if p in planned_pct:
            planned_pct[p] += sup.planned_attr_pct.get(monday(d), 0.0)
            cnt[p] += 1
    weeks_in = {p: cnt[p] / 7.0 for p in ids}
    planned_pct = {p: (planned_pct[p] / cnt[p]) * weeks_in[p] if cnt[p] else 0.0 for p in ids}  # % for the period
    avg_hc = _mean({d: sup.production.get(d, 0.0) + sup.nesting.get(d, 0.0) for d in ctx.span.days}, ctx, ids, grain)
    actual_pct = {p: (actual_leavers[p] / avg_hc[p] * 100.0) if avg_hc[p] and _is_past(p, grain, ctx.today) else None for p in ids}
    attr_rows = _grid(TABLE_SPEC["attr"], {
        "Planned Attrition HC (#)": planned_leavers,
        "Actual Attrition HC (#)": actual_leavers,
        "Planned Attrition %": planned_pct,
        "Actual Attrition %": actual_pct,
        "Variance vs Planned": {p: (actual_pct[p] - planned_pct[p]) if actual_pct[p] is not None else None for p in ids},
    }, ids)

    # ---- shrinkage -----------------------------------------------------------------
    shr_rows = _grid(TABLE_SPEC["shr"], _shrinkage_table(ctx, ids, grain), ids)

    # ---- training / new hire ---------------------------------------------------------
    train = {k: _sum(sup.events.get(k, {}), ids, grain) for k in TABLE_SPEC["train"][:4]}
    train["In Training (#)"] = training
    train["In Nesting (#)"] = nesting
    train_rows = _grid(TABLE_SPEC["train"], train, ids)
    nh_plan = _sum(sup.events.get("Planned New Hire HC (#)", {}), ids, grain)
    nh_act = _sum(sup.events.get("Actual New Hire HC (#)", {}), ids, grain)
    nh_rows = _grid(TABLE_SPEC["nh"], {
        "Planned New Hire HC (#)": nh_plan,
        "Actual New Hire HC (#)": nh_act,
        "Recruitment Achievement": {p: (nh_act[p] / nh_plan[p] * 100.0) if nh_plan[p] else None for p in ids},
    }, ids)

    # ---- ratios / seats / budget vs actual ------------------------------------------------
    tl = _mean(sup.tl_count, ctx, ids, grain)
    planned_ratio = {p: float(to_float(ctx.settings(_pdate(p)).get("tl_agent_ratio"), 15.0) or 15.0) for p in ids}
    planned_ratio.update(_week_override_series(ctx, "ratio", "Planned TL/Agent Ratio", ids, grain))
    actual_ratio = {p: (planned_hc[p] / tl[p]) if tl[p] else None for p in ids}
    ratio_rows = _grid(TABLE_SPEC["ratio"], {
        "Planned TL/Agent Ratio": planned_ratio,
        "Actual TL/Agent Ratio": actual_ratio,
        "Variance": {p: (actual_ratio[p] - planned_ratio[p]) if actual_ratio[p] is not None else None for p in ids},
    }, ids)
    seats_req = {p: planned_hc[p] + training[p] + (tl[p] or planned_hc[p] / max(planned_ratio[p], 1.0)) for p in ids}
    seats_av = _week_override_series(ctx, "seat", "Seats Available (#)", ids, grain)
    seat_rows = _grid(TABLE_SPEC["seat"], {
        "Seats Required (#)": seats_req,
        "Seats Available (#)": seats_av,
        "Seat Utilization %": {p: (seats_req[p] / seats_av[p] * 100.0) if seats_av.get(p) else None for p in ids},
        "Variance vs Available": {p: (seats_av[p] - seats_req[p]) if p in seats_av else None for p in ids},
    }, ids)
    actual_fte = {p: (actual_hc[p] if _is_past(p, grain, ctx.today) else None) for p in ids}
    bva_rows = _grid(TABLE_SPEC["bva"], {
        "Budgeted FTE (#)": budget_fte,
        "Actual FTE (#)": actual_fte,
        "Variance (#)": {p: (actual_fte[p] - budget_fte[p]) if actual_fte[p] is not None and p in budget_fte else None for p in ids},
    }, ids)

    return {
        "grain": grain,
        "upper": upper_rows,
        "tables": {
            "fw": fw_rows, "hc": hc_rows, "attr": attr_rows, "shr": shr_rows, "train": train_rows,
            "ratio": ratio_rows, "seat": seat_rows, "bva": bva_rows, "nh": nh_rows,
        },
        "meta": {"demand_grain": dem.grain_in or None, "periods": ids, "plan_type": ptype},
    }


def _pdate(p: str) -> dt.date:
    return dt.date.fromisoformat(p)


def _is_past(p: str, grain: str, today: dt.date) -> bool:
    return _pdate(p) <= today


def _from_weekly(bucket: dict[dt.date, float], ids: list[str], grain: str, how: str) -> dict[str, float]:
    """Weekly-keyed planner inputs shown at another grain."""
    if grain == "week":
        return {w.isoformat(): v for w, v in bucket.items() if w.isoformat() in ids}
    acc: dict[str, list[float]] = {}
    for w, v in bucket.items():
        for i in range(7):
            p = period_of(w + dt.timedelta(days=i), grain)
            if p in ids:
                acc.setdefault(p, []).append(v / 7.0 if how == "sum" else v)
    return {p: (sum(v) if how == "sum" else sum(v) / len(v)) for p, v in acc.items()}


def shrinkage_rows_for(plan: dict, channels: list[str], rows: list[dict]) -> list[dict]:
    """Uploaded weekly shrinkage rows for this plan's BA / SBA / channel.
    Rows without a sub business area or channel (older uploads) match any."""
    ba = str(plan.get("business_area") or "").strip().lower()
    sba = str(plan.get("sub_business_area") or "").strip().lower()
    out = []
    for row in rows:
        program = str(pick(row, "program", "business_area", "ba") or "").strip().lower()
        if program and program not in {ba, sba, f"{ba}|{sba}", "all"} and ba and program not in ba:
            continue
        row_sba = str(row.get("sub_business_area") or "").strip().lower()
        if row_sba and row_sba != "all" and sba and row_sba != sba:
            continue
        row_ch = str(row.get("channel") or "").strip()
        if row_ch and row_ch not in channels:
            continue
        out.append(row)
    return out


def _shrinkage_table(ctx: Ctx, ids: list[str], grain: str) -> dict[str, dict[str, Any]]:
    ooo_h = {p: 0.0 for p in ids}
    ino_h = {p: 0.0 for p in ids}
    base_h = {p: 0.0 for p in ids}
    ttw_h = {p: 0.0 for p in ids}   # back office: in-office % is over time-to-work hours
    for row in shrinkage_rows_for(ctx.plan, ctx.channels, ctx.inputs.shrinkage_weekly):
        w = to_date(pick(row, "week", "date"))
        if not w:
            continue
        p = period_of(monday(w), grain) if grain != "day" else None
        if grain == "day":
            for i in range(7):
                pd_ = period_of(monday(w) + dt.timedelta(days=i), "day")
                if pd_ in ids:
                    ooo_h[pd_] += (to_float(pick(row, "ooo_hours", "ooo_hrs"), 0.0) or 0.0) / 7
                    ino_h[pd_] += (to_float(pick(row, "ino_hours", "in_office_hours", "ino_hrs"), 0.0) or 0.0) / 7
                    base_h[pd_] += (to_float(pick(row, "base_hours", "scheduled_hours", "paid_hours"), 0.0) or 0.0) / 7
                    ttw_h[pd_] += (to_float(pick(row, "ttw_hours"), 0.0) or 0.0) / 7
            continue
        if p in ids:
            ooo_h[p] += to_float(pick(row, "ooo_hours", "ooo_hrs"), 0.0) or 0.0
            ino_h[p] += to_float(pick(row, "ino_hours", "in_office_hours", "ino_hrs"), 0.0) or 0.0
            base_h[p] += to_float(pick(row, "base_hours", "scheduled_hours", "paid_hours"), 0.0) or 0.0
            ttw_h[p] += to_float(pick(row, "ttw_hours"), 0.0) or 0.0
    ooo_pct = {p: (ooo_h[p] / base_h[p] * 100.0) if base_h[p] else None for p in ids}
    is_bo = ctx.channels[0] == "Back Office"
    ino_den = {p: (ttw_h[p] if is_bo and ttw_h[p] else base_h[p]) for p in ids}
    ino_pct = {p: (ino_h[p] / ino_den[p] * 100.0) if ino_den[p] else None for p in ids}
    overall = {
        p: ((1 - (1 - (ooo_pct[p] or 0) / 100.0) * (1 - (ino_pct[p] or 0) / 100.0)) * 100.0) if base_h[p] else None
        for p in ids
    }
    planned: dict[str, float] = {}
    for p in ids:
        ds = [d for d in ctx.span.days if period_of(d, grain) == p]
        planned[p] = (sum(ctx.shrink(d) for d in ds) / len(ds) * 100.0) if ds else 0.0
    return {
        "OOO Shrink Hours (#)": ooo_h,
        "In-Office Shrink Hours (#)": ino_h,
        "OOO Shrinkage %": ooo_pct,
        "In-Office Shrinkage %": ino_pct,
        "Overall Shrinkage %": overall,
        "Planned Shrinkage %": planned,
        "Variance vs Planned": {p: (overall[p] - planned[p]) if overall[p] is not None else None for p in ids},
    }


def _voice_capacity(ctx: Ctx, dem: Demand, supply: dict[str, float], ids: list[str], grain: str):
    """Calls the projected supply can handle, and the service level it would give.

    Productive agent-hours available = supply × paid hours × (1 − shrinkage).
    Capacity = available hours × occupancy cap × 3600 / AHT.
    Service level is evaluated with Erlang C at the period's average load per
    open interval, using the average number of productive agents per interval.
    """
    vol = _sum(dem.fw_day.get("Forecast", {}), ids, grain)
    aht = _wavg(dem.fw_avg.get("Forecast AHT/SUT", {}), ids, grain)
    cap: dict[str, float | None] = {}
    sl: dict[str, float | None] = {}
    for p in ids:
        d0 = _pdate(p)
        s = ctx.settings(d0)
        shr = ctx.shrink(d0)
        avail_hours = supply[p] * ctx.paid_hours(p, grain) * (1 - shr)
        a = aht.get(p)
        if not a:
            cap[p] = None
            sl[p] = None
            continue
        occ = frac(s.get("occupancy_cap_voice"), 0.85)
        cap[p] = avail_hours * occ * 3600.0 / a
        ivl_min = int(to_float(s.get("interval_minutes"), 30) or 30)
        open_days = sum(1 for d in ctx.span.days if period_of(d, grain) == p and dem.prod_hours.get(d, 0.0) > 0)
        open_hours = max(open_days * float(to_float(s.get("open_hours_per_day"), 10.0) or 10.0), 1.0)
        ivls = open_hours * 60.0 / ivl_min
        calls_per_ivl = (vol.get(p) or 0.0) / ivls
        agents = avail_hours / open_hours
        traffic = calls_per_ivl * a / (ivl_min * 60.0)
        if calls_per_ivl <= 0:
            sl[p] = None
        else:
            sl[p] = service_level(int(math.floor(agents)), traffic, a, float(to_float(s.get("sl_seconds"), 20) or 20)) * 100.0
    return cap, sl


def _interval_view(ctx: Ctx, dem: Demand, sup: Supply, interval_date: str | None) -> dict:
    day = to_date(interval_date) or ctx.span.days[0]
    s = ctx.settings(day)
    ivl_min = int(to_float(s.get("interval_minutes"), 30) or 30)
    ids = [f"{(m // 60):02d}:{(m % 60):02d}" for m in range(0, 24 * 60, ivl_min)]
    slots = dem.interval.get(day, {})
    # Scheduled agents per interval from the shift roster, if one is loaded.
    scheduled = _scheduled_agents(ctx, day, ids, ivl_min)
    shr = ctx.shrink(day)
    metrics: dict[str, dict[str, Any]] = {}
    for ivl, vals in slots.items():
        for k, v in vals.items():
            metrics.setdefault(k, {})[ivl] = v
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
        if scheduled is not None:
            up["Projected Service Level"] = {
                i: service_level(int(math.floor(scheduled.get(i, 0.0) * (1 - shr) + 1e-9)), v["_traffic"], v["_aht"], v["_sl_seconds"]) * 100
                for i, v in slots.items() if "_traffic" in v}
    if scheduled is not None:
        up["Scheduled Agents (#)"] = scheduled
        up["Scheduled Productive Agents (#)"] = {i: v * (1 - shr) for i, v in scheduled.items()}
        up["FTE Over/Under (#)"] = {i: (scheduled.get(i, 0.0) * (1 - shr) - (prod_req.get(i) or 0.0)) for i in ids if i in prod_req or scheduled.get(i)}
    fw_rows = _grid(fw_spec, metrics, ids)
    upper_rows = _grid(upper_spec, up, ids)
    empty = {k: _grid(TABLE_SPEC[k], {}, ids) for k in TABLE_SPEC}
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
                 "interval_days": sorted(d.isoformat() for d, v in dem.interval.items() if v)},
    }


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
    a, b = entry.split("-", 1)
    a, b = to_hhmm(a), to_hhmm(b)
    if not a or not b:
        return None
    start, end = hhmm_minutes(a), hhmm_minutes(b)
    if end <= start:
        end += 24 * 60
    return start, end


def _overnight(row: dict) -> bool:
    span = _shift_minutes(row)
    return span is not None and span[1] > 24 * 60
