"""Reference data used by plans: settings, holidays, volume uploads, budgets,
headcount hierarchy, schedule roster, new-hire classes, shrinkage, attrition
and FTE demand.

Writes (enforced here AND by RLS, migrations 004/005): data keyed to a business
area needs planner rights in that business area; organisation-wide data (scope
"global" or "location|...") needs a tenant administrator.
Reads: business-area keyed data only inside the reader's business areas (RLS);
tenant-wide documents are filtered per row and personal details blanked for
non-planners (see app.access).
"""

from __future__ import annotations


import datetime as dt
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from .. import domain, dq
from ..access import access, access_for, canonical_columns, planner_areas, visible_rows
from ..api_route import GuardedRoute
from ..calc.hours import open_days
from ..calc import desks
from ..calc import roles as role_rules
from ..calc.engine import (GENERAL_SETTING_RULES, QUEUE_SETTING_KEYS, shrinkage_rows_for, validate_general_settings,
                           validate_queue_settings)
from ..calc.cache import heavy_read
from ..calc.loader import (attrition_rows_for, holiday_closed, make_settings_resolver, plan_settings_keys, schedule_rows_for,
                           resolver_from_versions, settings_provenance, settings_scope_keys, settings_versions)
from ..calc.supply_model import (
    DEFAULT_TENURE_BANDS,
    SUPPLY_SETTING_KEYS,
    TENURE_KEY,
    band_for,
    calendar_configured,
    class_phase_defaults,
    leave_year,
    parse_bands,
    suggest_band_rates,
    training_hours,
    validate_supply_settings,
)
from ..calc.util import canon_channel, channel_label_variants, localize_dates, localize_numbers, monday, pick, plan_channels, to_date, to_float, given_week, week_name
from ..db import Db, active_viewer, get_db
from ..history import ROSTER_KEYS
from ..security import ROLE_PLANNER, Principal, require_role
from ..scope import BA_FIELDS, NOT_A_BUSINESS_AREA, ba_of, is_org_wide_key, name_key, row_in_scope, same_name
from ..store import MAX_ROWS, as_rows, ds_get, ds_meta, ds_put, ds_scopes, get_plan, list_plans, lock_scope, load_table, scope_key, text, week_shifts, week_starts

router = APIRouter(route_class=GuardedRoute)
planner = require_role(ROLE_PLANNER)


SCOPE_TYPES = ("global", "location", "hier", "hierarchy")


def _scope_from_payload(scope: Any) -> str:
    if not isinstance(scope, dict):
        raise HTTPException(422, "scope must be an object")
    stype = str(scope.get("scope_type") or "global").lower()
    if stype not in SCOPE_TYPES:
        # RC9-10: "site", "ba" or a typo used to fall through to the organisation-wide scope and
        # replace its settings or holidays. Cost settings use another vocabulary; say which.
        raise HTTPException(422, "scope_type must be global, location or hier")
    loc = text(scope.get("location"))
    ba, sba = text(scope.get("business_area") or scope.get("ba")), text(scope.get("sub_business_area") or scope.get("sba"))
    ch, site = text(scope.get("channel")), text(scope.get("site"))
    if stype == "location":
        if not loc:
            raise HTTPException(422, "location is required for a location scope")
        return f"location|{loc}"
    if stype in ("hier", "hierarchy"):
        if not (ba and sba and ch):
            raise HTTPException(422, "business area, sub business area and channel are required")
        return f"{ba}|{sba}|{ch}|{site}" if site else f"{ba}|{sba}|{ch}"
    return "global"


def _query_scope_key(scope_type: str, location: str | None, ba: str | None, sba: str | None, channel: str | None, site: str | None) -> list[str]:
    st = (scope_type or "global").lower()
    if st not in SCOPE_TYPES:
        raise HTTPException(422, "scope_type must be global, location or hier")
    if st == "location":
        return settings_scope_keys(location or "")
    if st in ("hier", "hierarchy"):
        return settings_scope_keys(location or "", ba or "", sba or "", channel or "", site or "")
    return ["global"]


# ---------------------------------------------------------------------------
# Settings & holidays
# ---------------------------------------------------------------------------


def _localized(raw: list[dict], db: Db | None = None, headers: bool = False) -> list[dict]:
    """A preview, or an upload route that derives rows before its data-quality gate, reads the
    file's numbers and dates exactly as a gated upload does (RC9-8, RB10-8, RB11-10): numbers in
    the file's own locale, dates in one order (``headers``: also the day-column headers of a
    shift schedule); values that could be read two ways and files with both date orders are
    refused."""
    dates = localize_dates(raw, dq.date_order(db), headers=headers)
    if dates.get("same_day"):
        raise HTTPException(422, f"Two columns are the same day ({dates['same_day']}), both with values: keep one column per day.")
    if dates["conflict"]:
        raise HTTPException(422, f"Dates in this file are written both day-first and month-first (e.g. {dates['conflict']}): "
                                 "write them as yyyy-mm-dd.")
    two_way = localize_numbers(raw)
    if two_way:
        raise HTTPException(422, f"{len(two_way)} value(s) could be read two ways (e.g. {two_way[0]}): write numbers "
                                 "without thousands separators, or with a decimal point.")
    return raw


def _refuse_empty_replace(db: Db, kind: str, key: str, rows: list, payload: dict) -> None:
    """Saving zero rows over existing data is almost always a stray click on an
    empty or not-yet-loaded table. Require an explicit allow_empty to clear."""
    if not rows and not payload.get("allow_empty") and ds_get(db, kind, key):
        raise HTTPException(422, "Nothing to save: there are no rows. Existing data was kept "
                                 "(send allow_empty to clear it on purpose).")


@router.get("/api/forecast/settings")
def get_settings(scope_type: str = "global", location: str | None = None, ba: str | None = None, sba: str | None = None,
                 channel: str | None = None, site: str | None = None, effective_date: str | None = None,
                 db: Db = Depends(get_db, scope="function")) -> dict:
    keys = _query_scope_key(scope_type, location, ba, sba, channel, site)
    versions = settings_versions(db, keys)
    d = to_date(effective_date) or dt.date.today()
    settings = resolver_from_versions(keys, versions)(d)
    # What this scope sets itself, and where every other value comes from (RC6-1), so the
    # form saves only what is changed here and shows inherited values as inherited.
    own, source = settings_provenance(keys, versions, d)
    if ba and sba and channel:
        budget = ds_get(db, "budget", scope_key(ba, sba, channel, site))
        if budget:
            last = budget[-1]
            if canon_channel(channel) == "Back Office":
                settings["last_budget_sut_sec"] = last.get("budget_sut_sec")
            else:
                settings["last_budget_aht_sec"] = last.get("budget_aht_sec")
    return {"status": "ok", "settings": settings, "own": own, "source": source,
            "scope_key": keys[-1]}


