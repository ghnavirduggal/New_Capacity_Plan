"""Current-user profile and display-name lookups."""

from __future__ import annotations

import base64
import binascii
import re

from fastapi import APIRouter, Body, Depends, HTTPException

from ..access import (BUILT_IN_VISIBLE, MAX_EXTRA_COLUMNS, VIEWER_COLUMN_WORDS, VIEWER_COLUMNS_KIND,
                      clean_extra_columns, sort_extra_columns)
from ..api_route import GuardedRoute
from ..db import Db, get_db
from ..store import ds_get_obj, ds_put, person, text

router = APIRouter(route_class=GuardedRoute)

_DATA_URL = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$")
MAX_PHOTO_BYTES = 256 * 1024


def _me(db: Db) -> dict:
    row = db.one(
        "SELECT id::text AS id, display_name, idp_name, email, photo_url, profile, created_at FROM app.users WHERE id = app.current_user_id()"
    )
    if not row:
        raise HTTPException(404, "User not found")
    roles = db.all("SELECT business_area, role FROM app.memberships WHERE user_id = app.current_user_id() ORDER BY business_area")
    profile = row.get("profile") or {}
    return {
        "key": row["id"],
        "id": row["id"],
        "name": row["display_name"] or row["idp_name"] or row["email"],
        "idp_name": row["idp_name"],   # name from the identity provider (shown next to a chosen name)
        "renamed": bool(row["display_name"] and row["idp_name"] and row["display_name"] != row["idp_name"]),
        "email": row["email"],
        "photo_url": row["photo_url"],
        "roles": [{"business_area": r["business_area"], "role": r["role"]} for r in roles],
        "is_admin": any(r["business_area"] == "*" and r["role"] == "capacity.admin" for r in roles),
        **{k: v for k, v in profile.items() if k in {"business_area", "sub_business_area", "role", "manager", "location", "brid"}},
    }


@router.get("/api/user")
def get_user(db: Db = Depends(get_db, scope="function")) -> dict:
    return _me(db)


