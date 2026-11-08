from typing import Literal

from pydantic import Field

from .common import Model
from .rows import Event, Message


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
