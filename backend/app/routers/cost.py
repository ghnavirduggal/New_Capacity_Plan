"""Cost settings (Settings › Cost) and who may see plan costs.

Cost figures are sensitive. Rules (API here, and RLS in migration 007):

* see costs (settings, plan cost rows, close-the-gap, cost in compare, roll-ups and
  exports): planner or admin in the plan's business area. Viewers and recruiters
  never see costs;
* change organisation-wide cost settings ('global': defaults, reporting currency and
  conversion rates; 'site|<Site>': a site's currency and costs): tenant admin;
* change business-area cost settings ('<BA>', '<BA>|site|<Site>'): planner in that
  business area.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..access import access
from ..api_route import GuardedRoute
from ..calc.cost import validate_settings, scope_key_for
from ..calc.util import monday, to_date
from ..db import Db, get_db, jsonb
from ..scope import scope_norm
from ..security import _ROLE_RANK, ROLE_PLANNER, require_role
from ..store import clean, lock_scope, text

router = APIRouter(route_class=GuardedRoute)
planner = require_role(ROLE_PLANNER)

SCOPE_TYPES = ("global", "site", "ba", "ba_site")
MAX_VERSIONS = 200


def can_see_costs(db: Db, business_area: Any) -> bool:
    """Planner or admin in this business area (tenant-wide roles included)."""
    return access(db.principal).rank(business_area) >= _ROLE_RANK[ROLE_PLANNER]


def can_see_costs_for(db: Db, plans: list[dict]) -> bool:
    return bool(plans) and all(can_see_costs(db, p.get("business_area")) for p in plans)


def _scope(payload_scope: Any) -> tuple[str, str, str, str]:
    if not isinstance(payload_scope, dict):
        raise HTTPException(422, "scope must be an object")
    stype = str(payload_scope.get("scope_type") or "global").lower()
    if stype not in SCOPE_TYPES:
        raise HTTPException(422, f"scope_type must be one of {', '.join(SCOPE_TYPES)}")
    ba, site = text(payload_scope.get("ba") or payload_scope.get("business_area")), text(payload_scope.get("site"))
    key = scope_key_for(stype, ba, site)
    if key is None:
        need = {"site": "a site", "ba": "a business area", "ba_site": "a business area and a site"}.get(stype, "")
        raise HTTPException(422, f"This scope needs {need} (without '|').")
    return key, stype, ba, site


def _describe(key: str) -> dict:
    if key.lower() == "global":
        return {"scope_type": "global", "ba": "", "site": ""}
    if key.lower().startswith("site|"):
        return {"scope_type": "site", "ba": "", "site": key.split("|", 1)[1]}
    if "|site|" in key:
        ba, site = key.split("|site|", 1)
        return {"scope_type": "ba_site", "ba": ba, "site": site}
    return {"scope_type": "ba", "ba": key, "site": ""}


def _stored_key(db: Db, key: str) -> str:
    """The key this scope is stored under, whatever the letter case and spaces (app.scope), so a
    scope keeps one row: the exact key, else the newest match, else ``key`` as typed. Read under
    the caller's RLS, so check write rights on the key returned here."""
    keys = [r["scope_key"] for r in db.all("SELECT scope_key FROM app.cost_settings ORDER BY updated_at DESC, scope_key")]
    return key if key in keys else next((k for k in keys if scope_norm(k) == scope_norm(key)), key)


def _versions(db: Db, key: str) -> list[dict]:
    row = db.one("SELECT versions FROM app.cost_settings WHERE scope_key = %s", (key,))
    rows = row["versions"] if row else []
    return rows if isinstance(rows, list) else []


def _can_write(db: Db, key: str) -> bool:
    row = db.one("SELECT app.can_write_costs(%s) AS ok", (key,))
    return bool(row and row["ok"])


def _require_writer(db: Db, key: str, stype: str, ba: str) -> None:
    if not _can_write(db, key):
        raise HTTPException(403, "Only a system administrator can change organisation-wide or site cost settings."
                            if stype in ("global", "site")
                            else f"You need planner rights in business area '{ba}' to change its cost settings.")


def _require_cost_reader(db: Db, key: str) -> None:
    ba = _describe(key)["ba"]
    if ba and not can_see_costs(db, ba):
        raise HTTPException(403, f"Costs are visible to planners and admins of business area '{ba}' only.")


