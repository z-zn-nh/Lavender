"""Pure next-fire computation: four schedule kinds, no cron, no I/O."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from lavender.models.script import (
    DailySchedule, IntervalSchedule, OnceSchedule, ScheduleSpec, WeeklySchedule,
)


def _at(day: date, moment: time, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, moment, tzinfo=zone)


def next_fire(schedule: ScheduleSpec, now: datetime) -> datetime | None:
    """Return the next fire strictly after now, in UTC, or None for a spent one-off."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if isinstance(schedule, OnceSchedule):
        at = schedule.at.astimezone(UTC)
        return at if at > now else None
    if isinstance(schedule, IntervalSchedule):
        return now + timedelta(seconds=schedule.seconds)
    zone = ZoneInfo(schedule.timezone)
    moment = time.fromisoformat(schedule.time)
    local = now.astimezone(zone)
    if isinstance(schedule, DailySchedule):
        candidate = _at(local.date(), moment, zone)
        if candidate <= local:
            candidate = _at(local.date() + timedelta(days=1), moment, zone)
        return candidate.astimezone(UTC)
    for offset in range(8):
        day = local.date() + timedelta(days=offset)
        if day.weekday() in schedule.days:
            candidate = _at(day, moment, zone)
            if candidate > local:
                return candidate.astimezone(UTC)
    return None
