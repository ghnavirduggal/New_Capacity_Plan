"""Authentication, authorisation and HTTP hardening.

* Bearer JWTs issued by an OIDC provider (Entra ID, Okta, Keycloak, Auth0, …)
  are verified against the provider's JWKS: signature, issuer, audience, expiry.
* Role-based access control via a roles claim in the token.
* Security headers, request size limits, rate limiting and request IDs.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import quote

import anyio
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from .config import Settings

log = logging.getLogger("capacity.security")
audit = logging.getLogger("capacity.audit")

ROLE_VIEWER = "capacity.viewer"
ROLE_RECRUITER = "capacity.recruiter"   # HR: reads like a viewer, writes hiring results only
ROLE_PLANNER = "capacity.planner"
ROLE_ADMIN = "capacity.admin"
# Same order as app.role_rank() in the database (migration 003).
_ROLE_RANK = {ROLE_VIEWER: 1, ROLE_RECRUITER: 2, ROLE_PLANNER: 3, ROLE_ADMIN: 4}

JWKS_TIMEOUT_SECONDS = 5

_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"]


def _role_base(role: str) -> str:
    """'capacity.planner@Retail' -> 'capacity.planner' (business-area scoped role)."""
    return role.split("@", 1)[0]


@dataclass(frozen=True)
class Principal:
    subject: str
    roles: frozenset[str] = field(default_factory=frozenset)
    issuer: str = ""
    name: str = ""
    email: str = ""
    tenant_key: str = ""

    def has_at_least(self, role: str) -> bool:
        """Coarse API gate: holds ``role`` (or higher) for at least one business area.

        Fine-grained, per-business-area enforcement happens in PostgreSQL RLS.
        """
        need = _ROLE_RANK[role]
        return any(_ROLE_RANK.get(_role_base(r), 0) >= need for r in self.roles)

    @property
    def is_admin(self) -> bool:
        return ROLE_ADMIN in self.roles  # tenant-wide admin only


_bearer = HTTPBearer(auto_error=False)


class TokenVerifier:
    def __init__(self, settings: Settings):
        if not settings.oidc_audience:
            raise RuntimeError("OIDC_AUDIENCE must be set: tokens are always checked for this API's audience")
        self.settings = settings
        # Short network timeout and a long key cache: a slow or unreachable IdP must not
        # hold requests for long (RA-10). Verification runs in a worker thread (see
        # require_role), never on the event loop.
        self._jwks = (jwt.PyJWKClient(settings.oidc_jwks_url, cache_keys=True, lifespan=3600, timeout=JWKS_TIMEOUT_SECONDS)
                      if settings.oidc_jwks_url else None)

    def verify(self, token: str) -> Principal:
        if self._jwks is None:
            raise jwt.InvalidTokenError("No JWKS configured")
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=_ALGORITHMS,  # never allow "none" or HS* with a public key
                issuer=self.settings.oidc_issuer,
                audience=self.settings.oidc_audience,
                options={
                    "require": ["exp", "iat", "sub", "iss", "aud"],
                    "verify_aud": True,   # always (RA-5): tokens for other applications are refused
                },
                leeway=30,
            )
        except jwt.PyJWTError:
            raise
        except Exception as exc:  # noqa: BLE001 - whatever stops a check, the token is refused
            log.warning("token check failed: %s", type(exc).__name__)
            raise jwt.InvalidTokenError("The token could not be checked") from exc
        raw_roles = claims.get(self.settings.roles_claim, [])
        if isinstance(raw_roles, str):
            raw_roles = raw_roles.split()     # one string holds roles separated by spaces; a list's are whole
        if not isinstance(raw_roles, list):
            raw_roles = []
        roles = frozenset(str(r)[:250] for r in raw_roles if _ROLE_RANK.get(_role_base(str(r))))
        tenant = self.settings.tenant_key
        if self.settings.tenant_claim:
            tenant = str(claims.get(self.settings.tenant_claim) or "")
        return Principal(
            subject=str(claims["sub"])[:250],
            roles=roles,
            issuer=str(claims["iss"])[:500],
            name=str(claims.get(self.settings.name_claim) or "")[:200],
            email=str(claims.get(self.settings.email_claim) or claims.get("preferred_username") or "")[:320],
            tenant_key=tenant[:200],
        )


def require_role(role: str) -> Callable[..., Principal]:
    """FastAPI dependency: authenticated principal holding ``role`` or higher."""

    # A plain function: FastAPI runs it in its worker thread pool, so a JWKS fetch
    # (network I/O when the key cache is cold or an unknown key id arrives) never
    # blocks the event loop (round-3 review RA-10).
    def dependency(
        request: Request,
        creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    ) -> Principal:
        settings: Settings = request.app.state.settings
        if settings.auth_disabled:
            # DEV_USER picks the dev identity (development only; see README "Trying approvals").
            who = settings.dev_user or "local-dev"
            principal = Principal(
                subject=who,
                # DEV_ROLES (development only) runs the app as another role (RC11-3).
                roles=frozenset(settings.dev_roles) if settings.dev_roles else frozenset({ROLE_ADMIN}),
                issuer="local-dev",
                name="Local Developer" if who == "local-dev" else f"Local Developer ({who})",
                email="dev@localhost",
                tenant_key=settings.tenant_key,
            )
        else:
            if creds is None or creds.scheme.lower() != "bearer":
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED,
                    "Authentication required",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            try:
                # The sign-in gate (AuthGateMiddleware) already verified this token before
                # the body was read; reuse its result rather than verifying twice.
                principal = getattr(request.state, "verified_principal", None) or request.app.state.verifier.verify(creds.credentials)
            except jwt.PyJWTError as exc:
                log.info("token rejected: %s", type(exc).__name__)
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED,
                    "Invalid or expired token",
                    headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
                ) from None
        if not getattr(request.state, "rate_checked", False):
            # The sign-in gate already counted this request against the user's own limit,
            # before the body was read (RA8-1); only requests it did not see count here.
            check_identity_rate(request, user_key(principal))
        if not principal.has_at_least(role):
            audit.warning("forbidden sub=%s path=%s need=%s", principal.subject, log_path(request.scope), role)
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions")
        request.state.principal = principal
        return principal

    return dependency


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cache-Control": "no-store",
}


def security_headers(hsts: bool) -> dict[str, str]:
    """Headers for every response; main._unhandled uses them too (it answers outside the middleware)."""
    return {**_SECURITY_HEADERS, **({"Strict-Transport-Security": "max-age=63072000; includeSubDomains"} if hsts else {})}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, hsts: bool):
        super().__init__(app)
        self.hsts = hsts

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        for k, v in security_headers(self.hsts).items():
            # Let the interactive docs (dev only) load their own assets.
            if k == "Content-Security-Policy" and request.url.path == "/docs":
                continue
            response.headers.setdefault(k, v)
        return response


class BodyTooLarge(HTTPException):
    """Raised from the wrapped ``receive`` once a body passes its limit (413)."""

    def __init__(self) -> None:
        super().__init__(413, "Request body too large")


class JsonTooLargeMiddleware:
    """A route's own body limit (Starlette) answers 413 as plain text "Content Too Large"; every
    other refusal is JSON {"detail": ...}, which the web app and API clients read (RA9-2)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rewrite = False

        async def _send(message) -> None:
            nonlocal rewrite
            if message["type"] == "http.response.start" and message["status"] == 413:
                ctype = dict(message.get("headers") or []).get(b"content-type", b"")
                if ctype.startswith(b"text/plain"):
                    rewrite = True
                    body = _TOO_LARGE_JSON
                    headers = [(k, v) for k, v in message.get("headers") or [] if k not in (b"content-type", b"content-length")]
                    message = {**message, "headers": headers + [(b"content-type", b"application/json"),
                                                                (b"content-length", str(len(body)).encode())]}
            elif message["type"] == "http.response.body" and rewrite:
                if message.get("more_body"):
                    return
                message = {"type": "http.response.body", "body": _TOO_LARGE_JSON}
            await send(message)

        await self.app(scope, receive, _send)


