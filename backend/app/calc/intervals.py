"""Interval length from the data's own spacing: one rule for the plan engine and the staffing
calculator (RB9-3; RB8-3 fixed the calculator only).

The most common gap between consecutive interval starts, not the smallest: one stray row
15 minutes off a 30-minute grid must not resize the whole day (each row still holds 30
minutes of calls). Ties go to the longer gap, whatever order the rows came in."""

from __future__ import annotations

from collections import Counter
from typing import Iterable


def dominant_gap(groups: Iterable[Iterable[int]]) -> int | None:
    """Most common positive gap (minutes) between sorted distinct starts within each group
    (a group is one day's starts, in minutes). None when no group has two rows."""
    counts: Counter[int] = Counter()
    for starts in groups:
        ordered = sorted(set(starts))
        counts.update(b - a for a, b in zip(ordered, ordered[1:]) if b > a)
    return max(counts, key=lambda g: (counts[g], g)) if counts else None
