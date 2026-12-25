"""Normalisation of uploaded reference data.

Ported from the CAP-CONNECT forecast-service logic (shrinkage superstates,
back-office activity buckets, attrition-from-leavers, roster wide→long,
new-hire classes, budgets), rewritten without pandas/global state so it can
run inside a request under the caller's database permissions.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from itertools import islice
from typing import Any, Callable

from fastapi import HTTPException

from .scope import BA_FIELDS, NOT_A_BUSINESS_AREA, ba_of, canonical_columns, name_key, numbered_rows
from .calc.util import (
    canon_channel,
    detect_grain,
    monday,
    on_time_left,
    overall_shrinkage,
    pct_float,
    pick,
    to_date,
    to_float,
    to_hhmm,
    week_name,
)

# ---------------------------------------------------------------------------
# Timeseries (volume / AHT) uploads
# ---------------------------------------------------------------------------

TS_KINDS = {f"{c}_{w}" for c in ("voice", "bo", "chat", "ob") for w in ("forecast", "actual", "tactical")}


def _refuse_period_clashes(kind: str, rows_at: dict[tuple, list[str]]) -> None:
    """Two rows for the same week or month would overwrite each other (uploads replace rows by
    date, they never add them up), so refuse rather than drop one silently."""
    clashes = [f"{kind} of {k[0].isoformat()}{f' {k[1]}' if k[1] else ''}: {' and '.join(r)}"
               for k, r in sorted(rows_at.items()) if len(r) > 1]
    if not clashes:
        return
    more = f"; and {len(clashes) - 5} more" if len(clashes) > 5 else ""
    booked = "a week is booked on its Monday" if kind == "week" else "months are booked on the 1st"
    raise HTTPException(422, f"More than one row falls in the same {kind} ({booked}): {'; '.join(clashes[:5])}{more}. "
                             f"Keep one row per {kind} or add them up in the file. Nothing was saved.")


def normalize_timeseries(kind: str, rows: list[dict]) -> list[dict]:
    if kind not in TS_KINDS:
        raise HTTPException(422, f"Unknown upload kind '{kind}'")
    is_bo = kind.startswith("bo_")
    out = []
    week_rows: dict[tuple, list[str]] = defaultdict(list)
    month_rows: dict[tuple, list[str]] = defaultdict(list)
    for n, row in numbered_rows(rows):
        d = to_date(pick(row, "date", "day", "week", "month", "start_date"))
        if d is None:
            continue
        explicit = str(pick(row, "grain", "_grain") or "").strip().lower()
        weekly = (pick(row, "date", "day") is None and pick(row, "week") is not None) or explicit == "week"
        # A row from a month column (or grain = month) is a month total; the engine spreads
        # it over the month's working days (review RB-6: it used to land on the 1st).
        monthly = not weekly and ((pick(row, "date", "day", "week") is None and pick(row, "month") is not None)
                                  or explicit == "month")
        ivl = to_hhmm(pick(row, "interval", "time", "interval start", "interval_start"))
        if monthly:
            month_rows[(d.replace(day=1), "" if is_bo else ivl or "")].append(f"row {n} ({d.isoformat()})")
            d = d.replace(day=1)
        if weekly:
            # A week is booked on its Monday: a row dated on any other day belongs to the
            # ISO week (Monday to Sunday) containing that date, so Sunday maps to the
            # Monday before it.
            week_rows[(monday(d), "")].append(f"row {n} ({d.isoformat()}, {d:%A})")
            d = monday(d)
        vol = to_float(pick(
            row, "volume", "items", "calls", "forecast volume", "actual volume", "tactical volume",
            "forecast items", "actual items", "txns", "transactions", "attempts", "dials",
        ))
        aht = to_float(pick(
            row, "aht_sec", "sut_sec", "aht", "sut", "forecast aht", "actual aht", "tactical aht",
            "forecast sut", "actual sut", "tactical sut", "avg aht",
        ))
        rec: dict[str, Any] = {"date": d.isoformat()}
        if ivl and not is_bo:
            rec["interval"] = ivl
        # Each row keeps its own grain, so a dataset can mix daily and monthly rows.
        rec["_grain"] = "week" if weekly else "month" if monthly else "interval" if rec.get("interval") else "day"
        billable = {k: to_float(pick(row, k, k.replace("_", " "))) for k in ("billable_hours", "billable_fte", "billable_txns")}
        billable = {k: v for k, v in billable.items() if v is not None}
        # A billable-only file must not write volume = 0 over uploaded volume.
        if vol is not None or not billable:
            rec["items" if is_bo else "volume"] = vol or 0.0
        if aht is not None:
            rec["sut_sec" if is_bo else "aht_sec"] = aht
        rec.update(billable)
        # Optional model inputs: measured backlog (back office), connect rate (outbound).
        extra = to_float(pick(row, "backlog", "backlog items", "closing backlog")) if is_bo else \
            to_float(pick(row, "connect_rate", "connect rate", "connect pct"))
        if extra is not None:
            rec["backlog" if is_bo else "connect_rate"] = extra
        out.append(rec)
    _refuse_period_clashes("week", week_rows)
    _refuse_period_clashes("month", month_rows)
    if not out:
        raise HTTPException(422, "No rows with a recognisable date were found")
    # Rows dated in a date column whose dates are all month starts a month or more apart
    # are monthly totals (Help: "month column or month-start dates").
    dated = [r for r in out if r["_grain"] == "day"]
    if len(dated) >= 2 and detect_grain([dt.date.fromisoformat(r["date"]) for r in dated], False) == "month":
        for r in dated:
            r["_grain"] = "month"
    return out


def sum_repeated_intervals(rows: list[dict]) -> list[dict]:
    """Rows of one upload for the same date and interval added together: the autumn clock change
    lists the repeated hour twice (RB11-2, decision). Volume is summed, AHT volume-weighted;
    the data-quality gate has already refused any other repeated row."""
    out: list[dict] = []
    at: dict[tuple[str, str], int] = {}
    for r in rows:
        k = (r.get("date"), r.get("interval"))
        if not r.get("interval") or k not in at:
            if r.get("interval"):
                at[k] = len(out)
            out.append(dict(r))
            continue
        a = out[at[k]]
        if "volume" in r or "volume" in a:       # back-office rows never carry an interval
            va, vb = to_float(a.get("volume"), 0.0) or 0.0, to_float(r.get("volume"), 0.0) or 0.0
            ta, tb = to_float(a.get("aht_sec")), to_float(r.get("aht_sec"))
            if ta is not None or tb is not None:
                # Weighted over the copies that carry a handling time only (review on #123).
                wa, wb = (va if ta is not None else 0.0), (vb if tb is not None else 0.0)
                w = wa + wb
                have = [x for x in (ta, tb) if x is not None]
                # No volume to weight by: the plain mean of the handling times given (review on #123).
                a["aht_sec"] = ((ta or 0.0) * wa + (tb or 0.0) * wb) / w if w else sum(have) / len(have)
            # The connect rate, weighted by volume like the AHT.
            ca, cb = to_float(a.get("connect_rate")), to_float(r.get("connect_rate"))
            if ca is not None or cb is not None:
                wa, wb = (va if ca is not None else 0.0), (vb if cb is not None else 0.0)
                a["connect_rate"] = ((ca or 0.0) * wa + (cb or 0.0) * wb) / (wa + wb) if wa + wb else (ca if ca is not None else cb)
            a["volume"] = va + vb
        # Every other amount of the repeated hour is added too, as the warning says (review on #123).
        for f in SUMMED_REPEAT_FIELDS:
            fa, fb = to_float(a.get(f)), to_float(r.get(f))
            if fa is not None or fb is not None:
                a[f] = (fa or 0.0) + (fb or 0.0)
    return out


SUMMED_REPEAT_FIELDS = ("billable_hours", "billable_fte", "billable_txns")


def _ts_grain_class(r: dict) -> str:
    g = str(r.get("_grain") or "")
    return g if g in ("week", "month") else ""


def merge_timeseries(existing: list[dict], new: list[dict]) -> list[dict]:
    """Merge volume rows field by field, keyed by date,
    interval and grain class, so a monthly row dated the 1st and a daily row for the
    1st are different rows. Stored rows from before rows carried a grain (no
    ``_grain``) are replaced by any new row for the same date and interval, as before."""
    new_keys = {(str(r.get("date", "")), str(r.get("interval", ""))) for r in new}
    kept = [r for r in existing
            if r.get("_grain") or (str(r.get("date", "")), str(r.get("interval", ""))) not in new_keys]
    index: dict[tuple, dict] = {}
    for r in kept:
        index[(str(r.get("date", "")), str(r.get("interval", "")), _ts_grain_class(r))] = dict(r)
    for r in new:
        k = (str(r.get("date", "")), str(r.get("interval", "")), _ts_grain_class(r))
        index[k] = {**index.get(k, {}), **r}
    return sorted(index.values(), key=lambda r: (str(r.get("date", "")), str(r.get("interval", "")), _ts_grain_class(r)))


def merge_rows(existing: list[dict], new: list[dict], keys: tuple[str, ...]) -> list[dict]:
    def key(r: dict) -> tuple:           # names match whatever their capitals ("nh-1", "NH-1")
        return tuple(name_key(r.get(k)) for k in keys)

    index = {key(r): r for r in existing}
    for r in new:
        index[key(r)] = r
    return sorted(index.values(), key=lambda r: tuple(str(r.get(k, "")) for k in keys))


# ---------------------------------------------------------------------------
# FTE demand (new plan type)
# ---------------------------------------------------------------------------

def normalize_demand(rows: list[dict], channel: str, default_shrink: float | None = None) -> tuple[list[dict], str]:
    """Normalise an FTE demand upload.

    Accepts productive FTE and/or total FTE per row; when only one is given and
    a shrinkage % is available (row column or default), the other is derived:
        total = productive / (1 − shrinkage),   productive = total × (1 − shrinkage)
    Interval rows are only accepted for voice/chat (not back office).
    """
    ch = canon_channel(channel)
    parsed = []
    for n, row in numbered_rows(rows):
        d = to_date(pick(row, "date", "day", "week", "week_start", "month", "start_date"))
        if d is None:
            continue
        ivl = to_hhmm(pick(row, "interval", "time", "interval_start", "interval start"))
        prod = to_float(pick(row, "productive_fte", "productive fte", "productive", "prod_fte", "net_fte", "net fte"))
        total = to_float(pick(row, "total_fte", "total fte", "total", "gross_fte", "gross fte", "fte_incl_shrinkage"))
        shrink = to_float(pick(row, "shrinkage_pct", "shrinkage %", "shrinkage", "shrink"))
        if shrink is not None and shrink > 1:
            shrink /= 100.0
        shrink_src = "file" if shrink is not None else ("default" if default_shrink is not None else "")
        if shrink is None:
            shrink = default_shrink
        if prod is None and total is None:
            continue
        given = "both" if prod is not None and total is not None else ("productive" if prod is not None else "total")
        if prod is not None and prod < 0 or total is not None and total < 0:
            raise HTTPException(422, "FTE values must not be negative")
        if shrink is not None and not 0 <= shrink < 1:
            raise HTTPException(422, "Shrinkage must be between 0% and 99%")
        if prod is None and shrink is not None:
            prod = total * (1 - shrink)
        if total is None and shrink is not None:
            total = prod / (1 - shrink)
        parsed.append((d, ivl, prod, total, shrink, row, given, shrink_src, n))
    if not parsed:
        raise HTTPException(422, "No rows with a date and an FTE value were found")
    has_ivl = any(p[1] for p in parsed)
    if has_ivl and ch == "Back Office":
        raise HTTPException(422, "Back office demand cannot be provided at interval level (use day, week or month)")
    first = parsed[0][5]
    # One Monday in a date column is a day; in a week column it is a week.
    hint = "day" if len({p[0] for p in parsed}) == 1 else None
    if pick(first, "date", "day", "start_date") is None:
        # The column the date is read from (week before month, as above and in normalize_timeseries).
        hint = "week" if pick(first, "week", "week_start") is not None else ("month" if pick(first, "month") is not None else None)
    grain = "interval" if has_ivl else (hint or detect_grain([p[0] for p in parsed], False))
    out = []
    rows_at: dict[tuple, list[str]] = defaultdict(list)
    for d, ivl, prod, total, shrink, _row, given, shrink_src, n in parsed:
        start = d if grain in ("day", "interval") else (monday(d) if grain == "week" else d.replace(day=1))
        rows_at[(start, "")].append(f"row {n} ({d.isoformat()})")
        rec: dict[str, Any] = {"date": start.isoformat(), "_grain": grain}
        if ivl and grain == "interval":
            rec["interval"] = ivl
        if prod is not None:
            rec["productive_fte"] = round(prod, 4)
        if total is not None:
            rec["total_fte"] = round(total, 4)
        if shrink is not None:
            rec["shrinkage_pct"] = round(shrink * 100, 4)
        # What the forecasting team actually supplied. When the other figure
        # was derived with the page's default shrinkage (not one in the file),
        # plans re-derive it from their own Settings, effective-dated.
        rec["_given"] = given
        if shrink_src:
            rec["_shrink_source"] = shrink_src
        out.append(rec)
    if grain in ("week", "month"):
        _refuse_period_clashes(grain, rows_at)
    return out, grain


def demand_template(grain: str, start: dt.date) -> list[dict]:
    base = monday(start)
    if grain == "interval":
        return [{"date": base.isoformat(), "interval": f"{h:02d}:{m:02d}", "productive_fte": 10 + h % 3, "total_fte": "", "shrinkage_pct": 30}
                for h in range(9, 11) for m in (0, 30)]
    if grain == "day":
        return [{"date": (base + dt.timedelta(days=i)).isoformat(), "productive_fte": 25, "total_fte": "", "shrinkage_pct": 30} for i in range(5)]
    if grain == "month":
        m = base.replace(day=1)
        return [{"month": m.isoformat(), "productive_fte": 40, "total_fte": "", "shrinkage_pct": 30}]
    return [{"week": (base + dt.timedelta(weeks=i)).isoformat(), "productive_fte": 40, "total_fte": "", "shrinkage_pct": 30} for i in range(4)]


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

def normalize_budget(rows: list[dict]) -> list[dict]:
    out: dict[str, dict] = {}
    for row in rows:
        w = to_date(pick(row, "week", "start_week", "monday", "date"))
        if w is None:
            continue
        rec = {"week": monday(w).isoformat()}
        for key, names in (
            ("budget_headcount", ("budget_headcount", "headcount", "budget hc", "budget_fte", "fte")),
            ("budget_aht_sec", ("budget_aht_sec", "aht_sec", "aht", "budget aht")),
            ("budget_sut_sec", ("budget_sut_sec", "sut_sec", "sut", "budget sut")),
            ("budget_volume", ("budget_volume", "volume", "items")),
        ):
            v = to_float(pick(row, *names))
            if v is not None:
                rec[key] = v
        out[rec["week"]] = rec
    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------------------
# Shrinkage
# ---------------------------------------------------------------------------

OOO_CODES = {"sc_absence_total", "sc_a_sick_long_term", "sc_holiday", "sc_vacation", "sc_leave", "sc_unpaid"}
INO_CODES = {"sc_training_total", "sc_breaks", "sc_system_exception", "sc_meeting", "sc_coaching"}


def _hhmm_hours(value: Any) -> float:
    if value is None or value == "":
        return 0.0
    s = str(value).strip()
    if ":" in s:
        parts = s.split(":")
        try:
            return int(parts[0]) + int(parts[1]) / 60.0 + (int(parts[2]) / 3600.0 if len(parts) > 2 else 0.0)
        except ValueError:
            return 0.0
    # A plain number is always hours: 0.5 is 30 minutes. A time cell of a spreadsheet arrives as
    # hh:mm:ss (decision, spec 0005: a file of short activities was read as fractions of a day).
    return to_float(s, 0.0) or 0.0


def _bo_bucket(activity: Any) -> str:
    t = str(activity or "").strip().lower()
    for key, bucket in (
        ("divert", "diverted"), ("down", "downtime"), ("staff complement", "staff_complement"), ("flex", "flextime"),
        ("borrow", "borrowed_staff"), ("overtime", "overtime"), ("core time", "core_time"),
        ("time worked", "time_worked"), ("work out", "work_out"), ("workout", "work_out"),
    ):
        if key in t:
            return bucket
    # At the start of a word: "Calendar admin" and "Blended work" are not lent staff.
    if re.search(r"(?<![a-z])lend", t):
        return "lend_staff"
    return "ot" if t == "ot" else "other"


def is_voice_like(rows: list[dict]) -> bool:
    return bool(rows) and pick(rows[0], "superstate") is not None and pick(rows[0], "hours") is not None


def shrinkage_from_raw(kind: str, rows: list[dict], shift_of: Callable[[Any], int] = lambda _ba: 0) -> dict[str, list[dict]]:
    """Raw activity rows -> normalised raw, daily summary and weekly %."""
    channel = {"bo": "Back Office", "back office": "Back Office", "backoffice": "Back Office", "chat": "Chat",
               "ob": "Outbound", "outbound": "Outbound"}.get(kind, "Voice")
    raw: list[dict] = []
    daily: dict[tuple, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    voice = kind not in {"bo", "back office", "backoffice"} or is_voice_like(rows)
    for row in rows:
        d = to_date(pick(row, "date"))
        if d is None:
            continue
        # One reading of the business area (scope.ba_of); a raw file's blank business area is
        # refused before this runs (RC12-4), so "All" only marks a row with none.
        ba = str(ba_of(row, BA_FIELDS["shrinkage_raw"])[0] or "All").strip() or "All"
        sba = str(pick(row, "sub business area", "level 3") or "All").strip() or "All"
        key = (d.isoformat(), ba, sba, channel)
        if voice:
            state = str(pick(row, "superstate") or "").strip()
            hours = _hhmm_hours(pick(row, "hours"))
            raw.append({"date": d.isoformat(), "brid": str(pick(row, "brid", "agentid(brid)", "employee id") or ""),
                        "superstate": state, "hours": round(hours, 4), "Business Area": ba, "Sub Business Area": sba, "Channel": channel})
            code = state.lower()
            if code == "sc_included_time":
                daily[key]["base"] += hours
            elif code in OOO_CODES:
                daily[key]["ooo"] += hours
            elif code in INO_CODES:
                daily[key]["ino"] += hours
        else:
            secs = to_float(pick(row, "durationseconds", "duration (sec)", "duration_seconds"), None)
            hours = (secs / 3600.0) if secs is not None else _hhmm_hours(pick(row, "time", "hours"))
            bucket = _bo_bucket(pick(row, "activity"))
            raw.append({"date": d.isoformat(), "brid": str(pick(row, "agentid(brid)", "staffreferenceid", "brid") or ""),
                        "activity": str(pick(row, "activity") or ""), "bucket": bucket, "hours": round(hours, 4),
                        "Business Area": ba, "Sub Business Area": sba, "Channel": channel})
            daily[key][bucket] += hours
    daily_rows = []
    for (d, ba, sba, ch), v in sorted(daily.items()):
        if voice:
            base, ooo, ino = v.get("base", 0.0), v.get("ooo", 0.0), v.get("ino", 0.0)
            ttw = base
        else:
            base = v.get("staff_complement", 0.0)
            ooo = v.get("downtime", 0.0)
            ino = v.get("diverted", 0.0)
            ttw = base - ooo + v.get("flextime", 0.0) + v.get("overtime", 0.0) + v.get("borrowed_staff", 0.0) - v.get("lend_staff", 0.0)
        daily_rows.append({"date": d, "Business Area": ba, "Sub Business Area": sba, "Channel": ch,
                           "OOO Hours": round(ooo, 4), "In Office Hours": round(ino, 4), "Base Hours": round(base, 4), "TTW Hours": round(ttw, 4)})
    weekly = weekly_from_daily(daily_rows, voice, shift_of)
    return {"raw": raw, "daily": daily_rows, "weekly": weekly}


def weekly_from_daily(daily_rows: list[dict], voice: bool, shift_of: Callable[[Any], int] = lambda _ba: 0) -> list[dict]:
    agg: dict[tuple, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in daily_rows:
        w = week_name(to_date(r["date"]), shift_of(r.get("Business Area"))).isoformat()
        a = agg[(w, r.get("Business Area") or "All", r.get("Sub Business Area") or "All", r.get("Channel") or "")]
        a["ooo"] += r["OOO Hours"]
        a["ino"] += r["In Office Hours"]
        a["base"] += r["Base Hours"]
        a["ttw"] += r.get("TTW Hours", r["Base Hours"])
    out = []
    for (w, program, sba, channel), a in sorted(agg.items()):
        ooo_pct = (a["ooo"] / a["base"] * 100) if a["base"] > 0 else None
        left = not voice and a["ttw"] > 0
        ino_den = a["ttw"] if left else a["base"]
        ino_pct = (a["ino"] / ino_den * 100) if ino_den > 0 else None
        out.append({"week": w, "program": program, "sub_business_area": sba, "channel": channel,
                    "ooo_hours": round(a["ooo"], 4), "ino_hours": round(a["ino"], 4),
                    "base_hours": round(a["base"], 4), "ttw_hours": round(a["ttw"], 4), "ooo_pct": _r(ooo_pct), "ino_pct": _r(ino_pct),
                    "overall_pct": _r(overall_shrinkage(ooo_pct, ino_pct, left))})
    return out


def _r(v: float | None) -> float | None:
    return None if v is None else round(v, 4)


def _ino_base(r: dict) -> float:
    """Hours an in-office % is measured against: back office uses time-to-work hours (as the
    plan engine does, engine._shrinkage_table), every other channel the base hours."""
    return (r["ttw_hours"] if _on_time_left(r) else r["base_hours"]) or 0.0


def _on_time_left(r: dict) -> bool:
    return on_time_left(r["channel"], r["ttw_hours"], r["base_hours"])


def normalize_shrink_weekly(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        w = to_date(pick(row, "week", "date"))
        if w is None:
            continue
        rec = {
            "week": monday(w).isoformat(),
            "program": str(pick(row, "program", "business area") or "All"),
            "sub_business_area": str(pick(row, "sub_business_area", "sub business area") or "All"),
            "channel": canon_channel(pick(row, "channel", "lob")) if pick(row, "channel", "lob") else "",
            "ttw_hours": to_float(pick(row, "ttw_hours", "ttw hours")),
            "ooo_hours": to_float(pick(row, "ooo_hours", "ooo hours")),
            "ino_hours": to_float(pick(row, "ino_hours", "in office hours", "in_office_hours")),
            "base_hours": to_float(pick(row, "base_hours", "base hours")),
            "ooo_pct": pct_float(pick(row, "ooo_pct", "ooo %", "ooo shrinkage %")),
            "ino_pct": pct_float(pick(row, "ino_pct", "ino %", "in-office shrinkage %")),
            "overall_pct": pct_float(pick(row, "overall_pct", "overall %", "overall shrinkage %")),
        }
        base = rec["base_hours"]
        # The hours are the one source of truth (RB10-6, decision): where a row has them, its
        # percentages are worked out from them, whatever percentages came with it, so the page,
        # its chart and the plans read the same shrinkage.
        from_hours = False
        if base and rec["ooo_hours"] is not None:
            rec["ooo_pct"], from_hours = rec["ooo_hours"] / base * 100, True
        if base and rec["ino_hours"] is not None:
            rec["ino_pct"], from_hours = rec["ino_hours"] / _ino_base(rec) * 100, True
        # The parts say the whole; an overall % is kept where a part is missing (spec 0008).
        if rec["overall_pct"] is None or from_hours or None not in (rec["ooo_pct"], rec["ino_pct"]):
            rec["overall_pct"] = _r(overall_shrinkage(rec["ooo_pct"], rec["ino_pct"], bool(base) and _on_time_left(rec)))
        out.append(rec)
    return out


def merge_shrink_weekly(existing: list[dict], new: list[dict]) -> list[dict]:
    """Combine by (week, BA, SBA, channel), weighting each percentage by the hours it is measured against."""
    agg: dict[tuple, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in normalize_shrink_weekly(existing) + normalize_shrink_weekly(new):
        a = agg[shrink_key(r)]
        base = r["base_hours"] or 0.0
        a["ttw_hours"] += r["ttw_hours"] or 0.0
        a["ooo_hours"] += r["ooo_hours"] or 0.0
        a["ino_hours"] += r["ino_hours"] or 0.0
        a["base_hours"] += base
        for k, hours in (("ooo_pct", base), ("ino_pct", _ino_base(r)), ("overall_pct", base)):
            if r[k] is not None:
                w = hours if hours > 0 else 1.0
                a[f"n_{k}"] += r[k] * w
                a[f"d_{k}"] += w
    out = []
    for (w, program, sba, channel), a in sorted(agg.items()):
        ooo = a["n_ooo_pct"] / a["d_ooo_pct"] if a["d_ooo_pct"] else None
        ino = a["n_ino_pct"] / a["d_ino_pct"] if a["d_ino_pct"] else None
        whole = a["n_overall_pct"] / a["d_overall_pct"] if a["d_overall_pct"] else None
        if None not in (ooo, ino):
            whole = overall_shrinkage(ooo, ino, on_time_left(channel, a["ttw_hours"], a["base_hours"]))
        out.append({"week": w, "program": program, "sub_business_area": sba, "channel": channel,
                    "ooo_hours": a["ooo_hours"], "ino_hours": a["ino_hours"], "base_hours": a["base_hours"],
                    "ttw_hours": a["ttw_hours"] or None, "ooo_pct": _r(ooo), "ino_pct": _r(ino), "overall_pct": _r(whole)})
    return out


def shrink_key(r: dict) -> tuple[str, str, str, str]:
    """Weekly shrinkage is kept per week, business area, sub business area and channel."""
    return (r["week"], r["program"], r.get("sub_business_area") or "All", r.get("channel") or "")


def replace_shrink_weeks(existing: list[dict], new: list[dict]) -> list[dict]:
    """The stored weekly rows with ``new`` (normalised) put in: a week and scope in ``new``
    replaces the stored one, everything else is kept. Hours are never added up, so the same
    file sent twice changes nothing. Names are compared without case and extra spaces.
    An old row naming no business area (no plan uses those) goes when its week and channel are
    sent again: nothing else could replace it."""
    def key(r: dict) -> tuple[str, ...]:
        return tuple(name_key(p) for p in shrink_key(r))
    sent = {key(r) for r in new}
    weeks = {(r["week"], name_key(r.get("channel"))) for r in new}

    def superseded(r: dict) -> bool:
        unnamed = name_key(r["program"]) in ("", "all", "*")
        return key(r) in sent or (unnamed and (r["week"], name_key(r.get("channel"))) in weeks)
    return sorted([r for r in normalize_shrink_weekly(existing) if not superseded(r)] + new, key=shrink_key)


def shrinkage_template(kind: str, business_area: str = "Retail") -> list[dict]:
    """A raw shrinkage template that uploads as it is: every row names a business area (RC12-4),
    the caller's own where known."""
    today = dt.date.today()
    if kind in {"bo", "back office", "backoffice"}:
        cats = ["Staff Complement", "Flextime", "Borrowed Staff", "Lend Staff", "Overtime", "Core Time", "Diverted", "Downtime", "Time Worked", "Work out"]
        return [{"Category": "Shrinkage", "Date": today.isoformat(), "Activity": c, "AgentID(BRID)": f"IN{1000 + i}",
                 "DurationSeconds": 1800 if c in ("Diverted", "Downtime") else 3600, "Business Area": business_area,
                 "Sub Business Area": ""}
                for i, c in enumerate(cats)]
    states = ["SC_INCLUDED_TIME", "SC_ABSENCE_TOTAL", "SC_A_Sick_Long_Term", "SC_HOLIDAY", "SC_TRAINING_TOTAL", "SC_BREAKS", "SC_SYSTEM_EXCEPTION"]
    return [{"BRID": f"UK{2000 + i}", "Superstate": s_, "Date": today.isoformat(), "Hours": "08:00" if s_ == "SC_INCLUDED_TIME" else "00:30",
             "Business Area": business_area, "Sub Business Area": "", "Channel": "Voice"} for i, s_ in enumerate(states)]


