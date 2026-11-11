"""Editable persona (SOUL.md) with a repo default and approval-gated edits.

The default persona ships in the repo next to this module as
``SOUL.default.md``. The live persona is ``SOUL.md`` inside the memory
directory: on first start the default is copied there (only when absent, never
overwriting an existing file) and read back with a hard character cap.

Nothing here writes the file on its own. The Router exposes
``propose_soul_edit`` to the model, which records an Approval instead of a
write; the persona only changes once the user approves that Approval, and the
previous version is kept as ``SOUL.md.bak-<timestamp>`` (at most five).
"""

from __future__ import annotations

import difflib
import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path

from lavender.models import Approval

log = logging.getLogger(__name__)

SOUL_NAME = "SOUL.md"
BACKUP_GLOB = SOUL_NAME + ".bak-*"
DEFAULT_NAME = "SOUL.default.md"
SOUL_LIMIT = 4000
SOUL_DIFF_LIMIT = 2000
SOUL_BACKUPS = 5
EDIT_TOOL = "propose_soul_edit"

# Only used when the shipped default file itself is unreadable.
FALLBACK_SOUL = "你是 Lavender，zining 自己的助手。说话直接、自然，先给结论，有自己的判断。\n"

_PACKAGE_DIR = Path(__file__).resolve().parent


def default_path() -> Path:
    return _PACKAGE_DIR / DEFAULT_NAME


def default_soul() -> str:
    """The repo default persona, or a tiny fallback if it cannot be read."""
    try:
        text = default_path().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        log.warning("could not read the default persona at %s", default_path())
        return FALLBACK_SOUL
    return text or FALLBACK_SOUL


def clip_soul(text: str) -> str:
    if len(text) <= SOUL_LIMIT:
        return text
    log.warning("persona is %d chars; clipping to %d", len(text), SOUL_LIMIT)
    return text[:SOUL_LIMIT]


def make_diff(old: str, new: str, limit: int = SOUL_DIFF_LIMIT) -> str:
    """A unified diff of the persona change, clipped so an approval card stays short."""
    diff = "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile=SOUL_NAME, tofile=SOUL_NAME, n=2))
    if len(diff) > limit:
        return diff[:limit] + f"\n…[diff clipped, {len(diff)} chars total]"
    return diff


class SoulStore:
    """Read/write ``SOUL.md`` under one memory directory."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.path = self.root / SOUL_NAME

    @classmethod
    def from_memory(cls, memory) -> "SoulStore":
        return cls(memory.root)

    def ensure(self) -> str:
        """Copy the default into place when ``SOUL.md`` is absent; never overwrite."""
        if not self.path.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            self.path.write_text(default_soul(), encoding="utf-8")
        return self.text()

    def raw(self) -> str:
        """Current content without the cap, falling back to the default when unusable."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            log.warning("could not read %s; using the default persona", self.path)
            return default_soul()
        return text if text.strip() else default_soul()

    def read(self) -> tuple[str, str]:
        """``(content, source)`` where source is ``file`` or ``default``."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            log.warning("could not read %s; using the default persona", self.path)
            return clip_soul(default_soul()), "default"
        if not text.strip():
            return clip_soul(default_soul()), "default"
        return clip_soul(text), "file"

    def text(self) -> str:
        """The persona as it goes into the system prompt (already capped)."""
        return self.read()[0]

    def backups(self) -> list[Path]:
        return sorted(self.root.glob(BACKUP_GLOB))

    def write(self, content: str) -> Path:
        """Replace ``SOUL.md``, keeping the previous version as a backup."""
        content = (content or "").strip()
        if not content:
            raise ValueError("SOUL content must not be empty")
        if len(content) > SOUL_LIMIT:
            raise ValueError(f"SOUL content is {len(content)} chars, limit {SOUL_LIMIT}")
        self.root.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
            shutil.copy2(self.path, self.root / f"{SOUL_NAME}.bak-{stamp}")
            self._prune()
        self.path.write_text(content if content.endswith("\n") else content + "\n",
                             encoding="utf-8")
        return self.path

    def _prune(self) -> None:
        for stale in self.backups()[:-SOUL_BACKUPS]:
            try:
                stale.unlink()
            except OSError:
                log.warning("could not remove old soul backup %s", stale)


def persona_tools() -> list:
    """The single tool that can change the persona: an approval, never a write."""
    from lavender.router.tools import ApprovalRequired, Tool

    async def propose_soul_edit(context, arguments: dict):
        new_content = arguments.get("new_content")
        reason = arguments.get("reason")
        if not isinstance(new_content, str) or not new_content.strip():
            raise ValueError("new_content must be a non-empty string")
        if len(new_content) > SOUL_LIMIT:
            raise ValueError(f"new_content is {len(new_content)} chars, limit {SOUL_LIMIT}")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("reason must be a string")
        reason = (reason or "").strip() or "没有说明原因"
        store = context.router.soul
        diff = make_diff(store.raw(), new_content)
        approval = context.router.repo.add(Approval(
            conversation_id=context.conversation_id, tool_name=EDIT_TOOL,
            arguments={"reason": reason, "diff": diff, "new_content": new_content},
            action_tiers=[], message_ids=list(context.message_ids)))
        context.router.repo.append_event(context.conversation_id, "tool.blocked", {
            "tool_name": EDIT_TOOL, "reason": "approval_required", "approval_id": approval.id})
        raise ApprovalRequired(f"Approval {approval.id} required to change the persona")

    return [Tool(
        EDIT_TOOL, propose_soul_edit,
        "Propose a change to your own persona (SOUL.md). This only records a proposal: "
        "the file is written after the user approves it, so never claim the change is done.",
        {"type": "object", "properties": {
            "new_content": {"type": "string",
                            "description": "The complete new content of SOUL.md."},
            "reason": {"type": "string",
                       "description": "Why this change is worth making, in the user's language."}},
         "required": ["new_content", "reason"]})]


__all__ = [
    "BACKUP_GLOB", "DEFAULT_NAME", "EDIT_TOOL", "SOUL_BACKUPS", "SOUL_DIFF_LIMIT",
    "SOUL_LIMIT", "SOUL_NAME", "SoulStore", "clip_soul", "default_path", "default_soul",
    "make_diff", "persona_tools",
]