_TOO_LARGE_JSON = b'{"detail":"The request body is too large for this endpoint: split it into smaller requests."}'


class BodySizeLimitMiddleware:
    """Caps every request body, whatever its framing (pure ASGI).

    A declared Content-Length over the limit is refused before anything is read.
    Chunked bodies (and bodies whose Content-Length is wrong) are counted as they
    arrive: the wrapped ``receive`` raises a 413 as soon as the running total
    passes the limit, so neither JSON parsing nor multipart spooling ever holds
    more than the limit, and this happens before authentication runs.
    Multipart (file upload) requests get the tighter ``upload_bytes`` cap.
    """

    MULTIPART_OVERHEAD = 64 * 1024   # form boundaries and part headers around the file

    def __init__(self, app, max_bytes: int, upload_bytes: int | None = None):
        self.app = app
        self.max_bytes = max_bytes
        self.upload_bytes = upload_bytes

    def limit_for(self, headers: dict[bytes, bytes]) -> int:
        ctype = headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower()
        if ctype == b"multipart/form-data" and self.upload_bytes is not None:
            return min(self.max_bytes, self.upload_bytes + self.MULTIPART_OVERHEAD)
        return self.max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        limit = self.limit_for(headers)
        length = headers.get(b"content-length")
        if length is not None:
            try:
                declared = int(length)
            except ValueError:
                await JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)(scope, receive, send)
                return
            if declared > limit:
                await JSONResponse({"detail": "Request body too large"}, status_code=413)(scope, receive, send)
                return

        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    raise BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except BodyTooLarge:
            # Normally turned into a 413 by FastAPI's exception handling; this covers
            # code paths that let it escape.
            if not started:
                await JSONResponse({"detail": "Request body too large"}, status_code=413)(scope, receive, send)


