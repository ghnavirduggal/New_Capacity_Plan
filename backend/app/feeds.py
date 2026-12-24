"""Pull feeds and push loads: identities, safe HTTPS fetching and the run lifecycle.

A feed run (scheduled, or "Run now" by a tenant admin; both run in the worker, never in an
API request, review RA12-2):

    1. as the feed identity: read its configuration, open a run record
    2. fetch the file over HTTPS (credentials decrypted in memory only)
    3. as the feed identity: map columns, then load through the same endpoint a
       manual upload uses (validation, data-quality gate, RLS, audit)
    4. as the feed identity: close the run record (status, rows, errors) and,
       on failure, queue a "feed failed" notification for tenant administrators

Each step is its own transaction, so a failed load still leaves its run record.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from fastapi import HTTPException

from . import cron, ingest
from .crypto import SecretsUnavailable, vault_from
from .db import Db, jsonb, session
from .dq import DQBlocked
from .fileparse import apply_mapping, parse_table
from .security import Principal

log = logging.getLogger("capacity.feeds")

FEED_ISSUER = "urn:cap-connect:feed"
KEY_ISSUER = "urn:cap-connect:api-key"
CRED_PURPOSE = "feed-credentials"
URL_QUERY_PURPOSE = "feed-url-query"     # the feed URL's query string (pre-signed / SAS tokens)


class FetchError(Exception):
    """A pull could not fetch its file; the message is safe to show (no secrets)."""


# ---------------------------------------------------------------------------- identities

def feed_principal(feed_id: int, name: str, kind: str, scope: dict, tenant_key: str) -> Principal:
    ba = ingest.target_ba(kind, scope)
    return Principal(subject=str(feed_id), roles=frozenset(ingest.roles_for([kind], [ba] if ba else ["*"])),
                     issuer=FEED_ISSUER, name=f"Feed: {name}"[:200], email="", tenant_key=tenant_key)


def key_principal(key_id: str, name: str, kinds: list[str], bas: list[str], tenant_key: str) -> Principal:
    return Principal(subject=str(key_id), roles=frozenset(ingest.roles_for(kinds, bas)), issuer=KEY_ISSUER,
                     name=f"API key: {name}"[:200], email="", tenant_key=tenant_key)


# ---------------------------------------------------------------------------- safe outbound HTTP

_EMBEDS_V4 = [ipaddress.ip_network(n) for n in ("::ffff:0:0/96",      # IPv4-mapped
                                                  "::/96",              # IPv4-compatible (deprecated)
                                                  "64:ff9b::/96",       # NAT64 well-known prefix
                                                  "64:ff9b:1::/48",     # NAT64 local-use prefix
                                                  "::ffff:0:0:0/96")]   # IPv4-translated


def blocked_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for anything that is not a plain public unicast address: private,
    loopback, link-local, reserved, multicast, and IPv6 forms that embed an IPv4
    address (mapped / compatible / NAT64 / translated, or 6to4 / Teredo carrying a
    non-public IPv4), which some networks route to the embedded address."""
    if not ip.is_global or ip.is_multicast:
        return True
    if ip.version == 6:
        if any(ip in n for n in _EMBEDS_V4):
            return True
        embedded = [e for e in (ip.sixtofour, *(ip.teredo or ())) if e is not None]
        if any(not e.is_global for e in embedded):
            return True
    return False


