from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError as PydanticValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg import errors as pg
from psycopg_pool import PoolTimeout

from .config import Settings, load_settings
from .calc.cache import Busy, TooMany
from .erlang import TooManyAgents
from .db import active_viewer_if_db, create_pool, request_scope
from .routers import (alerts, cost, data, deflection, governance, hiring, hub, insights, integrations, optimiser, planning, rollup,
                      staffing, users)
from .api_route import GuardedRoute
from .security import (
    BodySizeLimitMiddleware,
    JsonTooLargeMiddleware,
    FixedWindowLimiter,
    HealthAwareTrustedHostMiddleware,
    Principal,
    AuthGateMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
    TokenVerifier,
    log_path,
    security_headers,
)

log = logging.getLogger("capacity")


class _RequestDbScope:
    """Gives each HTTP request its own list of releasable database sessions (see db.request_scope)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with request_scope():
            await self.app(scope, receive, send)


def create_app(settings: Settings | None = None, pool=None) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    @asynccontextmanager
    async def lifespan(app_: FastAPI):
        yield
        if app_.state.pool is not None:  # pragma: no cover - lifecycle
            app_.state.pool.close()

    app = FastAPI(
        lifespan=lifespan,
        title="CAP-CONNECT Capacity Planning API",
        version="0.2.0",
        # Interactive docs expose the attack surface; only serve them locally.
        docs_url="/docs" if settings.is_dev else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.is_dev else None,
    )
    app.router.route_class = GuardedRoute   # JSON bodies: node budget, parsed off the event loop (RA7-5)
    app.state.settings = settings
    app.state.verifier = None if settings.auth_disabled else TokenVerifier(settings)
    app.state.identity_limiter = FixedWindowLimiter(settings.rate_limit_per_user_per_minute)
    if pool is None and settings.database_url:
        pool = create_pool(settings.database_url, settings.db_pool_max, settings.notify_max_idle_days,
                           settings.db_query_seconds)
    app.state.pool = pool

    # Middleware runs outermost-last-added. The body limit is innermost so the
    # route's body reader sees its counting receive() directly.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes, upload_bytes=settings.max_upload_bytes)
    app.add_middleware(JsonTooLargeMiddleware)       # route-tier 413s answer in JSON (RA9-2)
    # Sign-in before any body is read, and the per-address limit (review RA7-5 / RA7-6).
    app.add_middleware(AuthGateMiddleware, settings=settings)
    app.add_middleware(SecurityHeadersMiddleware, hsts=not settings.is_dev)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=False,  # bearer tokens, not cookies
            allow_methods=["GET", "POST", "PATCH"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            max_age=600,
        )
    app.add_middleware(HealthAwareTrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(_RequestDbScope)

    def _rid(request: Request) -> str:
        return getattr(request.state, "request_id", "-")

    @app.exception_handler(pg.InsufficientPrivilege)
    async def _db_forbidden(request: Request, exc: Exception):
        # Row-level security or a guard trigger refused the write.
        log.info("db refused rid=%s: %s", _rid(request), type(exc).__name__)
        msg = str(getattr(exc, "diag", None) and exc.diag.message_primary or "")
        if "locked" in msg:
            return JSONResponse({"detail": "Plan is locked (history)."}, status_code=409)
        return JSONResponse({"detail": "You do not have permission to do that."}, status_code=403)

    @app.exception_handler(pg.InvalidAuthorizationSpecification)
    async def _db_identity(request: Request, exc: Exception):
        log.info("identity refused rid=%s", _rid(request))
        return JSONResponse({"detail": "Your account is not enabled for this application."}, status_code=403)

    @app.exception_handler(pg.IntegrityError)
    async def _db_integrity(request: Request, exc: Exception):
        return JSONResponse({"detail": "The data conflicts with existing records or is out of range."}, status_code=409)

    @app.exception_handler(pg.DataError)
    async def _db_data(request: Request, exc: Exception):
        return JSONResponse({"detail": "Some values are invalid."}, status_code=422)

    @app.exception_handler(Busy)
    @app.exception_handler(PoolTimeout)
    async def _busy(request: Request, exc: Exception):
        # Every calculation slot or pooled connection stayed taken (review RC5-2): ask the
        # client to retry instead of failing with a 500.
        log.warning("busy rid=%s: %s", _rid(request), type(exc).__name__)
        return JSONResponse({"detail": "The service is busy. Please try again in a few seconds."},
                            status_code=503, headers={"Retry-After": "5"})

    @app.exception_handler(pg.QueryCanceled)
    async def _db_too_slow(request: Request, exc: Exception):
        # One statement ran past DB_QUERY_SECONDS (spec 0014). Not a "busy, retry" answer: the
        # browser repeats those by itself, and a slow query would run several times over.
        log.warning("database statement stopped at the time limit rid=%s method=%s path=%s",
                    _rid(request), request.method, log_path(request.scope))
        db = getattr(request.state, "db", None)      # none: a push or upload that saves in several steps
        saved = "" if request.method == "GET" or db is None or db.saved_part else " Nothing was saved."
        return JSONResponse({"detail": f"The database took too long, so this was stopped.{saved} Please try again. "
                                       "If it keeps happening, tell your administrator."}, status_code=504)

    @app.exception_handler(TooMany)
    async def _too_many(request: Request, exc: Exception):
        # One caller may not occupy every calculation slot (review RA6-3).
        log.warning("too many calculations rid=%s", _rid(request))
        return JSONResponse({"detail": "You already have calculations running. Please wait for them to finish."},
                            status_code=429, headers={"Retry-After": "5"})

    @app.exception_handler(TooManyAgents)
    async def _too_many_agents(request: Request, exc: Exception):
        # Bad input (a mistyped volume or AHT), not a server fault: say what to check (B21-10).
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        # Never leak stack traces or internals to clients.
        log.exception("unhandled error rid=%s", _rid(request))
        # Answered outside the middleware, so the headers it adds are set here.
        return JSONResponse({"detail": "Internal server error"}, status_code=500,
                            headers={**security_headers(not settings.is_dev), "X-Request-ID": _rid(request)})

    @app.exception_handler(PydanticValidationError)
    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: PydanticValidationError | RequestValidationError):
        # A model built inside a handler (e.g. intervals from an uploaded forecast) is bad input
        # too, not a server fault (RC9-7).
        # Return field locations and messages only, without echoing input values back.
        errors = [{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/me")
    def me(principal: Principal = Depends(active_viewer_if_db)) -> dict:
        return {"subject": principal.subject, "roles": sorted(principal.roles)}

    for r in (users.router, data.router, planning.router, rollup.router, insights.router, staffing.router, hiring.router, hub.router, alerts.router, cost.router, governance.router, deflection.router,
              integrations.router, optimiser.router):
        app.include_router(r)

    return app


# Run with: uvicorn app.main:create_app --factory
