"""Feed schedules: "every N hours" or a 5-field cron expression (UTC).

Cron fields: minute hour day-of-month month day-of-week, each '*', a number,
a range 'a-b', a list 'a,b,c' or a step '*/n' / 'a-b/n'. Day of week 0-6 with
0 = Sunday (7 also means Sunday). When both day fields are restricted, a day
matching either runs (standard cron behaviour).
"""

from __future__ import annotations

import datetime as dt

_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_NAMES = ("minute", "hour", "day of month", "month", "day of week")


class CronError(ValueError):
    pass


def _field(text: str, lo: int, hi: int, name: str) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise CronError(f"empty {name} field")
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise CronError(f"bad step in {name}")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            if not (x.isdigit() and y.isdigit()):
                raise CronError(f"bad range in {name}")
            a, b = int(x), int(y)
        elif part.isdigit():
            a = b = int(part)
            if step > 1:
                b = hi
        else:
            raise CronError(f"bad value '{part[:10]}' in {name}")
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            raise CronError(f"{name} must be between {lo} and {hi}")
        out.update(range(a, b + 1, step))
    return out


class Cron:
    def __init__(self, expr: str):
        parts = (expr or "").split()
        if len(parts) != 5:
            raise CronError("cron needs 5 fields: minute hour day-of-month month day-of-week")
        self.minutes, self.hours, self.doms, self.months, dows = (
            _field(p, lo, hi, n) for p, (lo, hi), n in zip(parts, _BOUNDS, _NAMES))
        self.dows = {d % 7 for d in dows}
        # A field that covers every day ("*", "*/1", "1-31") restricts nothing.
        self.dom_any, self.dow_any = len(self.doms) == 31, len(self.dows) == 7

    def _day_ok(self, d: dt.date) -> bool:
        dow = (d.weekday() + 1) % 7  # Python Monday=0 -> cron Sunday=0
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any:
            return dow in self.dows
        if self.dow_any:
            return d.day in self.doms
        return d.day in self.doms or dow in self.dows

    def next_after(self, t: dt.datetime) -> dt.datetime:
        t = t.astimezone(dt.timezone.utc).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
        end = t + dt.timedelta(days=366 * 5)
        while t < end:
            if t.month not in self.months or not self._day_ok(t.date()):
                t = (t + dt.timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if t.hour not in self.hours:
                t = (t + dt.timedelta(hours=1)).replace(minute=0)
                continue
            if t.minute not in self.minutes:
                t += dt.timedelta(minutes=1)
                continue
            return t
        raise CronError("cron expression never runs")


def validate(schedule_cron: str | None, every_hours: int | None) -> None:
    if schedule_cron and every_hours:
        raise CronError("choose either a cron expression or every N hours, not both")
    if schedule_cron:
        Cron(schedule_cron).next_after(dt.datetime.now(dt.timezone.utc))
    elif every_hours is not None and not 1 <= int(every_hours) <= 744:
        raise CronError("every N hours must be between 1 and 744")


def next_run(schedule_cron: str | None, every_hours: int | None, after: dt.datetime | None = None) -> dt.datetime | None:
    after = after or dt.datetime.now(dt.timezone.utc)
    if schedule_cron:
        return Cron(schedule_cron).next_after(after)
    if every_hours:
        return after + dt.timedelta(hours=int(every_hours))
    return None
