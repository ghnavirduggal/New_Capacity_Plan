"""Automation and self-service deflection levers.

A **deflection initiative** (a chatbot, IVR self-service, a web form, ...) removes a share
of a channel's forecast demand from a start date. It is business-area data, stored in
``app.datasets`` (kind ``deflection_initiatives``, scope key = the business area), so the
existing dataset rules apply: viewers of the business area read it, planners there write it.

Fields of an initiative (see :func:`validate`):

    name               "Chatbot phase 1"
    business_area      required; sub_business_area and site are optional filters ("" = all)
    channel            the channel whose forecast is deflected (Voice, Chat, Back Office, Outbound)
    start_date         first day the initiative removes demand
    end_date           optional last day (nothing is removed after it)
    target_pct         share of the channel's forecast removed once fully ramped (0-100)
    ramp_weeks         weeks from the start date to the full target (0 = at once)
    ramp_shape         "linear" or "s_curve"
    note               free text (e.g. which contact types or segments it covers)
    shift_channel      optional channel some deflected contacts move to (e.g. 30% of deflected
    shift_pct          voice calls become chats); handled there with that channel's AHT and
    shift_aht_sec      model, or with shift_aht_sec when given, so the net saving can be partial

Ramp (t = days since the start ÷ (ramp_weeks × 7), capped at 1):

    linear    ramp(t) = t
    s_curve   ramp(t) = 3t² − 2t³          (slow start, fast middle, slow finish; 0.5 at t = 0.5)

    rate_i(day) = target_i × ramp(t)       0 before the start date and after the end date

Several initiatives on the same channel combine **multiplicatively** (each removes its share
of what the others left):

    combined(day) = 1 − Π (1 − rate_i(day))

e.g. 20% and 10% give 1 − 0.8 × 0.9 = 28%, not 30%. When contacts are shifted, each initiative
is credited with a share of the combined deflection in proportion to its own rate
(attributed_i = combined × rate_i ÷ Σ rate_j), so the shares add up to the combined figure.

Deflection never touches actuals and never applies before the current week (like the
what-if dials). The personal what-if dial ``deflection_delta`` (percentage points) moves
every initiative's target by the same number of points (clamped to 0-100), keeping its ramp.
"""

from __future__ import annotations

import datetime as dt
import math
import uuid
from typing import Any, Iterable

from .util import canon_channel, to_date, to_float

KIND = "deflection_initiatives"
CHANNELS = ("Voice", "Chat", "Back Office", "Outbound")
RAMP_SHAPES = ("linear", "s_curve")
MAX_RAMP_WEEKS = 156
MAX_INITIATIVES_PER_BA = 200
# Start and end dates must fall in this range (R4-10: far dates overflowed the ramp maths).
MIN_DATE, MAX_DATE = dt.date(2000, 1, 1), dt.date(2100, 12, 31)
# Fields the calculation reads (everything else is description only).
CALC_FIELDS = ("id", "name", "sub_business_area", "site", "channel", "start_date", "end_date", "target_pct",
               "ramp_weeks", "ramp_shape", "shift_channel", "shift_pct", "shift_aht_sec")


# ---------------------------------------------------------------------------
# Maths
# ---------------------------------------------------------------------------

def ramp_fraction(shape: str, ramp_weeks: float, start: dt.date, d: dt.date) -> float:
    """Share of the target reached on day ``d`` (0 before the start, 1 once ramped)."""
    if d < start:
        return 0.0
    span = float(ramp_weeks or 0) * 7.0
    if span <= 0:
        return 1.0
    t = min((d - start).days / span, 1.0)
    if shape == "s_curve":
        return t * t * (3.0 - 2.0 * t)
    return t


def rate_on(init: dict, d: dt.date, delta_pts: float = 0.0) -> float:
    """This initiative's deflection rate (0-1) on day ``d``; ``delta_pts`` moves the target."""
    start = to_date(init.get("start_date"))
    if start is None or d < start:
        return 0.0
    end = to_date(init.get("end_date"))
    if end is not None and d > end:
        return 0.0
    target = min(max((to_float(init.get("target_pct"), 0.0) or 0.0) + delta_pts, 0.0), 100.0) / 100.0
    if target <= 0:
        return 0.0
    return target * ramp_fraction(str(init.get("ramp_shape") or "linear"), to_float(init.get("ramp_weeks"), 0.0) or 0.0, start, d)


def combine(rates: Iterable[float]) -> float:
    """1 − Π(1 − r): several initiatives on the same demand."""
    keep = 1.0
    for r_ in rates:
        keep *= 1.0 - min(max(r_, 0.0), 1.0)
    return 1.0 - keep


def attribute(rates: list[float]) -> list[float]:
    """Each initiative's share of the combined rate, in proportion to its own rate."""
    total = sum(rates)
    if total <= 0:
        return [0.0 for _ in rates]
    comb = combine(rates)
    return [comb * r_ / total for r_ in rates]


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------

def _low(v: Any) -> str:
    return " ".join(str(v or "").split()).lower()


def applies_to(init: dict, plan: dict) -> bool:
    """Business area must match; sub business area and site match when set (case and
    spaces ignored, like every business-area match)."""
    if _low(init.get("business_area")) and _low(init.get("business_area")) != _low(plan.get("business_area")):
        return False
    for key in ("sub_business_area", "site"):
        if _low(init.get(key)) and _low(init.get(key)) != _low(plan.get(key)):
            return False
    return True


