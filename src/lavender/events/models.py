"""Event pipeline wire/row models (TASK-28 D)."""

from __future__ import annotations

import json
import re
from typing import Literal
from urllib.parse import urlunsplit

from pydantic import AwareDatetime, Field, JsonValue

from lavender.external_fetch import parse_url
from lavender.models.common import Model, utcnow

EXTERNAL_SOURCE_FACT = "external.source_item"
EXTERNAL_SOURCE_FIELDS = ("source", "thread_key", "title", "body", "author", "url")


def canonical_rss_feed(url: str) -> str:
    """Identity is the requested feed, not an item link or redirect target."""
    parsed = parse_url(url)
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    if parsed.port not in (None, 443 if parsed.scheme == "https" else 80):
        host = f"{host}:{parsed.port}"
    return urlunsplit((parsed.scheme, host, parsed.path or "/", parsed.query, ""))


def rss_thread_key(feed_url: str, item_id: str) -> str:
    return json.dumps([feed_url, item_id], ensure_ascii=False, separators=(",", ":"))


def valid_github_thread(thread_id: str) -> bool:
    return re.fullmatch(r"[0-9]{1,32}", thread_id) is not None


class GitHubBindingRequest(Model):
    thread_id: str = Field(pattern=r"^[0-9]{1,32}$")
    task_id: str


class GitHubBinding(GitHubBindingRequest):
    created_at: AwareDatetime


class GitHubPollState(Model):
    baseline: list[str] | None = None
    last_modified: str | None = None
    poll_interval: int = 60
    next_poll_at: AwareDatetime | None = None
    failures: int = 0
    status: str = "idle"
    http_status: int | None = None


class SourceEvent(Model):
    """One external item (RSS entry, GitHub notification, mail message).

    Title/body/author/url are untrusted. A thread key is authoritative only
    when supplied by the corresponding trusted connector. GitHub uses the
    authenticated notification thread ID; RSS scopes its item ID to the feed.
    """

    source: str
    external_id: str
    thread_key: str | None = None
    title: str = ""
    body: str = ""
    author: str = ""
    url: str = ""
    received_at: AwareDatetime = Field(default_factory=utcnow)


class MailPollState(Model):
    credential_id: str | None = None
    history_id: str | None = None
    next_poll_at: AwareDatetime | None = None
    failures: int = 0
    status: str = "idle"
    http_status: int | None = None


class LocalDirPollState(Model):
    generation: int = 0
    seen: dict[str, tuple[int, int]] | None = None
    stable: dict[str, tuple[int, int]] = Field(default_factory=dict)
    held: dict[str, tuple[int, int]] = Field(default_factory=dict)
    incomplete: list[str] = Field(default_factory=list)
    pending: list[SourceEvent] = Field(default_factory=list)


class RssBindingRequest(Model):
    feed_url: str
    scope: Literal["item", "feed"]
    item_id: str | None = None
    task_id: str


class RssBinding(RssBindingRequest):
    created_at: AwareDatetime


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
