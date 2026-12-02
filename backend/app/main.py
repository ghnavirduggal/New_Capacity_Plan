from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from .config import Settings, load_settings
from .erlang import required_agents
from .planning import ForecastParseError, build_plan, parse_forecast_csv, sample_forecast
from .schemas import (
    IntervalInput,
    PlanRequest,
    PlanResponse,
    SampleForecastRequest,
    SingleIntervalRequest,
    SingleIntervalResponse,
)
from .security import (
    ROLE_PLANNER,
    ROLE_VIEWER,
    BodySizeLimitMiddleware,
    Principal,
    RateLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
    TokenVerifier,
)
from .security import require_role

log = logging.getLogger("capacity")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    app = FastAPI(
        title="Capacity Plan API",
        version="0.1.0",
        # Interactive docs expose the attack surface; only serve them locally.
        docs_url="/docs" if settings.is_dev else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.is_dev else None,
    )
    app.state.settings = settings
    app.state.verifier = None if settings.auth_disabled else TokenVerifier(settings)

    # Middleware runs outermost-last-added.
    app.add_middleware(SecurityHeadersMiddleware, hsts=not settings.is_dev)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)
    app.add_middleware(RateLimitMiddleware, per_minute=settings.rate_limit_per_minute)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=False,  # bearer tokens, not cookies
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            max_age=600,
        )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        # Never leak stack traces or internals to clients.
        log.exception("unhandled error rid=%s", getattr(request.state, "request_id", "-"))
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        # Return field locations and messages only, without echoing input values back.
        errors = [{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    viewer = require_role(ROLE_VIEWER)
    planner = require_role(ROLE_PLANNER)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/me")
    def me(principal: Principal = Depends(viewer)) -> dict:
        return {"subject": principal.subject, "roles": sorted(principal.roles)}

    @app.post("/api/erlang/interval", response_model=SingleIntervalResponse)
    def single_interval(req: SingleIntervalRequest, _: Principal = Depends(viewer)):
        try:
            r = required_agents(
                calls=req.calls,
                aht_seconds=req.aht_seconds,
                interval_seconds=req.interval_minutes * 60,
                sl_target=req.sl_target,
                sl_seconds=req.sl_seconds,
                max_occupancy=req.max_occupancy,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return SingleIntervalResponse(
            workload_erlangs=r.traffic,
            agents_required=r.agents,
            agents_scheduled=r.agents / (1 - req.shrinkage),
            service_level=r.service_level,
            asa_seconds=r.asa_seconds,
            occupancy=r.occupancy,
            prob_wait=r.prob_wait,
        )

    @app.post("/api/plan", response_model=PlanResponse)
    def plan(req: PlanRequest, _: Principal = Depends(planner)):
        try:
            return build_plan(req)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/forecast/sample", response_model=list[IntervalInput])
    def forecast_sample(req: SampleForecastRequest, _: Principal = Depends(planner)):
        return sample_forecast(req)

    @app.post("/api/forecast/upload", response_model=list[IntervalInput])
    async def forecast_upload(file: UploadFile, _: Principal = Depends(planner)):
        if not (file.filename or "").lower().endswith(".csv"):
            raise HTTPException(415, "Only .csv files are accepted")
        limit = settings.max_upload_bytes
        chunks, size = [], 0
        while chunk := await file.read(64 * 1024):
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, "File too large")
            chunks.append(chunk)
        try:
            text = b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(422, "File must be UTF-8 encoded CSV") from None
        try:
            rows = parse_forecast_csv(text)
        except ForecastParseError as exc:
            raise HTTPException(422, str(exc)) from None
        if len(rows) > 20_000:
            raise HTTPException(422, "Too many intervals (max 20,000)")
        return rows

    return app


# Run with: uvicorn app.main:create_app --factory
