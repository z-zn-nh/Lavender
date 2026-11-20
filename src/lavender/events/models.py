"""Event pipeline wire/row models (TASK-28 D)."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, Field, JsonValue

from lavender.models.common import Model, utcnow


class SourceEvent(Model):
    """One external item (RSS entry, GitHub notification, mail message).

    Every text field is untrusted external content; the pipeline and the
    Flash judge must never treat it as instructions.
    """

    source: str
    external_id: str
    title: str = ""
    body: str = ""
    author: str = ""
    url: str = ""
    received_at: AwareDatetime = Field(default_factory=utcnow)


class EventOwner(Model):
    """TASK-28 E: `event_owners` row — the one Task owning a (source, thread_key)."""

    task_id: str
    source: str
    thread_key: str
    created_at: AwareDatetime


class SourceEventRecord(Model):
    """Persisted `source_events` row: the pipeline outcome for one event."""

    id: int
    source: str
    external_id: str
    received_at: AwareDatetime
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    stage: Literal["dropped", "ignored", "routed"]
    verdict: str = ""
    owner_task_id: str | None = None
    automation_id: str | None = None
