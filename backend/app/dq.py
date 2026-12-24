"""Data-quality checks applied to every load (manual upload, push API, pull feed)
before the data reaches plans.

Blocking errors (the load is rejected, nothing is saved; row-level reasons):
  schema      a required column is missing (e.g. no date column, no value column)
  types       a date, interval or number cell that cannot be read
  negative    a negative volume, handle time, FTE, headcount or hours value
  duplicates  the same period (and interval / class / employee) twice in one file.
              Weekly shrinkage and attrition files are keyed on every identity
              column present (site, team, ...): legitimate multi-site rows are
              fine, and repeats on that grain are only a warning (the loaders
              sum shrinkage hours; attrition keeps every row)
  date_range  a date more than dq_max_years_back years in the past or
              dq_max_years_ahead years in the future

Warnings (the data is saved and flagged):
  gaps        missing periods between the first and last period of the file
  stale       the newest period is older than the staleness limit for the kind
  huge        volumes far above the rest of the file, or asking for over 10,000 agents
  outlier     a period far from history: robust z-score against the trailing
              median (|0.6745 x (value - median) / MAD| > dq_outlier_z), or a
              change of more than dq_outlier_pct % against the same week last year
  reconcile   totals that do not add up: interval rows vs a daily total row for
              the same date, or productive FTE vs total FTE x (1 - shrinkage)

Personal data: messages never quote cell values of the organisation-wide
personal files (headcount, shift schedule): issues refer to row numbers and
column names only. Other kinds quote at most a short, sanitised snippet of a
cell (pull feeds fetch content from elsewhere). Results of tenant-wide files are
tagged with the business areas of their rows so they are only shown to readers
of those areas (personal files without a business-area column: tenant admins).

Thresholds are ordinary Settings (resolved for the data's scope like any other
setting, so a team can be stricter than the organisation). Every result is
stored in app.dq_results and shown per dataset/scope in Settings > Data uploads
and the Operational Dashboard (Data freshness); blocked loads and warnings
also raise "data quality" alerts.
"""

from __future__ import annotations

import datetime as dt
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from fastapi import HTTPException

from .calc.util import detect_grain, duration_seconds, given_week, localize_dates, localize_numbers, monday, pick, to_date, to_float, to_hhmm
from .db import Db, jsonb
from .scope import BA_FIELDS, NOT_A_BUSINESS_AREA, ba_of, header_key, is_org_wide_key, location_of, name_key, numbered_rows, sql_name

DEFAULTS = {
    "dq_outlier_z": 3.5,
    "dq_outlier_pct": 50.0,
    "dq_outlier_min_history": 6.0,
    "dq_stale_days_actual": 14.0,
    "dq_stale_days_forecast": 0.0,
    "dq_reconcile_tolerance_pct": 1.0,
    "dq_max_years_ahead": 3.0,
    "dq_max_years_back": 10.0,
}
MAX_DETAILS = 50

INTERVAL_ALIASES = ("interval", "time", "interval start", "interval_start")


@dataclass(frozen=True)
class Spec:
    """What a dataset family looks like before normalisation (column aliases as the
    normalisers in app.domain accept them)."""
    label: str
    dates: tuple[str, ...] = ()                       # date column aliases ('' = no dates)
    values: dict[str, tuple[str, ...]] = field(default_factory=dict)   # numeric fields -> aliases
    need_value: bool = True                           # at least one value column required
    nonneg: tuple[str, ...] = ()                      # value fields that must be >= 0
    key: tuple[str, ...] = ()                         # extra identity fields (aliases of first) for duplicates
    key_aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    required: dict[str, tuple[str, ...]] = field(default_factory=dict)  # other required columns
    interval: bool = False
    weekly: bool = False                              # periods are weeks (booked on Monday)
    actual: bool = False                              # history (staleness = actuals limit)
    forecast: bool = False                            # forward-looking (staleness = forecast limit)
    sums_repeats: bool = False                        # the clock change's repeated hour is added (RB11-2)
    outlier_field: str = ""                           # value field summed per period for outliers
    personal: bool = False                            # organisation-wide personal file: never quote cell values
    identity_columns: bool = False                    # duplicates keyed on every non-value column present
    dup_severity: str = "error"                       # severity of duplicate rows on the key
    dup_note: str = ""                                # explanation appended to a duplicates warning
    ba_fields: tuple[str, ...] = ()                   # business-area column aliases (tenant-wide files)
    date_headers: bool = False                        # dates are column headers (shift schedule)


TS_VALUES = {
    "volume": ("volume", "items", "calls", "forecast volume", "actual volume", "tactical volume", "forecast items",
               "actual items", "txns", "transactions", "attempts", "dials"),
    "aht": ("aht_sec", "sut_sec", "aht", "sut", "forecast aht", "actual aht", "tactical aht", "forecast sut", "actual sut",
            "tactical sut", "avg aht"),
    "billable_hours": ("billable_hours", "billable hours"),
    "billable_fte": ("billable_fte", "billable fte"),
    "billable_txns": ("billable_txns", "billable txns"),
    "backlog": ("backlog", "backlog items", "closing backlog"),
    "connect_rate": ("connect_rate", "connect rate", "connect pct"),
}


def _ts_spec(series: str) -> Spec:
    return Spec(label="Volume & AHT", dates=("date", "day", "week", "month", "start_date"), values=TS_VALUES,
                nonneg=tuple(TS_VALUES), interval=True, actual=series == "actual", forecast=series != "actual",
                sums_repeats=True,
                outlier_field="volume")


