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

from .util import monday, month_start


def forward_start(grain: str = "week", today: dt.date | None = None, requested: dt.date | None = None) -> dt.date:
    """The first period a forward-looking number may count: the current week (month, day) for
    the grain, or ``requested`` when that is later."""
    from . import engine

    today = today or engine.TODAY()
    floor = {"month": month_start(today), "day": today}.get(grain, monday(today))
    return requested if requested is not None and requested > floor else floor