class FixedWindowLimiter:
    """Fixed one-minute windows per key, in process (thread safe), O(1) per request.

    The table only holds the current window (it is emptied when a new minute starts).
    Once it holds ``max_keys`` keys, further new keys in that minute share one overflow
    bucket instead of growing the table or rebuilding it on every request (RA5-8: a
    flood from many distinct addresses used to make each request scan 50,000 keys)."""

    OVERFLOW = "\x00overflow"

    def __init__(self, per_minute: int, max_keys: int = 50_000):
        self.per_minute = per_minute
        self.max_keys = max_keys
        self._window = -1
        self._hits: dict[str, int] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        """Count one request for ``key``; False when it is over the limit."""
        if self.per_minute <= 0:
            return True
        window = int(time.time() // 60)
        with self._lock:
            if window != self._window:
                self._window, self._hits = window, {}
            if key not in self._hits and len(self._hits) >= self.max_keys:  # bound memory
                key = self.OVERFLOW
            count = self._hits.get(key, 0) + 1
            self._hits[key] = count
        return count <= self.per_minute


def log_path(scope) -> str:
    """The request path for a log line, percent-encoded: a decoded line break or space could forge one."""
    return quote(scope.get("path", ""), safe="/:@", errors="replace")


def too_many_requests() -> HTTPException:
    return HTTPException(429, "Too many requests", headers={"Retry-After": "60"})


def user_key(principal: "Principal") -> str:
    """The per-user rate-limit key, shared by the sign-in gate and require_role (RA8-1)."""
    return f"user:{principal.tenant_key}|{principal.issuer}|{principal.subject}"


def check_identity_rate(request: Request, key: str) -> None:
    """Second limit, per signed-in user or API key (RA-4): changing the client address
    (or the X-Forwarded-For header) does not raise an authenticated caller's budget."""
    limiter: FixedWindowLimiter | None = getattr(request.app.state, "identity_limiter", None)
    if limiter is not None and not limiter.hit(key):
        audit.warning("rate limited identity=%s path=%s", key[:120], log_path(request.scope))
        raise too_many_requests()


class InFlight:
    """Requests in progress per user and per tenant (review RA11-5). Used on the event loop
    only, before the request is handed to a worker thread, so no lock is needed."""

    def __init__(self, per_user: int, per_tenant: int):
        self.per_user, self.per_tenant = per_user, per_tenant
        self.users: dict[str, int] = {}
        self.tenants: dict[str, int] = {}

    def enter(self, tenant: str, user: str) -> bool:
        if self.per_user > 0 and self.users.get(user, 0) >= self.per_user:
            return False
        if self.per_tenant > 0 and self.tenants.get(tenant, 0) >= self.per_tenant:
            return False
        self.users[user] = self.users.get(user, 0) + 1
        self.tenants[tenant] = self.tenants.get(tenant, 0) + 1
        return True

    def leave(self, tenant: str, user: str) -> None:
        for d, k in ((self.users, user), (self.tenants, tenant)):
            n = d.get(k, 0) - 1
            if n > 0:
                d[k] = n
            else:
                d.pop(k, None)


class AuthGateMiddleware:
    """Signs the caller in before anything reads the request body (pure ASGI).

    Review RA7-5: FastAPI parses a JSON body before a route's dependencies (and so the
    sign-in check) run, so anyone could make the API parse 25 MB bodies without a token.
    Every /api request except /api/health and the API-key push route (which checks its key
    before reading) now needs a valid bearer token first; the token is verified in a worker
    thread and the result handed to require_role.

    Review RA7-6 / RA8-1: the per-address limit applies to requests that fail to sign in,
    including tokens that carry no role in this application. Behind a load balancer or a
    corporate NAT every user shares one address, so a signed-in request first meets its
    user's own limit, here, before the body is read; only requests that limit admitted count
    against a much higher ceiling per (tenant, address). One user flooding, or a user of
    another tenant, can no longer lock out everyone at the same address. With sign-in disabled
    (local development) every request counts against the per-address limit, as before.
    """

    EXEMPT = frozenset({"/api/health"})
    EXEMPT_PREFIXES = ("/api/feeds/push/",)
    SIGNED_IN_BACKSTOP = 10   # x the per-address limit, for signed-in traffic from one address

    def __init__(self, app, settings: Settings):
        self.app = app
        self.settings = settings
        self.per_minute = settings.rate_limit_per_minute
        self.address = FixedWindowLimiter(self.per_minute)
        ceiling = settings.rate_limit_signed_in_per_address_per_minute
        self.ceiling = self.per_minute * self.SIGNED_IN_BACKSTOP if ceiling is None else ceiling
        self.backstop = FixedWindowLimiter(self.ceiling)
        self.inflight = InFlight(settings.inflight_per_user, settings.inflight_per_tenant)

    @staticmethod
    async def _reply(scope, receive, send, code: int, detail: str, headers: dict[str, str] | None = None) -> None:
        await JSONResponse({"detail": detail}, status_code=code, headers=headers)(scope, receive, send)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path in self.EXEMPT:
            await self.app(scope, receive, send)
            return

        def too_many(detail: str = "Too many requests", retry: str = "60"):
            return self._reply(scope, receive, send, 429, detail, {"Retry-After": retry})

        client = (scope.get("client") or ("unknown", 0))[0]
        limited = self.per_minute > 0
        gated = (not self.settings.auth_disabled and path.startswith("/api/")
                 and not path.startswith(self.EXEMPT_PREFIXES) and scope.get("method") != "OPTIONS")
        if path.startswith(self.EXEMPT_PREFIXES):
            # API-key push: the route checks the key first; only failed keys meet this
            # address limit (integrations.push), valid keys their own (RA8-1).
            scope.setdefault("state", {})["address_limiter"] = self.address if limited else None
            await self.app(scope, receive, send)
            return
        if not gated:
            if limited and not self.address.hit(client):
                await too_many()
                return
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        scheme, _, token = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
        principal = None
        if scheme.lower() == "bearer" and token.strip():
            try:
                principal = await anyio.to_thread.run_sync(scope["app"].state.verifier.verify, token.strip())
            except jwt.PyJWTError as exc:
                log.info("token rejected: %s", type(exc).__name__)
        if principal is None or not principal.roles:
            # Not signed in, or signed in to the organisation but not given this application:
            # the per-address limit, never the signed-in buckets (RA8-1).
            if limited and not self.address.hit(client):
                await too_many()
            elif principal is not None:
                await self._reply(scope, receive, send, 403, "Your account has no access to this application")
            else:
                missing = not token.strip()
                await self._reply(scope, receive, send, 401, "Authentication required" if missing else "Invalid or expired token",
                                  {"WWW-Authenticate": "Bearer" if missing else 'Bearer error="invalid_token"'})
            return
        key = user_key(principal)
        identity = getattr(scope["app"].state, "identity_limiter", None)
        if identity is not None and not identity.hit(key):
            audit.warning("rate limited identity=%s path=%s", key[:120], log_path(scope))
            await too_many()
            return
        if limited and self.ceiling > 0 and not self.backstop.hit(f"{principal.tenant_key}|{client}"):
            await too_many()
            return
        tenant, user = str(principal.tenant_key or ""), f"{principal.tenant_key}|{key}"
        if not self.inflight.enter(tenant, user):
            audit.warning("in-flight limit identity=%s path=%s", key[:120], log_path(scope))
            await too_many("Too many requests in progress; try again shortly", "2")
            return
        state = scope.setdefault("state", {})
        state["verified_principal"] = principal
        state["rate_checked"] = True
        try:
            await self.app(scope, receive, send)
        finally:
            self.inflight.leave(tenant, user)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attaches a request ID and writes one audit line per request."""

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if incoming and len(incoming) <= 64 and incoming.replace("-", "").isalnum() else uuid.uuid4().hex
        request.state.request_id = rid
        started = time.perf_counter()
        code = 500                       # an unhandled error is answered outside this middleware (main._unhandled)
        try:
            response = await call_next(request)
            code = response.status_code
        finally:
            principal = getattr(request.state, "principal", None)
            audit.info(
                "rid=%s method=%s path=%s status=%s sub=%s ms=%.1f",
                rid,
                request.method,
                log_path(request.scope),
                code,
                principal.subject if principal else "-",
                (time.perf_counter() - started) * 1000,
            )
        response.headers["X-Request-ID"] = rid
        return response


class HealthAwareTrustedHostMiddleware:
    """TrustedHostMiddleware that lets the liveness probe through.

    Container health checks call the API on 127.0.0.1, which is not (and should
    not be) in ALLOWED_HOSTS. /api/health returns only {"status": "ok"}, so it
    is safe to answer for any Host; every other path is host-checked.
    """

    HEALTH_PATH = "/api/health"

    def __init__(self, app, allowed_hosts: list[str]):
        from starlette.middleware.trustedhost import TrustedHostMiddleware

        self.app = app
        self.checked = TrustedHostMiddleware(app, allowed_hosts=allowed_hosts)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == self.HEALTH_PATH and scope.get("method") == "GET":
            await self.app(scope, receive, send)
        else:
            await self.checked(scope, receive, send)
