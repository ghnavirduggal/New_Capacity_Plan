"""People per desk worked out from the uploaded shift schedule (spec 0012)."""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict
from typing import Any

from ..scope import name_key
from .engine import _shift_minutes
from .util import to_date

WINDOW_DAYS = 28        # the last four weeks of the schedule: people who left long ago do not count


def _person(row: dict, n: int) -> str:
    """BRID, else name; a row with neither is a person of its own."""
    return next((v for k in ("BRID", "Name") if (v := str(row.get(k) or "").strip().casefold())), f"row {n}")


def _busiest(spans: list[tuple[int, int, str]]) -> tuple[int, int, int]:
    """(people, from, to): the most people on shift at one moment, and the first stretch of it.
    A shift that ends as another starts frees its desk. Someone's split shifts are one person."""
    events = sorted([(a, 1, who) for a, _b, who in spans] + [(b, -1, who) for _a, b, who in spans], key=lambda e: e[:2])
    on: dict[str, int] = defaultdict(int)
    best = start = end = 0
    open_peak = False
    for at, step, who in events:
        before = len(on)
        on[who] += step
        if not on[who]:
            del on[who]
        if open_peak and len(on) < before:
            end, open_peak = at, False
        if len(on) > best:
            best, start, open_peak = len(on), at, True
    return best, start, end


def suggest(rows: list[dict], home_pct: float, spare_pct: float) -> dict:
    """``rows``: the long shift schedule of one team. People ÷ desks, where each site needs desks
    for the most people on shift there at one moment, less those at home, plus spare desks."""
    dated = [(d, r) for r in rows if (d := to_date(r.get("date")))]
    if not dated:
        return {"people": 0, "sites": [], "suggested": None}
    last = max(d for d, _r in dated)
    first = last - dt.timedelta(days=WINDOW_DAYS - 1)
    people: set[str] = set()
    unread = 0
    by_site: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    names: dict[str, str] = {}
    for n, (d, r) in enumerate(dated):
        if d < first:
            continue
        who = _person(r, n)
        people.add(who)
        span = _shift_minutes(r)
        if span is None:
            unread += any(c.isdigit() for c in str(r.get("entry") or ""))
            continue
        label = str(r.get("Site") or "").strip()
        site = name_key(label)
        names.setdefault(site, label)
        day = (d - first).days * 1440
        by_site[site].append((day + span[0], day + span[1], who))

    def moment(minute: int) -> str:
        return (dt.datetime.combine(first, dt.time()) + dt.timedelta(minutes=minute)).isoformat(timespec="minutes")
    sites: list[dict[str, Any]] = []
    for site in sorted(by_site):
        most, a, b = _busiest(by_site[site])
        need = most * (1 - home_pct / 100) * (1 + spare_pct / 100)
        sites.append({"site": names[site], "most_on_shift": most, "from": moment(a), "to": moment(b), "desks": max(math.ceil(need - 1e-9), 1)})
    desks = sum(s["desks"] for s in sites)
    # Rounded down, so the desks never come out below the number counted; 1 to 10 as the setting allows.
    ratio = min(max(math.floor(len(people) / desks * 10 + 1e-9) / 10, 1.0), 10.0) if desks else None
    return {"people": len(people), "sites": sites, "desks": desks, "suggested": ratio, "unread": unread,
            "from": min(d for d, _r in dated if d >= first).isoformat(), "to": last.isoformat()}
