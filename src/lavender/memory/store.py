"""Read side of the Dreaming-level memory directory. Only Dreaming writes here."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess

from .thread_memory import FILE as THREAD_NOTES_FILE, RETAIN_LIMIT
log = logging.getLogger(__name__)
TOPIC_NAME = re.compile(r"[\w\-\u4e00-\u9fa5]+")


class MemoryStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    @classmethod
    def from_env(cls, workspace: str | Path) -> "MemoryStore":
        return cls(os.environ.get("LAVENDER_MEMORY_DIR") or Path(workspace) / "memory")

    @property
    def topics_dir(self) -> Path:
        return self.root / "topics"

    def ensure(self) -> None:
        """Create the layout on first start and commit it when git is available."""
        fresh = not self.root.exists()
        self.topics_dir.mkdir(parents=True, exist_ok=True)
        for name, content in (("PROFILE.md", ""), ("INDEX.md", ""), (".dream_watermark.json", "{}\n")):
            path = self.root / name
            if not path.exists():
                path.write_text(content, encoding="utf-8")
        keep = self.topics_dir / ".gitkeep"
        if not any(self.topics_dir.iterdir()):
            keep.write_text("", encoding="utf-8")
        if (self.root / ".git").exists():
            return
        if shutil.which("git") is None:
            log.warning("git not found; memory directory %s is not versioned", self.root)
            return
        author = os.environ.get("LAVENDER_GIT_AUTHOR", "Lavender <lavender@localhost>")
        match = re.fullmatch(r"\s*(.*?)\s*<(.+)>\s*", author)
        name, email = match.groups() if match else ("Lavender", "lavender@localhost")
        try:
            git = ["git", "-C", str(self.root), "-c", f"user.name={name}", "-c", f"user.email={email}"]
            subprocess.run([*git, "init", "-q"], check=True, capture_output=True, timeout=30)
            subprocess.run([*git, "add", "-A"], check=True, capture_output=True, timeout=30)
            subprocess.run([*git, "commit", "-q", "-m", "memory: initialize" if fresh else "memory: adopt"],
                           check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("could not initialize git in %s: %s", self.root, exc)

    def _read(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def profile(self) -> str:
        return self._read(self.root / "PROFILE.md")

    def index(self) -> str:
        return self._read(self.root / "INDEX.md")

    def topic_path(self, name: str) -> Path:
        if not isinstance(name, str) or not TOPIC_NAME.fullmatch(name):
            raise ValueError("Invalid topic name")
        path = (self.topics_dir / f"{name}.md").resolve()
        if not path.is_relative_to(self.topics_dir.resolve()):
            raise ValueError("Invalid topic name")
        return path

    def topic(self, name: str) -> str:
        path = self.topic_path(name)
        if not path.is_file():
            raise KeyError(f"No topic named {name}")
        return path.read_text(encoding="utf-8")

    def list_topics(self) -> list[str]:
        if not self.topics_dir.is_dir():
            return []
        return sorted(path.stem for path in self.topics_dir.glob("*.md") if path.is_file())

    def watermark(self) -> dict:
        try:
            return json.loads(self._read(self.root / ".dream_watermark.json") or "{}")
        except json.JSONDecodeError:
            log.warning("invalid dream watermark in %s", self.root)
            return {}

    def thread_notes(self) -> list[dict]:
        try:
            with (self.root / THREAD_NOTES_FILE).open(encoding="utf-8") as stream:
                raw = stream.read(100_001)
            rows = json.loads(raw) if len(raw) <= 100_000 else None
        except (OSError, ValueError):
            return []
        if not isinstance(rows, list):
            return []
        return [row for row in rows[-RETAIN_LIMIT:] if isinstance(row, dict)
                and isinstance(row.get("thread_id"), str) and type(row.get("event_id")) is int]
