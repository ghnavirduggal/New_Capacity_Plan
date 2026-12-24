from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RequestModel(BaseModel):
    """Every model read from a request: no inf/NaN (RC9-7: an infinite AHT or call count gave a
    500 deep in the Erlang code). Response models keep the plain BaseModel."""
    model_config = ConfigDict(allow_inf_nan=False)


class PlanSettings(RequestModel):
    """Assumptions applied across the whole plan."""

    interval_minutes: Literal[15, 30, 60] = 30
    aht_seconds: float = Field(300, gt=0, le=86_400, description="Default average handle time")
    sl_target: float = Field(0.8, gt=0, lt=1, description="Service level target, e.g. 0.8 for 80%")
    sl_seconds: float = Field(20, ge=0, le=3_600, description="Answer-within threshold for the SL target")
    max_occupancy: float = Field(0.85, gt=0, le=1)
    shrinkage: float = Field(0.30, ge=0, lt=1, description="Fraction of paid time not available for contacts")
    hours_per_fte_week: float = Field(37.5, gt=0, le=168)
    open_days_per_week: int = Field(7, ge=1, le=7, description="Days a week the operation is open; scales a forecast shorter than a week")
    available_fte: float | None = Field(None, ge=0, le=1_000_000, description="Current headcount (FTE) for gap analysis")


class IntervalInput(RequestModel):
    start: datetime
    calls: float = Field(ge=0, le=1_000_000)
    aht_seconds: float | None = Field(None, gt=0, le=86_400, description="Overrides the default AHT for this interval")


class PlanRequest(RequestModel):
    settings: PlanSettings = PlanSettings()
    intervals: list[IntervalInput] = Field(min_length=1, max_length=20_000)

    @model_validator(mode="after")
    def _unique_starts(self) -> "PlanRequest":
        starts = [i.start for i in self.intervals]
        check_one_time_form(starts)
        if len(starts) != len(set(starts)):
            raise ValueError("Interval start times must be unique")
        return self


def check_one_time_form(starts: list[datetime]) -> None:
    """All times with a UTC offset, or none (RD12-3: a mix could not be sorted, so Calculate
    answered 500)."""
    aware = {s.tzinfo is not None and s.utcoffset() is not None for s in starts}
    if len(aware) > 1:
        raise ValueError("Some interval times have a UTC offset and others do not: write them all one way.")


class IntervalResult(BaseModel):
    start: datetime
    calls: float
    aht_seconds: float
    workload_erlangs: float
    agents_required: int
    agents_scheduled: float
    service_level: float
    asa_seconds: float
    occupancy: float


class DailyResult(BaseModel):
    date: date
    calls: float
    workload_hours: float
    agent_hours: float
    scheduled_hours: float
    peak_agents: int
    service_level: float


class WeeklyResult(BaseModel):
    week_start: date
    days_covered: int
    calls: float
    agent_hours: float
    scheduled_hours: float
    required_fte: float
    available_fte: float | None
    gap_fte: float | None


class PlanSummary(BaseModel):
    total_calls: float
    weighted_aht_seconds: float
    total_agent_hours: float
    total_scheduled_hours: float
    peak_agents: int
    peak_interval: datetime | None
    service_level: float
    required_fte: float
    available_fte: float | None
    gap_fte: float | None


class PlanResponse(BaseModel):
    settings: PlanSettings
    summary: PlanSummary
    intervals: list[IntervalResult]
    daily: list[DailyResult]
    weekly: list[WeeklyResult]
    # e.g. the rows are 15 minutes apart, so they were sized as 15-minute intervals (RB8-3).
    notes: list[str] = []


class SingleIntervalRequest(RequestModel):
    calls: float = Field(ge=0, le=1_000_000)
    aht_seconds: float = Field(gt=0, le=86_400)
    interval_minutes: Literal[15, 30, 60] = 30
    sl_target: float = Field(0.8, gt=0, lt=1)
    sl_seconds: float = Field(20, ge=0, le=3_600)
    max_occupancy: float = Field(0.85, gt=0, le=1)
    shrinkage: float = Field(0.30, ge=0, lt=1)


class SingleIntervalResponse(BaseModel):
    workload_erlangs: float
    agents_required: int
    agents_scheduled: float
    service_level: float
    asa_seconds: float
    occupancy: float
    prob_wait: float


class SampleForecastRequest(RequestModel):
    start_date: date
    days: int = Field(7, ge=1, le=91)
    # One interval holds at most 1,000,000 calls (IntervalInput); 10 M a week keeps the busiest
    # sample interval well inside it (RC9-7: 1e8 a week gave a 500).
    weekly_calls: float = Field(10_000, gt=0, le=10_000_000)
    interval_minutes: Literal[15, 30, 60] = 30
    open_hour: int = Field(8, ge=0, le=23)
    close_hour: int = Field(20, ge=1, le=24)
    aht_seconds: float = Field(300, gt=0, le=86_400)

    @model_validator(mode="after")
    def _hours(self) -> "SampleForecastRequest":
        if self.close_hour <= self.open_hour:
            raise ValueError("close_hour must be after open_hour")
        if (date.max - self.start_date).days < self.days:
            raise ValueError("start_date is too late")
        return self
