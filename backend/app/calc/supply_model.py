"""Supply-model building blocks used by the engine and the hiring solver.

* **Tenure attrition** – attrition rates by tenure band (0–3, 3–6, 6–12, 12+ months by
  default). A band's rate is typed per week or per year (annual ÷ 52, the same
  conversion as the flat "planned attrition (annualised %)" setting).
* **Leave and training calendar** – an annual leave allowance phased over the leave
  year (monthly weights, school-holiday peaks, blackout periods where no leave is
  allowed, an optional daily cap) plus scheduled training/meeting events. The engine
  turns them into weekly *Planned Leave %* and *Training %* shrinkage components.
* **Hiring limits** – trainer capacity, classroom seats, class sizes, the gap between
  class starts, recruiting lead time, allowed start weekdays and blackout weeks, all
  respected by :func:`solve_hiring`.

All functions are pure (no database access) so they can be unit-tested by hand.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable

from .util import to_date, to_float, week_name


def class_phase_defaults(settings: dict) -> tuple[int, int]:
    """Training and nesting weeks a class gets when the planner gives none: 4 training weeks
    and Settings › Nesting (OJT) weeks, 0 included (review RB12-8: a saved 0 was read as
    "not set" and became 2). Shared by the hiring solver, close-the-gap, the optimiser and the
    tenure suggestion, so they agree with the engine's class dates."""
    nw = to_float(settings.get("nesting_weeks"), 0.0)
    return 4, int(min(max(nw if nw is not None else 0.0, 0.0), 52.0))

WEEKS_PER_MONTH = 52.0 / 12.0  # 3 months = 13 weeks, 6 = 26, 12 = 52

DEFAULT_TENURE_BANDS = [
    {"from_months": 0, "to_months": 3},
    {"from_months": 3, "to_months": 6},
    {"from_months": 6, "to_months": 12},
    {"from_months": 12, "to_months": None},
]

LEAVE_KEYS = (
    "leave_allowance_days", "leave_phasing_monthly", "leave_blackout", "leave_peaks", "leave_max_daily_pct",
    "leave_year_start_month",
)
TRAINING_KEY = "training_events"
TENURE_KEY = "tenure_attrition_bands"
HIRING_LIMIT_KEYS = (
    "hiring_max_trainees", "hiring_max_concurrent_classes", "hiring_classroom_seats", "hiring_max_class_size",
    "hiring_min_class_size", "hiring_min_weeks_between_starts", "hiring_recruiting_lead_weeks",
    "hiring_start_weekdays", "hiring_blackout_weeks",
)
SUPPLY_SETTING_KEYS = {TENURE_KEY, TRAINING_KEY, *LEAVE_KEYS, *HIRING_LIMIT_KEYS}

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ---------------------------------------------------------------------------
# Tenure bands
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Band:
    from_weeks: float
    to_weeks: float | None     # None = open-ended (e.g. 12+ months)
    weekly_pct: float          # % of the band's headcount leaving per week
    label: str


def band_label(from_m: float, to_m: float | None) -> str:
    f = f"{from_m:g}"
    return f"{f}+ m" if to_m is None else f"{f}–{to_m:g} m"


