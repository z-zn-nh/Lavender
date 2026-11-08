from typing import Literal

from pydantic import Field

from .common import Model
from .rows import Brief, Event, Message, Result, Run, Schedule, Task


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
