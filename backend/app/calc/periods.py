"""Where forward-looking numbers start (round-7 review, RB7-10 / RB7-11 / RB7-5).

Rule: a number that says what still has to happen (a hiring need, how to split a target, who
can lend to whom) counts the current period and later ones only. Past weeks can no longer be
staffed, so a shortfall that is over must not raise a hiring need or attract hires. Views that
show what happened (trend lines, the Ops KPIs over a chosen range, roll-up series) keep the
range the user picked. tests/test_guards.py checks that every portfolio() call either starts
here or is marked "# guard: whole span".
"""

from __future__ import annotations

import datetime as dt
from typing import Iterable

from .util import monday, month_start, week_name


def forward_start(grain: str = "week", today: dt.date | None = None, requested: dt.date | None = None) -> dt.date:
    """The first period a forward-looking number may count: the current week (month, day) for
    the grain, or ``requested`` when that is later."""
    from . import engine

    today = today or engine.TODAY()
    floor = {"month": month_start(today), "day": today}.get(grain, monday(today))
    return requested if requested is not None and requested > floor else floor


def forward_keys(keys: list[str], grain: str = "week", today: dt.date | None = None) -> tuple[list[str], bool]:
    """The period keys (ISO dates) from the current period on, and False. A plan wholly in the
    past has none left: then all its keys and True ("whole plan", e.g. a history plan's pack)."""
    first = forward_start(grain, today).isoformat()
    ahead = [k for k in keys if str(k)[:10] >= first]
    return (ahead, False) if ahead else (list(keys), True)


def portfolio_shortfall(rows: Iterable[dict]) -> dict[str, float]:
    """Shortfall of several plans per period: each plan's own shortfall, added up (RB9-5).
    Staff are not banked across teams: one team's surplus does not cover another team's
    shortfall (the Roll-up page and _scope_balance rule). ``rows`` are per plan per period."""
    out: dict[str, float] = {}
    for r in rows:
        k = r["date"]
        out[k] = out.get(k, 0.0) + max(float(r.get("required_fte") or 0.0) - float(r.get("supply_fte") or 0.0), 0.0)
    return out


def flow_in_range(day_values: dict[str, float], lo: dt.date, hi: dt.date, grain: str, shift: int = 0) -> dict[str, float]:
    """A FLOW (cost, calls) over a date range: the days inside [lo, hi] only, summed into
    display buckets (D day, W Monday (``shift``: the plan's week_shift), M first of month, Q "2027-Q1", Y "2027"). The total is the
    same at every grain (RD9-1: the Cost tab counted whole edge weeks/months, 140 -> 210/350).
    Levels (FTE) use the overlap-and-average rule instead; never this."""
    out: dict[str, float] = {}
    for k, v in day_values.items():
        d = dt.date.fromisoformat(k[:10])
        if not lo <= d <= hi:
            continue
        g = (grain or "D").upper()
        key = (week_name(d, shift).isoformat() if g == "W" else month_start(d).isoformat() if g == "M"
               else f"{d.year}-Q{(d.month - 1) // 3 + 1}" if g == "Q" else str(d.year) if g == "Y" else d.isoformat())
        out[key] = out.get(key, 0.0) + float(v or 0.0)
    return out


def partial_buckets(lo: dt.date, hi: dt.date, grain: str, shift: int = 0) -> list[str]:
    """The first/last display buckets that extend past the range (marked partial on screen).
    ``shift``: calc.util.week_shift, for the weeks of one business area."""
    g = (grain or "D").upper()
    if g == "D":
        return []
    def start_end(d: dt.date) -> tuple[dt.date, dt.date, str]:
        if g == "W":
            name = week_name(d, shift)
            s = name + dt.timedelta(days=shift)
            return s, s + dt.timedelta(days=6), name.isoformat()
        if g == "M":
            s = month_start(d)
            n = month_start(s + dt.timedelta(days=32))
            return s, n - dt.timedelta(days=1), s.isoformat()
        if g == "Q":
            q = (d.month - 1) // 3
            s = dt.date(d.year, 3 * q + 1, 1)
            e = dt.date(d.year + (q == 3), (3 * q + 3) % 12 + 1, 1) - dt.timedelta(days=1)
            return s, e, f"{d.year}-Q{q + 1}"
        return dt.date(d.year, 1, 1), dt.date(d.year, 12, 31), str(d.year)
    out = []
    s, _e, k = start_end(lo)
    if s < lo:
        out.append(k)
    _s, e, k2 = start_end(hi)
    if e > hi and k2 not in out:
        out.append(k2)
    return out


def shortfall_stats(gaps: dict[str, float], grain: str = "week", today: dt.date | None = None) -> dict:
    """Forward-looking shortfall headline from per-period shortfalls (positive = short), for the
    numbers RB8-4/5/7/9 found counting past weeks: periods short, peak, the worst periods first.
    ``from`` is the first period counted; ``whole_span`` says the plan had no current period."""
    keys, whole = forward_keys(sorted(gaps), grain, today)
    short = [(k, float(gaps[k] or 0.0)) for k in keys if float(gaps[k] or 0.0) > 0.01]
    return {
        "from": keys[0] if keys else None,
        "whole_span": whole,
        "periods_short": len(short),
        "peak_shortfall": round(max((v for _k, v in short), default=0.0), 2),
        "worst": sorted(short, key=lambda kv: -kv[1]),
    }