def resolve_checked(url: str, settings, allowed_hosts: list[str] | None = None) -> tuple[urllib.parse.SplitResult, list[str]]:
    """HTTPS only (http:// only with FEEDS_ALLOW_HTTP in development), no credentials
    in the URL, and no private / loopback / link-local targets unless
    FEEDS_ALLOW_PRIVATE_HOSTS (development) - a guard against server-side request
    forgery into the private network. Returns the parsed URL and the validated
    addresses; the connection is made to one of THOSE addresses (no second DNS
    lookup, so a name that changes its answer cannot slip past the check)."""
    try:
        u = urllib.parse.urlsplit((url or "").strip())
        port = u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        raise FetchError("The URL is not valid.") from None
    if u.scheme not in ("https", "http") or (u.scheme == "http" and not settings.feeds_allow_http):
        raise FetchError("Only https:// URLs are allowed.")
    if not u.hostname or u.username or u.password:
        raise FetchError("The URL must have a host name and no user name or password (use the credentials fields).")
    host = u.hostname.lower().rstrip(".")
    if allowed_hosts is not None and not any(host == h or host.endswith("." + h) for h in allowed_hosts):
        raise FetchError(f"Host '{host[:80]}' is not an allowed host.")
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        raise FetchError(f"Host '{host[:80]}' could not be resolved.") from None
    ips: list[str] = []
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if not settings.feeds_allow_private and blocked_address(ip):
            raise FetchError(f"Host '{host[:80]}' resolves to a private or reserved address.")
        if str(ip) not in ips:
            ips.append(str(ip))
    if not ips:
        raise FetchError(f"Host '{host[:80]}' could not be resolved.")
    return u, ips


def check_url(url: str, settings, allowed_hosts: list[str] | None = None) -> urllib.parse.SplitResult:
    return resolve_checked(url, settings, allowed_hosts)[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Connects to a pre-validated address; the Host header stays the name."""

    def __init__(self, host: str, port: int, ip: str, **kw: Any):
        super().__init__(host, port, **kw)
        self._ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """TLS to a pre-validated address, verifying the certificate (and SNI) for the name."""

    def __init__(self, host: str, port: int, ip: str, **kw: Any):
        super().__init__(host, port, context=ssl.create_default_context(), **kw)
        self._ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _proxy_for(u: urllib.parse.SplitResult) -> str | None:
    """An egress proxy configured for this URL (HTTPS_PROXY / NO_PROXY): it then
    resolves and connects, and enforces its own deny list."""
    host = u.hostname or ""
    if urllib.request.proxy_bypass(host):
        return None
    return urllib.request.getproxies().get(u.scheme)


class _Tracked:
    """Connections an urllib opener makes, so the deadline watchdog can cut them (the proxy
    path; review on #133: without it a proxy or server dripping headers held the fetch)."""

    def __init__(self):
        self.conns: list[http.client.HTTPConnection] = []
        self.aborted = False
        self._lock = threading.Lock()

    def _track(self, conn):
        # http.client connects lazily, so cutting a socket is not enough (review on #133): a
        # connection refuses to connect once the deadline has fired, and is cut if it fires
        # while connecting.
        with self._lock:
            if self.aborted:
                raise FetchError("The server was too slow: no complete answer in time.")
            self.conns.append(conn)
        connect = conn.connect

        def guarded_connect() -> None:
            if self.aborted:
                raise FetchError("The server was too slow: no complete answer in time.")
            connect()
            if self.aborted:
                _abort(conn)

        conn.connect = guarded_connect  # type: ignore[method-assign]
        return conn

    def http(self, *a: Any, **kw: Any) -> http.client.HTTPConnection:
        return self._track(http.client.HTTPConnection(*a, **kw))

    def https(self, *a: Any, **kw: Any) -> http.client.HTTPSConnection:
        return self._track(http.client.HTTPSConnection(*a, **kw))

    def abort(self) -> None:
        with self._lock:
            self.aborted = True
            conns = list(self.conns)
        for conn in conns:
            _abort(conn)


class _TrackedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, tracked: _Tracked):
        super().__init__()
        self._tracked = tracked

    def http_open(self, req):  # noqa: D401
        return self.do_open(self._tracked.http, req)


class _TrackedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, tracked: _Tracked):
        super().__init__(context=ssl.create_default_context())
        self._tracked = tracked

    def https_open(self, req):  # noqa: D401
        return self.do_open(self._tracked.https, req, context=self._context)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise FetchError(f"The server redirected (HTTP {code}); use the final URL instead.")