@router.get("/api/cost/scopes")
def list_scopes(db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    """Cost scopes the caller can read (RLS), newest version first in each."""
    out = []
    stored = db.all("SELECT scope_key, versions, updated_at FROM app.cost_settings ORDER BY scope_key")
    # Rows of one scope in two spellings: plans use the newest, the page names the others.
    newest = {scope_norm(r["scope_key"]): r["scope_key"] for r in sorted(stored, key=lambda r: (r["updated_at"], r["scope_key"]))}
    for row in stored:
        vs = row["versions"] if isinstance(row["versions"], list) else []
        out.append({"scope_key": row["scope_key"], **_describe(row["scope_key"]), "versions": len(vs),
                    "latest": vs[-1] if vs else None, "updated_at": clean(row["updated_at"]),
                    "can_edit": _can_write(db, row["scope_key"]),
                    "not_used": newest[scope_norm(row["scope_key"])] != row["scope_key"]})
    return {"scopes": out, "can_edit_tenant_wide": _can_write(db, "global")}


@router.get("/api/cost/settings")
def get_cost_settings(scope_type: str = "global", ba: str | None = None, site: str | None = None,
                      db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    key, *_rest = _scope({"scope_type": scope_type, "ba": ba or "", "site": site or ""})
    _require_cost_reader(db, key)
    key = _stored_key(db, key)
    return {"scope_key": key, **_describe(key), "versions": _versions(db, key), "can_edit": _can_write(db, key)}


@router.post("/api/cost/settings")
def save_cost_settings(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    key, stype, ba, _site = _scope(payload.get("scope") or {})
    tenant_wide = stype in ("global", "site")
    settings, errors = validate_settings(payload.get("settings"), tenant_wide=stype == "global")
    if errors:
        raise HTTPException(422, "; ".join(errors)[:600])
    key = _stored_key(db, key)
    _require_writer(db, key, stype, ba)
    raw_eff = payload.get("effective_date")
    eff = to_date(raw_eff) if raw_eff else monday(dt.date.today())
    if eff is None:
        raise HTTPException(422, "effective_date must be a date (YYYY-MM-DD)")
    lock_scope(db, "cost_settings", key)
    stored = _versions(db, key)
    if any(str(v.get("effective_date")) == eff.isoformat() for v in stored) and payload.get("replace") is not True:
        # Replacing a version re-prices every plan from its date: only when asked for (RD12-5:
        # the page opened on the latest version's date and a routine save overwrote it).
        raise HTTPException(409, f"A cost version effective {eff.isoformat()} already exists. Send replace: true to "
                                 "replace it, or save with this week's date to add a new version.")
    versions = [v for v in stored if str(v.get("effective_date")) != eff.isoformat()]
    versions.append({"effective_date": eff.isoformat(), "settings": settings})
    versions.sort(key=lambda v: str(v.get("effective_date")))
    db.run("INSERT INTO app.cost_settings (scope_key, versions) VALUES (%s, %s)"
           " ON CONFLICT (tenant_id, scope_key) DO UPDATE SET versions = EXCLUDED.versions",
           (key, jsonb(clean(versions[-MAX_VERSIONS:]))))
    # The activity feed is readable by viewers: record that costs changed, never the figures.
    db.activity("updated cost settings", "settings", payload={"scope": key if not tenant_wide else "global",
                                                              "effective_date": eff.isoformat()})
    return {"status": "saved", "scope_key": key, "versions": versions[-MAX_VERSIONS:]}


@router.post("/api/cost/settings/delete")
def delete_cost_version(payload: dict = Body(...), db: Db = Depends(get_db, scope="function"), _=Depends(planner)) -> dict:
    key, stype, ba, _site = _scope(payload.get("scope") or {})
    eff = to_date(payload.get("effective_date"))
    if eff is None:
        raise HTTPException(422, "effective_date is required")
    key = _stored_key(db, key)
    _require_writer(db, key, stype, ba)
    lock_scope(db, "cost_settings", key)
    before = _versions(db, key)
    versions = [v for v in before if str(v.get("effective_date")) != eff.isoformat()]
    if len(versions) == len(before):
        raise HTTPException(404, "No cost settings with that effective date")
    if versions:
        db.run("UPDATE app.cost_settings SET versions = %s WHERE scope_key = %s", (jsonb(clean(versions)), key))
    else:
        db.run("DELETE FROM app.cost_settings WHERE scope_key = %s", (key,))
    db.activity("deleted cost settings version", "settings",
                payload={"scope": "global" if stype in ("global", "site") else key, "effective_date": eff.isoformat()})
    return {"status": "deleted", "scope_key": key, "versions": versions}