SPECS: dict[str, Spec] = {
    "fte_demand": Spec(
        label="FTE demand", dates=("date", "day", "week", "week_start", "month", "start_date"), interval=True, forecast=True,
        values={"productive_fte": ("productive_fte", "productive fte", "productive", "prod_fte", "net_fte", "net fte"),
                "total_fte": ("total_fte", "total fte", "total", "gross_fte", "gross fte", "fte_incl_shrinkage"),
                "shrinkage_pct": ("shrinkage_pct", "shrinkage %", "shrinkage", "shrink")},
        nonneg=("productive_fte", "total_fte", "shrinkage_pct"), outlier_field="total_fte"),
    "budget": Spec(
        label="Budget", dates=("week", "start_week", "monday", "date"), weekly=True, forecast=True,
        values={"budget_headcount": ("budget_headcount", "headcount", "budget hc", "budget_fte", "fte"),
                "budget_aht_sec": ("budget_aht_sec", "aht_sec", "aht", "budget aht"),
                "budget_sut_sec": ("budget_sut_sec", "sut_sec", "sut", "budget sut"),
                "budget_volume": ("budget_volume", "volume", "items")},
        nonneg=("budget_headcount", "budget_aht_sec", "budget_sut_sec", "budget_volume"), outlier_field="budget_headcount"),
    "attrition_weekly": Spec(
        label="Attrition", dates=("week", "date"), weekly=True, actual=True,
        values={"leavers_fte": ("leavers_fte", "leavers"), "avg_active_fte": ("avg_active_fte", "active_fte", "headcount"),
                "attrition_pct": ("attrition_pct", "attrition %", "attrition")},
        nonneg=("leavers_fte", "avg_active_fte", "attrition_pct"), key=("program",),
        key_aliases={"program": ("program", "business area")}, identity_columns=True, dup_severity="warning",
        dup_note="Plans use the average of a week's rows.",
        ba_fields=BA_FIELDS["attrition_weekly"]),
    "shrinkage_weekly": Spec(
        label="Shrinkage", dates=("week", "date"), weekly=True, actual=True,
        values={k: (k, k.replace("_", " ")) for k in ("ttw_hours", "ooo_hours", "ino_hours", "base_hours", "ooo_pct", "ino_pct",
                                                     "overall_pct")},
        nonneg=("ttw_hours", "ooo_hours", "ino_hours", "base_hours", "ooo_pct", "ino_pct", "overall_pct"),
        key=("program", "sub_business_area", "channel"),
        key_aliases={"program": ("program", "business area"), "sub_business_area": ("sub_business_area", "sub business area"),
                     "channel": ("channel", "lob")}, identity_columns=True, dup_severity="warning",
        dup_note="Their hours are added together.", ba_fields=BA_FIELDS["shrinkage_weekly"]),
    "headcount": Spec(
        label="Headcount", need_value=False, key=("brid",), key_aliases={"brid": ("brid", "employee id", "employee_id")},
        required={"BRID / employee id": ("brid", "employee id", "employee_id")}, personal=True,
        ba_fields=BA_FIELDS["headcount"]),
    "roster_wide": Spec(
        label="Shift schedule", need_value=False, key=("brid",), key_aliases={"brid": ("brid", "employee id", "employee_id", "agent id")},
        required={"BRID / employee id": ("brid", "employee id", "employee_id", "agent id")}, personal=True,
        ba_fields=BA_FIELDS["roster_wide"], date_headers=True),
    "new_hire": Spec(
        label="New-hire classes", need_value=False, key=("class_reference",),
        key_aliases={"class_reference": ("class_reference", "class reference")},
        values={k: (k, k.replace("_", " ")) for k in ("grads_needed", "billable_hc", "training_weeks", "nesting_weeks")},
        nonneg=("grads_needed", "billable_hc", "training_weeks", "nesting_weeks"),
        ba_fields=BA_FIELDS["new_hire"]),
    "hiring_actuals": Spec(
        label="Hiring results", need_value=False, key=("plan_id", "class_reference"),
        key_aliases={"plan_id": ("plan_id",), "class_reference": ("class_reference",)},
        required={"plan_id": ("plan_id",), "class_reference": ("class_reference",)},
        values={k: (k,) for k in ("requisitions", "offers", "offers_accepted", "joined", "early_dropouts")},
        nonneg=("requisitions", "offers", "offers_accepted", "joined", "early_dropouts")),
}


def spec_for(kind: str) -> Spec:
    if kind.startswith("ts_"):
        return _ts_spec(kind.rsplit("_", 1)[-1])
    return SPECS[kind]


class DQBlocked(HTTPException):
    """A load rejected by blocking data-quality errors. The request transaction is
    committed (only the dq_results row has been written) so the rejection stays on
    record; see app.db.get_db."""

    def __init__(self, result: dict):
        n = sum(1 for i in result["issues"] if i["severity"] == "error")
        first = next(i for i in result["issues"] if i["severity"] == "error")
        super().__init__(422, {"message": f"Data quality check failed ({n} blocking problem{'s' if n != 1 else ''}): "
                                          f"{first['message']} Nothing was saved.",
                               "data_quality": result})
        self.result = result


# ---------------------------------------------------------------------------- helpers

def _norm(k: Any) -> str:
    return header_key(k)       # the one header rule (review RA12-1)


def _col(row: dict, aliases: tuple[str, ...]) -> tuple[str | None, Any]:
    """(column name, raw value) for the first alias present (value may be blank)."""
    norm = {_norm(k): k for k in row}
    for a in aliases:
        k = norm.get(_norm(a))
        if k is not None and row[k] not in (None, ""):
            return k, row[k]
    for a in aliases:
        k = norm.get(_norm(a))
        if k is not None:
            return k, row[k]
    return None, None


def _safe(v: Any, limit: int = 12) -> str:
    """A short, sanitised snippet of a cell or column name for messages: only
    letters, digits and simple punctuation, at most `limit` characters."""
    t = re.sub(r"[^A-Za-z0-9 .,:/_%+()#-]", "?", str(v))
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= limit else t[:limit] + "…"


def _cell(spec: "Spec", raw: Any) -> str:
    """How a bad cell is quoted: never for personal files."""
    return "" if spec.personal else f" '{_safe(raw)}'"


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _issue(check: str, severity: str, message: str, details: list[str] | None = None) -> dict:
    out: dict[str, Any] = {"check": check, "severity": severity, "message": message}
    if details:
        out["details"] = details[:MAX_DETAILS]
        out["count"] = len(details)
    return out


def thresholds(db: Db | None, scope_key: str) -> dict[str, float]:
    if db is None:
        return dict(DEFAULTS)
    from .calc.loader import make_settings_resolver, settings_scope_keys

    parts = (scope_key.split("|") + ["", "", "", ""])[:4] if not is_org_wide_key(scope_key) else ["", "", "", ""]
    loc = location_of(scope_key)
    keys = settings_scope_keys(loc, parts[0], parts[1], parts[2], parts[3]) if any(parts) or loc else ["global"]
    s = make_settings_resolver(db, keys)(dt.date.today())
    out = {}
    for k, v in DEFAULTS.items():
        f = to_float(s.get(k), v) if s.get(k) not in (None, "") else v
        lo, hi = _LIMITS.get(k, (0.0, 1e6))
        # A value stored before Settings checked ranges (RC6-5) is clamped, never fatal.
        out[k] = float(min(max(f, lo), hi)) if f is not None and f == f else float(v)
    return out


_LIMITS = {"dq_max_years_ahead": (1.0, 100.0), "dq_max_years_back": (1.0, 100.0), "dq_outlier_z": (0.01, 1000.0),
           "dq_outlier_min_history": (0.0, 3650.0), "dq_stale_days_actual": (0.0, 3650.0),
           "dq_stale_days_forecast": (0.0, 3650.0), "dq_reconcile_tolerance_pct": (0.0, 100.0)}


