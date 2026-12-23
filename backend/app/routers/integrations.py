"""Feeds & notifications API.

Tenant administrators: API keys (push), pull feeds, run history.
Machines: POST /api/feeds/push/{kind} with an API key (X-API-Key header).
Everyone: data-quality status (what they can read), their own notification
preferences and messages.

Secrets (key secrets, feed credentials, Teams webhook URLs) are accepted here
but never returned: keys are shown once at creation; credentials and webhook
URLs are encrypted (app.crypto) before they reach the database.
"""

from __future__ import annotations

import datetime as dt
import json
import urllib.parse
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from .. import cron, dq, feeds, ingest, notify
from ..crypto import SecretsUnavailable, new_api_key, parse_api_key, vault_from
from ..access import is_tenant_admin
from ..api_route import GuardedRoute, hold_large_body, read_json
from ..db import Db, get_db, jsonb
from ..fileparse import FORMATS, apply_mapping, parse_upload
from ..store import as_rows, ds_get, ds_scope_keys, text
from ..scope import is_org_wide_key
from ..security import FixedWindowLimiter, check_identity_rate

router = APIRouter(route_class=GuardedRoute)

AUTH_TYPES = ("none", "bearer", "basic", "header")


def _require_tenant_admin(db: Db) -> None:
    if not is_tenant_admin(db):
        raise HTTPException(403, "Only a system administrator can manage data feeds and API keys.")


def _whole(v: Any) -> int:
    """A whole number from a request, or ValueError (never 1.9 -> 1, true -> 1, or 1e999 -> a crash)."""
    if isinstance(v, bool) or not isinstance(v, (int, float, str)) or isinstance(v, float) and not v.is_integer():
        raise ValueError("must be a whole number")
    return int(v)


def _feed_id(v: Any) -> int:
    try:
        return _whole(v)
    except ValueError:
        raise HTTPException(422, "id must be a feed id") from None


def _iso(v: Any) -> str | None:
    return v.isoformat() if v else None


# ---------------------------------------------------------------------------- catalogue

@router.get("/api/integrations/catalogue")
def catalogue(request: Request, db: Db = Depends(get_db, scope="function")) -> dict:
    s = request.app.state.settings
    return {
        "kinds": [{"key": k.key, "label": k.label, "scope": k.scope, "help": k.help} for k in ingest.KINDS.values()],
        "formats": list(FORMATS), "auth_types": list(AUTH_TYPES),
        "events": [{"key": k, "label": v} for k, v in notify.EVENTS.items()], "timezones": list(notify.TIMEZONES),
        "secrets_configured": vault_from(s).available,
        "email_configured": bool(s.smtp_host and s.smtp_from),
        "teams_allowed_hosts": s.teams_allowed_hosts,
        "dq_defaults": dq.DEFAULTS,
    }


# ---------------------------------------------------------------------------- API keys

DEFAULT_KEY_DAYS = 365

def _key_out(r: dict) -> dict:
    return {"id": str(r["id"]), "name": r["name"], "hint": r["hint"], "kinds": r["kinds"], "business_areas": r["business_areas"],
            "created_at": _iso(r["created_at"]), "expires_at": _iso(r["expires_at"]), "last_used_at": _iso(r["last_used_at"]),
            "revoked_at": _iso(r["revoked_at"]), "created_by": r.get("created_by_name") or "",
            # The person who created it no longer has access (review RA6-6): review the key.
            "creator_inactive": r.get("creator_active") is False,
            "status": "revoked" if r["revoked_at"] else ("expired" if r["expires_at"] and r["expires_at"] < dt.datetime.now(dt.timezone.utc)
                                                         else "active")}


@router.get("/api/integrations/keys")
def list_keys(db: Db = Depends(get_db, scope="function")) -> dict:
    _require_tenant_admin(db)
    rows = db.all("SELECT k.id, k.name, k.hint, k.kinds, k.business_areas, k.created_at, k.expires_at, k.last_used_at, k.revoked_at,"
                  " COALESCE(NULLIF(u.display_name, ''), u.email) AS created_by_name, u.is_active AS creator_active"
                  " FROM app.api_keys k LEFT JOIN app.users u ON u.id = k.created_by ORDER BY k.revoked_at NULLS FIRST, k.created_at DESC")
    return {"keys": [_key_out(r) for r in rows]}


