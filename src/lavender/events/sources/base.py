"""Source protocol: one external source polling entry point (TASK-28 D)."""

from __future__ import annotations

from typing import Protocol

from ..models import SourceEvent


class Source(Protocol):
    """A pollable external source. Implementations must not start polling in
    the background; the caller (manual endpoint, later an automation) drives
    every poll. All returned text is untrusted."""

    name: str

    def poll(self) -> list[SourceEvent]: ...