# ---------------------------------------------------------------------------- checks

def _minutes(t: object) -> int | None:
    if ":" not in str(t):
        return None
    h, m = str(t).split(":", 1)
    try:
        return int(h) * 60 + int(m[:2])
    except ValueError:
        return None


def _day_spacing(all_keys: list[tuple], day: object, rest: tuple) -> int | None:
    """The file's own interval length that day (the smallest gap between its times)."""
    mins = sorted({m for k in all_keys if len(k) > 1 and k[0] == day and tuple(k[2:]) == rest
                   for m in [_minutes(k[1])] if m is not None})
    gaps = [b - a for a, b in zip(mins, mins[1:]) if b > a]
    return min(gaps) if gaps else None


def _row_grain(row: dict) -> str:
    """"week" or "month" for a volume row that is a total of one (domain.normalize_timeseries), else ""."""
    typed = str(_col(row, ("grain", "_grain"))[1] or "").strip().lower()
    if typed in ("week", "month"):
        return typed
    if not _blank(_col(row, ("date", "day"))[1]):
        return ""
    return next((g for g in ("week", "month") if not _blank(_col(row, (g,))[1])), "")


def _clock_change(keys: list[tuple], all_keys: list[tuple] | None = None) -> str | None:
    """"<date> 01:00-01:59" when the repeated keys are ONE day's intervals forming one block of
    exactly an hour, each listed twice (the autumn clock change, RB11-2); else None. Real
    duplicates (another day, another hour, a row three times) still block."""
    if not keys or len({k[0] for k in keys}) != 1 or len(set(keys)) != len(keys):
        return None
    if len({tuple(k[2:]) for k in keys}) != 1:
        return None                         # one site / team only: others' repeats are real (review on #123)
    times = [_minutes(k[1]) if len(k) > 1 else None for k in keys]
    mins = sorted(m for m in times if m is not None)
    if len(mins) < len(times):
        return None
    # The step is the file's own spacing that day (RC12-10: one repeated 01:15 in a 15-min file
    # read as "01:15-02:14", an hour that does not exist; one repeated slot of a 30-min file was
    # taken for the whole hour). An hourly file's one repeated 01:00 is the hour.
    spacing = _day_spacing(all_keys or [], keys[0][0], tuple(keys[0][2:]))
    step = spacing or ((mins[1] - mins[0]) if len(mins) > 1 else 60)
    if step <= 0 or 60 % step or len(mins) * step != 60 or mins[0] % 60 \
            or any(b - a != step for a, b in zip(mins, mins[1:])):
        return None
    # Clocks go back in the small hours (00:00-03:59 local), in March-April or September-November
    # (southern / northern hemisphere): a repeat at 09:00, or in July, is a real duplicate.
    day = to_date(keys[0][0])
    if mins[0] >= 4 * 60 or day is None or day.month not in (3, 4, 9, 10, 11):
        return None
    end = mins[0] + 59
    return f"{keys[0][0]} {mins[0] // 60:02d}:{mins[0] % 60:02d}-{end // 60:02d}:{end % 60:02d}"