@router.patch("/api/user")
def patch_user(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    name = text(payload.get("name"), 200)
    photo = str(payload.get("photo_url") or "")
    if photo:
        m = _DATA_URL.match(photo)
        if not m:
            raise HTTPException(422, "Photo must be a PNG, JPEG or WebP image")
        try:
            raw = base64.b64decode(m.group(2), validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "Photo is not valid base64") from None
        if len(raw) > MAX_PHOTO_BYTES:
            raise HTTPException(413, "Photo must be 256 KB or smaller")
    db.run(
        "UPDATE app.users SET display_name = %s, photo_url = %s WHERE id = app.current_user_id()",
        (name, photo),
    )
    return _me(db)


@router.post("/api/users/display")
def users_display(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    keys = payload.get("keys") or []
    if not isinstance(keys, list):
        raise HTTPException(422, "keys must be a list")
    keys = [str(k)[:100] for k in keys][:500]
    uuids = [k for k in keys if re.fullmatch(r"[0-9a-fA-F-]{36}", k)]
    out: dict[str, dict] = {}
    if uuids:
        rows = db.all(
            "SELECT id::text AS id, display_name, idp_name, photo_url FROM app.users WHERE id = ANY(%s::uuid[])",
            (uuids,),
        )
        for r in rows:
            # Never an e-mail as a colleague's name (RA-9); "renamed" when it differs from the IdP's.
            who = person(r["display_name"], r["idp_name"])
            out[r["id"]] = {"name": who["name"], "renamed": who["renamed"], "idp_name": who["idp_name"], "photo": r["photo_url"]}
    return out


# ---------------------------------------------------------------------------- tenant admin: people and access

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _require_tenant_admin(db: Db) -> None:
    row = db.one("SELECT app.is_tenant_admin() AS ok")
    if not row or not row["ok"]:
        raise HTTPException(403, "Only a system administrator can manage people's access.")


def _user_id(payload: dict) -> str:
    uid = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(uid, str) or not _UUID.match(uid):
        raise HTTPException(422, "id must be a user id")
    return uid


@router.get("/api/admin/users")
def admin_users(db: Db = Depends(get_db, scope="function")) -> dict:
    """People who have signed in to this tenant, with their roles (as of their last
    sign-in) and whether they still receive notifications. Tenant admins only."""
    _require_tenant_admin(db)
    idle = (db.one("SELECT app.notify_idle_days() AS d") or {}).get("d") or 30
    rows = db.all(
        "SELECT u.id::text AS id, COALESCE(NULLIF(u.display_name, ''), u.email) AS name, u.email, u.is_active, u.last_seen_at,"
        " app.can_receive_notifications(u.is_active, u.last_seen_at) AS notifiable,"
        " COALESCE((SELECT array_agg(CASE WHEN m.business_area = '*' THEN m.role ELSE m.role || '@' || m.business_area END"
        "                            ORDER BY m.business_area) FROM app.memberships m WHERE m.user_id = u.id), ARRAY[]::text[]) AS roles"
        " FROM app.users u WHERE u.idp_issuer NOT LIKE 'urn:cap-connect:%%'"
        " ORDER BY u.is_active DESC, lower(COALESCE(NULLIF(u.display_name, ''), u.email)) LIMIT 2000"
    )
    me = db.user_id
    return {"idle_days": idle, "users": [
        {"id": r["id"], "name": r["name"], "email": r["email"], "active": r["is_active"],
         "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None, "receives_notifications": r["notifiable"],
         "roles": list(r["roles"] or []), "is_me": r["id"] == me} for r in rows]}


def _set_active(db: Db, uid: str, active: bool) -> dict:
    _require_tenant_admin(db)
    if uid == db.user_id:
        raise HTTPException(422, "You cannot deactivate your own account.")
    row = db.one("SELECT app.set_user_active(%s::uuid, %s) AS ok", (uid, active))
    if not row or row["ok"] is None:
        raise HTTPException(404, "User not found")
    out: dict = {"status": "active" if active else "deactivated", "id": uid}
    if not active:
        # API keys are service credentials and keep working when their creator leaves (an
        # integration must not stop silently); say which ones to review (review RA6-6).
        keys = db.all("SELECT id::text AS id, name FROM app.api_keys WHERE created_by = %s::uuid AND revoked_at IS NULL"
                      " AND (expires_at IS NULL OR expires_at > now()) ORDER BY name", (uid,))
        out["active_api_keys"] = [{"id": k["id"], "name": k["name"]} for k in keys]
    return out


@router.post("/api/admin/users/deactivate")
def deactivate_user(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Remove a person's access now: memberships, notification preferences and queued
    messages are deleted and sign-in is refused until they are reactivated."""
    return _set_active(db, _user_id(payload), False)


@router.post("/api/admin/users/reactivate")
def reactivate_user(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Allow sign-in again; roles come back from the identity provider at the next sign-in."""
    return _set_active(db, _user_id(payload), True)


# ---------------------------------------------------------------------------- tenant admin: columns visible to viewers

@router.get("/api/settings/viewer-columns")
def get_viewer_columns(db: Db = Depends(get_db, scope="function")) -> dict:
    """Roster / headcount columns shown to viewers and recruiters: the built-in allow-list
    (fields the calculation uses) plus the extra columns a tenant administrator added.
    Every other column is hidden from them."""
    cols = clean_extra_columns(ds_get_obj(db, VIEWER_COLUMNS_KIND, "global").get("columns"))[0]
    row = db.one("SELECT app.is_tenant_admin() AS ok")
    return {"columns": cols, "built_in": BUILT_IN_VISIBLE, "can_edit": bool(row and row["ok"]),
            "words": sorted(VIEWER_COLUMN_WORDS)}


@router.post("/api/settings/viewer-columns")
def save_viewer_columns(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Tenant administrators only. Column names that hold personal details (names, employee
    ids, managers, contact details, dates of birth, ...) cannot be made visible."""
    row = db.one("SELECT app.is_tenant_admin() AS ok")
    if not row or not row["ok"]:
        raise HTTPException(403, "Only a system administrator can change which columns viewers see.")
    raw = payload.get("columns")
    if not isinstance(raw, list):
        raise HTTPException(422, "columns must be a list of column names")
    ok, personal, unknown = sort_extra_columns(raw)
    if personal or unknown:
        parts = []
        if personal:
            parts.append("These columns hold personal details and stay hidden from viewers and recruiters: "
                         + ", ".join(personal[:20]) + ".")
        if unknown:
            parts.append("These columns use words that are not on the list of work attributes, so they stay "
                         "hidden from viewers (planners still see them): " + ", ".join(unknown[:20]) + ".")
        raise HTTPException(422, " ".join(parts))
    if len(ok) > MAX_EXTRA_COLUMNS:
        raise HTTPException(422, f"At most {MAX_EXTRA_COLUMNS} extra columns")
    ds_put(db, VIEWER_COLUMNS_KIND, "global", {"columns": ok})
    db.activity("changed the columns visible to viewers", "settings", payload={"scope": "global", "columns": ok})
    return {"columns": ok, "built_in": BUILT_IN_VISIBLE, "can_edit": True, "words": sorted(VIEWER_COLUMN_WORDS)}
