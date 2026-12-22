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

from .util import monday, month_start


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


def portfolio_shortfall(rows: Iterable[dict], key: str = "date", req: str = "required_fte",
                        sup: str = "supply_fte") -> dict[str, float]:
    """Shortfall of several plans per period: each plan's own shortfall, added up (RB9-5).
    Staff are not banked across teams: one team's surplus does not cover another team's
    shortfall (the Roll-up page and _scope_balance rule). ``rows`` are per plan per period."""
    out: dict[str, float] = {}
    for r in rows:
        k = r[key]
        out[k] = out.get(k, 0.0) + max(float(r.get(req) or 0.0) - float(r.get(sup) or 0.0), 0.0)
    return out


def shortfall_stats(gaps: dict[str, float], grain: str = "week", today: dt.date | None = None,
                    tol: float = 0.01) -> dict:
    """Forward-looking shortfall headline from per-period shortfalls (positive = short), for the
    numbers RB8-4/5/7/9 found counting past weeks: periods short, peak, the worst periods first.
    ``from`` is the first period counted; ``whole_span`` says the plan had no current period."""
    keys, whole = forward_keys(sorted(gaps), grain, today)
    short = [(k, float(gaps[k] or 0.0)) for k in keys if float(gaps[k] or 0.0) > tol]
    return {
        "from": keys[0] if keys else None,
        "whole_span": whole,
        "periods_short": len(short),
        "peak_shortfall": round(max((v for _k, v in short), default=0.0), 2),
        "worst": sorted(short, key=lambda kv: -kv[1]),
    }