# ---------------------------------------------------------------------------
# Attrition
# ---------------------------------------------------------------------------

def replace_attrition_weeks(existing: list[dict], new: list[dict]) -> list[dict]:
    """The stored weekly rows with ``new`` put in: a week and business area in ``new`` replaces the
    stored one, everything else is kept, so past weeks stay there to be audited (owner decision)."""
    def key(r: dict) -> tuple[str, str]:
        return str(r.get("week", "")), name_key(r.get("program"))
    sent = {key(r) for r in new}
    return sorted([r for r in existing if key(r) not in sent] + new, key=key)


def leaver_week(row: dict, scope_ba: str = "", shift_of: Callable[[Any], int] = lambda _ba: 0) -> tuple[str, str] | None:
    """The (week, program) a leaver is counted in, or None without a readable leaving date."""
    term = to_date(pick(row, "termination date", "terminate date", "resignation date", "term date", "termination_date"))
    if term is None:
        return None
    program = str(ba_of(row, BA_FIELDS["attrition_raw"])[0] or scope_ba or "All").strip() or "All"
    return week_name(term, shift_of(scope_ba or program)).isoformat(), program


def attrition_from_raw(rows: list[dict], roster_wide: list[dict], scope: dict | None,
                       shift_of: Callable[[Any], int] = lambda _ba: 0) -> list[dict]:
    """Leavers (one row per leaver) -> weekly leavers FTE and annualised %."""
    leavers: dict[tuple, float] = defaultdict(float)
    scope_ba = str((scope or {}).get("business_area") or "").strip()
    for row in rows:
        key = leaver_week(row, scope_ba, shift_of)
        if key is None:
            continue
        leavers[key] += to_float(pick(row, "fte", "hc fte", "leavers fte"), 1.0)
    # Denominator: average active FTE per week from the schedule roster (people
    # with any non-leave entry), else unknown.
    # A leaver's rate uses the headcount of their own business area; people on roster rows
    # naming none count in every area, and leavers of "All" are measured against everyone.
    shifts = {program: shift_of(scope_ba or program) for _w, program in leavers}
    active: dict[tuple, set] = defaultdict(set)      # (week shift, week, business area; "" = everyone)
    untagged: dict[tuple, set] = defaultdict(set)
    for r in roster_wide:
        ba = name_key(pick(r, "business area"))
        brid = str(pick(r, "brid") or "").strip()
        for k, v in r.items():
            d = to_date(k) if isinstance(k, str) and k[:2] in ("19", "20") else None
            if d and str(v or "").strip() and str(v).strip().lower() not in LEAVE:
                for s in set(shifts.values()):
                    w = week_name(d, s).isoformat()
                    active[(s, w, "")].add(brid)
                    (active[(s, w, ba)] if ba else untagged[(s, w)]).add(brid)
    out = []
    for (w, program), fte in sorted(leavers.items()):
        area = name_key(scope_ba or program)
        area = "" if area in NOT_A_BUSINESS_AREA else area
        den = len(active.get((shifts[program], w, area), set()) | untagged.get((shifts[program], w), set())) or None
        pct = (fte / den * 52 * 100) if den else None
        out.append({"week": w, "program": program, "leavers_fte": round(fte, 4), "avg_active_fte": den,
                    "attrition_pct": None if pct is None else round(pct, 2)})
    return out