@router.post("/api/integrations/keys")
def create_key(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    _require_tenant_admin(db)
    name = text(payload.get("name"), 120)
    if not name:
        raise HTTPException(422, "name is required")
    kinds = payload.get("kinds")
    if not isinstance(kinds, list) or not kinds or len(kinds) > 20 or any(not isinstance(k, str) or k not in ingest.KINDS for k in kinds):
        raise HTTPException(422, f"kinds must be a non-empty list of: {', '.join(ingest.KINDS)}")
    bas = payload.get("business_areas")
    if not isinstance(bas, list) or not bas or len(bas) > 50 or any(not isinstance(b, str) or not text(b) for b in bas):
        raise HTTPException(422, "business_areas must be a non-empty list of business areas, or ['*'] for all")
    bas = ["*"] if "*" in [text(b) for b in bas] else sorted({text(b) for b in bas})
    org = sorted(k for k in kinds if ingest.KINDS[k].scope == "org")
    if org and bas != ["*"]:
        raise HTTPException(422, f"Organisation-wide data ({', '.join(org)}) needs a key for all business areas ('*').")
    # New keys expire after a year unless another period (or "never") is chosen (RA6-6).
    expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=DEFAULT_KEY_DAYS)
    if str(payload.get("expires_days") or "").strip().lower() == "never":
        expires = None
    elif payload.get("expires_days") not in (None, ""):
        try:
            days = _whole(payload["expires_days"])
        except ValueError:
            raise HTTPException(422, "expires_days must be a whole number") from None
        if not 1 <= days <= 730:
            raise HTTPException(422, "expires_days must be between 1 and 730")
        expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days)
    kid, full, digest, hint = new_api_key()
    db.run("INSERT INTO app.api_keys (id, name, secret_hash, hint, kinds, business_areas, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
           (kid, name, digest, hint, sorted(set(kinds)), bas, expires))
    db.activity(f"created API key {name}", "integration", payload={"key": str(kid), "kinds": kinds, "business_areas": bas, "scope": "admin"})
    row = db.one("SELECT id, name, hint, kinds, business_areas, created_at, expires_at, last_used_at, revoked_at FROM app.api_keys WHERE id = %s",
                 (kid,))
    # The full key is returned exactly once; only its hash is stored.
    return {"key": _key_out(row), "secret": full}


