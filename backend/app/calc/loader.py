"""Collect everything a plan needs from the database (under the caller's RLS)."""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
from typing import Any

from ..db import Db
from ..store import ds_get, load_table, norm_key
from ..scope import location_of, row_in_scope, rows_by_scope, stored_by_scope
from . import deflection as dfl
from .cost import CostConfig, cost_scope_keys, make_resolver
from .cache import settings_fingerprint
from .engine import INPUT_METRICS, PlanInputs
from .util import channel_kind, plain_copy, plan_channels, to_date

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


def settings_versions(db: Db, keys: list[str]) -> dict[str, list[dict]]:
    """Effective-dated settings versions per scope key (sorted by effective date)."""
    # Matched like every scope (app.scope): case and spaces ignored, for location keys too
    # (the old fallback only ran with more than two keys).


    return {k: sorted((r for r in (rows or []) if isinstance(r, dict)), key=lambda r: str(r.get("effective_date") or ""))
            for k, rows in zip(keys, rows_by_scope(db, "settings", keys))}


def resolver_from_versions(keys: list[str], versions: dict[str, list[dict]]):
    """Return f(date) -> merged settings effective on that date."""

    def resolve(d: dt.date) -> dict:
        merged: dict[str, Any] = {}
        for k in keys:
            chosen = None
            for v in versions.get(k, []):
                eff = to_date(v.get("effective_date")) or dt.date.min
                if eff <= d:
                    chosen = v
            if chosen is None and k == "global" and versions.get(k):
                # The organisation baseline has nothing to fall back to, so its
                # first version also covers earlier dates. Scoped overrides
                # apply strictly from their effective date.
                chosen = versions[k][0]
            if chosen:
                merged.update({kk: vv for kk, vv in (chosen.get("settings") or {}).items() if vv not in (None, "")})
        return merged

    return resolve


def holiday_closed(h: dict) -> bool:
    """A stored holiday's closed flag: closed unless explicitly marked open (rows saved
    before the flag existed are closed)."""
    v = h.get("closed")
    return not (v is False or str(v).strip().lower() in ("false", "no", "0", "open"))


def holiday_sets(scoped: list[list[dict]]) -> tuple[set[dt.date], set[dt.date]]:
    """(all holiday dates, dates the centre is open) from holiday lists ordered least to
    most specific scope; a more specific scope's flag wins for the same date."""
    closed: dict[dt.date, bool] = {}
    for rows in scoped:
        for h in rows or []:
            if not isinstance(h, dict):
                continue
            d = to_date(h.get("date"))
            if d:
                closed[d] = holiday_closed(h)
    return set(closed), {d for d, c in closed.items() if not c}


def _holidays_by_key(db: Db, keys: list[str]) -> list[list]:
    """Holidays per scope key, matched like settings (review RB6-6)."""


    return rows_by_scope(db, "holidays", keys)


def settings_provenance(keys: list[str], versions: dict[str, list[dict]], d: dt.date) -> tuple[dict, dict[str, str]]:
    """The most specific scope's own settings in force on ``d`` and, per key of the merged
    result, which scope it comes from (review RC6-1: the Settings form could not tell a
    value set at a team from one inherited from Global, so it saved everything)."""
    source: dict[str, str] = {}
    own: dict[str, Any] = {}
    for k in keys:
        chosen = None
        for v in versions.get(k, []):
            if (to_date(v.get("effective_date")) or dt.date.min) <= d:
                chosen = v
        if chosen is None and k == "global" and versions.get(k):
            chosen = versions[k][0]
        vals = {kk: vv for kk, vv in ((chosen or {}).get("settings") or {}).items() if vv not in (None, "")}
        for kk in vals:
            source[kk] = "global" if k == "global" else ("location" if location_of(k) else "scope" if k == keys[-1] else "team")
        if k == keys[-1]:
            own = vals
    return own, source


def make_settings_resolver(db: Db, keys: list[str]):
    """Return f(date) -> merged settings effective on that date."""
    return resolver_from_versions(keys, settings_versions(db, keys))