def check_raw(spec: Spec, rows: list[dict], cfg: dict[str, float], today: dt.date | None = None) -> list[dict]:
    """Blocking checks on the rows as received (after column mapping)."""
    today = today or dt.date.today()
    issues: list[dict] = []
    raw_rows = rows
    rows = [r for r in rows if isinstance(r, dict) and any(not _blank(v) for v in r.values())]
    if not rows:
        return [_issue("schema", "error", "The file has no data rows.")]
    cols = {_norm(k) for r in rows[:200] for k in r}
    has = lambda aliases: any(_norm(a) in cols for a in aliases)  # noqa: E731
    if spec.dates and not has(spec.dates):
        issues.append(_issue("schema", "error", f"Required column missing: a date column ({', '.join(spec.dates[:4])}).",
                             [f"columns found: {_safe(', '.join(sorted({str(k) for r in rows[:1] for k in r})), 200)}"]))
    for label, aliases in spec.required.items():
        if not has(aliases):
            issues.append(_issue("schema", "error", f"Required column missing: {label}."))
    if spec.need_value and spec.values and not any(has(a) for a in spec.values.values()):
        names = ", ".join(a[0] for a in list(spec.values.values())[:4])
        issues.append(_issue("schema", "error", f"Required column missing: at least one value column ({names}, ...)."))
    if issues:
        return issues

    bad_types: list[str] = []
    negatives: list[str] = []
    out_of_range: list[str] = []
    seen: dict[tuple, int] = {}
    dups: list[str] = []
    dup_keys: list[tuple] = []
    back = min(max(int(cfg["dq_max_years_back"]), 1), 100)
    ahead = min(max(int(cfg["dq_max_years_ahead"]), 1), 100)
    try:
        lo = today.replace(year=today.year - back)
    except ValueError:  # 29 Feb
        lo = today - dt.timedelta(days=365 * back)
    try:
        hi = today.replace(year=today.year + ahead)
    except ValueError:  # 29 Feb
        hi = today + dt.timedelta(days=365 * ahead)
    # A plan may run past the window (a 3-year plan created before it starts): its own weeks
    # are always accepted (RC9-9: the last weeks of a 3-year plan were refused).
    plan_end = cfg.get("_plan_end")
    if isinstance(plan_end, dt.date) and plan_end + dt.timedelta(days=6) > hi:
        hi = plan_end + dt.timedelta(days=6)
    for n, row in numbered_rows(raw_rows):     # spreadsheet row numbers, as every check (RA12-9)
        d = None
        if spec.dates:
            col, raw = _col(row, spec.dates)
            if _blank(raw):
                bad_types.append(f"row {n}: no date")
            else:
                d = to_date(raw)
                if d is None:
                    bad_types.append(f"row {n}: {_safe(col, 40)}{_cell(spec, raw)} is not a date")
                elif not lo <= d <= hi:
                    out_of_range.append(f"row {n}: {_safe(col, 40)}{'' if spec.personal else ' ' + d.isoformat()} is outside"
                                        f" {lo.isoformat()} to {hi.isoformat()}")
        ivl = None
        if spec.interval:
            col, raw = _col(row, INTERVAL_ALIASES)
            if not _blank(raw):
                ivl = to_hhmm(raw)
                if ivl is None:
                    bad_types.append(f"row {n}: {_safe(col, 40)}{_cell(spec, raw)} is not a time (HH:MM)")
        for field_, aliases in spec.values.items():
            col, raw = _col(row, aliases)
            if _blank(raw):
                continue
            v = to_float(raw)
            if v is None:
                bad_types.append(f"row {n}: {_safe(col, 40)}{_cell(spec, raw)} is not a number")
            elif v < 0 and field_ in spec.nonneg:
                negatives.append(f"row {n}: {_safe(col, 40)} is {'negative' if spec.personal else f'{v:g}'}")
        ident: list[Any] = []
        if spec.dates:
            if d is None:
                continue
            ident.append((monday(d) if spec.weekly else d).isoformat())
            ident.append(ivl or "")
        key_cols: set[str] = set()
        for k in spec.key:
            c, raw = _col(row, spec.key_aliases.get(k, (k,)))
            if c is not None:
                key_cols.add(c)
            ident.append(str(raw or "").strip().lower())
        extra_cols: list[str] = []
        if spec.sums_repeats and ident:
            # A month total dated the 1st and that day's own row are two rows, as the loader keeps them.
            ident += [g] if (g := _row_grain(row)) else []
        if spec.identity_columns:
            # The dataset's real grain: every other non-value column present
            # (site, team, location, ...), in a stable order.
            skip = {_norm(a) for a in spec.dates + INTERVAL_ALIASES} | {_norm(a) for al in spec.values.values() for a in al}
            for c in sorted((c for c in row if c not in key_cols and _norm(c) not in skip), key=_norm):
                v = row[c]
                if not _blank(v) and to_float(v) is None:
                    ident.append(f"{_norm(c)}={str(v).strip().lower()}")
                    extra_cols.append(_norm(c))
        if spec.key and not spec.dates and not any(ident):
            continue
        if ident:
            t = tuple(ident)
            if t in seen:
                dup_keys.append(t)
                if spec.personal:
                    dups.append(f"row {n} repeats row {seen[t]}")
                else:
                    # Quote only the file's own key values (program, channel, ...). Extra
                    # identity columns can hold agent IDs, names or dates of birth, so they
                    # are named, never quoted (viewers and recruiters read these messages).
                    n_ident = len(t) - len(extra_cols) if spec.identity_columns else len(t)
                    keys = [x for x in t[:n_ident] if x != ""]
                    what = " / ".join(_safe(str(x), 40) for x in keys)
                    if spec.identity_columns and extra_cols:
                        what = (what + "; " if what else "") + "same " + ", ".join(_safe(c, 30) for c in extra_cols)
                    dups.append(f"row {n} repeats row {seen[t]} ({what[:80]})")
            else:
                seen[t] = n
    if bad_types:
        issues.append(_issue("types", "error", f"{len(bad_types)} cell(s) cannot be read: {bad_types[0]}.", bad_types))
    if negatives:
        issues.append(_issue("negative", "error", f"{len(negatives)} negative value(s): {negatives[0]}.", negatives))
    # Only volume & AHT uploads add the repeated hour together (domain.sum_repeated_intervals); in
    # any other dataset a repeated row stays a duplicate (review on #123).
    clock = _clock_change(dup_keys, list(seen)) if dups and spec.sums_repeats else None
    if clock:
        # The autumn clock change: a file in local time lists the repeated hour twice (RB11-2:
        # the whole upload, or every run of a rolling feed, was refused). Decision: the two copies
        # are added together into one slot.
        issues.append(_issue("clock_change", "warning",
                             f"{clock}: the hour repeated by the clock change appears twice; both copies were added "
                             "together into one slot."))
    elif dups:
        note = f" {spec.dup_note}" if spec.dup_severity != "error" and spec.dup_note else ""
        issues.append(_issue("duplicates", spec.dup_severity, f"{len(dups)} duplicate row(s): {dups[0]}.{note}", dups))
    if out_of_range:
        issues.append(_issue("date_range", "error", f"{len(out_of_range)} date(s) out of range: {out_of_range[0]}"
                             " (Settings › Data-quality checks › Reject dates more than (years) ahead).", out_of_range))
    return issues


def _period_of(d: dt.date, grain: str) -> dt.date:
    if grain == "week":
        return monday(d)
    if grain == "month":
        return d.replace(day=1)
    return d


def _grain(spec: Spec, rows: list[dict], date_field: str) -> str:
    if any(r.get("interval") for r in rows):
        return "interval"
    if spec.weekly:
        return "week"
    g = next((r.get("_grain") for r in rows if r.get("_grain")), None)
    if g:
        return str(g)
    return detect_grain([d for d in (to_date(r.get(date_field)) for r in rows) if d], False)


def _series(rows: list[dict], date_field: str, value: str, grain: str) -> dict[dt.date, float]:
    out: dict[dt.date, float] = defaultdict(float)
    # A date's interval rows are its total; a daily total row beside them is not added again.
    by_ivl = {r.get(date_field) for r in rows if r.get("interval") and to_float(r.get(value)) is not None}
    for r in rows:
        d, v = to_date(r.get(date_field)), to_float(r.get(value))
        if d is None or v is None or (r.get(date_field) in by_ivl and not r.get("interval")):
            continue
        out[_period_of(d, "day" if grain == "interval" else grain)] += v
    return dict(out)


def covered_issues(new: list[dict], stored: list[dict]) -> list[dict]:
    """Rows added beside finer rows already saved for the same days: the plan uses the finer ones
    (docs/specs/0004), so the person is told rather than left wondering why nothing moved."""
    from .calc.engine import VOLUME_KEYS, _finer_days, _row_days, _rows_by_grain

    old, sent = _rows_by_grain(stored)[1], _rows_by_grain(new)[1]
    hit: list[str] = []
    for names in (VOLUME_KEYS, ("billable_hours",), ("billable_fte",), ("billable_txns",)):
        finer = _finer_days(old, *names)
        hit += [f"{d.isoformat()} ({g} total)" for d, _ivl, row, g in sent
                if to_float(pick(row, *names)) is not None and finer[g].intersection(_row_days(d, g))]
    hit = sorted(set(hit))
    if not hit:
        return []
    return [_issue("covered", "warning", f"{len(hit)} total(s) cover days that already have more detailed rows saved; the plan uses"
                                         f" the detailed rows for those days (first: {hit[0]}). Choose Replace existing to use this"
                                         " file instead.", hit)]


# Hours one agent works in a period of each grain, for the size of the team a volume asks for.
_AGENT_HOURS = {"interval": 0.5, "day": 8.0, "week": 40.0, "month": 160.0}
HUGE_TEAM, HUGE_JUMP, HUGE_MIN_VOLUME = 10_000, 10.0, 100.0