@router.post("/api/integrations/keys/revoke")
def revoke_key(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    _require_tenant_admin(db)
    kid = text(payload.get("id"), 40)
    try:
        n = db.run("UPDATE app.api_keys SET revoked_at = now() WHERE id = %s::uuid AND revoked_at IS NULL", (kid,))
    except Exception:
        raise HTTPException(422, "id is not a valid key id") from None
    if not n:
        raise HTTPException(404, "Key not found or already revoked")
    db.activity("revoked API key", "integration", payload={"key": kid, "scope": "admin"})
    return {"status": "revoked"}


# ---------------------------------------------------------------------------- push (machine)

def _key_auth(request: Request) -> tuple[Any, dict]:
    raw = request.headers.get("x-api-key") or ""
    auth = request.headers.get("authorization") or ""
    if not raw and auth.lower().startswith("bearer cck_"):
        raw = auth.split(" ", 1)[1]
    parsed = parse_api_key(raw)
    if parsed is None:
        raise HTTPException(401, "A valid API key is required (X-API-Key header).", headers={"WWW-Authenticate": "ApiKey"})
    pool = request.app.state.pool
    if pool is None:
        raise HTTPException(503, "Database is not configured")
    with pool.connection() as conn:
        row = conn.execute("SELECT * FROM app.authenticate_api_key(%s, %s)", parsed).fetchone()
    if not row:
        raise HTTPException(401, "The API key is unknown, revoked or expired.", headers={"WWW-Authenticate": "ApiKey"})
    s = request.app.state.settings
    if not s.tenant_claim and row["tenant_key"] != s.tenant_key:
        raise HTTPException(401, "The API key is unknown, revoked or expired.")
    return parsed[0], row


@router.post("/api/feeds/push/{kind}")
async def push(kind: str, request: Request, business_area: str = "", sub_business_area: str = "", channel: str = "",
               site: str = "", mode: str = "replace", format: str = "") -> Any:  # noqa: A002
    """Load rows for one dataset kind with an API key.

    JSON body: {"scope": {"business_area", "sub_business_area", "channel", "site"}, "rows": [...],
                "mode": "replace"|"append", "mapping": {"source column": "field"}, "default_shrinkage_pct": 30}
    or a CSV / JSON / XLSX file as the raw body (Content-Type text/csv, application/json or the xlsx
    type, or ?format=) with the scope in the query string.
    """
    from fastapi.concurrency import run_in_threadpool
    from fastapi.responses import JSONResponse

    try:
        key_id, key = await run_in_threadpool(_key_auth, request)
    except HTTPException as exc:
        # Failed keys meet the per-address limit for unsigned traffic; valid keys only their
        # own limit, so one key flooding from a shared ETL host does not lock out the others (RA8-1).
        limiter = getattr(request.state, "address_limiter", None)
        if exc.status_code == 401 and limiter is not None and not limiter.hit(request.client.host if request.client else "unknown"):
            raise HTTPException(429, "Too many requests", headers={"Retry-After": "60"}) from None
        raise
    check_identity_rate(request, f"apikey:{key_id}")
    request.state.principal = feeds.key_principal(str(key_id), key["name"], key["kinds"], key["business_areas"], key["tenant_key"])
    body = await request.body()
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    fmt = format.lower() or {"text/csv": "csv", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx"}.get(ctype, "")
    options: dict = {"mode": mode}
    scope_in: dict = {"business_area": business_area, "sub_business_area": sub_business_area, "channel": channel, "site": site}
    mapping: dict = {}
    # A body over 1 MB holds a large-body slot until its rows are loaded (RA8-2, review on #93).
    with hold_large_body(body, f"apikey:{key_id}"):
        # Parsing is CPU-bound: keep it off the event loop (RA-7).
        if fmt:
            # One file at a time per API key, like one per person on the upload page (RA6-1).
            rows = await run_in_threadpool(parse_upload, f"apikey:{key_id}", body, fmt)
        else:
            # The shared intake bounds (values, depth): RA8-3.
            doc = await read_json(body or b"{}")
            if not isinstance(doc, dict):
                raise HTTPException(422, "JSON body must be an object with 'rows'")
            rows = await run_in_threadpool(as_rows, doc.get("rows"))
            if isinstance(doc.get("scope"), dict):
                scope_in = doc["scope"]
            options = {"mode": doc.get("mode") or mode, "default_shrinkage_pct": doc.get("default_shrinkage_pct")}
            mapping = doc.get("mapping")
        if not rows:
            raise HTTPException(422, "No rows to load")
        scope = ingest.clean_scope(kind, scope_in)
        ingest.check_allowed(kind, scope, key["kinds"], key["business_areas"])
        rows = apply_mapping(rows, _clean_mapping(mapping))
        res = await run_in_threadpool(feeds.push, request.app.state.pool, request.state.principal, str(key_id), kind, scope, rows, options)
        err = res["errors"][0].get("status") if res["errors"] else None
        code = {"ok": 200, "warning": 200, "blocked": 422}.get(res["status"]) or {422: 422, 403: 403, 404: 403}.get(err, 400)
        return JSONResponse(res, status_code=code)


# ---------------------------------------------------------------------------- pull feeds

def _clean_mapping(m: Any) -> dict[str, str]:
    if not isinstance(m, dict):
        return {}
    if len(m) > 100:
        raise HTTPException(422, "mapping can have at most 100 columns")
    return {text(k, 120): text(v, 120) for k, v in m.items() if text(k, 120) and text(v, 120)}


def _feed_out(r: dict) -> dict:
    return {"id": r["id"], "name": r["name"], "url": _redact_url(r["url"]), "format": r["format"], "kind": r["kind"],
            "scope": r["scope"], "options": r["options"], "mapping": r["mapping"], "auth_type": r["auth_type"],
            "credentials_set": bool(r["credentials_enc"]), "query_set": bool(r.get("url_query_enc")),
            "schedule_cron": r["schedule_cron"], "every_hours": r["every_hours"],
            "enabled": r["enabled"], "next_run_at": _iso(r["next_run_at"]), "last_run_at": _iso(r["last_run_at"]),
            "last_status": r["last_status"], "last_error": r["last_error"], "updated_at": _iso(r["updated_at"])}


PLACEHOLDER = "…"
_PLACEHOLDERS = (PLACEHOLDER, urllib.parse.quote(PLACEHOLDER), urllib.parse.quote(PLACEHOLDER).lower())


def _redact_query(query: str) -> str:
    """Parameter names kept, every value replaced by "…" (raw segments, order kept)."""
    return "&".join(f"{seg.split('=', 1)[0]}={PLACEHOLDER}" for seg in query.split("&") if seg)


def _redact_url(url: str) -> str:
    """Query strings often carry tokens (pre-signed / SAS URLs): never show their values."""
    u = urllib.parse.urlsplit(url)
    if not u.query:
        return url
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, _redact_query(u.query), ""))


def _origin(url: str) -> tuple[str, str, int | None]:
    """(scheme, host, port) of a feed address; the default port is made explicit."""
    try:
        u = urllib.parse.urlsplit(url or "")
        port = u.port
    except ValueError:
        return ("", "", None)
    scheme = (u.scheme or "").lower()
    return (scheme, (u.hostname or "").lower().rstrip("."), port or {"https": 443, "http": 80}.get(scheme))


ORIGIN_CHANGED_MSG = ("The feed's address now points to a different server (scheme, host or port), so its stored "
                      "secrets were cleared and are never sent there: re-enter {what}.")


