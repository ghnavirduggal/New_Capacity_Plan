"""Regression tests for review RA5-6: after a secrets-key rotation, every stored secret
can be moved to the new key so the old key can really be retired."""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import json
import os
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.rows import dict_row

from app.crypto import SecretsUnavailable, Vault, key_id
from app.feeds import CRED_PURPOSE
from scripts import rotate_secrets
from tests.feed_helpers import run_now
from tests.test_integrations import (  # noqa: F401 - module fixture (own database, fake servers)
    FEED_TOKEN,
    MON,
    MORT_ADMIN,
    TADMIN,
    env,
    feed_body,
    su,
)

NEW_KEY = base64.b64encode(os.urandom(32)).decode()   # generated per run, never committed


@pytest.fixture
def rotated(env):
    """The app restarted with NEW_KEY as current and the original key as old."""
    app = env.c.app
    before = app.state.settings
    app.state.settings = dataclasses.replace(before, secrets_key=NEW_KEY, secrets_key_old=before.secrets_key)
    yield app.state.settings
    app.state.settings = before


@contextmanager
def _original_key(env):
    """The app as it was before the rotation: what is saved here is stored under the original key."""
    app = env.c.app
    now, app.state.settings = app.state.settings, env.settings
    try:
        yield
    finally:
        app.state.settings = now


def _hook(env):
    return su(env, "SELECT np.teams_webhook_enc FROM app.notification_prefs np JOIN app.users u ON u.id = np.user_id"
                   " WHERE u.idp_subject = 'int-madmin'")[0]["teams_webhook_enc"]


def test_rotate_script_moves_every_secret_to_the_new_key(env, rotated):
    old = Vault(env.settings.secrets_key)
    new_only = Vault(NEW_KEY)
    # Secrets saved under the original key: feed credentials + URL query, and a Teams webhook.
    # Next week's Monday: once a fixed week is over, the run is a warning (demand in the past), not "ok".
    week = (MON + dt.timedelta(weeks=1)).isoformat()
    env.web.files["/rot.csv?sig=s3cr3t"] = (200, f"Week Start,Gross FTE\n{week},5\n".encode())
    hook = env.web.base + "/teams/rot"
    with _original_key(env):
        f = env.c.post("/api/integrations/feeds", headers=TADMIN, json={**feed_body(env.web.base + "/rot.csv?sig=s3cr3t"),
                                                                        "name": "Rotation feed"}).json()["feed"]
        assert env.c.post("/api/notifications/prefs", headers=MORT_ADMIN, json={"prefs": {}, "teams_webhook_url": hook}).status_code == 200
    row = su(env, "SELECT credentials_enc, url_query_enc, tenant_id::text AS t FROM app.data_feeds WHERE id = %s", (f["id"],))[0]
    assert key_id(row["credentials_enc"]) == key_id(old.encrypt("x", "p", "t"))

    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        dry = rotate_secrets.rotate(conn, Vault(NEW_KEY, env.settings.secrets_key), dry_run=True)
        conn.rollback()
    assert dry["moved"]["credentials_enc"] >= 1 and dry["moved"]["teams_webhook_enc"] >= 1
    assert su(env, "SELECT credentials_enc FROM app.data_feeds WHERE id = %s", (f["id"],))[0]["credentials_enc"] == row["credentials_enc"]

    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        report = rotate_secrets.rotate(conn, Vault(NEW_KEY, env.settings.secrets_key))
    assert not report["unreadable"]
    # Every value now decrypts with the NEW key alone, to the same secret.
    after = su(env, "SELECT credentials_enc, url_query_enc FROM app.data_feeds WHERE id = %s", (f["id"],))[0]
    assert json.loads(new_only.decrypt(after["credentials_enc"], CRED_PURPOSE, row["t"]))["token"] == FEED_TOKEN
    assert new_only.is_current(after["url_query_enc"]) and new_only.is_current(_hook(env))
    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        again = rotate_secrets.rotate(conn, Vault(NEW_KEY))
    assert sum(again["moved"].values()) == 0 and not again["unreadable"]

    # The old key retired: the feed still runs with the right credentials.
    app = env.c.app
    app.state.settings = dataclasses.replace(rotated, secrets_key_old=None)
    try:
        run = run_now(env.c, TADMIN, f["id"])
        assert run["status"] == "ok", run
        assert env.web.requests[-1]["headers"]["Authorization"] == f"Bearer {FEED_TOKEN}"
        assert "sig=s3cr3t" in env.web.requests[-1]["path"]
    finally:
        app.state.settings = rotated


def test_resaving_a_feed_moves_kept_credentials_to_the_new_key(env, rotated):
    with _original_key(env):
        f = env.c.post("/api/integrations/feeds", headers=TADMIN, json={**feed_body(env.web.base + "/x.csv"),
                                                                        "name": "Resave feed"}).json()["feed"]
    r = env.c.post("/api/integrations/feeds", headers=TADMIN,
                   json={**feed_body(f["url"]), "name": "Resave feed", "id": f["id"], "credentials": None})
    assert r.status_code == 200, r.text
    stored = su(env, "SELECT credentials_enc FROM app.data_feeds WHERE id = %s", (f["id"],))[0]["credentials_enc"]
    assert Vault(NEW_KEY).is_current(stored)


def test_saving_notification_settings_moves_the_webhook_to_the_new_key(env, rotated):
    with _original_key(env):
        assert env.c.post("/api/notifications/prefs", headers=MORT_ADMIN,
                          json={"prefs": {}, "teams_webhook_url": env.web.base + "/teams/w2"}).status_code == 200
    assert not Vault(NEW_KEY).is_current(_hook(env))
    assert env.c.post("/api/notifications/prefs", headers=MORT_ADMIN, json={"prefs": {}}).status_code == 200
    assert Vault(NEW_KEY).is_current(_hook(env))


def test_unreadable_values_are_reported_not_changed(env):
    r = env.c.post("/api/integrations/feeds", headers=TADMIN, json={**feed_body(env.web.base + "/u.csv"), "name": "Unreadable feed"})
    assert r.status_code == 200, r.text
    with psycopg.connect(env.su, row_factory=dict_row) as conn:
        report = rotate_secrets.rotate(conn, Vault(base64.b64encode(os.urandom(32)).decode()), dry_run=True)
        conn.rollback()
    # Reported by location and key id only, never the value.
    assert report["unreadable"] and all(set(u) == {"table", "column", "row", "key", "reason"} for u in report["unreadable"])
    assert {u["reason"] for u in report["unreadable"]} == {"stored secret was encrypted with a key that is not configured"}
    with pytest.raises(SecretsUnavailable):
        rotate_secrets.rotate(None, Vault(None))