ALLOWED_SETTINGS = {
    "interval_minutes", "shrinkage_pct", "target_sl", "sl_seconds", "occupancy_cap_voice", "util_bo",
    "util_ob", "chat_shrinkage_pct", "ob_shrinkage_pct", "util_chat", "chat_concurrency", "bo_capacity_model",
    "bo_tat_days", "bo_workdays_per_week", "bo_hours_per_day", "bo_shrinkage_pct", "nesting_weeks", "sda_weeks",
    "nesting_productivity_pct", "nesting_aht_uplift_pct", "sda_productivity_pct", "sda_aht_uplift_pct",
    "throughput_train_pct", "throughput_nest_pct", "cross_skill_efficiency_pct", "max_lend_pct", "lock_critical_teams",
    "cross_skill_group",
    "planned_attrition_annual_pct", "tl_agent_ratio", "people_per_desk", "workdays_per_week", "open_hours_per_day", "opening_hours", "default_aht_sec", "bo_default_sut_sec",
    # Back Office queue and Outbound dialler models
    "bo_opening_backlog", "ob_capacity_model", "ob_connect_rate", "ob_attempt_sec", "ob_abandon_rate", "ob_hours_per_day",
    # Voice / Chat queue model: Erlang C (default) or Erlang A (patience, max abandon rate)
    *QUEUE_SETTING_KEYS,
    # Dashboard alerts (Operational Dashboard / Hiring Cadence)
    "alert_achievement_pct", "alert_shortfall_fte", "alert_stale_days", "alert_budget_variance_pct",
    # Supply model: tenure attrition bands, hiring limits, leave and training calendar
    *SUPPLY_SETTING_KEYS,
    # Data-quality thresholds (app.dq)
    "dq_outlier_z", "dq_outlier_pct", "dq_outlier_min_history", "dq_stale_days_actual", "dq_stale_days_forecast",
    "dq_reconcile_tolerance_pct", "dq_max_years_ahead", "dq_max_years_back", "upload_date_order",
    # Roster role names -> agent / sme / team_leader / support (calc.roles, RB11-3)
    "role_mapping",
}


def _settings_week(db: Db, key: str, d: dt.date) -> dt.date:
    """The week (by its name) a settings version of this scope applies from."""
    return monday(d) if is_org_wide_key(key) else given_week(d, week_shifts(db)(key.split("|")[0]))


@router.get("/api/forecast/week-start")
def get_week_starts(db: Db = Depends(get_db, scope="function")) -> dict:
    """The business areas whose week does not start on Monday (spec 0011): {name: 0 (Monday) to 6}."""
    names = {name_key(r["scope_key"]): r["scope_key"] for r in ds_scopes(db, "week_start")}
    return {"week_starts": {names[k]: v[-1]["day"] for k, v in week_starts(db).items() if v and v[-1]["day"]}}