def _total_seconds(settings, total: float | None) -> float:
    return float(total if total is not None else getattr(settings, "feeds_total_seconds", 120.0))


def _too_slow(total: float) -> FetchError:
    return FetchError(f"The server was too slow: no complete answer within {total:g} seconds.")


def _read_all(resp, limit: int, deadline: float, total: float) -> bytes:
    """Read a response body chunk by chunk, stopping at the size limit or the deadline (a
    server that sends one byte at a time used to hold a fetch for ever, RA12-2)."""
    parts: list[bytes] = []
    size = 0
    while True:
        if time.monotonic() >= deadline:
            raise _too_slow(total)
        chunk = resp.read1(64 * 1024)
        if not chunk:
            if time.monotonic() >= deadline:      # the watchdog cut the connection
                raise _too_slow(total)
            if getattr(resp, "length", None):      # fewer bytes than Content-Length announced
                raise FetchError("The server closed the connection before sending the whole file.")
            return b"".join(parts)
        parts.append(chunk)
        size += len(chunk)
        if size > limit:
            return b"".join(parts)


def http_request(url: str, settings, *, method: str = "GET", headers: dict | None = None, body: bytes | None = None,
                 allowed_hosts: list[str] | None = None, max_bytes: int | None = None,
                 total_seconds: float | None = None) -> tuple[int, bytes]:
    """Every outbound call (feed pulls, Teams webhooks). ``total_seconds`` bounds the whole
    call, connecting and reading included (default FEEDS_TOTAL_SECONDS); each single read
    still waits at most FEEDS_TIMEOUT_SECONDS."""
    u, ips = resolve_checked(url, settings, allowed_hosts)
    limit = max_bytes or settings.feeds_max_bytes
    total = _total_seconds(settings, total_seconds)
    deadline = time.monotonic() + total
    hdrs = {"User-Agent": "cap-connect-feeds/1", **(headers or {})}
    try:
        if _proxy_for(u):
            tracked = _Tracked()
            opener = urllib.request.build_opener(_NoRedirect, _TrackedHTTPHandler(tracked), _TrackedHTTPSHandler(tracked))
            req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
            watchdog = threading.Timer(total, tracked.abort)
            watchdog.daemon = True
            watchdog.start()
            try:
                with opener.open(req, timeout=min(settings.feeds_timeout, total)) as resp:  # nosec B310 - scheme and host checked above
                    data, status = _read_all(resp, limit, deadline, total), resp.status
            finally:
                watchdog.cancel()
        else:
            status, data = _pinned(u, ips, settings.feeds_timeout, method, hdrs, body, limit, deadline, total)
    except urllib.error.HTTPError as exc:
        raise FetchError(f"The server answered HTTP {exc.code}.") from None
    except FetchError:
        raise
    except (http.client.HTTPException, OSError) as exc:
        if time.monotonic() >= deadline:
            raise _too_slow(total) from None
        reason = getattr(exc, "reason", exc)
        raise FetchError(f"Could not connect: {type(reason).__name__}.") from None
    if len(data) > limit:
        raise FetchError(f"The file is larger than the {limit // (1024 * 1024)} MB limit.")
    return status, data


