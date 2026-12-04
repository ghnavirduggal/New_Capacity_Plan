"""Greedy hiring solver (shared by the Hiring plan and the cost "close the gap" view).

Schedule classes so that graduates reach production by each week with a
shortfall, after the training + nesting lead time. Gaps before a class starting
this week could reach production are reported as "too soon" (hiring cannot
close them in time).
"""

from __future__ import annotations

import datetime as dt
import math


def solve(weeks: list[str], req: dict[str, float], sup: dict[str, float], attr_by_week: dict[str, float],
          lead_weeks: int, buffer: float, today_w: dt.date) -> dict:
    """``attr_by_week`` holds weekly attrition as a fraction (0.01 = 1 % a week).

    Returns shortfall (before), added FTE from the recommended classes per week
    (after attrition), residual shortfall, the classes and the too-soon weeks."""
    shortfall = [max(req[w] * (1 + buffer) - sup.get(w, 0.0), 0.0) for w in weeks]
    added = [0.0] * len(weeks)
    classes: list[dict] = []
    too_soon: list[str] = []
    for i, w in enumerate(weeks):
        gap = shortfall[i] - added[i]
        if gap <= 0.01:
            continue
        prod_w = dt.date.fromisoformat(w)
        start_w = prod_w - dt.timedelta(weeks=lead_weeks)
        if start_w < today_w:
            # Hiring cannot close this gap in time; recommending a class for it
            # would only add people after the gap has passed.
            too_soon.append(w)
            continue
        grads = math.ceil(gap)
        classes.append({"start_week": start_w.isoformat(), "production_week": prod_w.isoformat(), "grads_needed": grads,
                        "addresses_week": w, "uncoverable_in_time": False})
        keep = 1.0
        for j in range(len(weeks)):
            wj = dt.date.fromisoformat(weeks[j])
            if wj > prod_w:
                keep *= 1 - attr_by_week[weeks[j]]
            if wj >= prod_w:
                added[j] += grads * keep
    residual = [max(shortfall[i] - added[i], 0.0) for i in range(len(weeks))]
    return {"shortfall": shortfall, "added": added, "residual": residual, "classes": classes, "too_soon": too_soon}
