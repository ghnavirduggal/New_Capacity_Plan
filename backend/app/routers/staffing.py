"""Staffing calculator (Erlang C) — the interval-level view from the first release."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from ..erlang import required_agents
from ..schemas import (
    IntervalInput,
    PlanRequest,
    PlanResponse,
    SampleForecastRequest,
    SingleIntervalRequest,
    SingleIntervalResponse,
)
from ..api_route import GuardedRoute
from ..db import active_viewer_if_db, session
from ..dq import date_order
from ..security import Principal
from ..staffing import ForecastParseError, build_plan, parse_forecast_csv, sample_forecast

router = APIRouter(route_class=GuardedRoute)
# Same identity checks as database-backed routes (active account, tenant), so a
# deactivated user loses the calculator too, not only when their token expires.
viewer = active_viewer_if_db


@router.post("/api/staffing/interval", response_model=SingleIntervalResponse)
def single_interval(req: SingleIntervalRequest, _: Principal = Depends(viewer)):
    try:
        r = required_agents(req.calls, req.aht_seconds, req.interval_minutes * 60, req.sl_target, req.sl_seconds, req.max_occupancy)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return SingleIntervalResponse(
        workload_erlangs=r.traffic, agents_required=r.agents, agents_scheduled=r.agents / (1 - req.shrinkage),
        service_level=r.service_level, asa_seconds=r.asa_seconds, occupancy=r.occupancy, prob_wait=r.prob_wait,
    )


@router.post("/api/staffing/plan", response_model=PlanResponse)
def staffing_plan(req: PlanRequest, _: Principal = Depends(viewer)):
    try:
        return build_plan(req)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/api/staffing/sample", response_model=list[IntervalInput])
def staffing_sample(req: SampleForecastRequest, _: Principal = Depends(viewer)):
    return sample_forecast(req)


@router.post("/api/staffing/upload", response_model=list[IntervalInput])
async def staffing_upload(request: Request, file: UploadFile, principal: Principal = Depends(viewer)):
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(415, "Only .csv files are accepted")
    limit = request.app.state.settings.max_upload_bytes
    chunks, size = [], 0
    while chunk := await file.read(64 * 1024):
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, "File too large")
        chunks.append(chunk)
    try:
        content = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(422, "File must be UTF-8 encoded CSV") from None
    def read() -> list[IntervalInput]:
        pool, order = request.app.state.pool, "dmy"
        if pool is not None:
            with session(pool, principal) as db:
                order = date_order(db)
        return parse_forecast_csv(content, order)

    try:
        rows = await run_in_threadpool(read)   # off the event loop (RA-7)
    except ForecastParseError as exc:
        raise HTTPException(422, str(exc)) from None
    if len(rows) > 20_000:
        raise HTTPException(422, "Too many intervals (max 20,000)")
    return rows