def _abort(conn: http.client.HTTPConnection) -> None:
    """Deadline reached: cut the connection, so a read waiting on it ends at once (also while
    the server is still sending its headers)."""
    sock = conn.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _pinned(u: urllib.parse.SplitResult, ips: list[str], timeout: float, method: str, headers: dict, body: bytes | None,
            limit: int, deadline: float, total: float) -> tuple[int, bytes]:
    cls = _PinnedHTTPSConnection if u.scheme == "https" else _PinnedHTTPConnection
    path = urllib.parse.urlunsplit(("", "", u.path or "/", u.query, ""))
    last: Exception | None = None
    for ip in ips[:4]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _too_slow(total)
        # Tracked like the proxy path (review on #133): a watchdog that fires while the socket or
        # the TLS handshake is still being set up cuts the connection as soon as it exists.
        tracked = _Tracked()
        conn = tracked._track(cls(u.hostname, u.port or (443 if u.scheme == "https" else 80), ip,
                                  timeout=min(timeout, remaining)))
        watchdog = threading.Timer(remaining, tracked.abort)
        watchdog.daemon = True
        watchdog.start()
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise FetchError(f"The server redirected (HTTP {resp.status}); use the final URL instead.")
            if resp.status >= 400:
                raise FetchError(f"The server answered HTTP {resp.status}.")
            return resp.status, _read_all(resp, limit, deadline, total)
        except (http.client.HTTPException, OSError) as exc:
            if time.monotonic() >= deadline:
                raise _too_slow(total) from None
            last = exc  # try the next validated address
        finally:
            watchdog.cancel()
            conn.close()
    raise last or OSError("no address")


def auth_headers(auth_type: str, creds: dict) -> dict[str, str]:
    import base64

    if auth_type == "bearer":
        return {"Authorization": f"Bearer {creds.get('token', '')}"}
    if auth_type == "basic":
        raw = f"{creds.get('username', '')}:{creds.get('password', '')}".encode()
        return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    if auth_type == "header":
        return {str(creds.get("header") or "X-API-Key"): str(creds.get("value", ""))}
    return {}


# ---------------------------------------------------------------------------- runs

def _scope_of(row: dict) -> dict:
    return row["scope"] if isinstance(row.get("scope"), dict) else {}


def _issues_summary(result: dict | None) -> tuple[list, list]:
    issues = (result or {}).get("issues") or []
    errs = [{"check": i.get("check"), "message": i.get("message"), "details": (i.get("details") or [])[:20]}
            for i in issues if i.get("severity") == "error"]
    warns = [{"check": i.get("check"), "message": i.get("message")} for i in issues if i.get("severity") == "warning"]
    return errs, warns


def _http_detail(exc: HTTPException) -> str:
    d = exc.detail
    if isinstance(d, dict):
        return str(d.get("message") or d)[:1000]
    if isinstance(d, list):
        return "; ".join(str(x.get("msg") if isinstance(x, dict) else x) for x in d)[:1000]
    return str(d)[:1000]


def execute_load(pool, principal: Principal, source: str, kind: str, scope: dict, rows: list[dict],
                 options: dict) -> tuple[str, dict, list, list]:
    """Load rows as ``principal``. Returns (status, summary, errors, warnings); never raises
    for data problems (they are reported in the run record)."""
    summary: dict[str, Any] = {"rows_in": len(rows), "rows_loaded": 0, "data_quality": None}
    try:
        with session(pool, principal, source) as db:
            summary = ingest.load(db, kind, scope, rows, options)
    except DQBlocked as exc:
        errs, warns = _issues_summary(exc.result)
        return "blocked", {**summary, "data_quality": exc.result}, errs, warns
    except HTTPException as exc:
        return "failed", summary, [{"check": "load", "message": _http_detail(exc), "status": exc.status_code}], []
    errs, warns = _issues_summary(summary.get("data_quality"))
    return ("warning" if warns else "ok"), summary, errs, warns


def notify_feed_failure(db: Db, feed_name: str, status: str, message: str, run_id: int, base_url: str) -> None:
    from .notify import safe_enqueue

    what = "was rejected by data-quality checks" if status == "blocked" else "failed"
    safe_enqueue(db, "feed_failure", "*", "capacity.admin", None, "",
                 f"Data feed '{feed_name}' {what}", f"The data feed '{feed_name}' {what}: {message[:500]}\n"
                 "Nothing from this run reached the plans. Open Admin › Feeds & API keys for the run history.",
                 f"{base_url}/admin#settings-feeds", f"feed-run:{run_id}")