@router.post("/api/forecast/week-start")
def save_week_start(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """The day a business area's week starts on. Saved weeks keep their names and figures; only
    the seven days each one holds change."""
    ba, day = text(payload.get("business_area")), payload.get("day")
    if is_org_wide_key(ba) or name_key(ba) in NOT_A_BUSINESS_AREA or "|" in ba:
        raise HTTPException(422, "Choose the business area the week start is for.")
    if isinstance(day, bool) or not isinstance(day, int) or not 0 <= day <= 6:
        raise HTTPException(422, "day must be a whole number from 0 (Monday) to 6 (Sunday)")
    lock_scope(db, "week_start", ba)
    stored = ds_get(db, "week_start", ba)
    if (stored[-1]["day"] if stored else 0) != day:
        ds_put(db, "week_start", ba, [*stored, {"day": day, "at": dt.datetime.now(dt.timezone.utc).isoformat()}])
        db.activity("changed the week start", "settings", payload={"scope": ba, "day": f"{dt.date(2024, 1, 1 + day):%A}"})
    return {"status": "saved", "business_area": ba, "day": day}


@router.post("/api/forecast/settings")
def save_settings(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    key = _scope_from_payload(payload.get("scope") or {})
    body = payload.get("settings")
    if not isinstance(body, dict):
        raise HTTPException(422, "settings must be an object")
    if not body:
        raise HTTPException(422, "Nothing to save: send the settings to change (a key set to null clears it).")
    unknown = set(body) - ALLOWED_SETTINGS
    if unknown:
        raise HTTPException(422, f"Unknown settings: {', '.join(sorted(unknown))[:300]}")
    # Settings apply per week (the engine reads them by the week's name, its Monday), so an effective date is
    # snapped to the Monday of its week: a Tuesday date would otherwise leave the current
    # week on the old settings (review RB-17).
    raw_eff = payload.get("effective_date")
    shift = 0 if is_org_wide_key(key) else week_shifts(db)(key.split("|")[0])
    eff = to_date(raw_eff) if raw_eff else week_name(dt.date.today(), shift)
    if eff is None:
        raise HTTPException(422, "effective_date must be a date (YYYY-MM-DD)")
    eff = _settings_week(db, key, eff)
    lock_scope(db, "settings", key)
    stored = ds_get(db, "settings", key)
    # Merge over the version in force for this scope on that date (review RC5-10): keys not
    # sent keep their value, a key sent as null is cleared (then inherited from a broader
    # scope or the default). A partial body used to wipe every other setting of the scope.
    dated = sorted((v for v in stored if isinstance(v.get("settings"), dict)), key=lambda v: str(v.get("effective_date")))
    in_force = [v for v in dated if str(v.get("effective_date")) <= eff.isoformat()]
    if not in_force and key == "global":
        in_force = dated[:1]     # the first organisation-wide version covers earlier dates too (resolver_from_versions)
    base = in_force[-1]["settings"] if in_force else {}
    merged = {**base, **{k: v for k, v in body.items() if v is not None}}
    for k, v in body.items():
        if v is None:
            merged.pop(k, None)
    # Checked as a whole, so related limits (e.g. min and max class size) stay consistent.
    # A value stored before these checks keeps working (the engine clamps it) and never stops
    # another change: only what is new or changed in this save is refused.
    changed = {k: v for k, v in body.items() if v is not None and v != base.get(k)}
    old, new = (validate_supply_settings(s) + validate_queue_settings(s) for s in (base, changed))
    problems = [p for p in validate_supply_settings(merged) + validate_queue_settings(merged) if p in new or p not in old]
    problems += validate_general_settings(changed)
    problems += role_rules.validate_role_mapping(changed.get("role_mapping"), base.get("role_mapping"))
    grp = merged.get("cross_skill_group")
    if grp not in (None, "") and (not isinstance(grp, str) or len(grp.strip()) > 60 or "|" in grp):
        problems.append("cross_skill_group must be a short name (at most 60 characters, no '|')")
    if problems:
        raise HTTPException(422, "; ".join(problems[:10])[:1000])
    versions = [v for v in stored if str(v.get("effective_date")) != eff.isoformat()]
    versions.append({"effective_date": eff.isoformat(), "settings": merged})
    versions.sort(key=lambda v: str(v.get("effective_date")))
    ds_put(db, "settings", key, versions[-200:])
    db.activity("updated settings", "settings", payload={"scope": key, "effective_date": eff.isoformat(),
                                                         "changed": sorted(body)[:100]})
    return {"status": "saved", "settings": merged, "effective_date": eff.isoformat()}


@router.get("/api/forecast/settings/rules")
def settings_rules() -> dict:
    """The allowed range of every ordinary setting, as Settings saves check it: the form
    reads these, so the page and the API cannot disagree (one source of truth)."""
    out = {}
    for key, (lo, hi, kind, what) in GENERAL_SETTING_RULES.items():
        if kind == "choice":
            out[key] = {"kind": kind, "choices": list(lo), "what": what}
        else:
            out[key] = {"kind": kind, "min": lo, "max": hi, "what": what,
                        "min_exclusive": kind in ("frac_open", "frac_pos", "num_pos"),
                        "max_exclusive": kind == "frac_open"}
    return {"rules": out}


@router.post("/api/forecast/settings/delete")
def delete_settings_version(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """Remove one effective-dated version of a scope's settings (RC5-10); the version
    before it applies again from that date."""
    key = _scope_from_payload(payload.get("scope") or {})
    eff = to_date(payload.get("effective_date"))
    if not eff:
        raise HTTPException(422, "effective_date is required")
    lock_scope(db, "settings", key)
    stored = ds_get(db, "settings", key)
    kept = [v for v in stored if str(v.get("effective_date")) != _settings_week(db, key, eff).isoformat()]
    if len(kept) == len(stored):
        raise HTTPException(404, "No settings version on that date for this scope.")
    ds_put(db, "settings", key, kept)
    db.activity("deleted settings version", "settings", payload={"scope": key, "effective_date": _settings_week(db, key, eff).isoformat()})
    return {"status": "deleted", "effective_date": _settings_week(db, key, eff).isoformat(), "versions": len(kept)}


@router.post("/api/forecast/settings/supply-preview")
def supply_preview(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Read-only preview for Settings: the tenure survival curve and the weekly leave /
    training shrinkage a set of (unsaved) supply settings would give, with the same
    functions the plan engine uses, plus validation problems and warnings."""
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        raise HTTPException(422, "settings must be an object")
    unknown = set(settings) - ALLOWED_SETTINGS
    if unknown:
        raise HTTPException(422, f"Unknown settings: {', '.join(sorted(unknown))[:300]}")
    errors = validate_supply_settings(settings) + validate_queue_settings(settings) + validate_general_settings(settings)
    ft = to_float(payload.get("ft_weekly_hours"), 40.0) or 40.0
    if not 1 <= ft <= 80:
        raise HTTPException(422, "ft_weekly_hours must be between 1 and 80")
    workdays = open_days(settings, "")     # the form sends the channel's own number
    year_of = to_date(payload.get("date")) or dt.date.today()
    if not dt.date(1900, 1, 1) <= year_of <= dt.date(2200, 12, 31):
        raise HTTPException(422, "date must be between 1900-01-01 and 2200-12-31")
    holidays: set[dt.date] = set()
    scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
    keys = _query_scope_key(str(scope.get("scope_type") or "global"), text(scope.get("location")) or None,
                            text(scope.get("business_area") or scope.get("ba")) or None,
                            text(scope.get("sub_business_area") or scope.get("sba")) or None,
                            text(scope.get("channel")) or None, text(scope.get("site")) or None)
    for k in keys:
        for h in ds_get(db, "holidays", k):
            d = to_date(h.get("date")) if isinstance(h, dict) else None
            if d:
                holidays.add(d)
    out: dict[str, Any] = {"errors": errors, "warnings": [], "tenure": None, "leave": None}
    if errors:
        return out
    bands = parse_bands(settings.get(TENURE_KEY))
    if bands:
        curve, f = [], 1.0
        for k in range(0, 105):
            b = band_for(bands, k) if k else None
            if k:
                f *= max(1.0 - (b.weekly_pct if b else 0.0) / 100.0, 0.0)
            curve.append({"week": k, "remaining_pct": round(f * 100.0, 3), "band": b.label if b else None,
                          "weekly_pct": round(b.weekly_pct, 4) if b else None})
        out["tenure"] = {"bands": [{"label": b.label, "weekly_pct": round(b.weekly_pct, 4),
                                    "annual_pct": round(b.weekly_pct * 52, 2)} for b in bands], "curve": curve}
    if calendar_configured(settings):
        shift = week_shifts(db)(scope.get("business_area") or scope.get("ba"))
        ly = leave_year({**settings}, year_of, workdays, holidays)
        weeks = []
        w = week_name(ly.start, shift) + dt.timedelta(days=shift)
        while w <= ly.end:
            days = [w + dt.timedelta(days=i) for i in range(7)]
            leave_days = sum(ly.daily.get(d, 0.0) for d in days)
            tr = training_hours(settings, w, workdays, holidays) / ft
            weeks.append({"week": w.isoformat(), "leave_pct": round(leave_days / len(workdays) * 100.0, 3),
                          "training_pct": round(tr * 100.0, 3),
                          "holidays": sum(1 for d in days if d in holidays)})
            w += dt.timedelta(weeks=1)
        out["leave"] = {"year_start": ly.start.isoformat(), "year_end": ly.end.isoformat(), "allowance_days": ly.allowance,
                        "placed_days": round(ly.placed, 2), "unplaced_days": round(ly.unplaced, 2), "weeks": weeks,
                        "public_holidays": len([d for d in holidays if ly.start <= d <= ly.end])}
        out["warnings"].extend(ly.warnings)
    return out


@router.get("/api/forecast/settings/tenure-suggestions")
def tenure_suggestions(ba: str | None = None, sba: str | None = None, channel: str | None = None, site: str | None = None,
                       pre_production_weeks: float | None = Query(None, ge=0, le=104),
                       db: Db = Depends(get_db, scope="function")) -> dict:
    """Suggested weekly leaving rates per tenure band (the planner confirms them).

    Leavers with a hire date and a leaving date come from the uploaded attrition
    history (raw leaver file) and plan rosters; the agents currently employed by
    tenure come from the plan rosters of this scope (read under the caller's RLS).
    rate = leavers in the band per week of history ÷ (agents in the band now + half the
    band's leavers).

    Tenure bands apply from the production start (losses in training and nesting are
    the throughput %), so people who left before reaching production are left out, and
    so are agents still in training or nesting. A row's production start is used when
    it has one; otherwise anyone whose tenure is within ``pre_production_weeks`` (default:
    4 training weeks + the scope's nesting weeks, 0 included) counts as pre-production."""
    today = dt.date.today()
    since = today - dt.timedelta(weeks=52)
    leavers: list[tuple[dt.date, dt.date]] = []
    active: list[dt.date] = []
    key, _ = _attr_scope({"ba": ba, "sba": sba, "channel": channel, "site": site})
    if pre_production_weeks is None:
        keys = settings_scope_keys("", ba or "", sba or "", channel or "", site or "")
        tw, nw = class_phase_defaults(make_settings_resolver(db, keys)(today))
        pre_production_weeks = float(tw + nw)      # Settings nesting, 0 included (RB12-8)
    pre = dt.timedelta(weeks=pre_production_weeks)
    skipped = {"leavers": 0, "active": 0}

    def in_production(hire: dt.date, when: dt.date, prod: dt.date | None) -> bool:
        return when >= prod if prod else when - hire > pre
    raw = ds_get(db, "attrition_raw", key)
    from_org_file = not raw
    if from_org_file:
        raw = ds_get(db, "attrition_raw", "global")  # guard: scope-filtered
    # Tenant-wide leaver files: only rows of business areas the caller can read, and of this BA.
    raw, _ = visible_rows(raw, access(db.principal), BA_FIELDS["attrition_raw"], mask=False)
    wanted = {"business_area": ba, "sub_business_area": sba, "site": site}
    channels = [v for c in plan_channels(channel) for v in channel_label_variants(c)]

    def person_id(row: dict) -> str:
        return str(pick(row, *ROSTER_KEYS) or "").strip().casefold()
    from_file: set[str] = set()
    for row in raw:
        # Data uploaded for a business area is used only for that business area (RB7-1): rows of
        # the organisation-wide file that name another business area, or none, are skipped. So are
        # rows naming another sub business area, channel or site than the one asked for.
        if ba and from_org_file and not row_in_scope(
                wanted, ba_of(row, BA_FIELDS["attrition_raw"])[0], pick(row, "sub business area") if sba else None,
                pick(row, "channel", "lob") if channel else None, pick(row, "site"), channels=channels):
            continue
        end = to_date(pick(row, "termination date", "terminate date", "resignation date", "term date", "termination_date"))
        hire = to_date(pick(row, "hire date", "hire_date", "date of joining", "doj", "joining date", "start date"))
        prod = to_date(pick(row, "production start", "production_start", "production date"))
        if end and hire and since <= end <= today and hire <= end:
            from_file.add(person_id(row))
            if in_production(hire, end, prod):
                leavers.append((hire, end))
            else:
                skipped["leavers"] += 1
    plans = list_plans(db, ba, sba, channel, None, site, "current") if ba else []
    for p in plans[:200]:
        emp = load_table(db, int(p["id"]), "emp")
        keys = plan_settings_keys(p)
        classify = role_rules.classifier_at(make_settings_resolver(db, keys), to_date(p.get("start_week")), today)
        for row in emp if isinstance(emp, list) else []:
            # Agents only, by the shared role rule (RB11-3: "manager" and "team lead" substrings).
            if not isinstance(row, dict) or classify(pick(row, "role", "position", "job_role")) not in (role_rules.AGENT, role_rules.SME):
                continue
            hire = to_date(pick(row, "hire_date", "date_of_joining", "doj", "training_start", "production_start"))
            end = to_date(pick(row, "terminate_date", "termination_date"))
            prod = to_date(pick(row, "production_start"))
            if not hire:
                continue
            if end and end <= today:
                who = person_id(row)      # one leaving, whether the file or the roster (or both) has it
                if end >= since and hire <= end and not (who and who in from_file):
                    if in_production(hire, end, prod):
                        leavers.append((hire, end))
                    else:
                        skipped["leavers"] += 1
            elif in_production(hire, today, prod):
                active.append(hire)
            else:
                skipped["active"] += 1
    weeks = 52.0
    if leavers:
        weeks = max(min((today - min(e for _, e in leavers)).days / 7.0, 52.0), 1.0)
    bands = [{"from_months": b["from_months"], "to_months": b["to_months"]} for b in DEFAULT_TENURE_BANDS]
    rows = suggest_band_rates(bands, leavers, active, weeks)
    note = None
    if not leavers or not active:
        note = ("Not enough history: suggestions need leavers with hire and leaving dates (attrition upload or plan "
                "rosters) and current agents with hire dates in plan rosters.")
    return {"bands": rows, "leavers": len(leavers), "active": len(active), "weeks_of_history": round(weeks, 1), "note": note,
            "pre_production_weeks": round(pre_production_weeks, 1), "left_before_production": skipped["leavers"],
            "still_in_training_or_nesting": skipped["active"]}


@router.get("/api/forecast/settings/desk-suggestion")
def desk_suggestion(ba: str = Query(..., min_length=1), sba: str = Query(..., min_length=1), channel: str = Query(..., min_length=1),
                    site: str = "", home_pct: float = Query(0, ge=0, le=95), spare_pct: float = Query(5, ge=0, le=100),
                    db: Db = Depends(get_db, scope="function")) -> dict:
    """People per desk of a team, worked out from its shift schedule (spec 0012). Counts only, no
    names; nothing is saved: the planner decides."""
    team = {"business_area": ba, "sub_business_area": sba, "channel": channel, "site": site}
    with heavy_read():          # fair across tenants; no pooled connection held while it decodes (RA12-6)
        stored = ds_get(db, "roster_long", "global")  # guard: scope-filtered
        acc = access_for(db)
        db.release()
        rows, _ = visible_rows(schedule_rows_for(team, stored), acc, ROSTER_BA_FIELDS, mask=False)
        return desks.suggest(rows, home_pct, spare_pct)


@router.get("/api/forecast/holidays")
def get_holidays(scope_type: str = "global", location: str | None = None, ba: str | None = None, sba: str | None = None,
                 channel: str | None = None, site: str | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    keys = _query_scope_key(scope_type, location, ba, sba, channel, site)
    # Rows saved before the closed/open flag existed are closed (review RB-11).
    rows = [{**h, "closed": holiday_closed(h)} for h in ds_get(db, "holidays", keys[-1]) if isinstance(h, dict)]
    return {"status": "ok", "rows": rows}


HOLIDAY_OPEN = ("open", "opened", "working", "worked")
HOLIDAY_CLOSED = ("closed", "close", "shut")


def _holiday_problems(rows: list[dict]) -> list[str]:
    """Rows the holiday reader would misread (RC12-8, decision): a date it cannot read was
    dropped without a word, and a status it does not know ("Opne", "working day", "Partially
    open") was taken as Closed. A blank status is still Closed, as documented."""
    out = []
    for n, r in enumerate(rows, start=2):           # spreadsheet row numbers: the header is row 1
        raw_date = pick(r, "date", "holiday_date")
        if str(raw_date or "").strip() and not to_date(raw_date):
            out.append(f"row {n}: date \"{str(raw_date)[:40]}\" is not a date (use yyyy-mm-dd)")
        status = str(pick(r, "status", "centre", "center", "centre_status") or "").strip()
        if status and status.lower() not in HOLIDAY_OPEN + HOLIDAY_CLOSED:
            out.append(f"row {n}: status \"{status[:40]}\" is not Open or Closed")
    return out


def _holiday_closed_flag(r: dict) -> bool:
    """Closed (the default) or open, from a 'closed' / 'open' / 'status' column:
    closed = true/yes/1/closed; open = 'open' status or closed = false/no/0. Anything else
    (or no column) is closed: staff are paid but unavailable and demand moves off the day."""
    status = str(pick(r, "status", "centre", "center", "centre_status") or "").strip().lower()
    if status in HOLIDAY_OPEN:
        return False
    if status in HOLIDAY_CLOSED:
        return True
    c = pick(r, "closed", "is_closed")
    if c is not None:
        return not (c is False or str(c).strip().lower() in ("false", "no", "n", "0", "open"))
    o = pick(r, "open", "is_open")
    if o is not None:
        return not (o is True or str(o).strip().lower() in ("true", "yes", "y", "1", "open"))
    return True


@router.post("/api/forecast/holidays")
def save_holidays(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    key = _scope_from_payload(payload.get("scope") or {})
    rows = []
    # One date order for the whole file (RB11-10: a US "07/04/2030" was saved as 7 April).
    source = _localized(as_rows(payload.get("rows"), 5000), db)
    problems = _holiday_problems(source)
    if problems:
        more = f" (and {len(problems) - 10} more)" if len(problems) > 10 else ""
        raise HTTPException(422, "Nothing was saved. Fix these rows and upload again: " + "; ".join(problems[:10]) + more + ".")
    for r in source:
        d = to_date(pick(r, "date", "holiday_date"))
        if d:
            rows.append({"date": d.isoformat(), "name": text(pick(r, "name", "holiday", "holiday_name"), 200),
                         "closed": _holiday_closed_flag(r)})
    _refuse_empty_replace(db, "holidays", key, rows, payload)
    ds_put(db, "holidays", key, rows)
    db.activity("updated holidays", "settings", payload={"scope": key, "rows": len(rows)})
    return {"status": "saved", "rows": rows}


# ---------------------------------------------------------------------------
# Volume / AHT uploads
# ---------------------------------------------------------------------------

@router.post("/api/uploads/timeseries")
def save_timeseries(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    kind = str(payload.get("kind") or "")
    raw_scope = str(payload.get("scope_key") or "global")[:600]
    parts = [p.strip() for p in raw_scope.split("|")]
    if len(parts) >= 4 and not parts[-1]:
        parts = parts[:3]
    key = "|".join(parts) or "global"
    mode = str(payload.get("mode") or "append").lower()
    if kind not in domain.TS_KINDS:
        raise HTTPException(422, f"Unknown upload kind '{kind[:40]}'")
    if key != "global" and not (3 <= len(parts) <= 4 and parts[0] and parts[2]):
        raise HTTPException(422, "scope_key must be business area | sub business area | channel | site: "
                                 "no plan reads any other key.")
    raw = as_rows(payload.get("rows"))
    if not raw:
        _refuse_empty_replace(db, f"ts_{kind}", key, raw, payload)
    lock_scope(db, f"ts_{kind}", key)
    gate = dq.start(db, f"ts_{kind}", key, raw) if raw else None
    # The clock change's repeated hour (the only repeat the gate lets through) is one slot (RB11-2).
    rows = domain.sum_repeated_intervals(domain.normalize_timeseries(kind, raw)) if raw else []
    if gate and mode == "append":
        gate.issues += dq.covered_issues(rows, ds_get(db, f"ts_{kind}", key))
    # Outliers are judged against everything already saved for this scope, even on replace.
    history = domain.merge_timeseries(ds_get(db, f"ts_{kind}", key), rows)
    merged = history if mode == "append" else domain.merge_timeseries([], rows)
    quality = gate.finish(rows, history) if gate else None
    ds_put(db, f"ts_{kind}", key, merged, {"mode": mode})
    db.activity(f"uploaded {kind.replace('_', ' ')}", "timeseries", payload={"scope": key, "rows": len(rows)})
    return {"status": "saved", "rows": len(rows), "total": len(merged), "scope_key": key, "data_quality": quality}


@router.post("/api/uploads/timeseries/preview")
def preview_timeseries(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """Planners only, like the upload it previews (RA10-2: viewers never save uploads)."""
    raw = _localized(as_rows(payload.get("rows")), db)
    dq._handling_times(dq.spec_for("ts_forecast"), raw)      # "05:30" and "AHT (min)" as the save reads them (B17-V3)
    ba = str(payload.get("scope_key") or "").split("|")[0]
    shift = week_shifts(db)(ba)
    dq.name_weeks(raw, lambda _r: shift)
    rows = domain.normalize_timeseries(str(payload.get("kind") or ""), raw)
    return {"rows": rows[:200], "count": len(rows)}


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

@router.get("/api/forecast/budget")
def get_budget(ba: str | None = None, subba: str | None = None, channel: str | None = None, site: str | None = None,
               db: Db = Depends(get_db, scope="function")) -> dict:
    # Site is optional on save, so it must be optional on read as well.
    if not (ba and subba and channel):
        return {"rows": []}
    return {"rows": ds_get(db, "budget", scope_key(ba, subba, channel, site))}


@router.post("/api/forecast/budget")
def save_budget(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    scope = payload.get("scope") or {}
    if not isinstance(scope, dict):
        raise HTTPException(422, "scope must be an object")
    ba, sba, ch, site = (text(scope.get(k)) for k in ("business_area", "sub_business_area", "channel", "site"))
    if not (ba and sba and ch):
        raise HTTPException(422, "business area, sub business area and channel are required")
    key = scope_key(ba, sba, ch, site)
    raw = as_rows(payload.get("rows"), 20000)
    lock_scope(db, "budget", key)
    gate = dq.start(db, "budget", key, raw) if raw else None
    rows = domain.normalize_budget(raw)
    # Only an asked-for replace deletes the weeks the file does not name.
    replace = str(payload.get("mode") or "").lower() == "replace"
    if replace:
        _refuse_empty_replace(db, "budget", key, rows, payload)
    merged = rows if replace else domain.merge_rows(ds_get(db, "budget", key), rows, ("week",))
    quality = gate.finish(rows, merged) if gate else None
    ds_put(db, "budget", key, merged)
    db.activity("replaced budget" if replace else "updated budget", "budget", payload={"scope": key, "rows": len(rows)})
    return {"status": "saved", "rows": len(rows), "data_quality": quality}


# ---------------------------------------------------------------------------
# Headcount hierarchy (drives the BA / SBA / channel / site pickers)
# ---------------------------------------------------------------------------

@router.get("/api/forecast/headcount")
def get_headcount(rows: int = Query(50, ge=1, le=500), db: Db = Depends(get_db, scope="function")) -> dict:
    # Tenant-wide file: other business areas' rows are left out, personal details
    # blanked for people without planner rights in the row's business area.
    with heavy_read():          # fair across tenants; no pooled connection held while it decodes (RA12-6)
        stored = ds_get(db, "headcount", "global")
        acc = access_for(db)
        db.release()
        visible, hidden = visible_rows(stored, acc, HEADCOUNT_BA_FIELDS)
    return {"status": "ok", "rows": visible[:rows], "total": len(visible), "pii_hidden": hidden}


@router.post("/api/forecast/headcount")
def save_headcount(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    # One spelling for the columns read by name (RA11-4: "Business area" made every row untagged).
    rows = canonical_columns(as_rows(payload.get("rows")), HEADCOUNT_HEADERS)
    mode = "append" if str(payload.get("mode") or "").lower() == "append" else "replace"
    lock_scope(db, "headcount", "global")
    combined = rows
    if mode == "append":
        with heavy_read():      # the whole file, decoded in the fair read lane (RA12-6)
            combined = domain.merge_headcount(ds_get(db, "headcount", "global"), rows)
    if len(combined) > MAX_ROWS:
        raise HTTPException(413, f"The headcount file would have too many rows (max {MAX_ROWS:,}).")
    _refuse_empty_replace(db, "headcount", "global", combined, payload)
    if rows:
        dq.start(db, "headcount", "global", rows).finish(rows, combined)
    ds_put(db, "headcount", "global", combined)
    ds_put(db, "hierarchy", "global", domain.hierarchy_from_headcount(combined))
    db.activity("uploaded headcount", "headcount", payload={"rows": len(rows), "scope": "global"})
    return {"status": "saved", "rows": rows[:50], "saved": {"rows": len(rows)}, "data_quality": db.dq_last}


@router.get("/api/forecast/headcount/template")
def headcount_template(rows: int = Query(5, ge=1, le=50), _db: Db = Depends(get_db, scope="function")) -> dict:
    return {"rows": domain.headcount_template(rows)}


HEADCOUNT_BA_FIELDS = BA_FIELDS["headcount"]
# How the hierarchy columns are spelled when stored (any spelling is read the same way).
HEADCOUNT_HEADERS = ("Journey", "Level 3", "Business Area")


def _hierarchy(db: Db) -> list[dict]:
    rows, _ = visible_rows(ds_get(db, "hierarchy", "global"), access(db.principal), BA_FIELDS["hierarchy"], mask=False)
    # Plans the caller can see also contribute their scopes.
    for p in db.all("SELECT business_area, sub_business_area, channel, location, site FROM app.plans WHERE deleted_at IS NULL"):
        for ch in [c.strip() for c in (p["channel"] or "").split(",") if c.strip()] or [""]:
            rows.append({"ba": p["business_area"], "sba": p["sub_business_area"], "channel": ch,
                         "location": p["location"], "site": p["site"]})
    return rows


@router.get("/api/forecast/headcount/options")
def headcount_options(ba: str | None = None, sba: str | None = None, location: str | None = None,
                      db: Db = Depends(get_db, scope="function"), all_sites: bool = False) -> dict:
    h = _hierarchy(db)
    in_ba = [r for r in h if not ba or same_name(r["ba"], ba)]
    in_sba = [r for r in in_ba if not sba or same_name(r["sba"], sba)]
    in_loc = [r for r in in_ba if not location or same_name(r["location"], location)]

    def uniq(rows: list[dict], k: str) -> list[str]:
        """One entry per name (case and spaces ignored, RC7-5): the most used spelling, so the
        pickers never offer "Retail" and "retail" as two scopes."""
        counts: dict[str, dict[str, int]] = {}
        for r in rows:
            v = " ".join(str(r.get(k) or "").split())
            if v:
                counts.setdefault(name_key(v), {}).setdefault(v, 0)
                counts[name_key(v)][v] += 1
        return sorted((max(c.items(), key=lambda kv: (kv[1], kv[0]))[0] for c in counts.values()), key=str.casefold)
    channels = uniq(in_sba, "channel") or ["Voice", "Back Office", "Chat", "Outbound", "Blended", "MessageUs"]
    return {
        # The caller's own areas too, even with no headcount or plans yet (spec 0006); a spelling
        # already in use wins.
        "business_areas": uniq([*h, *({"ba": b} for b in planner_areas(db.principal) if not any(same_name(r["ba"], b) for r in h))], "ba"),
        "sub_business_areas": uniq(in_ba, "sba") if ba else [],
        "locations": uniq(in_ba, "location"),
        "sites": uniq(in_loc, "site") if ba or all_sites else [],
        "channels": channels,
    }


@router.get("/api/forecast/settings/critical-team-options")
def critical_team_options(ba: str | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    opts = sorted({f"{r['ba']}|{r['sba']}|{r['channel']}" for r in _hierarchy(db)
                   if r.get("ba") and (not ba or same_name(r["ba"], ba))})
    return {"options": opts[:500]}


# ---------------------------------------------------------------------------
# Schedule roster
# ---------------------------------------------------------------------------

ROSTER_BA_FIELDS = BA_FIELDS["roster_wide"]


@router.get("/api/forecast/roster")
def get_roster(rows: int = Query(50, ge=1, le=500), db: Db = Depends(get_db, scope="function")) -> dict:
    """The first ``rows`` rows of the saved shift schedule the caller may see, and how many
    there are. Not the long form (RA11-9: up to 500,000 person-day rows, ~0.5 GB per request
    for any viewer); the calculation reads that itself."""
    with heavy_read():          # fair across tenants; no pooled connection held while it decodes (RA12-6)
        stored = ds_get(db, "roster_wide", "global")
        acc = access_for(db)
        db.release()
        wide, hidden = visible_rows(stored, acc, ROSTER_BA_FIELDS)
    return {"wide": wide[:rows], "total": len(wide), "pii_hidden": hidden}


@router.post("/api/forecast/roster")
def save_roster(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    wide = canonical_columns(as_rows(payload.get("wide"), 20000), domain.ROSTER_ID_COLS)
    # The cap holds whether the long form is sent or built here (review on #108); checked first,
    # before any heavier work.
    if len(as_rows(payload.get("long"))) > MAX_ROSTER_LONG_ROWS or domain.roster_long_count(wide) > MAX_ROSTER_LONG_ROWS:
        raise HTTPException(413, f"This roster makes more than {MAX_ROSTER_LONG_ROWS:,} person-day rows. "
                                 "Split it by site or business area and upload each part.")
    lock_scope(db, "roster_wide", "global")
    append = str(payload.get("mode") or "").lower() == "append"
    if not append:
        _refuse_empty_replace(db, "roster_wide", "global", wide, payload)
    # The gate reads the file's dates (values AND the day-column headers) in one order BEFORE
    # the long form is built from them (RB11-10: a US schedule's 01/02..01/12 landed on the 1st
    # of February to December).
    gate = dq.start(db, "roster_wide", "global", wide) if wide else None
    combined = wide
    if append:
        with heavy_read():      # the whole schedule, decoded in the fair read lane (RA12-6)
            combined = domain.merge_roster(ds_get(db, "roster_wide", "global"), wide)
    if append and domain.roster_long_count(combined) > MAX_ROSTER_LONG_ROWS:
        raise HTTPException(413, f"With this file the schedule would have more than {MAX_ROSTER_LONG_ROWS:,} person-day rows. "
                                 "Choose Replace to start again from this file.")
    # Always from the checked schedule: a long form sent by the browser skipped every check, and
    # the two stored copies could disagree (review on #123).
    long = domain.roster_wide_to_long(combined)
    if gate:
        gate.finish(wide, combined)
    ds_put(db, "roster_wide", "global", combined)
    ds_put(db, "roster_long", "global", long)
    db.activity("saved roster", "roster", payload={"wide": len(combined), "long": len(long), "scope": "global"})
    return {"status": "saved", "counts": {"wide": len(combined), "long": len(long)}, "data_quality": db.dq_last}


# The long form of a saved roster is stored whole; above this it is refused (RA9-7: one body
# under every intake bound expanded to 1.3 M rows and ~1.8 GB). About 5,500 people x 90 days.
MAX_ROSTER_LONG_ROWS = 500_000
ROSTER_PREVIEW_ROWS = 200


@router.post("/api/forecast/roster/normalize")
def normalize_roster(payload: dict = Body(...), _db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """A preview of the long form (planners: it previews their save). Only the first rows are
    built and returned, with the total count (RA9-7: any viewer could make the API build and
    send the whole expansion)."""
    wide = _localized(as_rows(payload.get("rows"), 20000), _db, headers=True)
    return {"rows": domain.roster_wide_to_long(wide, ROSTER_PREVIEW_ROWS), "count": domain.roster_long_count(wide)}


@router.get("/api/forecast/roster/template")
def roster_template(start: str = Query(...), end: str = Query(...), sample: bool = False, _db: Db = Depends(get_db, scope="function")) -> dict:
    s, e = to_date(start), to_date(end)
    if not s or not e:
        raise HTTPException(422, "start and end must be dates")
    return {"rows": domain.roster_template(s, e, sample)}


# ---------------------------------------------------------------------------
# New hire (org-level class register)
# ---------------------------------------------------------------------------

def _class_nesting(db: Db):
    """Settings nesting weeks for an organisation-wide class without its own: the
    organisation's Settings at its training start (a class names no sub business area or
    channel, and Settings has no scope for a business area alone)."""
    settings_at = make_settings_resolver(db, ["global"])

    def nesting_for(row: dict) -> float | None:
        start = to_date(row.get("training_start"))
        return class_phase_defaults(settings_at(start))[1] if start else None
    return nesting_for


def save_new_hires(payload: dict, db: Db) -> dict:
    """Replace the class register (feeds and API pushes; no page or route saves it)."""
    raw = as_rows(payload.get("rows"), 20000)
    lock_scope(db, "new_hire", "global")
    gate = dq.start(db, "new_hire", "global", raw) if raw else None
    rows = domain.normalize_new_hire(raw, nesting_for=_class_nesting(db), stored=ds_get(db, "new_hire", "global"))
    _refuse_empty_replace(db, "new_hire", "global", rows, payload)
    quality = gate.finish(rows) if gate else None
    ds_put(db, "new_hire", "global", rows)
    db.activity("saved new hire classes", "newhire", payload={"rows": len(rows), "scope": "global"})
    return {"status": "saved", "rows": len(rows), "data_quality": quality}


def append_new_hires(payload: dict, db: Db) -> dict:
    """Add or update classes by reference (feeds and API pushes in append mode)."""
    raw = as_rows(payload.get("rows"), 20000)
    lock_scope(db, "new_hire", "global")
    gate = dq.start(db, "new_hire", "global", raw) if raw else None
    new = domain.normalize_new_hire(raw, nesting_for=_class_nesting(db), stored=ds_get(db, "new_hire", "global"))
    merged = domain.merge_rows(ds_get(db, "new_hire", "global"), new, ("class_reference",))
    quality = gate.finish(new, merged) if gate else None
    ds_put(db, "new_hire", "global", merged)
    db.activity("added new hire classes", "newhire", payload={"rows": len(new), "scope": "global"})
    return {"rows": merged, "data_quality": quality}


# ---------------------------------------------------------------------------
# Shrinkage
# ---------------------------------------------------------------------------

@router.get("/api/forecast/shrinkage")
def get_shrinkage(plan_id: int | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    """The weekly rows the caller may read; with ``plan_id``, only those that plan uses."""
    plan = get_plan(db, plan_id) if plan_id is not None else None  # 404 unless the caller can read the plan
    rows, _ = visible_rows(ds_get(db, "shrinkage_weekly", "global"), access(db.principal), BA_FIELDS["shrinkage_weekly"], mask=False)
    # Normalised again: an overall % saved under an earlier rule reads as the plans use it.
    return {"rows": domain.normalize_shrink_weekly(
        shrinkage_rows_for(plan, plan_channels(plan.get("channel")), rows) if plan else rows)}


@router.post("/api/forecast/shrinkage")
def save_shrinkage(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    raw = as_rows(payload.get("rows"), 50000)
    lock_scope(db, "shrinkage_weekly", "global")
    # The Weekly table sends every row back: older rows naming no business area pass unchanged
    # (RC12-4); new or edited ones need theirs.
    stored = ds_get(db, "shrinkage_weekly", "global")
    gate = dq.start(db, "shrinkage_weekly", "global", raw, kept=stored) if raw else None
    rows = domain.normalize_shrink_weekly(raw)
    mode = "append" if str(payload.get("mode") or "").lower() == "append" else "replace"
    combined = domain.replace_shrink_weeks(stored, rows) if mode == "append" else rows
    _refuse_empty_replace(db, "shrinkage_weekly", "global", combined, payload)
    quality = gate.finish(rows, combined) if gate else None
    ds_put(db, "shrinkage_weekly", "global", combined)
    db.activity("uploaded shrinkage", "shrinkage", payload={"rows": len(rows), "scope": "global"})
    return {"status": "saved", "rows": combined, "count": len(rows), "data_quality": quality}


@router.get("/api/forecast/shrinkage/template")
def shrinkage_template(kind: str = "voice", db: Db = Depends(get_db, scope="function")) -> dict:
    # The template names the caller's first business area (decision after round 12; RC12-4:
    # a blank one failed the business-area rule on upload), else a fixed example.
    return {"rows": domain.shrinkage_template(kind.strip().lower(), _example_business_area(db))}


def _example_business_area(db: Db) -> str:
    names = sorted({r.partition("@")[2].strip() for r in db.principal.roles if "@" in r} - {"", "*"}, key=str.casefold)
    return names[0] if names else "Retail"


@router.post("/api/forecast/shrinkage/raw")
def shrinkage_raw(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    kind = str(payload.get("kind") or "voice").strip().lower()
    mode = "append" if str(payload.get("mode") or "").lower() == "append" else "replace"
    # Dates read in the file's one order before the weekly rows are derived (RB11-10).
    raw_rows = _localized(as_rows(payload.get("rows")), db)
    # The business-area rule on the file as uploaded, in the preview too (RC12-4).
    ba_check = dq.raw_business_area_check("shrinkage_raw", "global", raw_rows)
    if ba_check and payload.get("save"):
        raise dq.DQBlocked(ba_check)
    result = domain.shrinkage_from_raw(kind, raw_rows, week_shifts(db))
    new_rows = domain.normalize_shrink_weekly(result["weekly"])
    if payload.get("save"):
        lock_scope(db, "shrinkage_weekly", "global")
    existing = ds_get(db, "shrinkage_weekly", "global")
    if mode == "append":
        combined = domain.merge_shrink_weekly(existing, result["weekly"])
    else:
        # Replace only the weeks/scopes this upload covers (same channel), so a
        # Voice upload never removes Back Office shrinkage and vice versa.
        combined = domain.replace_shrink_weeks(existing, new_rows)
    if payload.get("save"):
        if not db.principal.has_at_least(ROLE_PLANNER):
            raise HTTPException(403, "Insufficient permissions")
        if new_rows:
            dq.start(db, "shrinkage_weekly", "global", new_rows).finish(new_rows, combined)
        ds_put(db, "shrinkage_weekly", "global", combined)
        db.activity("uploaded shrinkage", "shrinkage", payload={"rows": len(result["raw"]), "kind": kind, "scope": "global"})
    # The merged view includes stored rows of every business area: return only the
    # ones the caller may read (RA-8), as GET /api/forecast/shrinkage does.
    combined = visible_rows(combined, access(db.principal), BA_FIELDS["shrinkage_weekly"], mask=False)[0]
    return {**result, "combined": combined, "data_quality": ba_check or db.dq_last}


# ---------------------------------------------------------------------------
# Attrition
# ---------------------------------------------------------------------------

def _attr_scope(payload_scope: Any) -> tuple[str, dict | None]:
    if isinstance(payload_scope, dict):
        ba = text(payload_scope.get("business_area") or payload_scope.get("ba"))
        sba = text(payload_scope.get("sub_business_area") or payload_scope.get("sba"))
        ch, site = text(payload_scope.get("channel")), text(payload_scope.get("site"))
        if any((ba, sba, ch, site)):
            if not ba:
                # A sub-area, channel or site with no business area made a key no rule treated
                # as organisation-wide or as any area's (review RA12-5; decision: refuse).
                raise HTTPException(422, "Attrition for a sub business area, channel or site needs its business area too.")
            return scope_key(ba, sba, ch, site), {"business_area": ba, "sub_business_area": sba, "channel": ch, "site": site}
    return "global", None


def _attrition_rows(db: Db, key: str) -> list[dict]:
    rows = ds_get(db, "attrition_weekly", key)
    if not is_org_wide_key(key):
        return rows  # business-area keyed: RLS already decided
    return visible_rows(rows, access(db.principal), BA_FIELDS["attrition_weekly"], mask=False)[0]


@router.get("/api/forecast/attrition")
def get_attrition(ba: str | None = None, sba: str | None = None, channel: str | None = None, site: str | None = None,
                  plan_id: int | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    """The rows saved for exactly this scope; with ``plan_id``, the ones that plan uses instead."""
    if plan_id is not None:
        return {"rows": attrition_rows_for(db, get_plan(db, plan_id))}  # 404 unless the caller can read the plan
    key, _ = _attr_scope({"ba": ba, "sba": sba, "channel": channel, "site": site})
    return {"rows": _attrition_rows(db, key)}


@router.get("/api/forecast/attrition/forecast")
def attrition_forecast(ba: str | None = None, sba: str | None = None, channel: str | None = None, site: str | None = None,
                       horizon: int = Query(12, ge=1, le=104), db: Db = Depends(get_db, scope="function")) -> dict:
    key, _ = _attr_scope({"ba": ba, "sba": sba, "channel": channel, "site": site})
    return domain.project_attrition(domain.normalize_attrition_weekly(_attrition_rows(db, key)), horizon)


@router.post("/api/forecast/attrition")
def save_attrition(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    key, _scope = _attr_scope(payload.get("scope"))
    raw = as_rows(payload.get("rows"), 20000)
    lock_scope(db, "attrition_weekly", key)
    gate = dq.start(db, "attrition_weekly", key, raw) if raw else None
    rows = domain.normalize_attrition_weekly(raw)
    # Weeks the file does not name are always kept; only an empty save with allow_empty clears.
    combined = domain.replace_attrition_weeks(ds_get(db, "attrition_weekly", key), rows) if rows else []
    _refuse_empty_replace(db, "attrition_weekly", key, combined, payload)
    quality = gate.finish(rows, combined) if gate else None
    ds_put(db, "attrition_weekly", key, combined)
    db.activity("uploaded attrition", "attrition", payload={"rows": len(rows), "scope": key})
    return {"status": "saved", "rows": combined, "count": len(rows), "data_quality": quality}


@router.post("/api/forecast/attrition/raw")
def attrition_raw(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    key, scope = _attr_scope(payload.get("scope"))
    acc = access(db.principal)
    if scope and scope.get("business_area") and not acc.can_read_ba(scope["business_area"]):
        raise HTTPException(403, f"You have no access to business area '{scope['business_area']}'.")
    # Dates read in the file's one order before leavers are booked into weeks (RB11-10).
    raw = _localized(as_rows(payload.get("rows")), db)
    sent_rows = len(raw)
    # An organisation-wide leaver file names each row's business area, checked on the file as
    # uploaded, in the preview too (RC12-4).
    ba_check = dq.raw_business_area_check("attrition_raw", key, raw)
    if ba_check and payload.get("save"):
        raise dq.DQBlocked(ba_check)
    # Active headcount comes from the tenant-wide roster: only rows of business
    # areas the caller may read count (RA-8).
    shift_of = week_shifts(db)
    with heavy_read():          # the whole schedule, decoded in the fair read lane (RA12-6)
        stored = ds_get(db, "roster_wide", "global")
        db.release()            # no pooled connection held while it decodes (review on #137)
        roster = visible_rows(stored, acc, ROSTER_BA_FIELDS, mask=False)[0]
        weekly = domain.attrition_from_raw(raw, roster, scope, shift_of)
    combined = weekly
    if payload.get("save"):
        if not db.principal.has_at_least(ROLE_PLANNER):
            raise HTTPException(403, "Insufficient permissions")
        lock_scope(db, "attrition_weekly", key)
        combined = domain.replace_attrition_weeks(ds_get(db, "attrition_weekly", key), weekly) if weekly else []
        # A file whose leaving-date column is not recognised gives no weekly rows.
        _refuse_empty_replace(db, "attrition_weekly", key, combined, payload)
        if weekly:
            dq.start(db, "attrition_weekly", key, weekly).finish(weekly, combined)
        if weekly:
            # As in the weekly rows, a week and business area in the new file replaces the stored one.
            ba = (scope or {}).get("business_area") or ""

            def booked(r: dict) -> tuple[str, str] | None:
                at = domain.leaver_week(r, ba, shift_of)
                return (at[0], name_key(at[1])) if at else None
            sent = {(r["week"], name_key(r["program"])) for r in weekly}
            raw = [r for r in ds_get(db, "attrition_raw", key) if booked(r) not in sent] + raw
        ds_put(db, "attrition_raw", key, raw)
        ds_put(db, "attrition_weekly", key, combined)
        db.activity("uploaded attrition", "attrition", payload={"rows": sent_rows, "scope": key})
    return {"weekly": weekly, "combined": combined, "data_quality": ba_check or db.dq_last}


# ---------------------------------------------------------------------------
# FTE demand (shared by the forecasting team)
# ---------------------------------------------------------------------------

def _demand_key(ba: str, sba: str, channel: str, site: str = "") -> str:
    if not (ba and sba and channel):
        raise HTTPException(422, "business area, sub business area and channel are required")
    return scope_key(ba, sba, canon_channel(channel), site)


def _default_shrink(payload: dict) -> float | None:
    """The default shrinkage sent with a demand file, as a share (30 and 0.3 are both 30%)."""
    v = payload.get("default_shrinkage_pct")
    try:
        share = None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        raise HTTPException(422, "default_shrinkage_pct must be a number") from None
    return share / 100.0 if share is not None and share > 1 else share


@router.get("/api/demand")
def list_demand(db: Db = Depends(get_db, scope="function")) -> dict:
    out = []
    for r in ds_scopes(db, "fte_demand"):
        rows = r["rows"] if isinstance(r["rows"], list) else []
        dates = sorted(x.get("date") for x in rows if x.get("date"))
        out.append({"scope_key": r["scope_key"], "rows": len(rows), "grain": (r["meta"] or {}).get("grain"),
                    "start": dates[0] if dates else None, "end": dates[-1] if dates else None,
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None})
    return {"scopes": out}


@router.get("/api/demand/rows")
def get_demand(ba: str, sba: str, channel: str, site: str = "", db: Db = Depends(get_db, scope="function")) -> dict:
    key = _demand_key(ba, sba, channel, site)
    meta = ds_meta(db, "fte_demand", key)
    return {"scope_key": key, "rows": ds_get(db, "fte_demand", key), "grain": ((meta or {}).get("meta") or {}).get("grain")}


@router.post("/api/demand")
def save_demand(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    scope = payload.get("scope") or {}
    if not isinstance(scope, dict):
        raise HTTPException(422, "scope must be an object")
    ba, sba, ch, site = (text(scope.get(k)) for k in ("business_area", "sub_business_area", "channel", "site"))
    key = _demand_key(ba, sba, ch, site)
    default_shrink = _default_shrink(payload)
    raw = as_rows(payload.get("rows"))
    lock_scope(db, "fte_demand", key)
    gate = dq.start(db, "fte_demand", key, raw)
    rows, grain = domain.normalize_demand(raw, ch, default_shrink)
    mode = "append" if str(payload.get("mode") or "").lower() == "append" else "replace"
    saved = ds_get(db, "fte_demand", key)
    existing = saved if mode == "append" else []
    old_grain = existing[0].get("_grain") if existing else None  # guard: one upload (one scope, one grain)
    if old_grain not in (None, grain):
        raise HTTPException(409, f"Existing demand for this scope is {old_grain}-level; replace it instead of appending {grain}-level rows")
    merged = domain.merge_rows(existing, rows, ("date", "interval"))
    same_grain = [r for r in saved if r.get("_grain") == grain]
    quality = gate.finish(rows, domain.merge_rows(same_grain, rows, ("date", "interval")))
    ds_put(db, "fte_demand", key, merged, {"grain": grain, "channel": canon_channel(ch)})
    db.activity(f"uploaded FTE demand ({grain})", "demand", payload={"scope": key, "rows": len(rows)})
    return {"status": "saved", "scope_key": key, "grain": grain, "rows": merged, "count": len(rows), "data_quality": quality}


@router.post("/api/demand/preview")
def preview_demand(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    scope = payload.get("scope") or {}
    if not isinstance(scope, dict):
        raise HTTPException(422, "scope must be an object")
    ch = text(scope.get("channel")) or "Voice"
    default_shrink = _default_shrink(payload)
    raw = _localized(as_rows(payload.get("rows")), db)
    shift = week_shifts(db)(text(scope.get("business_area")))
    dq.name_weeks(raw, lambda _r: shift, detect=True)
    rows, grain = domain.normalize_demand(raw, ch, default_shrink)
    return {"rows": rows[:5000], "grain": grain, "count": len(rows)}


@router.get("/api/demand/template")
def demand_template(grain: str = "week", channel: str = "Voice", _db: Db = Depends(get_db, scope="function")) -> dict:
    if grain not in ("interval", "day", "week", "month"):
        raise HTTPException(422, "grain must be interval, day, week or month")
    if grain == "interval" and canon_channel(channel) == "Back Office":
        raise HTTPException(422, "Back office demand is not provided at interval level")
    return {"rows": domain.demand_template(grain, dt.date.today())}


# ---------------------------------------------------------------------------
# Spreadsheet parsing (every page that takes an .xlsx file reads it here)
# ---------------------------------------------------------------------------

@router.post("/api/forecast/ingest/original")
async def ingest_original(request: Request, file: UploadFile, _principal: Principal = Depends(active_viewer)) -> dict:
    """Parse an uploaded spreadsheet into rows. The body is capped by the ASGI middleware
    (MAX_UPLOAD_BYTES) before anything is spooled, the caller is checked with a short
    database transaction that is released before parsing (no pooled connection is held
    while a large file is parsed), and the CPU-bound parse runs in a worker thread so
    other requests are not blocked (round-3 review RA-6/RA-7)."""
    name = (file.filename or "").lower()
    if not name.endswith((".xlsx", ".csv")):
        raise HTTPException(415, "Only .xlsx and .csv files are accepted")
    limit = request.app.state.settings.max_upload_bytes
    data = bytearray()
    while chunk := await file.read(64 * 1024):
        data += chunk
        if len(data) > limit:
            raise HTTPException(413, "File too large")
    from ..fileparse import parse_upload

    # One file at a time per person (review RA5-7): parsing is memory- and CPU-heavy.
    who = f"{_principal.tenant_key}|{_principal.issuer}|{_principal.subject}"
    rows = await run_in_threadpool(parse_upload, who, bytes(data), "csv" if name.endswith(".csv") else "xlsx")
    return {"rows": rows}
