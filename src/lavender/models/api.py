from typing import Literal

from pydantic import Field, JsonValue

from .common import Budget, Model
from .rows import (
    Approval, Brief, Event, Feedback, Message, Result, Run, Schedule, SideEffect, Task,
)


class PostMessageRequest(Model):
    conversation_id: str = Field(default="default", min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=100_000)


class PostMessageResponse(Model):
    message: Message
    event_id: int


class EventsResponse(Model):
    events: list[Event]
    last_event_id: int


class WebSocketEvent(Model):
    type: Literal["event"] = "event"
    event: Event


class TaskView(Model):
    task: Task
    brief: Brief | None = None
    schedule: Schedule | None = None
    runs: list[Run] = Field(default_factory=list)
    results: list[Result] = Field(default_factory=list)


class TasksResponse(Model):
    tasks: list[TaskView] = Field(default_factory=list)


class InboxItem(Model):
    task_id: str
    name: str
    kind: str
    status: str
    conversation_id: str
    last_step: Event | None = None
    needs_user: bool = False


class InboxResponse(Model):
    tasks: list[InboxItem] = Field(default_factory=list)
    memory_changes: list[Event] = Field(default_factory=list)
    profile_revert_event_id: int | None = None


class ProfileRevertRequest(Model):
    event_id: int | None = Field(default=None, gt=0)


class InboxDetail(Model):
    task: Task
    briefs: list[Brief] = Field(default_factory=list)
    schedule: Schedule | None = None
    events: list[Event] = Field(default_factory=list)
    runs: list[Run] = Field(default_factory=list)
    results: list[Result] = Field(default_factory=list)
    feedback: list[Feedback] = Field(default_factory=list)
    cards: list[Event] = Field(default_factory=list)
    side_effects: list[SideEffect] = Field(default_factory=list)
    approvals: list[Approval] = Field(default_factory=list)


class InboxActionRequest(Model):
    action: Literal["retry", "answer", "cancel", "feedback", "approve", "reject"]
    answer: str | None = None
    text: str | None = None
    mode: Literal["next_run", "immediate"] = "next_run"
    goal: str | None = None
    verify: list[list[str]] | None = None
    budget: Budget | None = None
    approval_id: str | None = None
    reason: str | None = None


class InboxActionResponse(Model):
    task_id: str
    action: str
    result: dict[str, JsonValue] = Field(default_factory=dict)