def _merge_query(submitted: str, existing: str) -> str:
    """Put the stored value back wherever the form sent a "…" placeholder (matched by
    parameter name and occurrence), so editing one parameter or the path keeps the
    secret ones. A placeholder with nothing stored to restore is refused."""
    old: dict[str, list[str]] = {}
    for seg in (existing or "").split("&"):
        if seg:
            k, _, v = seg.partition("=")
            old.setdefault(k, []).append(v)
    seen: dict[str, int] = {}
    out = []
    for seg in (submitted or "").split("&"):
        if not seg:
            continue
        k, eq, v = seg.partition("=")
        i = seen.get(k, 0)
        seen[k] = i + 1
        if eq and v in _PLACEHOLDERS:
            prev = old.get(k, [])
            if i >= len(prev) or prev[i] in _PLACEHOLDERS:
                raise HTTPException(422, f"Re-enter the value of the URL parameter '{urllib.parse.unquote(k)[:60]}'"
                                         " (only its placeholder was sent).")
            v = prev[i]
        out.append(f"{k}{eq}{v}")
    return "&".join(out)


def _stored_query(settings, db: Db, row: dict | None) -> str:
    """The real query string of a saved feed (decrypted), or a legacy plain one."""
    if not row:
        return ""
    if row.get("url_query_enc"):
        try:
            return vault_from(settings).decrypt(row["url_query_enc"], feeds.URL_QUERY_PURPOSE, db.tenant_id)
        except SecretsUnavailable as exc:
            raise HTTPException(422, f"The stored URL parameters cannot be read: {exc}") from None
    return urllib.parse.urlsplit(row["url"]).query


def _store_url(settings, db: Db, base: urllib.parse.SplitResult, query: str) -> tuple[str, str | None]:
    """(url column: address with "…" placeholders, encrypted query string or None)."""
    if not query:
        return urllib.parse.urlunsplit((base.scheme, base.netloc, base.path, "", "")), None
    try:
        enc = vault_from(settings).encrypt(query, feeds.URL_QUERY_PURPOSE, db.tenant_id)
    except SecretsUnavailable as exc:
        raise HTTPException(422, f"URL parameters are stored encrypted: {exc}") from None
    return urllib.parse.urlunsplit((base.scheme, base.netloc, base.path, _redact_query(query), "")), enc


def _upgrade_plain_queries(settings, db: Db, rows: list[dict]) -> None:
    """Feeds saved before query strings were encrypted: move them now (best effort)."""
    for r in rows:
        u = urllib.parse.urlsplit(r["url"])
        if r.get("url_query_enc") or not u.query or u.query == _redact_query(u.query):
            continue
        try:
            url, enc = _store_url(settings, db, u, u.query)
        except HTTPException:
            return  # no secrets key configured: leave as is
        db.run("UPDATE app.data_feeds SET url = %s, url_query_enc = %s WHERE id = %s", (url, enc, r["id"]))
        r["url"], r["url_query_enc"] = url, enc


FEED_COLS = ("id, name, url, url_query_enc, format, kind, scope, options, mapping, auth_type, credentials_enc, schedule_cron,"
             " every_hours, enabled, next_run_at, last_run_at, last_status, last_error, updated_at")


@router.get("/api/integrations/feeds")
def list_feeds(request: Request, db: Db = Depends(get_db, scope="function")) -> dict:
    _require_tenant_admin(db)
    rows = db.all(f"SELECT {FEED_COLS} FROM app.data_feeds ORDER BY name")  # nosec B608
    _upgrade_plain_queries(request.app.state.settings, db, rows)
    return {"feeds": [_feed_out(r) for r in rows]}


