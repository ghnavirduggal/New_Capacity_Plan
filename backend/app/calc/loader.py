"""Collect everything a plan needs from the database (under the caller's RLS)."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

from ..db import Db
from ..store import ds_get
from ..scope import location_of, name_key, request_memory, row_in_scope, rows_by_scope, scope_norm, stored_by_scope
from . import deflection as dfl
from .cost import CostConfig, cost_scope_keys, make_resolver
from .cache import settings_fingerprint
from .engine import INPUT_METRICS, PlanInputs
from .util import canon_channel, channel_kind, channel_label_variants, plain_copy, plan_channels, settings_in_force, to_date, to_float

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


def settings_versions(db: Db, keys: list[str]) -> dict[str, list[dict]]:
    """Effective-dated settings versions per scope key (sorted by effective date)."""
    # Matched like every scope (app.scope): case and spaces ignored, for location keys too
    # (the old fallback only ran with more than two keys).


    return {k: sorted((r for r in (rows or []) if isinstance(r, dict)), key=lambda r: str(r.get("effective_date") or ""))
            for k, rows in zip(keys, rows_by_scope(db, "settings", keys))}


def _own_setting(name: str, kind: str) -> bool:
    """A setting only this channel reads: bo_..., util_bo, chat_..., queue_model_voice."""
    return name.startswith(f"{kind}_") or name.endswith(f"_{kind}") or (kind == "voice" and name == "shrinkage_pct")


def resolver_from_versions(keys: list[str], versions: dict[str, list[dict]]):
    """Return f(date) -> merged settings effective on that date. The first team key is the plan's
    first channel; a later key of another channel (plan_settings_keys) gives only that channel's
    own settings, e.g. Back Office utilisation and shrinkage."""
    channel = {k: name_key(k.split("|")[2]) for k in keys if k.count("|") >= 2}
    first = next(iter(channel.values()), "")

    def resolve(d: dt.date) -> dict:
        merged: dict[str, Any] = {}
        for k in keys:
            got = settings_in_force(versions.get(k, []), d, k == "global")
            other = channel.get(k, first) != first
            merged.update({n: v for n, v in got.items() if _own_setting(n, channel_kind(canon_channel(channel[k])))} if other else got)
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


def settings_provenance(keys: list[str], versions: dict[str, list[dict]], d: dt.date) -> tuple[dict, dict[str, str]]:
    """The most specific scope's own settings in force on ``d`` and, per key of the merged
    result, which scope it comes from (review RC6-1: the Settings form could not tell a
    value set at a team from one inherited from Global, so it saved everything)."""
    source: dict[str, str] = {}
    own: dict[str, Any] = {}
    for k in keys:
        vals = settings_in_force(versions.get(k, []), d, k == "global")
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
    for ch in plan_channels(plan.get("channel")):
        for variant in channel_label_variants(ch):
            if site:
                keys.append(scope_norm(f"{ba}|{sba}|{variant}|{site}"))
            keys.append(scope_norm(f"{ba}|{sba}|{variant}"))
    keys += [scope_norm(f"{ba}|{sba}"), scope_norm(ba)]
    for rows in rows_by_scope(db, "attrition_weekly", list(dict.fromkeys(k for k in keys if k.strip("|")))):
        if rows:
            return rows
    channels = [v for ch in plan_channels(plan.get("channel")) for v in channel_label_variants(ch)]
    return [r for r in ds_get(db, "attrition_weekly", "global")  # guard: scope-filtered
            if isinstance(r, dict) and row_in_scope(plan, r.get("program"), r.get("sub_business_area"),
                                                    r.get("channel"), r.get("site"), channels=channels)]


def overrides_for(db: Db, plan_id: int) -> dict[str, dict[str, dict[str, float]]]:
    tables = plan_tables(db, plan_id)
    return {key: tables[f"input_{key}"] for key in INPUT_METRICS if isinstance(tables.get(f"input_{key}"), dict)}


_PLAN_TABLES = ["emp", "nh_classes", *(f"input_{key}" for key in INPUT_METRICS)]


def _read_tables(db: Db, plan_ids: list[int]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {pid: {} for pid in plan_ids}
    for r in db.all("SELECT plan_id, name, rows FROM app.plan_tables WHERE plan_id = ANY(%s) AND name = ANY(%s)",
                    (plan_ids, _PLAN_TABLES)):
        out[r["plan_id"]][r["name"]] = r["rows"]
    return out


def read_ahead(db: Db, plans: list[dict]) -> None:
    """Read the grid tables of all these plans at once, for a page that calculates every one of
    them (it read each table of each plan on its own). Nothing to do once the request has written."""
    memory = request_memory(db)
    if memory is None:
        return
    held = memory.setdefault("plan_tables", {})
    missing = [p["id"] for p in plans if p["id"] not in held]
    if missing:
        held.update(_read_tables(db, missing))


def plan_tables(db: Db, plan_id: int) -> dict[str, Any]:
    """The roster, new-hire classes and typed grid values of a plan, by table name. Read-only:
    the tables may be shared within the request."""
    held = (request_memory(db) or {}).get("plan_tables", {})
    return held[plan_id] if plan_id in held else _read_tables(db, [plan_id])[plan_id]


def hiring_actuals_for(db: Db, plan_ids: list[int]) -> list[dict]:
    """HR-recorded hiring results for these plans (RLS limits them to readable plans)."""
    if not plan_ids:
        return []
    return db.all(
        "SELECT plan_id, class_reference, requisitions, offers, offers_accepted, joined, early_dropouts, join_date, notes,"
        " updated_at FROM app.hiring_actuals WHERE plan_id = ANY(%s) ORDER BY updated_at",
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
    wanted = {scope_norm(k): k for k in keys}
    versions: dict[str, list[dict]] = {}
    # Two rows can name one scope in different spellings: the newest is used (read last).
    memory = request_memory(db)
    rows = None if memory is None else memory.get("cost_settings")
    if rows is None:
        rows = db.all("SELECT scope_key, versions FROM app.cost_settings ORDER BY updated_at, scope_key DESC")
        if memory is not None:
            memory["cost_settings"] = rows
    for row in rows:
        k = wanted.get(scope_norm(row["scope_key"]))
        if k and isinstance(row["versions"], list):
            versions[k] = plain_copy(row["versions"])
    return CostConfig(make_resolver(versions, keys), fp=settings_fingerprint(keys, versions))


def deflection_for(db: Db, plan: dict) -> list[dict]:
    """Deflection initiatives of the plan's business area that match its sub business area
    and site (every channel: the engine picks its own channels and channel-shift sources).
    Read under RLS like any business-area dataset."""
    rows = rows_by_scope(db, dfl.KIND, [plan.get("business_area") or ""])[0]
    out = [dfl.calc_view(i) for i in rows if isinstance(i, dict) and dfl.applies_to(i, plan)]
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
        if init.get("shift_channel") not in targets or not (to_float(init.get("shift_pct")) or 0.0) > 0 or src in out:
            continue
        for variant in channel_label_variants(src):
            rows = scoped_rows(db, f"ts_{channel_kind(src)}_forecast", plan, variant)
            if rows:
                out[src] = rows
                break
    return out


def load_inputs(db: Db, plan: dict, with_cost: bool = False) -> PlanInputs:
    """``with_cost``: also price the plan (only for callers allowed to see costs).

    Remembered for the rest of the request while the request has only read (review RC5-3:
    the alert bell loaded each plan's inputs three times, ~3,200 SQL statements for 34
    plans): alerts, data flow and hiring cadence then share one load per plan. Once the
    request writes, the memory is dropped and inputs are read afresh, so a save followed
    by a recalculation never sees old data. Callers get their own copy."""
    memory = request_memory(db)
    if memory is None:
        return _load_inputs(db, plan, with_cost)
    # Keyed on what the load reads (the plan, its scope and dates, its last change), not on
    # the record's shape: list and single-plan reads of the same plan share one load. The
    # caller's own plan record goes back in the result, so a changed copy (another end
    # week, say) is calculated as given.
    # One load per plan whether or not costs are wanted (review RC11-7: the snapshot key read
    # it without costs and the calculation with them, so every compute loaded twice). Only
    # the cost configuration differs: it is added, or left out, on the shared load.
    key = tuple(str(plan.get(k) or "") for k in _MEMO_FIELDS)
    memo = memory.setdefault("inputs", {})
    if key not in memo:
        memo[key] = _load_inputs(db, plan, with_cost)
    cached = memo[key]
    if with_cost and cached.cost is None:
        cached = memo[key] = dataclasses.replace(cached, cost=cost_config_for(db, plan))
    elif not with_cost and cached.cost is not None:
        cached = dataclasses.replace(cached, cost=None)
    fields = {f.name: plain_copy(getattr(cached, f.name)) for f in dataclasses.fields(cached) if f.name != "plan"}
    return dataclasses.replace(cached, plan=plan, **fields)


_MEMO_FIELDS = ("id", "updated_at", "status", "plan_type", "business_area", "sub_business_area", "channel",
                "location", "site", "start_week", "end_week")


def plan_settings_keys(plan: dict) -> list[str]:
    """Settings scope keys of a plan, least to most specific. A plan with several channels uses
    its first one's settings, then each other channel's own (resolver_from_versions)."""
    where = plan.get("location", ""), plan.get("business_area", ""), plan.get("sub_business_area", "")
    first = (plan.get("channel") or "").split(",")[0].strip()
    keys = settings_scope_keys(*where, first, plan.get("site", ""))
    for ch in plan_channels(plan.get("channel")):
        if canon_channel(first) == ch:
            continue
        keys += [k for k in settings_scope_keys(*where, ch, plan.get("site", "")) if k not in keys]
    return keys


def _load_inputs(db: Db, plan: dict, with_cost: bool = False) -> PlanInputs:
    pid = int(plan["id"])
    keys = plan_settings_keys(plan)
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
    own = [k for k in keys if k.count("|") < 2 or k.split("|")[2] == (plan.get("channel") or "").split(",")[0].strip()]
    holidays, open_holidays = holiday_sets(rows_by_scope(db, "holidays", own))   # matched like settings (RB6-6)
    tables = plan_tables(db, pid)
    emp, classes = tables.get("emp"), tables.get("nh_classes")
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

    keys = plan_settings_keys(plan)
    if cache is not None and tuple(keys) in cache:
        return cache[tuple(keys)]       # one Settings read per scope in a request (pages over many plans)
    resolve = make_settings_resolver(db, keys)

    def nesting_for(row: dict) -> float | None:
        start = to_date(row.get("training_start"))
        return class_phase_defaults(resolve(start))[1] if start else None
    if cache is not None:
        cache[tuple(keys)] = nesting_for
    return nesting_for