# ---------------------------------------------------------------------------
# Scoped dataset lookup (BA|SBA|Channel[|Site], case-insensitive)
# ---------------------------------------------------------------------------

def scoped_rows(db: Db, kind: str, plan: dict, channel: str | None = None) -> list[dict]:
    ba, sba, site = plan.get("business_area", ""), plan.get("sub_business_area", ""), plan.get("site", "")
    ch = channel or plan.get("channel", "")
    candidates = []
    if site:
        candidates.append(f"{ba}|{sba}|{ch}|{site}")
    candidates.append(f"{ba}|{sba}|{ch}")
    # Only this plan's scopes are fetched (review RC11-7: not every scope's upload of the kind).
    for rows in stored_by_scope(db, kind, candidates):
        if isinstance(rows, list):
            return rows
    return []


def attrition_rows_for(db: Db, plan: dict) -> list[dict]:
    """Uploaded attrition history of this plan's own business area only (review RB7-1).

    The most specific upload for the plan's scope wins: business area | sub business area |
    channel | site, then without the site, then the sub business area, then the business area
    (each channel of a multi-channel plan is tried). Otherwise the organisation-wide upload's
    rows that name this business area (rows of other business areas, rows naming none and
    "All" rows are never used). Nothing found: no history, and the plan uses its planned
    attrition setting."""
    ba, sba, site = plan.get("business_area", ""), plan.get("sub_business_area", ""), plan.get("site", "")
    keys: list[str] = []
    for ch in plan_channels(plan.get("channel")) or [""]:
        for variant in channel_label_variants(ch) if ch else [""]:
            if site:
                keys.append(norm_key(f"{ba}|{sba}|{variant}|{site}"))
            keys.append(norm_key(f"{ba}|{sba}|{variant}"))
    keys += [norm_key(f"{ba}|{sba}"), norm_key(ba)]
    for rows in rows_by_scope(db, "attrition_weekly", list(dict.fromkeys(k for k in keys if k.strip("|")))):
        if isinstance(rows, list) and rows:
            return rows
    channels = [v for ch in plan_channels(plan.get("channel")) for v in channel_label_variants(ch)]
    return [r for r in ds_get(db, "attrition_weekly", "global")  # guard: scope-filtered
            if isinstance(r, dict) and row_in_scope(plan, r.get("program"), r.get("sub_business_area"),
                                                    r.get("channel"), r.get("site"), channels=channels)]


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


def hiring_actuals_for(db: Db, plan_ids: list[int]) -> list[dict]:
    """HR-recorded hiring results for these plans (RLS limits them to readable plans)."""
    if not plan_ids:
        return []
    return db.all(
        "SELECT plan_id, class_reference, requisitions, offers, offers_accepted, joined, early_dropouts, join_date, notes,"
        " updated_at FROM app.hiring_actuals WHERE plan_id = ANY(%s)",
        (list(plan_ids),),
    )


def schedule_rows_for(plan: dict, rows: list[dict]) -> list[dict]:
    """Shift-roster rows that belong to this plan (app.scope.row_in_scope): the row must name
    the plan's business area; a blank sub business area, LOB or site within it matches any
    plan of that business area. Rows naming no business area belong to no plan (RB7-1 rule)."""
    lobs = [v for ch in plan_channels(plan.get("channel")) for v in channel_label_variants(ch)]
    return [r for r in rows if isinstance(r, dict)
            and row_in_scope(plan, r.get("Business Area"), r.get("Sub Business Area"), r.get("LOB"), r.get("Site"),
                             channels=lobs)]


