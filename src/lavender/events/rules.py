"""TASK-28 D: pure code rules — the first filter, before any model judgment."""

from __future__ import annotations

from .models import SourceEvent


def _contains(haystack: str, needle: str) -> bool:
    return needle.casefold() in haystack.casefold()


def match(automation_trigger: dict, event: SourceEvent) -> bool:
    """Filter an event by {source, include, exclude, from} (all optional but source).

    - source: exact match on the event's source.
    - include: if non-empty, some keyword must appear in title/body.
    - exclude: any keyword hit in title/body rejects the event.
    - from: if non-empty, some entry must appear in the author field.

    Matching is case-insensitive; empty lists impose no constraint.
    """
    if automation_trigger.get("source") != event.source:
        return False
    text = f"{event.title}\n{event.body}"
    include = [k for k in automation_trigger.get("include") or [] if k.strip()]
    if include and not any(_contains(text, k) for k in include):
        return False
    exclude = [k for k in automation_trigger.get("exclude") or [] if k.strip()]
    if any(_contains(text, k) for k in exclude):
        return False
    authors = [a for a in automation_trigger.get("from") or [] if a.strip()]
    if authors and not any(_contains(event.author, a) for a in authors):
        return False
    return True