def normalize_attrition_weekly(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        w = to_date(pick(row, "week", "date"))
        if w is None:
            continue
        out.append({
            "week": monday(w).isoformat(),
            "program": str(pick(row, "program", "business area") or "All"),
            "leavers_fte": to_float(pick(row, "leavers_fte", "leavers")),
            "avg_active_fte": to_float(pick(row, "avg_active_fte", "active_fte", "headcount")),
            "attrition_pct": pct_float(pick(row, "attrition_pct", "attrition %", "attrition")),
        })
    return out


def project_attrition(rows: list[dict], horizon: int = 12) -> dict:
    """Level + damped trend projection of the weekly (annualised) attrition %, in the shape the
    Shrinkage page's Projected Attrition reads. Needs at least two weeks of history."""
    by_week: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        if r.get("attrition_pct") is not None:
            by_week[r["week"]].append(r["attrition_pct"])
    # One figure per week: a week's rows are averaged first, as engine.history_attrition_weekly does.
    series = [(w, sum(v) / len(v)) for w, v in sorted(by_week.items())]
    history = [{"week": w, "value": round(v, 2)} for w, v in series]
    if len(series) < 2:
        return {"status": "insufficient", "history": history, "forecast": []}
    vals = [v for _, v in series]
    level, trend, alpha, beta, phi = vals[0], 0.0, 0.4, 0.2, 0.9
    resid = []
    for v in vals[1:]:
        prev = level
        resid.append(v - (level + phi * trend))
        level = alpha * v + (1 - alpha) * (level + phi * trend)
        trend = beta * (level - prev) + (1 - beta) * phi * trend
    sd = (sum(x * x for x in resid) / len(resid)) ** 0.5 if resid else 0.0
    last = to_date(series[-1][0])
    fc, damp = [], 0.0
    for h in range(1, max(1, min(horizon, 104)) + 1):
        damp += phi ** h
        point = max(level + damp * trend, 0.0)
        band = 1.2816 * sd * (h ** 0.5)
        fc.append({"week": (last + dt.timedelta(weeks=h)).isoformat(), "value": round(point, 2),
                   "low": round(max(point - band, 0.0), 2), "high": round(point + band, 2)})
    # "Recent" is the last 8 weeks, as the plans' default attrition (engine.history_attrition_weekly).
    recent = sum(vals[-8:]) / len(vals[-8:])
    projected = sum(f["value"] for f in fc) / len(fc)
    recent_w, projected_w = round(recent / 52, 2), round(projected / 52, 2)
    return {
        "status": "ok", "method": "Level and damped trend, with a P10/P90 band", "history": history, "forecast": fc,
        "summary": {
            "recent_avg_annualized_pct": round(recent, 2), "projected_avg_annualized_pct": round(projected, 2),
            "recent_avg_weekly_pct": recent_w, "projected_avg_weekly_pct": projected_w,
            "direction": "rising" if projected_w > recent_w else "falling" if projected_w < recent_w else "stable",
        },
    }


# ---------------------------------------------------------------------------
# Roster (shift schedule)
# ---------------------------------------------------------------------------

ROSTER_ID_COLS = ["BRID", "Name", "Team Manager", "Business Area", "Sub Business Area", "LOB", "Site", "Location", "Country"]
LEAVE = {"leave", "l", "off", "pto"}


def roster_template(start: dt.date, end: dt.date, sample: bool) -> list[dict]:
    if end < start:
        start, end = end, start
    end = min(end, start + dt.timedelta(days=92))
    days = [(start + dt.timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    blank = {c: "" for c in ROSTER_ID_COLS + days}
    if not sample:
        return [blank]
    r1 = dict(blank, BRID="IN0001", Name="Asha Rao", **{"Team Manager": "Priyanka Menon", "Business Area": "Retail",
              "Sub Business Area": "Cards", "LOB": "Back Office", "Site": "Chennai", "Location": "IN-Chennai", "Country": "India"})
    r2 = dict(blank, BRID="UK0002", Name="Alex Doe", **{"Team Manager": "Chris Lee", "Business Area": "Retail",
              "Sub Business Area": "Cards", "LOB": "Voice", "Site": "Glasgow", "Location": "UK-Glasgow", "Country": "UK"})
    if days:
        r1[days[0]] = "09:00-17:30"
        r2[days[0]] = "Leave"
    if len(days) > 1:
        r1[days[1]] = "10:00-18:00"
    return [r1, r2]


def roster_wide_to_long(rows: list[dict], limit: int | None = None) -> list[dict]:
    """The long form (one row per person per dated column) of a wide roster. Each distinct
    header is read as a date once, not once per cell (RA9-7: 73 us per non-date column, for
    every row). ``limit`` stops building after that many rows (a preview). ID columns are
    read in any spelling ("Business area", RA11-4)."""
    rows = canonical_columns(rows, ROSTER_ID_COLS)
    return list(islice(_roster_long_iter(rows), limit)) if limit is not None else list(_roster_long_iter(rows))


def roster_long_count(rows: list[dict]) -> int:
    """How many long rows a wide roster makes, without building them (no row dicts). Shares
    _roster_cells with the expansion, so the cap and the real expansion cannot disagree."""
    return sum(1 for _ in _roster_cells(canonical_columns(rows, ROSTER_ID_COLS)))


def merge_roster(existing: list[dict], new: list[dict]) -> list[dict]:
    """The stored shift schedule with the file's people added or updated by BRID: the dates in the
    file replace the same dates (an empty cell clears that day), other dates and people stay."""
    names: dict[str, str] = {}

    def column(k: str) -> str:
        if k not in names:
            d = to_date(k) if k not in ROSTER_ID_COLS and any(ch.isdigit() for ch in str(k)) else None
            names[k] = d.isoformat() if d else k
        return names[k]

    def tidy(rows: list[dict]) -> list[dict]:
        return [{column(k): v for k, v in r.items()} for r in canonical_columns(rows, ROSTER_ID_COLS)]

    out = tidy(existing)
    at = {brid: i for i, r in enumerate(out) if (brid := name_key(r.get("BRID")))}
    for r in tidy(new):
        i = at.get(name_key(r.get("BRID")))
        if i is None:
            out.append(r)
        else:
            # A person's details left empty in the file keep their stored value.
            out[i] = {**out[i], **{k: v for k, v in r.items() if k not in ROSTER_ID_COLS or v not in (None, "")}}
    return out


def _roster_cells(rows: list[dict]):
    """(row, date, entry) for every dated, non-empty roster cell: the ONE rule for counting and
    expanding. Each distinct header is read as a date once."""
    dates: dict[str, str | None] = {}
    for row in rows:
        for k, v in row.items():
            if k in ROSTER_ID_COLS:
                continue
            if k not in dates:
                d = to_date(k) if any(ch.isdigit() for ch in str(k)) else None
                dates[k] = d.isoformat() if d else None
            entry = str(v or "").strip()
            if dates[k] is not None and entry:
                yield row, dates[k], entry


def _roster_long_iter(rows: list[dict]):
    ids_of: dict[int, dict] = {}
    for row, day, entry in _roster_cells(rows):
        ids = ids_of.get(id(row))
        if ids is None:
            ids = ids_of.setdefault(id(row), {c: row.get(c, "") for c in ROSTER_ID_COLS if c in row})
        yield {**ids, "date": day, "entry": entry, "is_leave": entry.lower() in LEAVE}


# ---------------------------------------------------------------------------
# New hire classes (org level)
# ---------------------------------------------------------------------------

NH_FIELDS = [
    "business_area", "class_reference", "source_system_id", "emp_type", "status", "class_type", "class_level",
    "grads_needed", "billable_hc", "training_weeks", "nesting_weeks", "induction_start", "training_start",
    "training_end", "nesting_start", "nesting_end", "production_start",
]


def _truthy(v: Any) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes")


# No class date is worked out past this: an absurd number of weeks must not stop a plan computing.
LAST_CLASS_DATE = dt.date(9000, 1, 1)


def _phase_end(start: dt.date, weeks: float) -> dt.date:
    """The last day of a phase of ``weeks`` weeks from ``start``, held at LAST_CLASS_DATE."""
    try:
        return min(start + dt.timedelta(weeks=weeks, days=-1), LAST_CLASS_DATE)
    except OverflowError:
        return LAST_CLASS_DATE


def _next_day(d: dt.date) -> dt.date:
    return min(d, LAST_CLASS_DATE) + dt.timedelta(days=1)


def class_dates(row: dict, nesting_default: float = 0.0):
    """(training start, training end, nesting start, nesting end, production start) of a
    new-hire class: the ONE rule used by the plan engine, the hiring solver's Apply and
    uploads (review RB7-3: two copies used to disagree with the solver). Typed dates win.

    0 training weeks means no training at all: the class nests, or is in production, from
    its start day (training end = the day before the start). A stored training end equal
    to the start with 0 weeks (the old rule) reads the same way. Without nesting weeks on
    the class, ``nesting_default`` (the Settings value) applies; nesting end is None when
    there is no nesting. A class marked ``nesting_from_settings`` (its nesting and production
    dates were worked out from Settings, not typed) has them worked out again, so a later
    change to Settings › Nesting weeks reaches it."""
    tr_s = to_date(row.get("training_start"))
    if tr_s is None:
        return None
    tr_w = to_float(row.get("training_weeks"), None)
    ne_w = to_float(row.get("nesting_weeks"), None)
    typed_end = to_date(row.get("training_end"))
    if not tr_w and (typed_end is None or typed_end == tr_s):
        tr_e = tr_s - dt.timedelta(days=1)
    else:
        tr_e = typed_end or _phase_end(tr_s, tr_w or 0)
    ne_s = to_date(row.get("nesting_start")) or _next_day(tr_e)
    ne_weeks = ne_w if ne_w is not None else (nesting_default or 0.0)
    auto = ne_w is None and _truthy(row.get("nesting_from_settings"))
    ne_e = (None if auto else to_date(row.get("nesting_end"))) or (_phase_end(ne_s, ne_weeks) if ne_weeks else None)
    prod_s = (None if auto else to_date(row.get("production_start"))) or (_next_day(ne_e) if ne_e else ne_s)
    return tr_s, tr_e, ne_s, ne_e, prod_s


def check_class_dates(row: dict, nesting_default: float | None = None, label: str = "") -> None:
    """422 for training or nesting weeks so long that a date worked out from them leaves the calendar."""
    fields = ("training_start", "training_end", "nesting_start", "nesting_end", "production_start")
    try:
        dates = class_dates(row, nesting_default or 0.0) or ()
        ok = not any(d and d >= LAST_CLASS_DATE and not to_date(row.get(f)) for f, d in zip(fields, dates))
    except OverflowError:                   # a typed date on the calendar's first day
        ok = False
    if not ok:
        label = label or f"class {str(row.get('class_reference') or '')[:60]}"
        raise HTTPException(422, f"Training or nesting weeks are too long for a date ({label})")


def auto_dates(row: dict, nesting_default: float | None = None) -> dict:
    """The class's dates filled in. A class with no nesting weeks of its own takes
    ``nesting_default`` (the Settings value for its scope; promised on #134)."""
    cd = class_dates(row, nesting_default or 0.0)
    if not cd:
        return row
    tr_s, tr_e, ne_s, ne_e, prod = cd
    row.update({
        # 0 training weeks: no training end is stored (the class starts nesting or production).
        "training_end": tr_e.isoformat() if tr_e >= tr_s else "",
        "nesting_start": ne_s.isoformat() if ne_e else "",
        "nesting_end": ne_e.isoformat() if ne_e else "",
        "production_start": prod.isoformat(),
    })
    return row


def _stored_by_ref(stored: list | None) -> dict[str, dict]:
    return {str(c.get("class_reference") or "").strip().lower(): c
            for c in (stored or []) if isinstance(c, dict) and _truthy(c.get("nesting_from_settings"))}


def follows_settings(row: dict, nesting: float | None, stored: dict | None = None) -> bool:
    """True when a class's nesting dates are the ones Settings gives: blank, equal to today's
    Settings value, or unchanged from the class as last saved with the marker (``stored``, so a
    copy loaded before a Settings change is not read as typed). Such a class keeps
    ``nesting_from_settings``; a nesting end or production start that differs from both was
    typed, and wins from then on."""
    cd = class_dates({**row, "nesting_from_settings": True}, nesting or 0.0)
    if not cd:
        return False
    ne_e, prod = cd[3], cd[4]
    old = stored or {}
    return (str(row.get("nesting_end") or "") in ("", ne_e.isoformat() if ne_e else "", str(old.get("nesting_end") or ""))
            and str(row.get("production_start") or "") in ("", prod.isoformat(), str(old.get("production_start") or "")))


def mark_classes(rows: list, nesting_for: Callable[[], Callable[[dict], float | None]], stored: list | None = None) -> list:
    """Rows saved as they are (the plan table API): a class keeps ``nesting_from_settings``
    only while its dates still match Settings or the class as saved (``stored``); one whose
    dates were changed loses it."""
    resolve = None
    before = _stored_by_ref(stored)
    out = []
    for c in rows:
        if isinstance(c, dict):
            check_class_dates(c)
        if isinstance(c, dict) and _truthy(c.get("nesting_from_settings")):
            resolve = resolve or nesting_for()
            old = before.get(str(c.get("class_reference") or "").strip().lower())
            if to_float(c.get("nesting_weeks"), None) is not None or not follows_settings(c, resolve(c), old):
                c = {k: v for k, v in c.items() if k != "nesting_from_settings"}
        out.append(c)
    return out


def current_classes(rows: list, nesting_for: Callable[[], Callable[[dict], float | None]]) -> list:
    """Classes as shown: one whose nesting dates came from Settings (``nesting_from_settings``)
    gets them worked out again from today's Settings value, as the engine does, so the Hiring
    Cadence, Governance and New Hire pages agree with the plan after a Settings change.
    ``nesting_for`` is a factory, so Settings are only read when a marked class exists."""
    resolve = None
    out = []
    for c in rows:
        if isinstance(c, dict) and _truthy(c.get("nesting_from_settings")) and to_float(c.get("nesting_weeks"), None) is None:
            resolve = resolve or nesting_for()
            c = auto_dates(dict(c), resolve(c))
        out.append(c)
    return out


_GENERATED_REF = re.compile(r"NH-\d{8}-\d{3,}")
_WORKED_OUT = ("nesting_start", "nesting_end", "production_start")


def _fill_references(classes: list[dict], places: list[int], stored: list | None) -> None:
    """References for the classes that name none, numbered by their place in the file but never
    one already in the file or saved (classes merge by reference). A class equal in every other
    field to a saved one with a generated reference takes that one, one for one: the same file
    sent twice adds nothing, while two equal classes in one file are both kept."""
    def key(c: dict) -> tuple:
        follows = _truthy(c.get("nesting_from_settings"))     # its dates move with Settings
        return tuple(c.get(f) for f in NH_FIELDS if f != "class_reference" and not (follows and f in _WORKED_OUT))

    typed = {str(c["class_reference"]).strip().lower() for c in classes}
    taken = set(typed)
    saved: dict[tuple, list[str]] = defaultdict(list)
    for c in stored or []:
        ref = str(c.get("class_reference") or "").strip() if isinstance(c, dict) else ""
        taken.add(ref.lower())
        if _GENERATED_REF.fullmatch(ref) and ref.lower() not in typed:
            saved[key(c)].append(ref)
    for c, n in zip(classes, places):
        if c["class_reference"]:
            continue
        if saved[key(c)]:
            c["class_reference"] = saved[key(c)].pop(0)
            continue
        prefix = f"NH-{dt.date.today():%Y%m%d}"
        while f"{prefix}-{n:03d}".lower() in taken:
            n += 1
        c["class_reference"] = f"{prefix}-{n:03d}"
        taken.add(c["class_reference"].lower())


def normalize_new_hire(rows: list[dict],
                       nesting_for: Callable[[dict], float | None] | None = None,
                       stored: list | None = None) -> list[dict]:
    """Uploaded or typed classes, cleaned. ``nesting_for(row)`` gives the Settings nesting
    weeks for a class that names none (at its training start): a blank nesting value is kept
    blank, never read as 0, so the class follows Settings. Fully blank rows are skipped."""
    before = _stored_by_ref(stored)
    numbered = numbered_rows(rows)
    out = []
    for n, row in numbered:
        rec = {f: pick(row, f, f.replace("_", " ")) for f in NH_FIELDS}
        rec = {k: ("" if v is None else v) for k, v in rec.items()}
        # The business area under any column the upload rule reads ("Program" included; review
        # RA12-8: the rule accepted "Program" but the class was stored with a blank one).
        rec["business_area"] = ba_of(row, BA_FIELDS["new_hire"])[0]
        label = f"class {str(rec['class_reference'])[:60]}" if rec["class_reference"] else f"row {n}"
        for k in ("grads_needed", "billable_hc", "training_weeks", "nesting_weeks"):
            raw = rec[k]
            if k == "nesting_weeks" and str(raw).strip() == "":
                rec[k] = ""                   # blank (spaces too): Settings decides, not 0
                continue
            v = 0.0 if str(raw).strip() == "" else to_float(raw)
            if v is None or v < 0:
                raise HTTPException(422, f"{k.replace('_', ' ').capitalize()} must be a number of 0 or more "
                                         f"({label})")
            rec[k] = v
        for k in ("induction_start", "training_start", "training_end", "nesting_start", "nesting_end", "production_start"):
            d = to_date(rec[k])
            rec[k] = d.isoformat() if d else ""
        rec["status"] = str(rec["status"] or "tentative").lower()
        rec["emp_type"] = str(rec["emp_type"] or "full-time").lower()
        nest_default = None
        if nesting_for and rec["nesting_weeks"] == "":
            nest_default = nesting_for(rec)
            # Dates worked out from Settings (none typed, or saved before with the marker) are
            # worked out again whenever the class is read, so a Settings change reaches them.
            if not (rec["nesting_end"] or rec["production_start"]) or (
                    _truthy(row.get("nesting_from_settings"))
                    and follows_settings(rec, nest_default, before.get(str(rec["class_reference"]).strip().lower()))):
                rec["nesting_from_settings"] = True
        check_class_dates(rec, nest_default, label)
        out.append(auto_dates(rec, nest_default))
    _fill_references(out, [n - 1 for n, _ in numbered], stored)
    return out


# ---------------------------------------------------------------------------
# Headcount hierarchy
# ---------------------------------------------------------------------------

HEADCOUNT_COLUMNS = [
    "Level 0", "Level 1", "Level 2", "Level 3", "Level 4", "Level 5", "Level 6", "BRID", "Full Name",
    "Position Description", "Headcount Operational Status Description", "Employee Group Description",
    "Corporate Grade Description", "Line Manager BRID", "Line Manager Full Name", "Current Organisation Unit",
    "Current Organisation Unit Description", "Position Location Country", "Position Location City",
    "Position Location Building Description", "CCID", "CC Name", "Journey", "Position Group",
]


def headcount_template(rows: int = 5) -> list[dict]:
    sample = ["BUK", "Operations", "Retail", "Cards", "Servicing", "Team A", "", "BR0001", "Sam Patel", "Agent",
              "Active", "Permanent", "BA4", "BR0100", "Chris Lee", "OU1", "Cards Servicing", "UK", "Glasgow",
              "Glasgow Campus", "CC1", "Cards Ops", "Retail", "Voice"]
    return [dict(zip(HEADCOUNT_COLUMNS, sample))] + [{c: "" for c in HEADCOUNT_COLUMNS} for _ in range(max(rows - 1, 0))]


def merge_headcount(existing: list[dict], new: list[dict]) -> list[dict]:
    """The stored headcount with the people in ``new`` added or updated (by BRID, compared as the
    duplicate check does). Rows without a BRID are kept, unless the same row is sent again."""
    def key(r: dict) -> Any:
        brid = str(pick(r, "brid", "employee id", "employee_id") or "").strip().lower()
        return brid or tuple(sorted((name_key(k), name_key(v)) for k, v in r.items()))
    sent = {key(r) for r in new}
    return [r for r in existing if key(r) not in sent] + new


def hierarchy_from_headcount(rows: list[dict]) -> list[dict]:
    """Business area / sub BA / channel / location / site tuples from the headcount file."""
    out = set()
    for r in rows:
        ba = str(ba_of(r, BA_FIELDS["headcount"])[0] or "").strip()
        sba = str(pick(r, "sub business area", "level 3") or "").strip()
        ch = str(pick(r, "position group", "channel", "lob") or "").strip()
        loc = str(pick(r, "position location country", "location", "country") or "").strip()
        site = str(pick(r, "position location building description", "site", "position location city") or "").strip()
        if ba:
            out.add((ba, sba, ch, loc, site))
    return [dict(zip(("ba", "sba", "channel", "location", "site"), t)) for t in sorted(out)]