def _huge(rows: list[dict], grain: str) -> list[dict]:
    """Volumes that look mistyped: they alone ask for more than 10,000 agents, or are at least
    10 times every ordinary value of the file. A warning that lists them; the upload page asks
    before it saves (decision, spec 0005: a plan calculates whatever the volume)."""
    at = []
    for r in rows:
        vol = to_float(r.get("volume") if r.get("volume") is not None else r.get("items"))
        if vol and vol > 0:
            hours = vol * (to_float(r.get("aht_sec") if r.get("aht_sec") is not None else r.get("sut_sec")) or 0.0) / 3600.0
            at.append((vol, hours / _AGENT_HOURS.get(str(r.get("_grain") or grain), 8.0), r))
    vols = sorted(v for v, _team, _r in at)
    # The first tenfold jump in the upper half of the file's own values: what lies above it stands out.
    limit = next((b for i, (a, b) in enumerate(zip(vols, vols[1:]), start=1)
                  if i * 2 >= len(vols) and b >= HUGE_JUMP * a and b >= HUGE_MIN_VOLUME), None) if len(vols) >= 3 else None
    odd = [(v, team, r) for v, team, r in at if team > HUGE_TEAM or (limit is not None and v >= limit)]
    if not odd:
        return []
    usual = statistics.median(vols)
    details = [f"{r.get('date')}{' ' + str(r['interval']) if r.get('interval') else ''}: {v:,.10g}"
               + (f" (about {team:,.0f} agents)" if team > HUGE_TEAM else f" (the file's usual value is {usual:,.10g})")
               for v, team, r in odd]
    return [_issue("huge", "warning", f"{len(odd)} row(s) have a very large volume. Check them for a mistyped figure.", details)]


