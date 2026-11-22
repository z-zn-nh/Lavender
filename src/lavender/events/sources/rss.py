"""RSS/Atom parsing and shared manual/scheduled polling."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import json
from weakref import WeakKeyDictionary
import xml.etree.ElementTree as ET

from lavender.db import Repository
from lavender.external_fetch import FetchResult, fetch_bytes
from lavender.models.common import utcnow

from ..judge import Judge
from ..models import SourceEvent, SourceEventRecord, canonical_rss_feed, rss_thread_key
from ..pipeline import OwnerHandler, ingest

Fetch = Callable[[str], str | bytes | FetchResult]
MIN_POLL_INTERVAL = timedelta(minutes=5)
_in_flight: WeakKeyDictionary[Repository, set[str]] = WeakKeyDictionary()


def default_fetch(url: str) -> bytes:
    return fetch_response(url).body


def fetch_response(url: str, *, conditional: tuple[str, dict[str, str]] | None = None) -> FetchResult:
    """Fetch raw XML in public-only mode, without clipping or proxy exceptions."""
    return fetch_bytes(url, timeout=15, conditional=conditional)


def _validator(value: str | None) -> str | None:
    if value and len(value) <= 1024 and all(32 <= ord(char) <= 126 for char in value):
        return value
    return None


class _FeedTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("DOCTYPE is not allowed in RSS/Atom XML")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(element: ET.Element, name: str) -> ET.Element | None:
    for child in element:
        if _local(child.tag) == name:
            return child
    return None


def _text(element: ET.Element, *names: str) -> str:
    for name in names:
        child = _find(element, name)
        if child is not None and child.text and child.text.strip():
            return child.text.strip()
    return ""


def _link(element: ET.Element) -> str:
    child = _find(element, "link")
    if child is None:
        return ""
    # Atom puts the URL in href; RSS uses the element text.
    return (child.get("href") or (child.text or "")).strip()


def _author(element: ET.Element) -> str:
    author = _find(element, "author")
    if author is not None:
        direct = (author.text or "").strip()
        if direct:  # RSS: <author>someone@example.com</author>
            return direct
        nested = _text(author, "name")  # Atom: <author><name>alice</name></author>
        if nested:
            return nested
    return _text(element, "creator")


def _entry(element: ET.Element, now: datetime, feed_url: str | None, id_tag: str) -> SourceEvent:
    link = _link(element)
    item_id = _text(element, id_tag)
    return SourceEvent(
        source="rss",
        external_id=item_id or link,
        thread_key=rss_thread_key(feed_url, item_id) if feed_url and item_id else None,
        title=_text(element, "title"),
        body=_text(element, "description", "summary", "content", "encoded"),
        author=_author(element),
        url=link,
        received_at=now,
    )


def parse_feed(text: str | bytes, *, now: datetime | None = None,
               feed_url: str | None = None) -> list[SourceEvent]:
    """Parse XML; only a connector-known feed URL can supply resource keys."""
    now = now or utcnow()
    feed_url = canonical_rss_feed(feed_url) if feed_url is not None else None
    try:
        root = ET.fromstring(text, parser=ET.XMLParser(target=_FeedTree()))
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise ValueError(f"not well-formed XML: {exc}") from None
    kind = _local(root.tag)
    if kind == "feed":  # Atom
        entries = [child for child in root if _local(child.tag) == "entry"]
    elif kind in {"rss", "RDF"}:  # RSS 2.0 / RSS 1.0
        channel = _find(root, "channel")
        container = channel if channel is not None else root
        entries = [child for child in container if _local(child.tag) == "item"]
        if not entries and channel is not None:  # RSS 1.0 keeps items at the top level
            entries = [child for child in root if _local(child.tag) == "item"]
    else:
        raise ValueError(f"not an RSS/Atom feed (root <{kind}>)")
    events = [_entry(entry, now, feed_url, "id" if kind == "feed" else "guid") for entry in entries]
    return [event for event in events if event.external_id]


async def poll(repo: Repository, url: str, *, fetch: Fetch | None = None,
               judge: Judge | None = None, owner_handler: OwnerHandler | None = None,
               now: datetime | None = None, scheduled: bool = False,
               should_continue: Callable[[], bool] = lambda: True) -> list[SourceEventRecord]:
    """Baseline once, then send new identities through the existing receipt pipeline."""
    feed_url = canonical_rss_feed(url)
    now = now or utcnow()
    active = _in_flight.setdefault(repo, set())

    def allowed() -> bool:
        if not should_continue():
            return False
        watch = repo.rss_watch_automation(feed_url)
        return not scheduled if watch is None else watch.enabled and watch.archived_at is None

    if feed_url in active or not allowed():
        return []
    state = repo.rss_poll_state(feed_url)
    if state is not None and now < datetime.fromisoformat(state["attempted_at"]) + MIN_POLL_INTERVAL:
        return []
    repo.begin_rss_poll(feed_url, now)
    active.add(feed_url)
    transfer = None
    try:
        baseline = None if state is None or state["baseline"] is None else set(json.loads(state["baseline"]))
        headers = {} if state is None else {name: state[column] for name, column in (
            ("If-None-Match", "etag"), ("If-Modified-Since", "last_modified")) if state[column]}
        conditional = (state["validator_url"], headers) if headers else None
        transfer = asyncio.create_task(asyncio.to_thread(fetch, url) if fetch is not None else
                                       asyncio.to_thread(fetch_response, feed_url, conditional=conditional))
        response = await asyncio.shield(transfer)
        if not allowed():
            return []
        if isinstance(response, FetchResult):
            if response.not_modified:
                if baseline is None:
                    raise ValueError("received 304 before RSS baseline")
                repo.finish_rss_poll(feed_url, "unchanged")
                return []
            text = response.body
            validators = (response.url, _validator(response.headers.get("ETag")),
                          _validator(response.headers.get("Last-Modified")))
        else:
            text = response
            validators = (None, None, None)
        events = parse_feed(text, now=now, feed_url=feed_url)
        if baseline is None:
            repo.finish_rss_poll(feed_url, "baseline", baseline={event.external_id for event in events},
                                 validators=validators)
            return []
        results = []
        for event in events:
            if event.external_id in baseline:
                continue
            if not allowed():
                return results
            owner_only = (scheduled or repo.rss_watch_automation(feed_url) is not None
                          or any(binding.feed_url == feed_url for binding in repo.rss_bindings()))
            record = await ingest(repo, event, judge=judge, owner_handler=owner_handler, now=now,
                                  _rss_feed=feed_url, _rss_owner_only=owner_only)
            if record.stage != "dropped":
                results.append(record)
        repo.finish_rss_poll(feed_url, "processed" if results else "unchanged", validators=validators)
        return results
    except Exception:
        if allowed():
            repo.finish_rss_poll(feed_url, "failed")
        raise
    finally:
        if transfer is not None and not transfer.done():
            # A cancelled coroutine cannot cancel the socket thread. Keep its claim
            # until the transfer ends; the callback never accesses SQLite.
            def release(done: asyncio.Task) -> None:
                active.discard(feed_url)
                if not done.cancelled():
                    done.exception()
            transfer.add_done_callback(release)
        else:
            active.discard(feed_url)
