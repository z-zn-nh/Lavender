"""TASK-28 C: automations — named time/event triggers firing remind or router_work.

Time triggers reuse the ScheduleSpec/next_fire machinery from tasks/schedule.py
and are fired by the scheduler tick. Event triggers store a
{source, include, exclude, from} filter that the event pipeline (TASK-28 D)
evaluates; they never fire here. Legacy per-Task schedules keep running
unchanged and surface through ``legacy_entries`` as read-only items.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Literal

from pydantic import TypeAdapter

from lavender.db import Repository
from lavender.models import Automation, Brief, Run, Task
from lavender.models.common import utcnow
from lavender.models.script import ScheduleSpec
from lavender.tasks.schedule import next_fire

SCHEDULE_KINDS = {"once", "interval", "daily", "weekly"}
_EVENT_LIST_KEYS = ("include", "exclude", "from")
_schedule_adapter = TypeAdapter(ScheduleSpec)


def derive_trigger_kind(trigger: dict) -> Literal["time", "event"]:
    if trigger.get("kind") in SCHEDULE_KINDS:
        return "time"
    if isinstance(trigger.get("source"), str):
        return "event"
    raise ValueError(
        "trigger must be a schedule (kind once/interval/daily/weekly) "
        "or an event rule (with source)")


def parse_time_trigger(trigger: dict) -> ScheduleSpec:
    return _schedule_adapter.validate_python(trigger)


def validate_event_trigger(trigger: dict) -> None:
    source = trigger.get("source")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("event trigger requires a non-empty source")
    for key in _EVENT_LIST_KEYS:
        value = trigger.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"event trigger {key} must be a list of strings")


def derive_action_kind(action: dict) -> Literal["remind", "router_work"]:
    if isinstance(action.get("prompt"), str):
        return "router_work"
    if isinstance(action.get("text"), str):
        return "remind"
    raise ValueError("action must carry a prompt (router_work) or a text (remind)")


def validate_action(action_kind: str, action: dict) -> None:
    key = "text" if action_kind == "remind" else "prompt"
    value = action.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{action_kind} action requires a non-empty {key}")


def build_automation(name: str, trigger: dict, action: dict, *,
                     trigger_kind: Literal["time", "event"] | None = None,
                     action_kind: Literal["remind", "router_work"] | None = None,
                     output_kind: Literal["line", "result"] = "line",
                     enabled: bool = True, now: datetime | None = None) -> Automation:
    """Validate trigger/action and compute the first fire time for a new rule."""
    if not name.strip():
        raise ValueError("name must not be blank")
    trigger_kind = trigger_kind or derive_trigger_kind(trigger)
    spec = parse_time_trigger(trigger) if trigger_kind == "time" else None
    if spec is None:
        validate_event_trigger(trigger)
    action_kind = action_kind or derive_action_kind(action)
    validate_action(action_kind, action)
    next_at = next_fire(spec, now or utcnow()) if enabled and spec is not None else None
    return Automation(name=name.strip(), enabled=enabled, trigger_kind=trigger_kind,
                      trigger=trigger, action_kind=action_kind, action=action,
                      output_kind=output_kind, next_fire_at=next_at)


def set_rss_watch(repo: Repository, feed_url: str, *, enabled: bool, minutes: int | None,
                  now: datetime) -> Automation:
    from lavender.events.models import canonical_rss_feed
    from lavender.events.sources.rss import MIN_POLL_INTERVAL

    feed_url = canonical_rss_feed(feed_url)
    if minutes is not None and not MIN_POLL_INTERVAL.total_seconds() <= minutes * 60 <= 86400:
        raise ValueError("RSS 轮询间隔须为 5–1440 分钟")
    if enabled and not any(binding.feed_url == feed_url for binding in repo.rss_bindings()):
        raise ValueError("请先为该 RSS 来源绑定卷宗")
    existing = repo.rss_watch_automation(feed_url)
    trigger = (existing.trigger if existing is not None and minutes is None else
               {"kind": "interval", "seconds": (30 if minutes is None else minutes) * 60})
    if (existing is not None and existing.archived_at is None
            and existing.enabled == enabled and existing.trigger == trigger):
        return existing
    next_at = next_fire(parse_time_trigger(trigger), now) if enabled else None
    if existing is not None:
        return repo.save_automation(existing.model_copy(update={
            "enabled": enabled, "trigger": trigger, "next_fire_at": next_at, "archived_at": None,
        }))
    return repo.add_automation(Automation(
        name="RSS 监听", enabled=enabled, trigger_kind="time", trigger=trigger,
        action_kind="rss_watch", action={"feed_url": feed_url}, next_fire_at=next_at, created_at=now,
    ))


def _conversation_id(automation: Automation) -> str:
    for source in (automation.action, automation.trigger):
        value = source.get("conversation_id")
        if isinstance(value, str) and value.strip():
            return value
    return "default"


def _execute(repo: Repository, automation: Automation) -> None:
    if automation.action_kind == "rss_watch":
        raise ValueError("RSS watch requires the time scheduler")
    conversation_id = _conversation_id(automation)
    if automation.action_kind == "remind":
        text = str(automation.action.get("text", "")).strip()
        # A one-line Router chat message, reusing the Router's reply event.
        repo.reply(conversation_id, f"⏰ {automation.name}：{text}", [], trust="core")
        return
    # router_work: open a real Task through the same path as POST /tasks; only
    # these automation runs show up in the Task list.
    prompt = str(automation.action.get("prompt", "")).strip()
    task = repo.add(Task(conversation_id=conversation_id, goal=prompt,
                         kind="single_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=prompt,
                           context={"automation_id": automation.id, "source_message_ids": []}))
    repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))


def execute_action(repo: Repository, automation: Automation) -> None:
    """Run an automation's action; used by the scheduler tick and by the
    event pipeline (TASK-28 D) for event-triggered rules."""
    _execute(repo, automation)


def fire_due(repo: Repository, now: datetime, *,
             queue_rss: Callable[[str, datetime], bool] | None = None) -> list[str]:
    """Fire due time-triggered automations; return the ids that fired.

    Event-triggered automations are the event pipeline's job (TASK-28 D) and are
    never fired here. A spent one-off disables itself, mirroring how the
    scheduler retires a Schedule whose next_fire is exhausted.
    """
    fired: list[str] = []
    for automation in repo.automations():
        if (not automation.enabled or automation.archived_at is not None
                or automation.trigger_kind != "time" or automation.next_fire_at is None
                or automation.next_fire_at > now):
            continue
        if automation.action_kind == "rss_watch":
            url = automation.action.get("feed_url")
            if queue_rss is None or not isinstance(url, str) or not queue_rss(url, now):
                continue
        else:
            _execute(repo, automation)
        next_at = next_fire(parse_time_trigger(automation.trigger), now)
        repo.save_automation(Automation.model_validate({
            **automation.model_dump(),
            "last_fired_at": now,
            "next_fire_at": next_at,
            "enabled": next_at is not None,
        }))
        fired.append(automation.id)
    return fired


def legacy_entries(repo: Repository) -> list[dict]:
    """Read-only view of legacy per-Task schedules for GET /automations."""
    entries = []
    for schedule in repo.schedules():
        task = repo.get(Task, schedule.task_id)
        if task.status == "cancelled" or task.one_shot or task.archived_at is not None:
            continue
        brief = repo.current_brief(task.id)
        trigger: dict = {}
        if brief is not None:
            raw = brief.context.get("subscription")
            if isinstance(raw, dict) and isinstance(raw.get("schedule"), dict):
                trigger = raw["schedule"]
            elif isinstance(brief.context.get("schedule"), dict):
                trigger = brief.context["schedule"]
        entries.append({
            "id": task.id,
            "legacy": True,
            "name": task.goal,
            "created_at": task.created_at.isoformat(),
            "enabled": schedule.enabled,
            "trigger_kind": "time",
            "trigger": trigger,
            "action_kind": "router_work",
            "action": {"prompt": task.goal},
            "output_kind": "result",
            "next_fire_at": schedule.next_fire_at.isoformat() if schedule.next_fire_at else None,
            "last_fired_at": schedule.last_fire_at.isoformat() if schedule.last_fire_at else None,
            "archived_at": None,
        })
    return entries