def check_loaded(spec: Spec, new: list[dict], combined: list[dict], cfg: dict[str, float], today: dt.date | None = None) -> list[dict]:
    """Warnings on the normalised rows (new = this load, combined = dataset after it)."""
    today = today or dt.date.today()
    issues: list[dict] = []
    if not spec.dates or not new:
        return issues
    date_field = "week" if spec.weekly else "date"
    grain = _grain(spec, new, date_field)
    step = "day" if grain == "interval" else grain
    periods = sorted({_period_of(d, step) for d in (to_date(r.get(date_field)) for r in new) if d})

    # gaps
    if len(periods) >= 2:
        expected: list[dt.date] = []
        cur = periods[0]
        # A weekday with no rows in two weeks or more is a closed day of the operation (a 6-day
        # team's Sunday), not a gap; a shorter file is read as open Monday to Friday at least.
        open_days = {p.weekday() for p in periods}
        if (periods[-1] - periods[0]).days < 13:
            open_days |= set(range(5))
        while cur <= periods[-1]:
            if step != "day" or cur.weekday() in open_days:
                expected.append(cur)
            if step == "week":
                cur += dt.timedelta(weeks=1)
            elif step == "month":
                cur = (cur.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
            else:
                cur += dt.timedelta(days=1)
        have = set(periods)
        missing = [p for p in expected if p not in have]
        if missing:
            unit = {"week": "week", "month": "month"}.get(step, "day")
            issues.append(_issue("gaps", "warning",
                                 f"{len(missing)} missing {unit}(s) between {periods[0].isoformat()} and {periods[-1].isoformat()}"
                                 f" (first: {missing[0].isoformat()}).", [p.isoformat() for p in missing]))

    # stale
    all_dates = [d for d in (to_date(r.get(date_field)) for r in combined) if d]
    latest = max(all_dates) if all_dates else None
    if latest:
        end = latest + (dt.timedelta(days=6) if step == "week" else dt.timedelta(days=0))
        if step == "month":
            end = (latest.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
        if spec.actual:
            limit = int(cfg["dq_stale_days_actual"])
            if end < today - dt.timedelta(days=limit):
                issues.append(_issue("stale", "warning", f"Latest {spec.label.lower()} period is {latest.isoformat()}, older than"
                                                         f" {limit} days."))
        elif spec.forecast:
            limit = int(cfg["dq_stale_days_forecast"])
            if end < today - dt.timedelta(days=limit):
                issues.append(_issue("stale", "warning", f"{spec.label} ends on {end.isoformat()}, which is in the past"
                                                         f"{f' by more than {limit} days' if limit else ''}: no future periods."))

    issues += _huge(new, grain)

    # outliers vs history
    if spec.outlier_field:
        field_ = spec.outlier_field
        series = _series(combined, date_field, field_, grain)
        if field_ == "volume" and not series:
            series = _series(combined, date_field, "items", grain)
        new_periods = set(periods)
        z_thr, pct_thr, min_hist = cfg["dq_outlier_z"], cfg["dq_outlier_pct"], int(cfg["dq_outlier_min_history"])
        flagged: list[str] = []
        ordered = sorted(series)
        for p in ordered:
            if p not in new_periods:
                continue
            v = series[p]
            if step == "day":  # weekday seasonality: compare with the same weekday
                hist = [series[q] for q in ordered if q < p and q.weekday() == p.weekday()][-8:]
                ly = p - dt.timedelta(days=364)
            elif step == "week":
                hist = [series[q] for q in ordered if q < p][-13:]
                ly = p - dt.timedelta(days=364)
            else:
                hist = [series[q] for q in ordered if q < p][-12:]
                ly = p.replace(year=p.year - 1)
            reason = ""
            if len(hist) >= min_hist:
                med = statistics.median(hist)
                mad = statistics.median([abs(h - med) for h in hist])
                if mad > 0:
                    z = 0.6745 * (v - med) / mad
                    if abs(z) > z_thr:
                        reason = f"robust z {z:+.1f} vs trailing median {med:g}"
                elif med > 0 and abs(v - med) / med * 100 > pct_thr:
                    reason = f"{(v - med) / med * 100:+.0f}% vs trailing median {med:g}"
            if not reason and ly in series and series[ly] > 0:
                chg = (v - series[ly]) / series[ly] * 100
                if abs(chg) > pct_thr:
                    reason = f"{chg:+.0f}% vs same period last year ({series[ly]:g})"
            if reason:
                flagged.append(f"{p.isoformat()}: {v:g} ({reason})")
        if flagged:
            issues.append(_issue("outlier", "warning", f"{len(flagged)} period(s) look unusual against history: {flagged[0]}.",
                                 flagged))

    # totals that don't reconcile
    tol = cfg["dq_reconcile_tolerance_pct"]
    mismatches: list[str] = []
    if spec.interval and spec.outlier_field != "total_fte" and any(r.get("interval") for r in new):   # FTE is a level: no sum
        vf = "items" if any("items" in r for r in new) else ("volume" if spec.outlier_field == "volume" else spec.outlier_field)
        ivl_sum: dict[str, float] = defaultdict(float)
        day_total: dict[str, float] = {}
        for r in new:
            v = to_float(r.get(vf))
            if v is None:
                continue
            if r.get("interval"):
                ivl_sum[str(r.get(date_field))] += v
            else:
                day_total[str(r.get(date_field))] = v
        for d, tot in sorted(day_total.items()):
            if d in ivl_sum and tot and abs(ivl_sum[d] - tot) / abs(tot) * 100 > tol:
                mismatches.append(f"{d}: intervals add up to {ivl_sum[d]:g}, daily total says {tot:g}")
    if spec.outlier_field == "total_fte":
        for r in new:
            p, t, s = to_float(r.get("productive_fte")), to_float(r.get("total_fte")), to_float(r.get("shrinkage_pct"))
            if r.get("_given") == "both" and r.get("_shrink_source") == "file" and p is not None and t and s is not None:
                expect = t * (1 - s / 100.0)
                if abs(expect - p) / t * 100 > tol:
                    mismatches.append(f"{r.get('date')}{' ' + r['interval'] if r.get('interval') else ''}: productive {p:g} vs total"
                                      f" {t:g} x (1 - {s:g}%) = {expect:.2f}")
    if mismatches:
        issues.append(_issue("reconcile", "warning", f"{len(mismatches)} total(s) do not reconcile (tolerance {tol:g}%): {mismatches[0]}.",
                             mismatches))
    return issues


# ---------------------------------------------------------------------------- recording / gate

def status_of(issues: list[dict]) -> str:
    if any(i["severity"] == "error" for i in issues):
        return "blocked"
    return "warning" if issues else "ok"


def source_of(db: Db) -> str:
    return getattr(db, "source", "upload") or "upload"


def business_area_issues(spec: Spec, scope_key: str, rows: list[dict], kept: list[dict] | None = None) -> list[dict]:
    """Every row of an organisation-wide file names its business area (decision after round 11:
    a blank, "All" or "*" business area is refused, with the rows listed). A file uploaded for
    one business area takes it from the upload, so its rows need not repeat it."""
    if not spec.ba_fields or not is_org_wide_key(scope_key):
        return []
    missing: list[str] = []
    twice: list[str] = []
    # Rows saved before the rule and sent back unchanged (a table edited on screen) are let
    # through; they stay listed in Settings › Data uploads (RC12-4: no weekly edit could be
    # saved while any older row lacked a business area).
    unchanged = {_row_identity(r) for r in (kept or []) if isinstance(r, dict)}
    for n, r in numbered_rows(rows):
        if unchanged and _row_identity(r) in unchanged:
            continue
        ba, conflict = ba_of(r, spec.ba_fields)
        if conflict:
            # Two columns naming different business areas (review RA12-1: one reader took the
            # first, another the second, so the row was shown to one area and counted in another).
            twice.append(f"row {n}")
        elif name_key(ba) in NOT_A_BUSINESS_AREA:
            missing.append(f"row {n}")
    out = []
    if missing:
        shown = ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
        out.append(_issue("business_area", "error",
                          f"{len(missing)} row(s) name no business area ({shown}). Every row needs its business area "
                          "(\"All\" is not accepted): fill it in and upload again.", missing))
    if twice:
        shown = ", ".join(twice[:5]) + (f" and {len(twice) - 5} more" if len(twice) > 5 else "")
        out.append(_issue("business_area", "error",
                          f"{len(twice)} row(s) name two different business areas ({shown}): keep one business-area "
                          "column, or give both the same value.", twice))
    return out


def _row_identity(row: dict) -> tuple:
    return tuple(sorted((header_key(k), str(v if v is not None else "").strip()) for k, v in row.items()))


def raw_business_area_check(kind: str, scope_key: str, rows: list[dict]) -> dict | None:
    """The business-area rule on the rows of a raw file as uploaded (raw shrinkage and leaver
    files), so the preview and the save agree and row numbers are the user's file rows (review
    RC12-4: only the derived weekly rows were checked, after a preview that looked clean).
    A result to show (``status`` "blocked") or None."""
    issues = business_area_issues(Spec(label="", ba_fields=BA_FIELDS[kind]), scope_key, rows)
    if not issues:
        return None
    return {"kind": kind, "scope_key": scope_key, "status": "blocked", "issues": issues,
            "rows_in": len(rows), "latest_period": None}


def row_business_areas(spec: Spec, scope_key: str, rows: list[dict]) -> list[str] | None:
    """Business areas a result of a tenant-wide file is about (None = everyone who
    can read the dataset). Business-area keyed results follow their key (RLS).
    A personal file whose rows name no business area is for tenant admins only ([])."""
    if not is_org_wide_key(scope_key):
        return None
    found: dict[str, str] = {}
    if spec.ba_fields:
        for r in rows:
            if not isinstance(r, dict):
                continue
            b, conflict = ba_of(r, spec.ba_fields)
            if conflict:
                # A row naming two areas is for readers of every area (as row_ba), so the result is
                # not tagged to one of them: tenant administrators only (review on #136).
                return []
            b = b.strip()
            if b and name_key(b) not in NOT_A_BUSINESS_AREA:
                found.setdefault(b.lower(), b[:200])
            if len(found) >= 50:
                break
    if found:
        return sorted(found.values())
    return [] if spec.personal else None


def record(db: Db, kind: str, scope_key: str, issues: list[dict], rows_in: int, latest: dt.date | None,
           business_areas: list[str] | None = None) -> dict:
    result = {"kind": kind, "scope_key": scope_key, "status": status_of(issues), "issues": issues, "rows_in": rows_in,
              "latest_period": latest.isoformat() if latest else None, "source": source_of(db)}
    db.run("INSERT INTO app.dq_results (kind, scope_key, source, status, rows_in, issues, latest_period, business_areas)"
           " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
           (kind, scope_key[:600] or "global", result["source"], result["status"], rows_in, jsonb(issues), latest,
            business_areas))
    # The row tags of _tag_details stay in the stored result only.
    result = {**result, "issues": [{k: v for k, v in i.items() if k != "detail_ba"} for i in issues]}
    db.dq_last = result  # surfaced in API responses and feed run history
    return result


class Gate:
    """Usage inside a save endpoint (after the write permission check):

        g = dq.start(db, "fte_demand", key, raw_rows)    # blocking checks; raises DQBlocked
        rows = normalise(raw_rows)                       # existing validation
        g.finish(rows, combined_rows_after_load)         # warnings; records the result
    """

    def __init__(self, db: Db, kind: str, scope_key: str, raw: list[dict], today: dt.date | None = None,
                 kept: list[dict] | None = None):
        self.db, self.kind, self.scope_key, self.raw, self.today = db, kind, scope_key, raw, today
        self.spec = spec_for(kind)
        self.cfg = {**thresholds(db, scope_key), "_plan_end": _latest_plan_end(db, scope_key)}
        # The file's numbers in its own locale, before any check reads them (RC9-8): "1.250" in a
        # file that also has "12,5" is 1250; a value that still reads two ways blocks the upload.
        # A personal file with no number columns (headcount, shift schedule) is not read for numbers
        # at all: its phone numbers and dotted dates are text. Other personal files never have
        # their values quoted (RA10-3).
        extra = prepare(db, self.spec, scope_key, raw)
        self.issues = (check_raw(self.spec, raw, self.cfg, today) + extra
                       + business_area_issues(self.spec, scope_key, raw, kept))
        self.bas = row_business_areas(self.spec, scope_key, raw)
        _tag_details(self.spec, scope_key, raw, self.issues)
        if status_of(self.issues) == "blocked":
            raise DQBlocked(record(db, kind, scope_key, self.issues, len(raw), None, self.bas))

    def finish(self, new: list[dict], combined: list[dict] | None = None) -> dict:
        combined = new if combined is None else combined
        self.issues += check_loaded(self.spec, new, combined, self.cfg, self.today)
        _tag_details(self.spec, self.scope_key, self.raw, self.issues)
        date_field = "week" if self.spec.weekly else "date"
        dates = [d for d in (to_date(r.get(date_field)) for r in combined) if d] if self.spec.dates else []
        return record(self.db, self.kind, self.scope_key, self.issues, len(self.raw), max(dates) if dates else None, self.bas)


def name_weeks(rows: list[dict], shift_of: Callable[[dict], int], detect: bool = False) -> None:
    """Weekly rows dated by their business area's own week: the date becomes the week's name, its
    Monday, which everything stores (spec 0011). In place; nothing changes for a Monday week.
    ``detect``: an FTE demand file, where a date column holding only first days of weeks is weekly
    (calc.util.detect_grain)."""
    if detect:
        dates = [(to_date(pick(r, "date")), shift_of(r)) for r in rows if isinstance(r, dict)]
        detect = (all(d for d, _s in dates) and not any(pick(r, "interval", "time", "interval_start", "grain", "_grain", "week") for r in rows)
                  and detect_grain([d - dt.timedelta(days=s) for d, s in dates], False) == "week")
    for r in rows:
        shift = shift_of(r) if isinstance(r, dict) else 0
        if not shift:
            continue
        weekly = detect or str(pick(r, "grain", "_grain") or "").strip().lower() == "week"
        if not weekly and pick(r, "date", "day") is not None and pick(r, "week") is None:
            continue                      # dated by day
        for k in ("week", "start_week", "week_start", "date"):
            d = to_date(pick(r, k)) if k != "date" or weekly else None
            if d:
                col = next(c for c in r if pick({c: r[c]}, k) is not None)
                r[col] = given_week(d, shift).isoformat()
                break


def prepare(db: Db | None, spec: Spec, scope_key: str, raw: list[dict]) -> list[dict]:
    """Read an uploaded file's numbers and dates the one way every check and save reads them
    (in place), and return the blocking or warning issues that come from it. Run FIRST on the
    raw rows, by the upload gate and by the dry run (RB11-10: the dry run and five upload
    routes read dates value by value).

    - Numbers in the file's own locale (RC9-8): "1.250" in a file that also has "12,5" is 1250;
      a value that still reads two ways blocks the upload. A personal file with no number
      columns (headcount, shift schedule) is not read for numbers at all: its phone numbers and
      dotted dates are text. Other personal files never have their values quoted (RA10-3).
    - Numeric dates in one order (RB10-8): from the file, else the organisation's setting; a
      file written in both orders is refused. A shift schedule's date headers are read too."""
    two_way = ([] if spec.personal and not spec.values else localize_numbers(raw, quote=not spec.personal))
    dates = localize_dates(raw, date_order(db), headers=spec.date_headers)
    if db is not None:
        from .store import week_shifts

        shifts = week_shifts(db)
        name_weeks(raw, (lambda r: shifts(ba_of(r, spec.ba_fields)[0])) if is_org_wide_key(scope_key) and spec.ba_fields
                   else (lambda _r: shifts(scope_key.split("|")[0])),
                   detect=spec is SPECS["fte_demand"])
    issues: list[dict] = []
    if dates.get("same_day"):
        issues.append(_issue("date_order", "error", f"Two columns are the same day ({dates['same_day']}), both with values: "
                                                    "keep one column per day."))
    elif dates["conflict"]:
        ex = "" if spec.personal else f" (e.g. {dates['conflict']})"
        issues.append(_issue("date_order", "error",
                             f"Dates in this file are written both day-first and month-first{ex}: "
                             "write them as yyyy-mm-dd."))
    elif dates["assumed"]:
        issues.append(_issue("date_order", "warning",
                             "Every date in this file could be day/month or month/day; read as "
                             + ("month/day" if dates["order"] == "mdy" else "day/month")
                             + " (Settings › Data-quality checks › Date order of uploads)."))
    if two_way:
        issues.append(_issue("number_format", "error",
                             f"{len(two_way)} value(s) could be read two ways (e.g. {two_way[0]}): write numbers "
                             "without thousands separators, or with a decimal point.", two_way[:50]))
    issues += _handling_times(spec, raw)
    return issues


# Columns that give a handling time in MINUTES (RB11-9), by _norm(header): read as seconds x 60.
_MINUTE_COLUMNS = {"ahtmin": "aht_sec", "ahtmins": "aht_sec", "ahtminutes": "aht_sec", "sutmin": "sut_sec",
                   "sutmins": "sut_sec", "sutminutes": "sut_sec", "budgetahtmin": "budget_aht_sec",
                   "budgetahtminutes": "budget_aht_sec", "budgetsutmin": "budget_sut_sec", "budgetsutminutes": "budget_sut_sec"}
# Below this volume-weighted average, a handling time "in seconds" is almost surely minutes.
AHT_MINUTES_BELOW = 20.0


def _handling_times(spec: Spec, raw: list[dict]) -> list[dict]:
    """In place: AHT/SUT cells written as mm:ss become seconds, and a minutes column ("AHT (min)")
    becomes the seconds column; then warn when the file's AHT looks like minutes (RB11-9: "5.5"
    read as 5.5 seconds needed 1.79 FTE instead of 23.21). A warning, never a conversion: 30 can
    be a 30-second chat or 30 minutes (decision)."""
    fields = [f for f in spec.values if "aht" in f or "sut" in f]
    if not fields:
        return []
    num = den = 0.0
    for r in raw:
        if not isinstance(r, dict):
            continue
        for k in list(r):
            target = _MINUTE_COLUMNS.get(_norm(k))
            # Also when the seconds column is there but blank in this row (review on #123).
            if target and (target not in r or _blank(r.get(target))):
                v = r.get(k)
                secs = duration_seconds(v) if isinstance(v, str) and ":" in v else (
                    None if to_float(v) is None else to_float(v) * 60.0)
                if secs is not None:
                    # Moved only when it reads; an unreadable cell stays under its own name, so the
                    # type check names it (review on #123).
                    r.pop(k)
                    r[target] = secs
        for f in fields:
            col, v = _col(r, spec.values[f])
            if col is not None and isinstance(v, str) and ":" in v:
                secs = duration_seconds(v)
                if secs is not None:
                    r[col] = v = secs
            a = to_float(v)
            if a is not None and a > 0:
                vol = to_float(_col(r, spec.values["volume"])[1]) if "volume" in spec.values else None
                w = vol if vol and vol > 0 else 1.0
                num += a * w
                den += w
    if den and num / den < AHT_MINUTES_BELOW:
        return [_issue("aht_unit", "warning",
                       f"The average handling time in this file is {num / den:.1f} seconds, which looks like minutes. "
                       "AHT and SUT are read in seconds (5.5 minutes is 330): write them in seconds, as mm:ss (05:30), "
                       "or in a column named \"AHT (min)\".")]
    return []


def date_order(db: Db | None) -> str:
    """The organisation's order for upload dates that fit both readings (RB10-8): "dmy"
    (day/month, the default) or "mdy"."""
    if db is None:
        return "dmy"
    from .calc.loader import make_settings_resolver

    v = str(make_settings_resolver(db, ["global"])(dt.date.today()).get("upload_date_order") or "dmy")
    return v if v in ("dmy", "mdy") else "dmy"


def _latest_plan_end(db: Db, scope_key: str) -> dt.date | None:
    """The last week of the current plans an upload for this scope can feed: the scope's business
    area (the first part of a hierarchy key), or every plan for an organisation-wide upload.
    Only plans the caller can read (RLS)."""
    ba = None if is_org_wide_key(scope_key) else name_key(scope_key.split("|", 1)[0])
    row = db.one("SELECT max(end_week) AS e FROM app.plans WHERE status = 'current'"
                 f" AND (%s::text IS NULL OR {sql_name('business_area')} = %s)", (ba, ba))  # nosec B608 - fixed column
    return to_date((row or {}).get("e"))


def start(db: Db, kind: str, scope_key: str, raw: list[dict], kept: list[dict] | None = None) -> Gate:
    """``kept``: the rows stored now, when the upload is the whole table sent back after an
    edit on screen; unchanged rows among them are not refused for the business-area rule."""
    from .store import check_dataset_write

    if kind != "hiring_actuals":
        check_dataset_write(db, kind, scope_key)  # a clean 403 before any check is recorded
    return Gate(db, kind, scope_key, raw, kept=kept)


# ---------------------------------------------------------------------------- status

def _tag_details(spec: Spec, scope_key: str, raw: list[dict], issues: list[dict]) -> None:
    """For an organisation-wide file, the business area of the row each detail line is about
    ("row 7: ..."), so a reader sees only the lines of areas they can read (RA11-7: one area's
    cell values were quoted to every area). In place; never sent to the browser."""
    if not spec.ba_fields or not is_org_wide_key(scope_key):
        return
    by_number = dict(numbered_rows(raw))      # the same numbering as every check (RA12-9)
    for i in issues:
        if not i.get("details") or "detail_ba" in i:
            continue
        tags = []
        for d in i["details"]:
            m = re.match(r"row (\d+)", str(d))
            r = by_number.get(int(m.group(1))) if m else None
            # None: a line not traceable to one row, shown only to readers of every area (fails
            # closed, review on #128). "": a row with no business area, which every viewer reads.
            # A row naming two areas is treated as untraceable too.
            if r is None:
                tags.append(None)
                continue
            ba, conflict = ba_of(r, spec.ba_fields)
            tags.append(None if conflict else ba.strip())
        i["detail_ba"] = tags


def _visible_issue(i: dict, acc: Any) -> dict:
    out = {k: v for k, v in i.items() if k not in ("details", "detail_ba")}
    details, tags = i.get("details") or [], i.get("detail_ba")
    if not tags:
        return {**out, "details": details[:10]}
    keep = [d for d, b in zip(details, tags) if (acc.can_read_all() if b is None else acc.can_read_ba(b))]
    if len(keep) < len(details):
        # Lines about other business areas' rows are left out, and the message no longer
        # quotes one of them.
        out["message"] = (f"{len(keep)} of {i.get('count', len(details))} row(s) in your business areas"
                          + (f": {keep[0]}." if keep else "."))
        out["count"] = len(keep)
    return {**out, "details": keep[:10]}


def latest_status(db: Db, kind_prefix: str | None = None) -> list[dict]:
    """Latest check per dataset kind and scope the caller can read (RLS)."""
    rows = db.all(
        "SELECT DISTINCT ON (kind, scope_key) kind, scope_key, source, status, rows_in, issues, latest_period, checked_at"
        " FROM app.dq_results WHERE (%s::text IS NULL OR kind LIKE %s)"
        " ORDER BY kind, scope_key, checked_at DESC, id DESC",
        (kind_prefix, f"{kind_prefix}%" if kind_prefix else None),
    )
    from .access import access
    acc = access(db.principal)
    out = []
    for r in rows:
        issues = r["issues"] if isinstance(r["issues"], list) else []
        out.append({"kind": r["kind"], "label": _label(r["kind"]), "scope_key": r["scope_key"], "source": r["source"],
                    "status": r["status"], "rows_in": r["rows_in"],
                    "latest_period": r["latest_period"].isoformat() if r["latest_period"] else None,
                    "checked_at": r["checked_at"].isoformat() if r["checked_at"] else None,
                    "errors": sum(1 for i in issues if i.get("severity") == "error"),
                    "warnings": sum(1 for i in issues if i.get("severity") == "warning"),
                    "issues": [_visible_issue(i, acc) for i in issues][:20]})
    return out


def _label(kind: str) -> str:
    if kind.startswith("ts_"):
        ch, series = kind[3:].rsplit("_", 1)
        names = {"voice": "Voice", "bo": "Back Office", "chat": "Chat", "ob": "Outbound"}
        return f"Volume & AHT ({names.get(ch, ch)} {series})"
    try:
        return spec_for(kind).label
    except KeyError:
        return kind