def calc_view(init: dict) -> dict:
    """The fields the calculation uses (keeps the cache key and frozen baselines small)."""
    return {k: init.get(k) for k in CALC_FIELDS}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _num(raw: dict, key: str, lo: float, hi: float, errors: list[str], label: str, required: bool = False) -> float | None:
    v = raw.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errors.append(f"{label} is required.")
        return None
    f = to_float(v)
    if f is None or isinstance(v, bool) or not math.isfinite(f):
        errors.append(f"{label} must be a number.")
        return None
    if f < lo or f > hi:
        errors.append(f"{label} must be between {lo:g} and {hi:g}.")
        return None
    return f


def _text(v: Any, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def validate(raw: Any) -> tuple[dict, list[str]]:
    """Clean an initiative typed by a planner; returns (initiative, reasons it was refused)."""
    errors: list[str] = []
    if not isinstance(raw, dict):
        return {}, ["initiative must be an object"]
    out: dict[str, Any] = {}
    out["id"] = _text(raw.get("id"), 40) or uuid.uuid4().hex[:12]
    if not out["id"].replace("-", "").replace("_", "").isalnum():
        errors.append("id may contain letters, digits, '-' and '_' only.")
    out["name"] = _text(raw.get("name"), 120)
    if not out["name"]:
        errors.append("Name is required.")
    out["business_area"] = _text(raw.get("business_area"), 200)
    if not out["business_area"] or _low(out["business_area"]) == "global" or "|" in out["business_area"]:
        errors.append("Business area is required (one business area, no '|').")
    for key in ("sub_business_area", "site"):
        out[key] = _text(raw.get(key), 200)
        if "|" in out[key]:
            errors.append(f"{key.replace('_', ' ').capitalize()} may not contain '|'.")
    ch = canon_channel(raw.get("channel")) if _text(raw.get("channel"), 60) else ""
    if ch not in CHANNELS:
        errors.append(f"Channel must be one of {', '.join(CHANNELS)}.")
    out["channel"] = ch
    start = to_date(raw.get("start_date"))
    if start is None:
        errors.append("Start date is required (YYYY-MM-DD).")
    elif not MIN_DATE <= start <= MAX_DATE:
        errors.append(f"Start date must be between {MIN_DATE.isoformat()} and {MAX_DATE.isoformat()}.")
        start = None
    out["start_date"] = start.isoformat() if start else None
    end = to_date(raw.get("end_date")) if _text(raw.get("end_date"), 40) else None
    if _text(raw.get("end_date"), 40) and end is None:
        errors.append("End date must be a date (YYYY-MM-DD) or empty.")
    elif end is not None and not MIN_DATE <= end <= MAX_DATE:
        errors.append(f"End date must be between {MIN_DATE.isoformat()} and {MAX_DATE.isoformat()}.")
        end = None
    if start and end and end < start:
        errors.append("End date must be on or after the start date.")
    out["end_date"] = end.isoformat() if end else None
    out["target_pct"] = _num(raw, "target_pct", 0.0, 100.0, errors, "Target deflection %", required=True)
    rw = _num(raw, "ramp_weeks", 0.0, MAX_RAMP_WEEKS, errors, "Ramp (weeks)")
    out["ramp_weeks"] = int(round(rw)) if rw is not None else 0
    shape = str(raw.get("ramp_shape") or "linear").strip().lower().replace("-", "_").replace(" ", "_")
    if shape == "scurve":
        shape = "s_curve"
    if shape not in RAMP_SHAPES:
        errors.append("Ramp shape must be 'linear' or 's_curve'.")
    out["ramp_shape"] = shape
    out["note"] = _text(raw.get("note"), 500)
    sch = canon_channel(raw.get("shift_channel")) if _text(raw.get("shift_channel"), 60) else ""
    if sch and sch not in CHANNELS:
        errors.append(f"Shift channel must be one of {', '.join(CHANNELS)} or empty.")
    if sch and sch == ch:
        errors.append("Shift channel must differ from the deflected channel.")
    out["shift_channel"] = sch
    sp = _num(raw, "shift_pct", 0.0, 100.0, errors, "Share shifted %")
    out["shift_pct"] = sp if (sp and sch) else 0.0
    if sch and not sp:
        errors.append("Share shifted % is required when a shift channel is chosen (1-100).")
    out["shift_aht_sec"] = _num(raw, "shift_aht_sec", 1.0, 86400.0, errors, "Handling time in the new channel (seconds)") \
        if sch else None
    return out, errors


# ---------------------------------------------------------------------------
# Preview (Settings) and summaries
# ---------------------------------------------------------------------------

def weekly_curve(inits: list[dict], start: dt.date, weeks: int, delta_pts: float = 0.0) -> list[dict]:
    """Rate of each initiative and the combined rate on each Monday (for the ramp preview)."""
    out = []
    for i in range(max(min(weeks, 260), 1)):
        d = start + dt.timedelta(weeks=i)
        rates = [rate_on(x, d, delta_pts) for x in inits]
        out.append({"week": d.isoformat(), "rates": [round(r_ * 100, 3) for r_ in rates],
                    "combined": round(combine(rates) * 100, 3)})
    return out
