"""Collect everything a plan needs from the database (under the caller's RLS)."""

from __future__ import annotations

import datetime as dt
from typing import Any

from ..db import Db
from ..store import ds_get, load_table, norm_key
from .engine import INPUT_METRICS, PlanInputs
from .util import channel_kind, plan_channels, to_date

# ---------------------------------------------------------------------------
# Settings (scope + effective-dated)
# ---------------------------------------------------------------------------


def settings_scope_keys(location: str = "", ba: str = "", sba: str = "", channel: str = "", site: str = "") -> list[str]:
    """Least to most specific; later keys override earlier ones."""
    keys = ["global"]
    if location:
        keys.append(f"location|{location.strip()}")
    if ba and sba and channel:
        keys.append(f"{ba.strip()}|{sba.strip()}|{channel.strip()}")
        if site:
            keys.append(f"{ba.strip()}|{sba.strip()}|{channel.strip()}|{site.strip()}")
    return keys


def _versions(db: Db, key: str) -> list[dict]:
    rows = ds_get(db, "settings", key)
    return sorted((r for r in rows if isinstance(r, dict)), key=lambda r: str(r.get("effective_date") or ""))


def make_settings_resolver(db: Db, keys: list[str]):
    """Return f(date) -> merged settings effective on that date (cached per key)."""
    versions = {k: _versions(db, k) for k in keys}
    # Also allow case-insensitive scope matches (uploads are free text).
    if len(keys) > 2:
        all_rows = db.all("SELECT scope_key, rows FROM app.datasets WHERE kind = 'settings'")
        wanted = {norm_key(k): k for k in keys}
        for row in all_rows:
            k = wanted.get(norm_key(row["scope_key"]))
            if k and not versions.get(k) and isinstance(row["rows"], list):
                versions[k] = sorted(row["rows"], key=lambda r: str(r.get("effective_date") or ""))

    def resolve(d: dt.date) -> dict:
        merged: dict[str, Any] = {}
        for k in keys:
            chosen = None
            for v in versions.get(k, []):
                eff = to_date(v.get("effective_date")) or dt.date.min
                if eff <= d:
                    chosen = v
            if chosen is None and versions.get(k):
                chosen = versions[k][0]  # earliest version applies before its date
            if chosen:
                merged.update({kk: vv for kk, vv in (chosen.get("settings") or {}).items() if vv not in (None, "")})
        return merged

    return resolve


# ---------------------------------------------------------------------------
# Scoped dataset lookup (BA|SBA|Channel[|Site], case-insensitive)
# ---------------------------------------------------------------------------

def scoped_rows(db: Db, kind: str, plan: dict, channel: str | None = None) -> list[dict]:
    ba, sba, site = plan.get("business_area", ""), plan.get("sub_business_area", ""), plan.get("site", "")
    ch = channel or plan.get("channel", "")
    candidates = []
    if site:
        candidates.append(norm_key(f"{ba}|{sba}|{ch}|{site}"))
    candidates.append(norm_key(f"{ba}|{sba}|{ch}"))
    rows = db.all("SELECT scope_key, rows FROM app.datasets WHERE kind = %s", (kind,))
    by_key = {norm_key(r["scope_key"]): r["rows"] for r in rows}
    for c in candidates:
        if c in by_key and isinstance(by_key[c], list):
            return by_key[c]
    return []


def channel_label_variants(channel: str) -> list[str]:
    return {"Back Office": ["Back Office", "BackOffice", "Backoffice", "BO"], "Voice": ["Voice"], "Chat": ["Chat", "MessageUs"],
            "Outbound": ["Outbound", "OB"]}.get(channel, [channel])


def overrides_for(db: Db, plan_id: int) -> dict[str, dict[str, dict[str, float]]]:
    out: dict[str, dict[str, dict[str, float]]] = {}
    for key in INPUT_METRICS:
        data = load_table(db, plan_id, f"input_{key}")
        if isinstance(data, dict):
            out[key] = data
    return out


def load_inputs(db: Db, plan: dict) -> PlanInputs:
    pid = int(plan["id"])
    keys = settings_scope_keys(plan.get("location", ""), plan.get("business_area", ""), plan.get("sub_business_area", ""),
                               (plan.get("channel") or "").split(",")[0].strip(), plan.get("site", ""))
    resolver = make_settings_resolver(db, keys)
    timeseries: dict[str, list[dict]] = {}
    demand: list[dict] = []
    for ch in plan_channels(plan.get("channel")):
        for variant in channel_label_variants(ch):
            for which in ("forecast", "actual", "tactical"):
                kind = f"ts_{channel_kind(ch)}_{which}"
                rows = scoped_rows(db, kind, plan, variant)
                if rows and not timeseries.get(f"{channel_kind(ch)}_{which}"):
                    timeseries[f"{channel_kind(ch)}_{which}"] = rows
            if plan.get("plan_type") == "FTE Demand Based":
                rows = scoped_rows(db, "fte_demand", plan, variant)
                if rows:
                    demand.extend({**r, "channel": ch} for r in rows)
                    break
    budget: list[dict] = []
    for ch in plan_channels(plan.get("channel")):
        for variant in channel_label_variants(ch):
            rows = scoped_rows(db, "budget", plan, variant)
            if rows:
                budget.extend(rows)
                break
    attrition = scoped_rows(db, "attrition_weekly", plan) or ds_get(db, "attrition_weekly", "global")
    holidays = set()
    for k in keys:
        for h in ds_get(db, "holidays", k):
            d = to_date(h.get("date"))
            if d:
                holidays.add(d)
    emp = load_table(db, pid, "emp")
    classes = load_table(db, pid, "nh_classes")
    schedule = [r for r in ds_get(db, "roster_long", "global")
                if str(r.get("Business Area", "")).strip().lower() in ("", str(plan.get("business_area", "")).strip().lower())]
    return PlanInputs(
        plan=plan,
        settings_for=resolver,
        timeseries=timeseries,
        demand_rows=demand,
        budget_rows=budget,
        shrinkage_weekly=ds_get(db, "shrinkage_weekly", "global"),
        attrition_weekly=attrition if isinstance(attrition, list) else [],
        roster=emp if isinstance(emp, list) else [],
        schedule=schedule,
        classes=classes if isinstance(classes, list) else [],
        holidays=holidays,
        overrides=overrides_for(db, pid),
    )