def feed_url(feed: dict, settings, tenant_id: str) -> str:
    """The address to fetch: the stored URL with its encrypted query string put back
    (feeds saved before migration 011 may still hold a plain one)."""
    if not feed.get("url_query_enc"):
        return feed["url"]
    u = urllib.parse.urlsplit(feed["url"])
    query = vault_from(settings).decrypt(feed["url_query_enc"], URL_QUERY_PURPOSE, tenant_id)
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, query, ""))


def run_feed(pool, settings, feed_id: int, tenant_key: str, name: str, kind: str, scope: dict, trigger: str) -> dict:
    principal = feed_principal(feed_id, name, kind, scope, tenant_key)
    with session(pool, principal, "pull") as db:
        feed = db.one("SELECT id, name, url, url_query_enc, format, kind, scope, options, mapping, auth_type, credentials_enc,"
                      " schedule_cron, every_hours, enabled FROM app.data_feeds WHERE id = %s", (feed_id,))
        if not feed:
            raise HTTPException(404, "Feed not found")
        run_id = db.one("SELECT app.feed_run_begin(%s, NULL, %s, %s, %s) AS id",
                        (feed_id, trigger, feed["kind"], ingest.target_key(feed["kind"], _scope_of(feed))))["id"]
        tenant_id = db.tenant_id
    status, summary, errs, warns = "failed", {"rows_in": 0, "rows_loaded": 0}, [], []
    try:
        creds: dict = {}
        if feed["auth_type"] != "none":
            if not feed["credentials_enc"]:
                raise FetchError("Credentials are not set.")
            creds = json.loads(vault_from(settings).decrypt(feed["credentials_enc"], CRED_PURPOSE, tenant_id))  # guard: not request data
        _code, data = http_request(feed_url(feed, settings, tenant_id), settings, headers=auth_headers(feed["auth_type"], creds))
        rows = apply_mapping(parse_table(data, feed["format"]), feed["mapping"] if isinstance(feed["mapping"], dict) else {})
        status, summary, errs, warns = execute_load(pool, principal, "pull", feed["kind"], _scope_of(feed), rows,
                                                    feed["options"] if isinstance(feed["options"], dict) else {})
    except (FetchError, SecretsUnavailable) as exc:
        errs = [{"check": "fetch", "message": str(exc)}]
    except HTTPException as exc:  # unreadable file
        errs = [{"check": "parse", "message": _http_detail(exc)}]
    except Exception as exc:  # noqa: BLE001 - one bad feed must not stop the others; never log secrets
        log.warning("feed %s failed: %s", feed_id, type(exc).__name__)
        errs = [{"check": "internal", "message": "Unexpected error while running the feed."}]
    nxt = cron.next_run(feed["schedule_cron"], feed["every_hours"]) if feed["enabled"] else None
    with session(pool, principal, "pull") as db:
        db.run("SELECT app.feed_run_end(%s, %s, %s, %s, %s, %s, %s)",
               (run_id, status, summary["rows_in"], summary["rows_loaded"], jsonb(errs), jsonb(warns), nxt))
        if status in ("failed", "blocked"):
            notify_feed_failure(db, feed["name"], status, (errs[0]["message"] if errs else status), run_id, settings.app_base_url)
    return {"feed_id": feed_id, "run_id": run_id, "status": status, "rows_in": summary["rows_in"],
            "rows_loaded": summary["rows_loaded"], "errors": errs, "warnings": warns}


# A claimed pull ends within FEEDS_TOTAL_SECONDS; the lease only matters if a worker dies
# mid-run, when the tenant's other feeds wait for it to expire.
CLAIM_LEASE_SECONDS = 900


def claim_feeds(pool, limit: int = 10) -> list[dict]:
    """Feeds to run now: due on their schedule or asked for with "Run now". At most one per
    tenant, oldest first across tenants, and none for a tenant with a pull still running
    (app.worker_claim_feeds, migration 022), so one tenant's feeds cannot hold up another's."""
    with pool.connection() as conn:
        return conn.execute("SELECT * FROM app.worker_claim_feeds(%s, %s)", (limit, CLAIM_LEASE_SECONDS)).fetchall()


