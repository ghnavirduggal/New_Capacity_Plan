"""The organisation's new-hire class register: loaded with an API key, read from the database."""

from __future__ import annotations

from app.db import session
from app.security import Principal
from app.store import ds_get
from tests.test_api_db import ISSUER


def push_classes(client, admin: dict, *rows: dict, mode: str = "replace"):
    key = client.post("/api/integrations/keys", headers=admin, json={"name": "classes", "kinds": ["new_hire"], "business_areas": ["*"]})
    assert key.status_code == 200, key.text
    return client.post("/api/feeds/push/new_hire", headers={"X-API-Key": key.json()["secret"]}, json={"rows": list(rows), "mode": mode})


def stored_classes(client, tenant: str = "org-a") -> list[dict]:
    who = Principal("class-reader", frozenset({"capacity.admin"}), issuer=ISSUER, tenant_key=tenant)
    with session(client.app.state.pool, who) as db:
        return ds_get(db, "new_hire", "global")
