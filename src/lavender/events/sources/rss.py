"""TASK-28 D: RSS/Atom source — parse feed text into SourceEvents.

Parsing only plus a poll skeleton; the fetch function is injectable so tests
never touch the network. Nothing here runs in the background: polling happens
when someone calls ``poll`` (wired to ``POST /sources/rss/poll``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
import xml.etree.ElementTree as ET

from lavender.db import Repository
from lavender.external_fetch import fetch_bytes
from lavender.models.common import utcnow

from ..judge import Judge
from ..models import SourceEvent
from ..pipeline import OwnerHandler, ingest

Fetch = Callable[[str], str | bytes]


def default_fetch(url: str) -> bytes:
    """Fetch raw XML in public-only mode, without clipping or proxy exceptions."""
    return fetch_bytes(url, timeout=30).body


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


def _entry(element: ET.Element, now: datetime) -> SourceEvent:
    link = _link(element)
    external_id = _text(element, "guid", "id") or link
    return SourceEvent(
        source="rss",
        external_id=external_id,
        title=_text(element, "title"),
        body=_text(element, "description", "summary", "content", "encoded"),
        author=_author(element),
        url=link,
        received_at=now,
    )


def parse_feed(text: str | bytes, *, now: datetime | None = None) -> list[SourceEvent]:
    """Parse RSS/Atom XML, honoring the encoding declaration for raw bytes."""
    now = now or utcnow()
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
    events = [_entry(entry, now) for entry in entries]
    return [event for event in events if event.external_id]


async def poll(repo: Repository, url: str, *, fetch: Fetch | None = None,
               judge: Judge | None = None, owner_handler: OwnerHandler | None = None,
               now: datetime | None = None):
    """Fetch a feed and ingest its entries. Manual trigger only — callers
    decide when this runs (endpoint today, an automation later)."""
    text = await asyncio.to_thread(fetch or default_fetch, url)
    events = parse_feed(text, now=now)
    results = []
    for event in events:
        results.append(await ingest(repo, event, judge=judge,
                                    owner_handler=owner_handler, now=now))
    return results