def cost_config_for(db: Db, plan: dict) -> CostConfig:
    """Cost settings for a plan. Read under RLS (migration 007): someone without planner
    rights in the plan's business area reads no rows, so their plan has no costs."""
    keys = cost_scope_keys(plan)
    wanted = {norm_key(k): k for k in keys}
    versions: dict[str, list[dict]] = {}
    for row in db.all("SELECT scope_key, versions FROM app.cost_settings"):
        k = wanted.get(norm_key(row["scope_key"]))
        if k and isinstance(row["versions"], list):
            versions[k] = row["versions"]
    return CostConfig(make_resolver(versions, keys), fp=settings_fingerprint(keys, versions))


def deflection_for(db: Db, plan: dict) -> list[dict]:
    """Deflection initiatives of the plan's business area that match its sub business area
    and site (every channel: the engine picks its own channels and channel-shift sources).
    Read under RLS like any business-area dataset."""
    ba = norm_key(plan.get("business_area") or "")
    out: list[dict] = []
    keys = [r["scope_key"] for r in db.all("SELECT scope_key FROM app.datasets WHERE kind = %s", (dfl.KIND,))
            if norm_key(r["scope_key"]) == ba]
    for row in db.all("SELECT scope_key, rows FROM app.datasets WHERE kind = %s AND scope_key = ANY(%s)",
                      (dfl.KIND, keys)) if keys else []:
        if not isinstance(row["rows"], list):
            continue
        out.extend(dfl.calc_view(i) for i in row["rows"] if isinstance(i, dict) and dfl.applies_to(i, plan))
    return sorted(out, key=lambda i: str(i.get("id") or ""))


def shift_rows_for(db: Db, plan: dict, inits: list[dict]) -> dict[str, list[dict]]:
    """Forecast rows (this plan's scope) of channels whose deflected contacts partly move
    into one of this plan's channels. Volume Based plans only."""
    if plan.get("plan_type") != "Volume Based":
        return {}
    targets = set(plan_channels(plan.get("channel")))
    out: dict[str, list[dict]] = {}
    for init in inits:
        src = init.get("channel")
        if init.get("shift_channel") not in targets or not (to_float_or_zero(init.get("shift_pct")) > 0) or src in out:
            continue
        for variant in channel_label_variants(src):
            rows = scoped_rows(db, f"ts_{channel_kind(src)}_forecast", plan, variant)
            if rows:
                out[src] = rows
                break
    return out