def run_claimed(pool, settings, f: dict) -> dict | None:
    try:
        res = run_feed(pool, settings, f["feed_id"], f["tenant_key"], f["name"], f["kind"],
                       f["scope"] if isinstance(f["scope"], dict) else {}, f.get("trigger") or "schedule")
    except Exception as exc:  # noqa: BLE001 - one bad feed must not stop the others
        # Failed before its run record was closed: hand the claim back (due again, a "Run now"
        # still recorded) instead of finishing it (review on #133: the feed stayed "running" for
        # the lease and its Run now was lost).
        log.warning("feed %s could not run: %s", f["feed_id"], type(exc).__name__)
        release_claim(pool, f)
        return None
    finish_claim(pool, f)
    return res


def _claim_call(pool, fn: str, f: dict) -> None:
    try:
        with pool.connection() as conn:
            conn.execute(f"SELECT app.{fn}(%s, %s)", (f["feed_id"], f.get("claim_token")))  # nosec B608 - fixed names
    except Exception as exc:  # noqa: BLE001 - the lease expires anyway
        log.warning("feed %s claim not updated (%s): %s", f.get("feed_id"), fn, type(exc).__name__)


def release_claim(pool, f: dict) -> None:
    """Hand back a claim whose run never started (worker stopping): due again at once; a "Run
    now" is still recorded. Only this claim's token counts (review on #133)."""
    _claim_call(pool, "worker_release_feed", f)


def finish_claim(pool, f: dict) -> None:
    """The claimed run is over: a "Run now" asked before the claim is done."""
    _claim_call(pool, "worker_finish_feed", f)


def run_due_feeds(pool, settings, limit: int = 10) -> list[dict]:
    """Run every feed claimed now, one after another (tests, ``worker --once``). The worker's
    loop runs them on their own threads instead (worker.FeedRunner)."""
    out = []
    for f in claim_feeds(pool, limit):
        res = run_claimed(pool, settings, f)
        if res is not None:
            out.append(res)
    return out


def request_run(db: Db, feed_id: int) -> bool:
    """"Run now": ask the worker to run the feed at its next pass (RA12-2: the fetch used to run
    inside the API request, so a slow server held a request thread and a database connection
    until a restart)."""
    return bool(db.run("UPDATE app.data_feeds SET run_requested_at = now() WHERE id = %s", (feed_id,)))


def push(pool, principal: Principal, key_id: str, kind: str, scope: dict, rows: list[dict], options: dict) -> dict:
    with session(pool, principal, "push") as db:
        run_id = db.one("SELECT app.feed_run_begin(NULL, %s, 'push', %s, %s) AS id",
                        (key_id, kind, ingest.target_key(kind, scope)))["id"]

    def close(status: str, loaded: int, errs: list, warns: list) -> None:
        with session(pool, principal, "push") as db:
            db.run("SELECT app.feed_run_end(%s, %s, %s, %s, %s, %s, NULL)",
                   (run_id, status, len(rows), loaded, jsonb(errs), jsonb(warns)))

    try:
        status, summary, errs, warns = execute_load(pool, principal, "push", kind, scope, rows, options)
    except Exception:
        # Busy pool, database error, ...: the client keeps its own answer (503, 409, ...), and the
        # run is closed instead of showing "running" for ever.
        try:
            close("failed", 0, [{"check": "internal", "message": "Unexpected error while loading."}], [])
        except Exception as exc:  # noqa: BLE001 - best effort; the load's own error is raised
            log.warning("push run %s not closed: %s", run_id, type(exc).__name__)
        raise
    close(status, summary["rows_loaded"], errs, warns)
    return {"run_id": run_id, "status": status, "rows_in": len(rows), "rows_loaded": summary["rows_loaded"],
            "errors": errs, "warnings": warns, "data_quality": summary.get("data_quality")}
