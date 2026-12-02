"""Current-user profile and display-name lookups."""

from __future__ import annotations

import base64
import binascii
import re

from fastapi import APIRouter, Body, Depends, HTTPException

from ..db import Db, get_db
from ..store import text

router = APIRouter()

_DATA_URL = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$")
MAX_PHOTO_BYTES = 256 * 1024


def _me(db: Db) -> dict:
    row = db.one(
        "SELECT id::text AS id, display_name, email, photo_url, profile, created_at FROM app.users WHERE id = app.current_user_id()"
    )
    if not row:
        raise HTTPException(404, "User not found")
    roles = db.all("SELECT business_area, role FROM app.memberships WHERE user_id = app.current_user_id() ORDER BY business_area")
    profile = row.get("profile") or {}
    return {
        "key": row["id"],
        "id": row["id"],
        "name": row["display_name"] or row["email"],
        "email": row["email"],
        "photo_url": row["photo_url"],
        "roles": [{"business_area": r["business_area"], "role": r["role"]} for r in roles],
        "is_admin": any(r["business_area"] == "*" and r["role"] == "capacity.admin" for r in roles),
        **{k: v for k, v in profile.items() if k in {"business_area", "sub_business_area", "role", "manager", "location", "brid"}},
    }


@router.get("/api/user")
def get_user(db: Db = Depends(get_db)) -> dict:
    return _me(db)


@router.patch("/api/user")
def patch_user(payload: dict = Body(...), db: Db = Depends(get_db)) -> dict:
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
def users_display(payload: dict = Body(...), db: Db = Depends(get_db)) -> dict:
    keys = payload.get("keys") or []
    if not isinstance(keys, list):
        raise HTTPException(422, "keys must be a list")
    keys = [str(k)[:100] for k in keys][:500]
    uuids = [k for k in keys if re.fullmatch(r"[0-9a-fA-F-]{36}", k)]
    out: dict[str, dict] = {}
    if uuids:
        rows = db.all(
            "SELECT id::text AS id, COALESCE(NULLIF(display_name, ''), email) AS name, photo_url FROM app.users WHERE id = ANY(%s::uuid[])",
            (uuids,),
        )
        for r in rows:
            out[r["id"]] = {"name": r["name"], "photo": r["photo_url"]}
    return out
