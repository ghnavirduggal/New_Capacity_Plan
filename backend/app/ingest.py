"""Machine ingestion (push API keys and pull feeds) for the existing dataset kinds.

Every load is handed to the SAME endpoint function a person's upload uses
(app.routers.data / hiring), inside a transaction whose identity is the key or
feed. So validation, normalisation, data-quality checks, the business-area
write rules (API check + RLS) and auditing are identical to a manual upload.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from .calc.util import canon_channel
from .db import Db
from .security import ROLE_ADMIN, ROLE_PLANNER
from .scope import name_key, name_set
from .store import scope_key, text

CH_KIND = {"Voice": "voice", "Back Office": "bo", "Chat": "chat", "Outbound": "ob"}


@dataclass(frozen=True)
class FeedKind:
    key: str
    label: str
    scope: str          # "hier": BA/SBA/channel required; "ba_optional": BA scope or organisation; "org": organisation-wide; "plans": rows carry plan_id
    help: str


KINDS: dict[str, FeedKind] = {k.key: k for k in (
    FeedKind("volume_forecast", "Volume & AHT forecast", "hier", "Interval or daily volume with AHT/SUT (and billable columns)."),
    FeedKind("volume_actual", "Volume & AHT actuals", "hier", "Interval or daily actual volume with AHT/SUT."),
    FeedKind("volume_tactical", "Volume & AHT tactical", "hier", "Short-term re-forecast, interval or daily."),
    FeedKind("fte_demand", "FTE demand", "hier", "Productive and/or total FTE at interval, day, week or month."),
    FeedKind("budget", "Budget", "hier", "Weekly budgeted headcount and AHT/SUT."),
    FeedKind("attrition", "Attrition", "ba_optional", "Weekly leavers / attrition %, for a business area or the organisation."),
    FeedKind("shrinkage", "Shrinkage", "org", "Weekly shrinkage (organisation-wide file with business area columns)."),
    FeedKind("headcount", "Headcount / roster file", "org", "Organisation headcount file (BRID, hierarchy, manager)."),
    FeedKind("roster", "Shift schedule", "org", "One row per agent, one column per date."),
    FeedKind("new_hire", "New-hire classes", "org", "Class register (class reference, dates, graduates)."),
    FeedKind("hiring_results", "Hiring results", "plans", "Requisitions, offers, joiners per plan class (rows carry plan_id)."),
)}
ORG_KINDS = {k for k, v in KINDS.items() if v.scope == "org"}


def clean_scope(kind: str, scope: Any) -> dict:
    if kind not in KINDS:
        raise HTTPException(422, f"Unknown dataset kind '{str(kind)[:40]}'. Use one of: {', '.join(KINDS)}")
    s = scope if isinstance(scope, dict) else {}
    out = {k: text(s.get(k) or s.get(alt)) for k, alt in (("business_area", "ba"), ("sub_business_area", "sba"),
                                                         ("channel", "lob"), ("site", "site"))}
    if out["channel"]:
        out["channel"] = canon_channel(out["channel"])
    fk = KINDS[kind]
    if fk.scope == "hier" and not (out["business_area"] and out["sub_business_area"] and out["channel"]):
        raise HTTPException(422, "scope needs business_area, sub_business_area and channel for this kind")
    if fk.scope == "hier" and kind.startswith("volume_") and out["channel"] not in CH_KIND:
        raise HTTPException(422, "channel must be Voice, Back Office, Chat or Outbound for volume data")
    if fk.scope == "ba_optional" and not out["business_area"] and any(out.values()):
        # A sub-area, channel or site without its business area (review RA12-5: such a key was
        # neither organisation-wide nor any area's, so no rule or read filter applied to it).
        raise HTTPException(422, "scope needs business_area when it names a sub business area, channel or site")
    if fk.scope == "org":
        out = {k: "" for k in out}
    if fk.scope == "plans":
        out = {**{k: "" for k in out}, "business_area": out["business_area"]}
    return out


def target_ba(kind: str, scope: dict) -> str | None:
    """Business area a load writes to, or None for organisation-wide data."""
    fk = KINDS[kind]
    if fk.scope == "org":
        return None
    return scope.get("business_area") or None


def target_key(kind: str, scope: dict) -> str:
    fk = KINDS[kind]
    if fk.scope in ("org", "plans"):
        return scope.get("business_area") or "global"
    return scope_key(scope.get("business_area"), scope.get("sub_business_area"), scope.get("channel"), scope.get("site"))


def roles_for(kinds: list[str], business_areas: list[str]) -> list[str]:
    """Least roles that let a key/feed write the given kinds in the given business areas.

    Business-area data needs planner rights in THAT area (RLS). Organisation-wide
    kinds need a tenant administrator, so only keys scoped to every business area
    ('*') may carry them; the API still limits such a key to its kinds.
    """
    all_bas = "*" in business_areas
    roles = [ROLE_PLANNER] if all_bas else [f"{ROLE_PLANNER}@{ba}" for ba in business_areas]
    if all_bas and any(k in ORG_KINDS or (k == "attrition") for k in kinds):
        roles.append(ROLE_ADMIN)
    return roles


def check_allowed(kind: str, scope: dict, kinds: list[str], business_areas: list[str]) -> None:
    if kind not in kinds:
        raise HTTPException(403, f"This key is not allowed to load '{kind}'.")
    ba = target_ba(kind, scope)
    if "*" in business_areas:
        return
    if ba is None:
        raise HTTPException(403, "Organisation-wide data needs a key scoped to all business areas.")
    if name_key(ba) not in name_set(business_areas):
        raise HTTPException(403, f"This key is not allowed to load data for business area '{ba[:60]}'.")


def load(db: Db, kind: str, scope: dict, rows: list[dict], options: dict | None = None) -> dict:
    """Run the manual-upload endpoint for ``kind`` with these rows; returns a summary."""
    from .routers import data, hiring

    opts = options or {}
    # Budget and hiring results are only replaced when asked: that deletes what the file leaves out.
    mode = str(opts.get("mode") or "").lower()
    if mode not in ("append", "replace"):
        mode = "append" if kind in ("budget", "hiring_results") else "replace"
    hier = {k: scope.get(k, "") for k in ("business_area", "sub_business_area", "channel", "site")}
    if kind.startswith("volume_"):
        series = kind.split("_", 1)[1]
        res = data.save_timeseries({"kind": f"{CH_KIND[scope['channel']]}_{series}", "rows": rows, "mode": mode,
                                    "scope_key": target_key(kind, scope)}, db, None)
        loaded = res["rows"]
    elif kind == "fte_demand":
        res = data.save_demand({"scope": hier, "rows": rows, "mode": mode,
                                "default_shrinkage_pct": opts.get("default_shrinkage_pct")}, db, None)
        loaded = res["count"]
    elif kind == "budget":
        res = data.save_budget({"scope": hier, "rows": rows, "mode": mode}, db, None)
        loaded = res["rows"]
    elif kind == "attrition":
        res = data.save_attrition({"scope": hier if scope.get("business_area") else None, "rows": rows, "mode": mode}, db, None)
        loaded = res["count"]
    elif kind == "shrinkage":
        res = data.save_shrinkage({"rows": rows, "mode": mode}, db, None)
        loaded = res["count"]
    elif kind == "headcount":
        res = data.save_headcount({"rows": rows, "mode": mode}, db, None)
        loaded = res["saved"]["rows"]
    elif kind == "roster":
        res = data.save_roster({"wide": rows, "mode": mode}, db, None)
        loaded = res["counts"]["wide"]
    elif kind == "new_hire":
        if mode == "append":
            res = data.append_new_hires({"rows": rows}, db)
            loaded = len(rows)
        else:
            res = data.save_new_hires({"rows": rows}, db, None)
            loaded = res["rows"]
    elif kind == "hiring_results":
        ba = name_key(scope.get("business_area", ""))
        if ba:
            from .store import get_plan

            for r in rows:
                if name_key(get_plan(db, r.get("plan_id"))["business_area"]) != ba:
                    raise HTTPException(403, f"Plan {str(r.get('plan_id'))[:20]} is not in business area '{scope['business_area'][:60]}'.")
        res = hiring.save_actuals({"rows": rows, "mode": mode}, db, None)
        loaded = res["rows"]
    else:  # pragma: no cover - guarded by clean_scope
        raise HTTPException(422, "Unknown dataset kind")
    return {"kind": kind, "scope_key": target_key(kind, scope), "rows_in": len(rows), "rows_loaded": loaded,
            "data_quality": db.dq_last}
