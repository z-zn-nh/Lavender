"""Script Brief: argv, schedule rule, misfire policy, and notification mode."""

from datetime import time as clock_time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field, field_validator

from .common import Model


class ScriptSpec(Model):
    argv: list[str] = Field(min_length=1)
    timeout_s: float = Field(default=60, gt=0)


def _check_time(value: str) -> str:
    clock_time.fromisoformat(value)
    return value


def _check_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except Exception as exc:
        raise ValueError(f"unknown timezone: {value}") from exc
    return value


class OnceSchedule(Model):
    kind: Literal["once"] = "once"
    at: AwareDatetime


class IntervalSchedule(Model):
    kind: Literal["interval"] = "interval"
    seconds: float = Field(gt=0)


class DailySchedule(Model):
    kind: Literal["daily"] = "daily"
    time: str
    timezone: str

    @field_validator("time")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return _check_time(value)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        return _check_timezone(value)


class WeeklySchedule(Model):
    kind: Literal["weekly"] = "weekly"
    days: list[int] = Field(min_length=1)
    time: str
    timezone: str

    @field_validator("days")
    @classmethod
    def validate_days(cls, value: list[int]) -> list[int]:
        if any(day not in range(7) for day in value):
            raise ValueError("days are weekday numbers 0 (Monday) to 6 (Sunday)")
        if len(set(value)) != len(value):
            raise ValueError("days must not repeat")
        return value

    @field_validator("time")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return _check_time(value)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        return _check_timezone(value)


ScheduleSpec = Annotated[
    OnceSchedule | IntervalSchedule | DailySchedule | WeeklySchedule,
    Field(discriminator="kind"),
]


class ScriptBrief(Model):
    script: ScriptSpec
    schedule: ScheduleSpec | None = None
    misfire_policy: Literal["run_once", "skip"] = "run_once"
    notify: Literal["on_change", "always", "never"] = "on_change"