def to_float_or_zero(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def load_inputs(db: Db, plan: dict, with_cost: bool = False) -> PlanInputs:
    """``with_cost``: also price the plan (only for callers allowed to see costs).

    Remembered for the rest of the request while the request has only read (review RC5-3:
    the alert bell loaded each plan's inputs three times, ~3,200 SQL statements for 34
    plans): alerts, data flow and hiring cadence then share one load per plan. Once the
    request writes, the memory is dropped and inputs are read afresh, so a save followed
    by a recalculation never sees old data. Callers get their own copy."""
    if getattr(db, "_dirty", True):
        if hasattr(db, "_inputs_memo"):
            db._inputs_memo = {}
        return _load_inputs(db, plan, with_cost)
    # Keyed on what the load reads (the plan, its scope and dates, its last change), not on
    # the record's shape: list and single-plan reads of the same plan share one load. The
    # caller's own plan record goes back in the result, so a changed copy (another end
    # week, say) is calculated as given.
    # One load per plan whether or not costs are wanted (review RC11-7: the snapshot key read
    # it without costs and the calculation with them, so every compute loaded twice). Only
    # the cost configuration differs: it is added, or left out, on the shared load.
    key = tuple(str(plan.get(k) or "") for k in _MEMO_FIELDS)
    memo = getattr(db, "_inputs_memo", None)
    if memo is None:
        memo = db._inputs_memo = {}
    if key not in memo:
        memo[key] = _load_inputs(db, plan, with_cost)
    cached = memo[key]
    if dataclasses.is_dataclass(cached):
        if with_cost and cached.cost is None:
            cached = memo[key] = dataclasses.replace(cached, cost=cost_config_for(db, plan))
        elif not with_cost and cached.cost is not None:
            cached = dataclasses.replace(cached, cost=None)
    if dataclasses.is_dataclass(cached):
        fields = {f.name: plain_copy(getattr(cached, f.name)) for f in dataclasses.fields(cached) if f.name != "plan"}
        return dataclasses.replace(cached, plan=plan, **fields)
    return copy.deepcopy(cached)




_MEMO_FIELDS = ("id", "updated_at", "status", "plan_type", "business_area", "sub_business_area", "channel",
                "location", "site", "start_week", "end_week")


def _load_inputs(db: Db, plan: dict, with_cost: bool = False) -> PlanInputs:
    pid = int(plan["id"])
    keys = settings_scope_keys(plan.get("location", ""), plan.get("business_area", ""), plan.get("sub_business_area", ""),
                               (plan.get("channel") or "").split(",")[0].strip(), plan.get("site", ""))
    versions = settings_versions(db, keys)
    resolver = resolver_from_versions(keys, versions)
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
                # Tagged so a multi-channel plan sizes each channel's budget volume
                # with that channel's own workload (review RB7-8).
                budget.extend({**r, "_channel": ch} for r in rows)
                break
    attrition = attrition_rows_for(db, plan)
    holidays, open_holidays = holiday_sets(_holidays_by_key(db, keys))
    emp = load_table(db, pid, "emp")
    classes = load_table(db, pid, "nh_classes")
    if isinstance(classes, list) and classes:
        actuals = {str(a["class_reference"]).strip().lower(): a for a in hiring_actuals_for(db, [pid])}
        merged = []
        for c in classes:
            a = actuals.get(str(c.get("class_reference") or "").strip().lower())
            if a and a.get("joined") is not None:
                c = {**c, "_joined": a["joined"], "_early_dropouts": a.get("early_dropouts") or 0,
                     "_join_date": a["join_date"].isoformat() if a.get("join_date") else None}
            merged.append(c)
        classes = merged
    schedule = schedule_rows_for(plan, ds_get(db, "roster_long", "global"))  # guard: scope-filtered
    inits = deflection_for(db, plan)
    return PlanInputs(
        plan=plan,
        settings_for=resolver,
        timeseries=timeseries,
        demand_rows=demand,
        budget_rows=budget,
        shrinkage_weekly=ds_get(db, "shrinkage_weekly", "global"),  # guard: scope-filtered (engine.shrinkage_rows_for)
        attrition_weekly=attrition if isinstance(attrition, list) else [],
        roster=emp if isinstance(emp, list) else [],
        schedule=schedule,
        classes=classes if isinstance(classes, list) else [],
        holidays=holidays,
        open_holidays=open_holidays,
        overrides=overrides_for(db, pid),
        cost=cost_config_for(db, plan) if with_cost else None,
        settings_keys=keys,
        settings_versions=versions,
        settings_fp=settings_fingerprint(keys, versions),
        deflection=inits,
        shift_rows=shift_rows_for(db, plan, inits) if inits else {},
    )


def plan_class_nesting(db: Db, plan: dict, cache: dict | None = None):
    """``nesting_for(class_row)``: the plan's Settings › Nesting (OJT) weeks at a class's
    training start, for a class without nesting weeks of its own (#134, #145). Used when a
    class is saved and whenever its dates are shown, so a later Settings change reaches it."""
    from .supply_model import class_phase_defaults
    from .util import to_date

    keys = settings_scope_keys(plan.get("location", "") or "", plan.get("business_area", "") or "",
                               plan.get("sub_business_area", "") or "",
                               (plan.get("channel") or "").split(",")[0].strip(), plan.get("site", "") or "")
    if cache is not None and tuple(keys) in cache:
        return cache[tuple(keys)]       # one Settings read per scope in a request (pages over many plans)
    resolve = make_settings_resolver(db, keys)

    def nesting_for(row: dict) -> float | None:
        start = to_date(row.get("training_start"))
        return class_phase_defaults(resolve(start))[1] if start else None
    if cache is not None:
        cache[tuple(keys)] = nesting_for
    return nesting_for