@router.post("/api/integrations/feeds")
def save_feed(request: Request, payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    _require_tenant_admin(db)
    settings = request.app.state.settings
    fid = payload.get("id")
    existing = None
    if fid not in (None, ""):
        existing = db.one(f"SELECT {FEED_COLS} FROM app.data_feeds WHERE id = %s", (_feed_id(fid),))  # nosec B608
        if not existing:
            raise HTTPException(404, "Feed not found")
    name = text(payload.get("name"), 120)
    if not name:
        raise HTTPException(422, "name is required")
    url = payload.get("url")
    if url is not None and not isinstance(url, str):
        raise HTTPException(422, "url must be text")
    url = (url or "").strip()
    old_query = _stored_query(settings, db, existing)
    if existing and not url:
        url = _redact_url(existing["url"])  # unchanged: placeholders are filled in below
    try:
        u = urllib.parse.urlsplit(url)
        _port = u.port
    except ValueError:
        raise HTTPException(422, "url is not valid") from None
    # Stored secrets (credentials, URL query values such as SAS signatures) belong to the
    # server they were entered for: when the origin changes they are dropped and must be
    # entered again, so they cannot be replayed to another host (round-3 review RA-2).
    origin_changed = bool(existing) and _origin(existing["url"]) != _origin(url)
    if origin_changed:
        old_query = ""
    try:
        query = _merge_query(u.query, old_query)
    except HTTPException:
        if origin_changed:
            raise HTTPException(422, ORIGIN_CHANGED_MSG.format(what="the URL parameter values")) from None
        raise
    if len(url) > 2000 or len(query) > 4000 or u.scheme not in ("https", "http") or not u.hostname or u.username or u.password \
            or (u.scheme == "http" and not settings.feeds_allow_http):
        raise HTTPException(422, "url must be an https:// address with a host name and no user name or password "
                                 "(SFTP is not supported; put credentials in the credentials fields)")
    fmt = str(payload.get("format") or "csv").lower()
    if fmt not in FORMATS:
        raise HTTPException(422, f"format must be one of {', '.join(FORMATS)}")
    kind = str(payload.get("kind") or "")
    scope = ingest.clean_scope(kind, payload.get("scope"))
    opts_in = payload.get("options") if isinstance(payload.get("options"), dict) else {}
    options: dict[str, Any] = {"mode": "append" if opts_in.get("mode") == "append" else "replace"}
    if opts_in.get("default_shrinkage_pct") not in (None, ""):
        try:
            shrink = float(opts_in["default_shrinkage_pct"])
        except (TypeError, ValueError):
            raise HTTPException(422, "default_shrinkage_pct must be a number") from None
        # Read as the load reads it (a percentage above 1, else a fraction): refused here, not at the first run.
        if not 0 <= (shrink / 100.0 if shrink > 1 else shrink) < 1:
            raise HTTPException(422, "default_shrinkage_pct must be a percentage from 0 to below 100 (30, or 0.3)")
        options["default_shrinkage_pct"] = shrink
    mapping = _clean_mapping(payload.get("mapping"))
    auth_type = str(payload.get("auth_type") or "none")
    if auth_type not in AUTH_TYPES:
        raise HTTPException(422, f"auth_type must be one of {', '.join(AUTH_TYPES)}")
    creds_enc = existing["credentials_enc"] if existing and not origin_changed else None
    creds = payload.get("credentials")
    if auth_type == "none":
        creds_enc = None
    elif isinstance(creds, dict) and any(str(v or "").strip() for v in creds.values()):
        need = {"bearer": ("token",), "basic": ("username", "password"), "header": ("header", "value")}[auth_type]
        clean = {k: str(creds.get(k) or "")[:4000] for k in need}
        if any(not clean[k] for k in need):
            raise HTTPException(422, f"credentials need: {', '.join(need)}")
        if auth_type == "header" and not all(c.isalnum() or c == "-" for c in clean["header"]):
            raise HTTPException(422, "header name may only contain letters, digits and '-'")
        try:
            creds_enc = vault_from(settings).encrypt(json.dumps(clean), feeds.CRED_PURPOSE, db.tenant_id)
        except SecretsUnavailable as exc:
            raise HTTPException(422, str(exc)) from None
    elif origin_changed:
        raise HTTPException(422, ORIGIN_CHANGED_MSG.format(what="the credentials"))
    elif not creds_enc or (existing and existing["auth_type"] != auth_type):
        raise HTTPException(422, "credentials are required for this authentication type")
    else:
        # Kept credentials move to the current key on every save (RA5-6), so re-saving a
        # feed after a key rotation is enough; no need to type them again.
        try:
            creds_enc = vault_from(settings).reencrypt(creds_enc, feeds.CRED_PURPOSE, db.tenant_id)
        except SecretsUnavailable as exc:
            raise HTTPException(422, f"The saved credentials cannot be read ({exc}); enter them again.") from None
    sched_cron = text(payload.get("schedule_cron"), 120) or None
    every = payload.get("every_hours")
    every = None if every in (None, "") or sched_cron else every
    try:
        every = _whole(every) if every is not None else None
        cron.validate(sched_cron, every)
    except (cron.CronError, ValueError) as exc:
        raise HTTPException(422, f"schedule: {exc}") from None
    enabled = bool(payload.get("enabled", False))
    if enabled and not (sched_cron or every):
        raise HTTPException(422, "an enabled feed needs a schedule (cron expression or every N hours)")
    nxt = cron.next_run(sched_cron, every) if enabled else None
    url, query_enc = _store_url(settings, db, u, query)
    vals = (name, url, query_enc, fmt, kind, jsonb(scope), jsonb(options), jsonb(mapping), auth_type, creds_enc, sched_cron, every,
            enabled, nxt)
    if existing:
        db.run("UPDATE app.data_feeds SET name=%s, url=%s, url_query_enc=%s, format=%s, kind=%s, scope=%s, options=%s, mapping=%s,"
               " auth_type=%s, credentials_enc=%s, schedule_cron=%s, every_hours=%s, enabled=%s, next_run_at=%s WHERE id=%s",
               (*vals, existing["id"]))
        new_id = existing["id"]
    else:
        new_id = db.one("INSERT INTO app.data_feeds (name, url, url_query_enc, format, kind, scope, options, mapping, auth_type,"
                        " credentials_enc, schedule_cron, every_hours, enabled, next_run_at)"
                        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id", vals)["id"]
    db.activity(f"{'updated' if existing else 'created'} data feed {name}", "integration", payload={"feed": new_id, "kind": kind, "scope": "admin"})
    return {"feed": _feed_out(db.one(f"SELECT {FEED_COLS} FROM app.data_feeds WHERE id = %s", (new_id,)))}  # nosec B608


@router.post("/api/integrations/feeds/delete")
def delete_feed(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    _require_tenant_admin(db)
    fid = _feed_id(payload.get("id"))
    if not db.run("DELETE FROM app.data_feeds WHERE id = %s", (fid,)):
        raise HTTPException(404, "Feed not found")
    db.activity("deleted data feed", "integration", payload={"feed": fid, "scope": "admin"})
    return {"status": "deleted"}


@router.post("/api/integrations/feeds/run")
def run_feed_now(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Run a feed now (tenant admin). The worker runs it at its next pass, with the feed's own
    identity exactly like a scheduled run, and records it in its history. The fetch never runs
    inside this request (RA12-2: a slow server held a request thread and a database connection
    for ever)."""
    _require_tenant_admin(db)
    fid = _feed_id(payload.get("id"))
    f = db.one("SELECT id, name FROM app.data_feeds WHERE id = %s", (fid,))
    if not f or not feeds.request_run(db, fid):
        raise HTTPException(404, "Feed not found")
    db.activity("asked to run data feed", "integration", payload={"feed": fid, "scope": "admin"})
    return {"status": "queued", "feed_id": fid,
            "message": f"{f['name']}: queued. It runs within a minute; the result appears in its run history."}


@router.post("/api/integrations/feeds/preview")
def preview_feed_file(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Column mapping helper: apply a mapping to sample rows and run the data-quality
    checks without saving anything."""
    _require_tenant_admin(db)
    kind = str(payload.get("kind") or "")
    scope = ingest.clean_scope(kind, payload.get("scope"))
    rows = apply_mapping(as_rows(payload.get("rows"), 5000), _clean_mapping(payload.get("mapping")))
    return {"rows": rows[:50], "issues": _dry_run(db, kind, scope, rows)}


@router.get("/api/integrations/runs")
def list_runs(feed_id: int | None = None, key_id: str | None = None, limit: int = Query(20, ge=1, le=200),
              db: Db = Depends(get_db, scope="function")) -> dict:
    _require_tenant_admin(db)
    rows = db.all("SELECT id, feed_id, api_key_id::text AS api_key_id, source, trigger, kind, scope_key, status, rows_in, rows_loaded,"
                  " errors, warnings, started_at, finished_at FROM app.feed_runs"
                  " WHERE (%s::bigint IS NULL OR feed_id = %s) AND (%s::text IS NULL OR api_key_id::text = %s)"
                  " ORDER BY started_at DESC, id DESC LIMIT %s", (feed_id, feed_id, key_id, key_id, limit))
    return {"runs": [{**r, "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"])} for r in rows]}


# ---------------------------------------------------------------------------- data quality

DQ_KIND_FOR = {"volume_forecast": "ts_{ch}_forecast", "volume_actual": "ts_{ch}_actual", "volume_tactical": "ts_{ch}_tactical",
               "fte_demand": "fte_demand", "budget": "budget", "attrition": "attrition_weekly", "shrinkage": "shrinkage_weekly",
               "headcount": "headcount", "roster": "roster_wide", "new_hire": "new_hire", "hiring_results": "hiring_actuals"}


def _dry_run(db: Db, kind: str, scope: dict, rows: list[dict]) -> list[dict]:
    dkind = DQ_KIND_FOR[kind].format(ch=ingest.CH_KIND.get(scope.get("channel", ""), "voice"))
    spec = dq.spec_for(dkind)
    key = ingest.target_key(kind, scope)
    cfg = dq.thresholds(db, key)
    # Numbers and dates read exactly as the upload will read them (RB11-10: the preview passed
    # files the save refused, and read dates value by value).
    extra = dq.prepare(db, spec, key, rows)
    issues = dq.check_raw(spec, rows, cfg) + extra + dq.business_area_issues(spec, key, rows)
    if not any(i["severity"] == "error" for i in issues) and spec.dates:
        try:
            normalised = _normalise_for_check(kind, scope, rows)
            issues += dq.check_loaded(spec, normalised, normalised, cfg)
        except HTTPException as exc:
            issues.append({"check": "load", "severity": "error", "message": str(exc.detail)[:500]})
    return issues


def _normalise_for_check(kind: str, scope: dict, rows: list[dict]) -> list[dict]:
    from .. import domain

    if kind.startswith("volume_"):
        return domain.normalize_timeseries(f"{ingest.CH_KIND[scope['channel']]}_{kind.split('_', 1)[1]}", rows)
    if kind == "fte_demand":
        return domain.normalize_demand(rows, scope.get("channel") or "Voice", None)[0]
    if kind == "budget":
        return domain.normalize_budget(rows)
    if kind == "attrition":
        return domain.normalize_attrition_weekly(rows)
    if kind == "shrinkage":
        return domain.normalize_shrink_weekly(rows)
    return rows


@router.post("/api/dq/check")
def dq_check(payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    """Data-quality preview for an upload (nothing is saved or recorded)."""
    kind = str(payload.get("kind") or "")
    scope = ingest.clean_scope(kind, payload.get("scope"))
    issues = _dry_run(db, kind, scope, as_rows(payload.get("rows")))
    return {"status": dq.status_of(issues), "issues": issues}


# Organisation-wide datasets that carry a business area on every row (decision after round 11).
BA_DATASETS = (("roster_wide", "Shift schedule"), ("headcount", "Headcount"), ("new_hire", "New-hire classes"),
               ("shrinkage_weekly", "Shrinkage"), ("attrition_weekly", "Attrition"))


@router.get("/api/dq/missing-business-area")
def missing_business_area(db: Db = Depends(get_db, scope="function")) -> dict:
    """Stored organisation-wide rows that name no business area (blank, "All" or "*"), saved
    before uploads refused them: row numbers only, never their contents. Tenant admins."""
    _require_tenant_admin(db)
    out = []
    for kind, label in BA_DATASETS:
        # Every organisation-wide copy: the global one and each location's (review on #131).
        keys = sorted(k for k in ds_scope_keys(db, kind) if is_org_wide_key(k))
        for key in keys:
            rows = ds_get(db, kind, key)
            issues = dq.business_area_issues(dq.spec_for(kind), key, rows if isinstance(rows, list) else [])
            if issues:
                where = "" if key.strip().lower() == "global" else f" ({key.split('|', 1)[-1] or key})"
                out.append({"kind": kind, "label": label + where, "scope_key": key, "count": issues[0]["count"],
                            "rows": issues[0]["details"][:50]})
    return {"datasets": out}


@router.get("/api/dq/status")
def dq_status(kind: str | None = None, db: Db = Depends(get_db, scope="function")) -> dict:
    """Latest data-quality result per dataset and scope the caller can read."""
    return {"datasets": dq.latest_status(db, text(kind, 60) or None)}


# ---------------------------------------------------------------------------- notification preferences

def _prefs_out(db: Db, settings) -> dict:
    row = db.one("SELECT prefs, teams_webhook_enc IS NOT NULL AS teams_set FROM app.notification_prefs WHERE user_id = app.current_user_id()")
    me = db.one("SELECT email FROM app.users WHERE id = app.current_user_id()") or {}
    return {"prefs": notify.merged_prefs(row["prefs"] if row else {}), "teams_webhook_set": bool(row and row["teams_set"]),
            "email": me.get("email") or "", "email_configured": bool(settings.smtp_host and settings.smtp_from),
            "secrets_configured": vault_from(settings).available,
            "is_tenant_admin": is_tenant_admin(db)}


@router.get("/api/notifications/prefs")
def get_prefs(request: Request, db: Db = Depends(get_db, scope="function")) -> dict:
    return _prefs_out(db, request.app.state.settings)


@router.post("/api/notifications/prefs")
def save_prefs(request: Request, payload: dict = Body(...), db: Db = Depends(get_db, scope="function")) -> dict:
    settings = request.app.state.settings
    raw = payload.get("prefs")
    if not isinstance(raw, dict):
        raise HTTPException(422, "prefs must be an object")
    if raw.get("timezone") not in (None, "") and not notify._zone(raw.get("timezone")):
        raise HTTPException(422, "timezone is not a known time zone")
    q = raw.get("quiet_hours") if isinstance(raw.get("quiet_hours"), dict) else {}
    for k in ("start", "end"):
        if q.get(k) not in (None, "") and not notify._hhmm(q.get(k)):
            raise HTTPException(422, f"quiet_hours.{k} must be HH:MM")
    if raw.get("digest_hour") not in (None, "") and not (isinstance(raw.get("digest_hour"), int)
                                                       and not isinstance(raw["digest_hour"], bool) and 0 <= raw["digest_hour"] <= 23):
        raise HTTPException(422, "digest_hour must be a whole hour from 0 to 23")
    prefs = notify.merged_prefs(raw)
    if not is_tenant_admin(db):
        prefs["events"]["feed_failure"] = {c: False for c in notify.CHANNELS}
    enc_sql, enc_val = "", None
    hook = payload.get("teams_webhook_url")
    if hook is not None:
        hook = str(hook).strip()
        if hook:
            try:
                u = urllib.parse.urlsplit(hook)
            except ValueError:
                raise HTTPException(422, "Teams webhook URL is not valid") from None
            host = (u.hostname or "").lower()
            if (u.scheme != "https" and not (settings.feeds_allow_http and u.scheme == "http")) or len(hook) > 2000 \
                    or not any(host == h or host.endswith("." + h) for h in settings.teams_allowed_hosts):
                raise HTTPException(422, "Teams webhook URL must be an https:// URL on an allowed Microsoft host "
                                         f"({', '.join(settings.teams_allowed_hosts)})")
            try:
                enc_val = vault_from(settings).encrypt(hook, notify.TEAMS_PURPOSE, db.tenant_id)
            except SecretsUnavailable as exc:
                raise HTTPException(422, str(exc)) from None
        enc_sql = ", teams_webhook_enc = EXCLUDED.teams_webhook_enc"
    else:
        # A saved webhook moves to the current key whenever its owner saves (RA5-6).
        row = db.one("SELECT teams_webhook_enc FROM app.notification_prefs WHERE user_id = app.current_user_id()")
        stored = row["teams_webhook_enc"] if row else None
        vault = vault_from(settings)
        if stored and vault.available and not vault.is_current(stored):
            try:
                enc_val = vault.reencrypt(stored, notify.TEAMS_PURPOSE, db.tenant_id)
                enc_sql = ", teams_webhook_enc = EXCLUDED.teams_webhook_enc"
            except SecretsUnavailable:
                pass  # unreadable: left as is; delivery reports it and the user can paste it again
    db.run("INSERT INTO app.notification_prefs (prefs, teams_webhook_enc) VALUES (%s, %s)"
           f" ON CONFLICT (user_id) DO UPDATE SET prefs = EXCLUDED.prefs{enc_sql}",  # nosec B608 - constant fragment
           (jsonb(prefs), enc_val))
    return _prefs_out(db, settings)


@router.get("/api/notifications/outbox")
def my_messages(all: bool = False, limit: int = Query(30, ge=1, le=200), db: Db = Depends(get_db, scope="function")) -> dict:  # noqa: A002
    """Your recent messages and their delivery status (tenant admins: everyone's, without bodies)."""
    if all:
        _require_tenant_admin(db)
    rows = db.all("SELECT o.id, o.event_type, o.channel, o.subject, o.status, o.attempts, o.last_error, o.created_at, o.sent_at,"
                  " COALESCE(NULLIF(u.display_name, ''), u.email) AS recipient FROM app.notification_outbox o"
                  # Bookkeeping marks ("in an alert summary") are not messages (RC12-7).
                  " LEFT JOIN app.users u ON u.id = o.user_id WHERE (%s OR o.user_id = app.current_user_id()) AND NOT o.is_mark"
                  " ORDER BY o.created_at DESC, o.id DESC LIMIT %s", (all, limit))
    return {"messages": [{**r, "created_at": _iso(r["created_at"]), "sent_at": _iso(r["sent_at"])} for r in rows]}


@router.post("/api/notifications/test")
def test_message(request: Request, db: Db = Depends(get_db, scope="function")) -> dict:
    # At most one test a minute per user (RA11-11: one viewer could queue 1,200 a minute and hold
    # up every tenant's deliveries): this process refuses a second one, and the outbox keeps at
    # most one row per user, channel and minute whichever process takes the request.
    # Only channels that can deliver, and each one that cannot is named (RC11-12: "it arrives
    # within a minute" was promised when no e-mail server was set up and no webhook saved).
    prefs = _prefs_out(db, request.app.state.settings)
    skipped = []
    if not prefs["email_configured"]:
        skipped.append({"channel": "email", "reason": "No e-mail server is set up for this installation (SMTP_HOST / SMTP_FROM)."})
    elif not prefs["email"]:
        skipped.append({"channel": "email", "reason": "Your account has no e-mail address."})
    if not prefs["teams_webhook_set"]:
        skipped.append({"channel": "teams", "reason": "No Teams webhook is saved."})
    if len(skipped) == 2:
        return {"queued": 0, "skipped": skipped}
    # Counted only when a message can be queued (review on #124: a refused test used the minute).
    if not _test_limit(request).hit(str(db.user_id)):
        raise HTTPException(429, "A test message was already sent in the last minute. Wait a minute and try again.",
                            headers={"Retry-After": "60"})
    minute = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M")
    n = notify.enqueue(db, "test", "*", "capacity.viewer", [db.user_id], "", "CAP-CONNECT test message",
                       "This is a test message. If you can read it, your notification settings work.",
                       f"{request.app.state.settings.app_base_url}/settings#settings-notifications",
                       f"test:{minute}")
    return {"queued": n, "skipped": skipped}


def _test_limit(request: Request) -> FixedWindowLimiter:
    state = request.app.state
    lim = getattr(state, "notification_test_limiter", None)
    if lim is None:
        lim = state.notification_test_limiter = FixedWindowLimiter(state.settings.notification_tests_per_minute)
    return lim