def parse_bands(value: Any) -> list[Band]:
    """Configured bands, sorted by start; [] when none are configured.

    Each band: ``{"from_months", "to_months" (null = open), "rate_pct", "basis": "weekly"|"annual"}``.
    A band without a rate is skipped; if no band has a rate, tenure attrition is off.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)  # guard: not request data
        except ValueError:
            return []
    if not isinstance(value, list):
        return []
    out: list[Band] = []
    for b in value:
        if not isinstance(b, dict):
            continue
        rate = to_float(b.get("rate_pct"))
        fm = to_float(b.get("from_months"), 0.0) or 0.0
        tm = to_float(b.get("to_months"))
        if rate is None:
            continue
        basis = str(b.get("basis") or "weekly").strip().lower()
        weekly = rate / 52.0 if basis.startswith("a") else rate
        out.append(Band(fm * WEEKS_PER_MONTH, None if tm is None else tm * WEEKS_PER_MONTH, max(weekly, 0.0),
                        band_label(fm, tm)))
    out.sort(key=lambda b: b.from_weeks)
    return out


def band_for(bands: list[Band], tenure_week: float) -> Band | None:
    """Band for the k-th week of tenure (k = 1, 2, …): from < k ≤ to.

    With the default bands, weeks 1–13 are 0–3 months, 14–26 are 3–6, 27–52 are 6–12
    and week 53 on is 12+. A tenure past the last closed band uses the last band.
    """
    if not bands:
        return None
    chosen = bands[0]
    for b in bands:
        if tenure_week > b.from_weeks - 1e-9:
            chosen = b
        if b.from_weeks < tenure_week <= (b.to_weeks if b.to_weeks is not None else math.inf) + 1e-9:
            return b
    return chosen


def validate_bands(value: Any) -> list[str]:
    if value in (None, "", []):
        return []
    if not isinstance(value, list):
        return ["tenure_attrition_bands must be a list of bands"]
    errs: list[str] = []
    if len(value) > 12:
        errs.append("tenure_attrition_bands: at most 12 bands")
    prev_to: float | None = 0.0
    for i, b in enumerate(value[:12]):
        n = i + 1
        if not isinstance(b, dict):
            errs.append(f"tenure band {n}: must be an object")
            continue
        basis = str(b.get("basis") or "weekly").strip().lower()
        fm, tm, rate = to_float(b.get("from_months")), to_float(b.get("to_months")), to_float(b.get("rate_pct"))
        if fm is None or fm < 0:
            errs.append(f"tenure band {n}: 'from' months must be 0 or more")
            continue
        if b.get("to_months") not in (None, "") and (tm is None or tm <= fm):
            errs.append(f"tenure band {n}: 'to' months must be greater than 'from' months")
        if b.get("rate_pct") not in (None, "") and (rate is None or rate < 0 or rate > 100 * (52 if basis.startswith("a") else 1)):
            errs.append(f"tenure band {n}: rate must be between 0 and 100% per week (or 5200% a year)")
        if basis not in ("weekly", "annual"):
            errs.append(f"tenure band {n}: basis must be 'weekly' or 'annual'")
        if prev_to is None:
            errs.append(f"tenure band {n}: comes after an open-ended band")
        elif abs(fm - prev_to) > 1e-9:
            errs.append(f"tenure band {n}: must start where the previous band ends ({prev_to:g} months)")
        prev_to = tm if b.get("to_months") not in (None, "") else None
    return errs


# ---------------------------------------------------------------------------
# Leave and training calendar
# ---------------------------------------------------------------------------

def _ranges(value: Any) -> list[tuple[dt.date, dt.date, dict]]:
    out = []
    if isinstance(value, list):
        for r in value:
            if not isinstance(r, dict):
                continue
            s, e = to_date(r.get("start")), to_date(r.get("end") or r.get("start"))
            if s and e:
                out.append((min(s, e), max(s, e), r))
    return out


def leave_configured(s: dict) -> bool:
    return (to_float(s.get("leave_allowance_days"), 0.0) or 0.0) > 0


def calendar_configured(s: dict) -> bool:
    return leave_configured(s) or bool(_ranges(s.get(TRAINING_KEY)))


def _weekday(x: Any) -> bool:
    """A whole weekday number 0-6 (not a bool, not 1.5)."""
    v = None if isinstance(x, bool) else to_float(x)
    return v is not None and v == int(v) and 0 <= v <= 6


def leave_year_bounds(d: dt.date, start_month: int) -> tuple[dt.date, dt.date]:
    sm = min(max(int(start_month or 1), 1), 12)
    y = d.year if d.month >= sm else d.year - 1
    y = min(max(y, 2), 9998)  # dates at the very ends of the calendar
    start = dt.date(y, sm, 1)
    end = dt.date(y + 1, sm, 1) - dt.timedelta(days=1)
    return start, end


@dataclass
class LeaveYear:
    start: dt.date
    end: dt.date
    allowance: float                       # days per FTE
    daily: dict[dt.date, float] = field(default_factory=dict)  # leave days per FTE placed on each day
    placed: float = 0.0
    unplaced: float = 0.0
    warnings: list[str] = field(default_factory=list)


def leave_year(s: dict, d: dt.date, workdays: frozenset[int], holidays: set[dt.date]) -> LeaveYear:
    """Place one FTE's annual leave allowance on the working days of the leave year containing ``d``.

    weight(day) = monthly phasing weight × peak multiplier (0 in a blackout period);
    leave(day) = allowance × weight ÷ Σ weights, capped at ``leave_max_daily_pct`` of
    the team per day (excess re-spread over uncapped days). Holidays and non-working
    days get no leave. Whatever cannot be placed is reported as unplaced.
    """
    start, end = leave_year_bounds(d, int(to_float(s.get("leave_year_start_month"), 1) or 1))
    allowance = max(to_float(s.get("leave_allowance_days"), 0.0) or 0.0, 0.0)
    ly = LeaveYear(start, end, allowance)
    if allowance <= 0:
        return ly
    months = s.get("leave_phasing_monthly")
    mw = [max(to_float(v, 1.0) or 0.0, 0.0) for v in months] if isinstance(months, list) and len(months) == 12 else [1.0] * 12
    blackouts = _ranges(s.get("leave_blackout"))
    peaks = _ranges(s.get("leave_peaks"))
    cap_pct = to_float(s.get("leave_max_daily_pct"))
    cap = (cap_pct / 100.0) if cap_pct is not None and cap_pct > 0 else None
    weights: dict[dt.date, float] = {}
    day = start
    while day <= end:
        if day.weekday() in workdays and day not in holidays:
            w = mw[day.month - 1]
            for ps, pe, r in peaks:
                if ps <= day <= pe:
                    w *= max(to_float(r.get("multiplier"), 1.0) or 0.0, 0.0)
            if any(bs <= day <= be for bs, be, _ in blackouts):
                w = 0.0
            if w > 0:
                weights[day] = w
        day += dt.timedelta(days=1)
    if not weights:
        ly.unplaced = allowance
        ly.warnings.append(
            f"Leave year {start.isoformat()}–{end.isoformat()}: no working day is open for leave (blackouts, holidays or "
            f"zero phasing cover the whole year), so the {allowance:g}-day allowance cannot be placed.")
        return ly
    remaining = allowance
    free = dict(weights)
    for _ in range(400):
        tot = sum(free.values())
        if remaining <= 1e-9 or tot <= 0:
            break
        over = {}
        for dd, w in free.items():
            share = remaining * w / tot
            if cap is not None and ly.daily.get(dd, 0.0) + share > cap + 1e-12:
                over[dd] = cap - ly.daily.get(dd, 0.0)
        if not over:
            for dd, w in free.items():
                ly.daily[dd] = ly.daily.get(dd, 0.0) + remaining * w / tot
            remaining = 0.0
            break
        for dd, room in over.items():
            ly.daily[dd] = ly.daily.get(dd, 0.0) + room
            remaining -= room
            free.pop(dd)
    ly.placed = allowance - max(remaining, 0.0)
    ly.unplaced = max(remaining, 0.0)
    if ly.unplaced > 0.01:
        ly.warnings.append(
            f"Leave year {start.isoformat()}–{end.isoformat()}: {ly.unplaced:.1f} of {allowance:g} leave days per FTE cannot be "
            f"placed: the daily cap of {cap_pct:g}% is reached on every day that is open for leave. Shorten the blackout "
            f"periods or raise the cap.")
    return ly


def training_hours(s: dict, week: dt.date, workdays: frozenset[int], holidays: set[dt.date]) -> float:
    """Scheduled training/meeting hours per FTE in the week starting ``week``.

    Each event gives ``hours_per_week`` to ``share_pct``% of agents (default 100%) for the
    weeks it covers; a partly covered week counts its share of the working days covered.
    """
    total = 0.0
    days = [week + dt.timedelta(days=i) for i in range(7)]
    work = [d for d in days if d.weekday() in workdays and d not in holidays] or [d for d in days if d.weekday() in workdays]
    for es, ee, r in _ranges(s.get(TRAINING_KEY)):
        hours = max(to_float(r.get("hours_per_week"), 0.0) or 0.0, 0.0)
        share = min(max(to_float(r.get("share_pct"), 100.0) or 0.0, 0.0), 100.0) / 100.0
        if not hours or not share or not work:
            continue
        covered = sum(1 for d in work if es <= d <= ee)
        total += hours * share * covered / len(work)
    return total


def validate_calendar(s: dict) -> list[str]:
    errs: list[str] = []
    a = s.get("leave_allowance_days")
    if a not in (None, ""):
        v = to_float(a)
        if v is None or v < 0 or v > 100:
            errs.append("leave_allowance_days must be between 0 and 100 days per FTE per year")
    m = s.get("leave_phasing_monthly")
    if m not in (None, "", []):
        if not isinstance(m, list) or len(m) != 12 or any(to_float(x) is None or to_float(x) < 0 for x in m):  # type: ignore[operator]
            errs.append("leave_phasing_monthly must be 12 non-negative weights (Jan–Dec)")
    c = s.get("leave_max_daily_pct")
    if c not in (None, ""):
        v = to_float(c)
        if v is None or v <= 0 or v > 100:
            errs.append("leave_max_daily_pct must be more than 0 and at most 100")
    ysm = s.get("leave_year_start_month")
    if ysm not in (None, ""):
        v = to_float(ysm)
        if v is None or int(v) != v or not 1 <= v <= 12:
            errs.append("leave_year_start_month must be a month number 1–12")
    for key, extra in (("leave_blackout", None), ("leave_peaks", "multiplier"), (TRAINING_KEY, "hours_per_week"),
                       ("hiring_blackout_weeks", None)):
        val = s.get(key)
        if val in (None, "", []):
            continue
        if not isinstance(val, list) or len(val) > 200:
            errs.append(f"{key} must be a list of at most 200 date ranges")
            continue
        for i, r in enumerate(val):
            n = i + 1
            if not isinstance(r, dict) or not to_date(r.get("start")):
                errs.append(f"{key} row {n}: a start date (YYYY-MM-DD) is required")
                continue
            if r.get("end") not in (None, "") and not to_date(r.get("end")):
                errs.append(f"{key} row {n}: end date is not a date")
            elif r.get("end") not in (None, "") and to_date(r.get("end")) < to_date(r.get("start")):  # type: ignore[operator]
                errs.append(f"{key} row {n}: end date is before the start date")
            if extra == "multiplier":
                mv = to_float(r.get("multiplier"))
                if mv is None or mv < 0 or mv > 20:
                    errs.append(f"{key} row {n}: multiplier must be between 0 and 20")
            if extra == "hours_per_week":
                hv = to_float(r.get("hours_per_week"))
                if hv is None or hv < 0 or hv > 80:
                    errs.append(f"{key} row {n}: hours per FTE per week must be between 0 and 80")
                sh = r.get("share_pct")
                if sh not in (None, "") and (to_float(sh) is None or not 0 <= to_float(sh) <= 100):  # type: ignore[operator]
                    errs.append(f"{key} row {n}: share of agents must be between 0 and 100%")
            if len(str(r.get("label") or "")) > 120:
                errs.append(f"{key} row {n}: label is longer than 120 characters")
    return errs


# ---------------------------------------------------------------------------
# Hiring limits
# ---------------------------------------------------------------------------

# The largest class anything writes: Settings › Hiring limits accept at most this as the
# maximum class size, the optimiser splits a bigger need into several classes, and its
# Apply refuses more (review RC7-3: Run recommended a 5,000-starter class Apply refused).
MAX_CLASS_SIZE = 1000


@dataclass
class HiringLimits:
    max_trainees: float | None = None          # trainer capacity: trainees in training at once
    max_classes: int | None = None             # trainer capacity: classes in training at once
    seats: float | None = None                 # classroom seats
    max_size: int | None = None
    min_size: int | None = None
    min_gap_weeks: int = 0                     # minimum weeks between class starts
    recruit_lead_weeks: int = 0                # requisition -> class start
    start_weekdays: list[int] = field(default_factory=lambda: [0])
    blackouts: list[tuple[dt.date, dt.date, str]] = field(default_factory=list)
    shift: int = 0                             # calc.util.week_shift of the business area

    @staticmethod
    def of(s: dict) -> "HiringLimits":
        def pos(key: str) -> float | None:
            v = to_float(s.get(key))
            return v if v is not None and v >= 0 else None      # blank = no limit, 0 = none at all

        def posint(key: str) -> int | None:
            v = pos(key)
            return int(v) if v is not None else None

        wd = s.get("hiring_start_weekdays")
        days = sorted({int(to_float(x)) for x in wd if _weekday(x)}) if isinstance(wd, list) else []  # type: ignore[arg-type]
        return HiringLimits(
            max_trainees=pos("hiring_max_trainees"), max_classes=posint("hiring_max_concurrent_classes"),
            seats=pos("hiring_classroom_seats"), max_size=posint("hiring_max_class_size"),
            min_size=posint("hiring_min_class_size"),
            min_gap_weeks=int(to_float(s.get("hiring_min_weeks_between_starts"), 0) or 0),
            recruit_lead_weeks=int(to_float(s.get("hiring_recruiting_lead_weeks"), 0) or 0),
            start_weekdays=days or [0],
            blackouts=[(a, b, str(r.get("label") or "")) for a, b, r in _ranges(s.get("hiring_blackout_weeks"))],
        )

    def as_dict(self) -> dict:
        return {
            "max_trainees": self.max_trainees, "max_concurrent_classes": self.max_classes, "classroom_seats": self.seats,
            "max_class_size": self.max_size, "min_class_size": self.min_size, "min_weeks_between_starts": self.min_gap_weeks,
            "recruiting_lead_weeks": self.recruit_lead_weeks,
            "start_weekdays": [WEEKDAY_NAMES[d] for d in self.start_weekdays],
            "blackout_weeks": [{"start": a.isoformat(), "end": b.isoformat(), "label": lbl} for a, b, lbl in self.blackouts],
        }

    def start_date(self, week: dt.date) -> dt.date:
        """The first allowed start weekday in the week named ``week``."""
        first = week + dt.timedelta(days=self.shift)
        return first + dt.timedelta(days=min((d - first.weekday()) % 7 for d in self.start_weekdays))

    def blackout(self, day: dt.date) -> str | None:
        for a, b, lbl in self.blackouts:
            if a <= day <= b:
                return lbl or "blackout"
        return None


def validate_hiring_limits(s: dict) -> list[str]:
    errs: list[str] = []
    for key, hi in (("hiring_max_trainees", 10000), ("hiring_max_concurrent_classes", 100), ("hiring_classroom_seats", 10000),
                    ("hiring_max_class_size", MAX_CLASS_SIZE), ("hiring_min_class_size", MAX_CLASS_SIZE),
                    ("hiring_min_weeks_between_starts", 52), ("hiring_recruiting_lead_weeks", 52)):
        v = s.get(key)
        if v in (None, ""):
            continue
        f = to_float(v)
        if f is None or f < 0 or f > hi:
            errs.append(f"{key} must be a number between 0 and {hi}")
        elif key in ("hiring_max_concurrent_classes", "hiring_max_class_size", "hiring_min_class_size",
                     "hiring_min_weeks_between_starts", "hiring_recruiting_lead_weeks") and int(f) != f:
            errs.append(f"{key} must be a whole number")
    mn, mx = to_float(s.get("hiring_min_class_size")), to_float(s.get("hiring_max_class_size"))
    if mn and mx and mn > mx:
        errs.append("hiring_min_class_size cannot be larger than hiring_max_class_size")
    for cap_key in ("hiring_max_trainees", "hiring_classroom_seats"):
        cap = to_float(s.get(cap_key))
        if mn and cap and mn > cap:
            errs.append(f"hiring_min_class_size ({mn:g}) is larger than {cap_key} ({cap:g}): no class could ever start")
    wd = s.get("hiring_start_weekdays")
    if wd not in (None, "", []):
        if not isinstance(wd, list) or not all(_weekday(x) for x in wd):
            errs.append("hiring_start_weekdays must be a list of weekday numbers (0 = Monday … 6 = Sunday)")
    return errs


def validate_supply_settings(s: dict) -> list[str]:
    return validate_bands(s.get(TENURE_KEY)) + validate_calendar(s) + validate_hiring_limits(s)


# ---------------------------------------------------------------------------
# Hiring solver
# ---------------------------------------------------------------------------

@dataclass
class ExistingClass:
    start: dt.date               # training start
    train_weeks: list[dt.date]   # Mondays of the weeks in training
    size: float


def _week_label(weeks: list[dt.date], shift: int = 0) -> str:
    a, b = weeks[0], weeks[-1]
    wa, wb = a.isocalendar()[1], b.isocalendar()[1]
    a, b = a + dt.timedelta(days=shift), b + dt.timedelta(days=shift)      # shown by their first day
    if a == b:
        return f"week {wa} ({a.isoformat()})"
    return f"weeks {wa}–{wb} ({a.isoformat()} to {b.isoformat()})"


def solve_hiring(
    weeks: list[str],
    shortfall: list[float],
    today_w: dt.date,
    train_weeks: int,
    nest_weeks: int,
    limits: HiringLimits,
    keep: Callable[[dt.date, dt.date, dt.date], float],
    existing: list[ExistingClass] | None = None,
    ramp_weeks: int = 0,
    today: dt.date | None = None,
    counts_nesting: bool = False,
    paid: Callable[[dt.date, dt.date, dt.date], float] | None = None,
) -> dict:
    """Greedy, constraint-aware hiring plan.

    For each week with a gap (in order), the ideal class starts ``train+nest`` weeks
    earlier. If that start is blocked (blackout, class-start gap, trainer capacity,
    classroom seats, concurrent classes) the solver tries earlier weeks down to the
    earliest allowed start (today + recruiting lead time), splitting the need across
    several classes when a class-size or capacity limit binds. ``keep(start, prod, week)``
    is the share of a class's starters still there in ``week`` (attrition, including
    during training/nesting when tenure attrition is configured).

    ``ramp_weeks``: weeks after the production week before a graduate counts in full (a
    mid-week start, an SDA ramp-up); the class starts that much earlier when it can, and
    ``keep`` sizes it for whatever share it gives in the target week. No class starts
    before ``today`` (review RB-8).

    Returns the classes, the residual gap, and for every week left short the
    constraint that stopped it being closed.
    """
    lead = train_weeks + nest_weeks
    wk = [dt.date.fromisoformat(w) for w in weeks]
    # The first week whose start day is not in the past, then the recruiting lead time.
    soonest = today_w
    while today is not None and limits.start_date(soonest) < today:
        soonest += dt.timedelta(weeks=1)
    earliest = soonest + dt.timedelta(weeks=limits.recruit_lead_weeks)
    added = [0.0] * len(wk)
    added_paid = [0.0] * len(wk)
    trainees: dict[dt.date, float] = {}
    nclasses: dict[dt.date, int] = {}
    starts: list[dt.date] = []
    for ex in existing or []:
        starts.append(week_name(ex.start, limits.shift))
        for t in ex.train_weeks:
            trainees[t] = trainees.get(t, 0.0) + ex.size
            nclasses[t] = nclasses.get(t, 0) + 1
    classes: list[dict] = []
    reason: dict[int, str] = {}
    too_soon: list[str] = []

    def training_span(c: dt.date) -> list[dt.date]:
        return [c + dt.timedelta(weeks=k) for k in range(train_weeks)]

    def capacity(c: dt.date) -> tuple[float, str | None]:
        """Starters that still fit at start week ``c`` and the limit that binds."""
        room, why = math.inf, None
        for t in training_span(c):
            used = trainees.get(t, 0.0)
            for cap, name in ((limits.max_trainees, "trainer capacity"), (limits.seats, "classroom seats")):
                if cap is not None and cap - used < room:
                    room, why = max(cap - used, 0.0), name
        return room, why

    for i, w in enumerate(wk):
        gap = shortfall[i] - added[i]
        if gap <= 0.01:
            continue
        ideal = w - dt.timedelta(weeks=lead)
        if ramp_weeks and ideal - dt.timedelta(weeks=ramp_weeks) >= earliest:
            ideal -= dt.timedelta(weeks=ramp_weeks)
        if ideal < soonest:
            too_soon.append(weeks[i])
            reason[i] = "training and nesting lead time"
            continue
        if ideal < earliest:
            too_soon.append(weeks[i])
            reason[i] = "recruiting lead time"
            continue
        remaining = gap
        last_why: str | None = None
        c = ideal
        while c >= earliest and remaining > 0.01:
            sd = limits.start_date(c)
            bo = limits.blackout(sd)
            if bo:
                last_why = "blackout weeks"
                c -= dt.timedelta(weeks=1)
                continue
            same_week = [k for k in classes if k["_week"] == c]
            if limits.min_gap_weeks and any(abs((s - c).days) < limits.min_gap_weeks * 7 and s != c for s in starts):
                last_why = "minimum weeks between class starts"
                c -= dt.timedelta(weeks=1)
                continue
            if limits.min_gap_weeks and same_week == [] and c in starts:
                last_why = "minimum weeks between class starts"  # an existing class already starts that week
                c -= dt.timedelta(weeks=1)
                continue
            k_frac = max(keep(c, c + dt.timedelta(weeks=lead), w), 1e-9)
            while remaining > 0.01:
                need = math.ceil(remaining / k_frac - 1e-9)
                room, why = capacity(c)
                # Top up a class this solver already starts in this week, or start a new one.
                top = same_week[-1] if same_week and (limits.max_size is None or same_week[-1]["grads_needed"] < limits.max_size) else None
                if top is None and same_week and limits.min_gap_weeks:
                    last_why = "maximum class size"
                    break
                if top is None and limits.max_classes is not None:
                    if any(nclasses.get(t, 0) >= limits.max_classes for t in training_span(c)):
                        last_why = "trainer capacity (concurrent classes)"
                        break
                size_cap = (limits.max_size - (top["grads_needed"] if top else 0)) if limits.max_size is not None else math.inf
                if size_cap <= 0:
                    last_why = "maximum class size"
                    break
                size = int(min(need, size_cap, math.floor(room + 1e-9) if math.isfinite(room) else need))
                notes: list[str] = []
                if size < need:
                    last_why = why if room < min(need, size_cap) else "maximum class size"
                if top is None and limits.min_size and size < limits.min_size:
                    if need < limits.min_size and room + 1e-9 >= limits.min_size:
                        size = limits.min_size
                        notes.append(f"rounded up to the minimum class size of {limits.min_size}")
                    else:
                        last_why = why or "minimum class size"
                        break
                if size <= 0:
                    last_why = last_why or why
                    break
                prod = c + dt.timedelta(weeks=lead)
                if top is not None:
                    top["grads_needed"] += size
                else:
                    if c < ideal:
                        notes.append(f"brought forward {(ideal - c).days // 7} week(s) from {ideal + dt.timedelta(days=limits.shift)}")
                    top = {"_week": c, "start_week": c.isoformat(), "start_date": limits.start_date(c).isoformat(),
                           "production_week": prod.isoformat(), "grads_needed": size, "addresses_week": weeks[i],
                           "uncoverable_in_time": False, "notes": notes}
                    classes.append(top)
                    same_week.append(top)
                    starts.append(c)
                    for t in training_span(c):
                        nclasses[t] = nclasses.get(t, 0) + 1
                for t in training_span(c):
                    trainees[t] = trainees.get(t, 0.0) + size
                for j, wj in enumerate(wk):
                    # ``counts_nesting``: ``keep`` also gives the output of the nesting weeks
                    # (review RB7-3), so the class counts from its start, not its production.
                    if wj >= (c if counts_nesting else prod):
                        added[j] += size * keep(c, prod, wj)
                    if paid is not None and wj >= prod:
                        added_paid[j] += size * paid(c, prod, wj)
                remaining = shortfall[i] - added[i]
                if limits.min_gap_weeks and limits.max_size is not None and top["grads_needed"] >= limits.max_size:
                    break
            c -= dt.timedelta(weeks=1)
        if remaining > 0.01:
            reason[i] = last_why or ("recruiting lead time" if earliest > soonest else "training and nesting lead time")
    residual = [max(shortfall[i] - added[i], 0.0) for i in range(len(wk))]
    # Group weeks still short by the constraint that stopped them.
    groups: list[dict] = []
    for i, x in enumerate(residual):
        if x <= 0.01:
            continue
        why = reason.get(i, "no feasible class start")
        if groups and groups[-1]["constraint"] == why and groups[-1]["_last"] == i - 1:
            groups[-1]["weeks"].append(weeks[i])
            groups[-1]["_last"] = i
            groups[-1]["gap_fte"] = max(groups[-1]["gap_fte"], x)
        else:
            groups.append({"constraint": why, "weeks": [weeks[i]], "_last": i, "gap_fte": x})
    unclosed = []
    for g in groups:
        ws = [dt.date.fromisoformat(x) for x in g["weeks"]]
        unclosed.append({"constraint": g["constraint"], "weeks": g["weeks"], "peak_gap_fte": round(g["gap_fte"], 2),
                         "message": f"{g['constraint']} in {_week_label(ws, limits.shift)}"})
    for k in classes:
        k.pop("_week", None)
    return {"classes": classes, "residual": residual, "too_soon": too_soon, "unclosed": unclosed,
            "added": added, "earliest_start_week": earliest.isoformat(),
            # Graduates paid in production each week (RB11-5): ``added`` is OUTPUT, which also
            # counts nesting weeks (already paid as trainee weeks) and leaves out the SDA ramp
            # (people are paid in full while ramping).
            **({"added_paid": added_paid} if paid is not None else {})}


# ---------------------------------------------------------------------------
# Suggested tenure band rates from history
# ---------------------------------------------------------------------------

def suggest_band_rates(bands: list[dict], leavers: list[tuple[dt.date, dt.date]], active_hires: list[dt.date],
                       weeks_of_history: float) -> list[dict]:
    """Weekly leaving rate per band = leavers in the band per week ÷ agents in the band now.

    ``leavers`` are (hire date, leaving date) pairs over ``weeks_of_history`` weeks;
    ``active_hires`` are hire dates of agents currently employed (the exposure).
    """
    weeks = max(weeks_of_history, 1.0)
    out = []
    today = dt.date.today()
    for b in bands:
        fm = to_float(b.get("from_months"), 0.0) or 0.0
        tm = to_float(b.get("to_months"))
        lo, hi = fm * WEEKS_PER_MONTH, (tm * WEEKS_PER_MONTH if tm is not None else math.inf)

        def inb(tenure_weeks: float) -> bool:
            return lo < max(tenure_weeks, 1e-6) <= hi + 1e-9

        n_leave = sum(1 for h, e in leavers if inb((e - h).days / 7.0))
        n_active = sum(1 for h in active_hires if inb((today - h).days / 7.0))
        exposure = n_active + n_leave / 2.0  # leavers were in the band for part of the window
        rate = (n_leave / weeks) / exposure * 100.0 if exposure > 0 else None
        out.append({"from_months": fm, "to_months": tm, "label": band_label(fm, tm), "leavers": n_leave,
                    "active": n_active, "suggested_weekly_pct": None if rate is None else round(rate, 3)})
    return out
