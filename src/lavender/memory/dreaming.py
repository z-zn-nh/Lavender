"""Fold Epoch summaries, user messages and bounded thread facts into private memory.

The model gets only submit_memory. Raw CLI transcripts and tool outputs are not inputs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Set
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from zoneinfo import ZoneInfo

from lavender import constants
from lavender.db import Repository
from lavender.model import ChatRequest, ModelClient
from lavender.model.budget import BudgetBlocked
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused
from lavender.models.common import new_id, utcnow

from . import thread_memory
from .store import MemoryStore

log = logging.getLogger(__name__)
QUOTE = re.compile(r"「([^」]+)」|“([^”]+)”|\"([^\"]+)\"")
SUBMIT = "submit_memory"
EXPERIENCE_TITLE = "经验（Dreaming 校验）"
EXPERIENCE_HEADING = f"## {EXPERIENCE_TITLE}"
ATX_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
LEGACY_EXPERIENCE_TITLES = {"经验", "experience", "experiences"}
EXPERIENCE_LINE = re.compile(r"- （(推断，run [\w-]+|用户确认，事件 #[0-9]+)） (.+)")
CONFIRM_EXPERIENCE = "我确认经验「"

# Dreaming writes long-term memory only. SOUL.md (the editable persona) is
# deliberately absent: it may change only through an approved propose_soul_edit.
WRITE_WHITELIST = ("PROFILE.md", "INDEX.md", ".dream_watermark.json", thread_memory.FILE)
WRITE_PREFIXES = ("topics/",)


def writable(name: str) -> bool:
    return name in WRITE_WHITELIST or any(name.startswith(prefix) for prefix in WRITE_PREFIXES)


def _topic_lines(content: str) -> list[str]:
    return content.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _heading(line: str) -> tuple[int, str]:
    match = ATX_HEADING.fullmatch(line)
    if not match:
        return 0, ""
    marks, title = match.groups()
    return len(marks), re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", title or "").strip()


def _split_experiences(content: str) -> tuple[str, dict[str, str], list[str]]:
    """Separate code-owned sections from ordinary content, keeping hand edits."""
    body, entries, extra_lines = [], {}, []
    managed = False
    for line in _topic_lines(content):
        level, title = _heading(line)
        if level and level <= 2:
            managed = level == 2 and title == EXPERIENCE_TITLE
            if managed:
                continue
        if not managed:
            body.append(line)
        elif line.strip():
            match = EXPERIENCE_LINE.fullmatch(line.rstrip())
            if not match:
                extra_lines.append(line)
                continue
            receipt, claim = match.groups()
            # Older files may have duplicate sections; never replace a confirmation with an inference.
            if claim not in entries or receipt.startswith("用户确认") and entries[claim].startswith("推断"):
                entries[claim] = receipt
    return "\n".join(body), entries, extra_lines


def _legacy_experiences(content: str) -> list[str]:
    lines = _topic_lines(content)
    headings = []
    for i, line in enumerate(lines):
        level, title = _heading(line)
        if level:
            headings.append((i, level, title.casefold()))
    sections = []
    for pos, (start, level, title) in enumerate(headings):
        if title not in LEGACY_EXPERIENCE_TITLES:
            continue
        end = next((i for i, depth, _ in headings[pos + 1:] if depth <= level), len(lines))
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        sections.append("\n".join(lines[start:end]))
    return sections


class DreamError(RuntimeError):
    pass


class Dreamer:
    def __init__(self, repo: Repository, model: ModelClient, memory: MemoryStore) -> None:
        self.repo = repo
        self.model = model
        self.memory = memory
        self._lock = asyncio.Lock()
        self._runner: asyncio.Task | None = None
        self._auto_block: BudgetBlocked | TaskUsagePaused | None = None
        self._auto_cancel_until: datetime | None = None

    # Inputs -----------------------------------------------------------------

    def _watermark_id(self) -> int:
        value = self.memory.watermark().get("last_event_id", 0)
        return value if isinstance(value, int) and value >= 0 else 0

    def _summary_watermark_id(self) -> int:
        # Old watermarks tracked covered events, which cannot identify late summaries.
        # Start their summary cursor at zero so none of those summaries is lost.
        value = self.memory.watermark().get("last_summary_event_id", 0)
        return value if isinstance(value, int) and value >= 0 else 0

    def pending_summaries(self, after: int, upto: int | None = None) -> list[dict]:
        sql = ("SELECT s.*, e.id AS rolled_event_id FROM epoch_summaries s JOIN events e "
               "ON e.conversation_id = s.conversation_id AND e.kind = 'epoch.rolled' "
               "AND e.trust = 'core' AND json_extract(e.payload, '$.epoch') = s.epoch "
               "WHERE e.id > ?")
        params: list = [after]
        if upto is not None:
            sql += " AND e.id <= ?"
            params.append(upto)
        return [dict(row) for row in self.repo.connection.execute(sql + " ORDER BY e.id", params)]

    def _user_messages(self, after: int) -> list[dict]:
        """Read at most the budget, resuming an unfinished message at its offset."""
        rows, size = [], 0
        partial = self.memory.watermark().get("partial_message") or {}
        candidates = self.repo.connection.execute("""
            SELECT id, json_extract(CASE WHEN json_valid(payload) THEN payload ELSE '{}' END,
                                    '$.message.content') AS content
            FROM events WHERE id > ? AND kind = 'message.received' AND trust = 'user_typed' ORDER BY id
        """, (after,))
        for event in candidates:
            text = str(event["content"] or "")
            remaining = constants.DREAM_INPUT_CHARS - size
            if remaining <= 0:
                break
            offset = partial.get("offset", 0) if partial.get("event_id") == event["id"] else 0
            end = min(len(text), offset + remaining)
            rows.append({"event_id": event["id"], "text": text[offset:end], "offset": offset,
                         "end_offset": end, "complete": end == len(text)})
            size += end - offset
            if end < len(text):
                break
        return rows

    def due(self, now: datetime | None = None) -> str | None:
        watermark = self.memory.watermark()
        after = self._watermark_id()
        summary_after = self._summary_watermark_id()
        if len(self.pending_summaries(summary_after)) >= constants.DREAM_SUMMARY_THRESHOLD:
            return "threshold"
        now = now or utcnow()
        local = now.astimezone(ZoneInfo(constants.DREAM_TIMEZONE))
        if local.hour < constants.DREAM_NIGHT_HOUR:
            return None
        if watermark.get("last_nightly") == local.date().isoformat():
            return None
        has_new = (self.pending_summaries(summary_after) or self._user_messages(after)
                   or self._thread_input(watermark, self._latest_event_id())[0])
        return "nightly" if has_new else None

    def _latest_event_id(self) -> int:
        return self.repo.connection.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]

    def _thread_input(self, watermark: dict, latest: int) -> tuple[list[dict], dict[str, int]]:
        return thread_memory.collect(self.repo, watermark.get("thread_cursors"), latest)

    # Model output validation ------------------------------------------------

    def _user_said(self, quote: str, inputs: list[dict]) -> bool:
        # Partial chunks can omit the opening confirmation marker; check those against the full archive.
        if any(quote in item["text"] and item["offset"] == 0 and item["complete"]
               and not item["text"].startswith(CONFIRM_EXPERIENCE) for item in inputs):
            return True
        row = self.repo.connection.execute(
            "SELECT 1 FROM events WHERE kind = 'message.received' AND trust = 'user_typed' "
            "AND instr(json_extract(payload, '$.message.content'), ?) > 0 "
            "AND instr(json_extract(payload, '$.message.content'), ?) != 1 LIMIT 1",
            (quote, CONFIRM_EXPERIENCE),
        ).fetchone()
        return row is not None

    def clean_profile(self, text: str, inputs: list[dict], *,
                      experience_claims: Set[str] = frozenset()) -> tuple[str, list[str]]:
        """Keep headings and lines whose every quote is the user's own words."""
        kept, dropped = [], []
        for line in text.splitlines():
            stripped = line.strip()
            quotes = [next(g for g in match.groups() if g) for match in QUOTE.finditer(stripped)]
            is_heading = stripped.startswith("#")
            has_experience = not is_heading and (
                stripped.removeprefix("- ").strip() in experience_claims
                or any(quote.strip() in experience_claims for quote in quotes)
            )
            if (CONFIRM_EXPERIENCE not in stripped and EXPERIENCE_HEADING not in stripped
                    and not EXPERIENCE_LINE.fullmatch(stripped) and not has_experience
                    and all(self._user_said(quote, inputs) for quote in quotes)
                    and (quotes or not stripped or is_heading)):
                kept.append(line)
            else:
                dropped.append(stripped)
        return "\n".join(kept).strip() + "\n", dropped

    def build_index(self, topics: dict[str, str] | None = None) -> str:
        if topics is None:
            topics = {name: self.memory.topic(name) for name in self.memory.list_topics()}
        lines = ["# INDEX", "", "Generated by Lavender from topics/. Do not edit.", ""]
        for name, content in sorted(topics.items()):
            first = next((line.strip("# ").strip() for line in content.splitlines()
                          if line.strip()), "")
            lines.append(f"- {name}: {first[:80]}")
        return "\n".join(lines) + "\n"

    # Run ----------------------------------------------------------------------

    def _request(self, run_id: str, summaries: list[dict], messages: list[dict], feedback: str | None,
                 *, threads: list[dict] | None = None) -> ChatRequest:
        topics = {}
        size = 0
        for name in self.memory.list_topics():
            content = self.memory.topic(name)
            if size + len(content) > constants.DREAM_INPUT_CHARS:
                topics[name] = "(not loaded: input cap)"
                continue
            topics[name] = content
            size += len(content)
        dream = {
            "run_id": run_id, "profile": self.memory.profile(), "topics": topics,
            "summaries": [{"conversation_id": s["conversation_id"], "epoch": s["epoch"],
                           "summary": s["summary"]} for s in summaries],
            "user_messages": messages,
            "limits": {"profile": constants.PROFILE_LIMIT, "topic": constants.TOPIC_LIMIT,
                       "index": constants.INDEX_LIMIT},
        }
        if threads:
            dream["thread_notes_untrusted"] = threads
        if feedback:
            dream["feedback"] = feedback
        return ChatRequest(phase="dream", conversation_id="dreaming", run_id=run_id,
                           messages=[], context={"dream": dream})

    def _parse(self, response) -> dict:
        call = next((c for c in response.tool_calls if c.name == SUBMIT), None)
        if call is None:
            raise DreamError("model did not call submit_memory")
        args = call.arguments
        profile = args.get("profile")
        topics = args.get("topics") or []
        if profile is not None and not isinstance(profile, str):
            raise DreamError("profile must be a string or null")
        if not isinstance(topics, list) or not all(
                isinstance(t, dict) and isinstance(t.get("name"), str) and isinstance(t.get("content"), str)
                for t in topics):
            raise DreamError("topics must be a list of {name, content}")
        experiences = args.get("experiences")
        if experiences is None:
            experiences = []
        if not isinstance(experiences, list) or not all(
                isinstance(item, dict) and isinstance(item.get("topic"), str)
                and isinstance(item.get("text"), str) and item["text"].strip()
                and item["text"].splitlines() == [item["text"]] for item in experiences):
            raise DreamError("experiences must be a list of {topic, text} with single-line text")
        problems = []
        if profile is not None and len(profile) > constants.PROFILE_LIMIT:
            problems.append(f"PROFILE is {len(profile)} chars, limit {constants.PROFILE_LIMIT}: move detail into topics")
        for topic in topics:
            try:
                self.memory.topic_path(topic["name"])
            except ValueError:
                problems.append(f"invalid topic name {topic['name']!r}")
            if len(topic["content"]) > constants.TOPIC_LIMIT:
                problems.append(f"topic {topic['name']} is {len(topic['content'])} chars, limit {constants.TOPIC_LIMIT}")
        for item in experiences:
            try:
                self.memory.topic_path(item["topic"])
            except ValueError:
                problems.append(f"invalid experience topic name {item['topic']!r}")
        if problems:
            raise DreamError("; ".join(problems))
        return {"profile": profile, "topics": topics, "experiences": experiences,
                "notes": str(args.get("notes") or "")}

    def _confirmed_experience(self, topic: str, claim: str, event_id: object, messages: list[dict]) -> bool:
        # Trust a complete, explicit, topic-bound receipt from this archive batch, not a
        # substring, a summary, a partial message, or an ID asserted by the model.
        quote = f"{CONFIRM_EXPERIENCE}{topic}」：{claim}"
        if type(event_id) is not int or not any(
                item["event_id"] == event_id and item["offset"] == 0
                and item["complete"] and item["text"] == quote for item in messages):
            return False
        source = self.repo.connection.execute(
            "SELECT conversation_id, json_extract(payload, '$.message.id') AS message_id "
            "FROM events WHERE id = ? AND kind = 'message.received' AND trust = 'user_typed'", (event_id,),
        ).fetchone()
        if source is None or not isinstance(source["message_id"], str):
            return False
        try:
            _, archived = self.repo.verify_user_messages(source["conversation_id"], [source["message_id"]])
        except ValueError:
            return False
        return archived == quote

    def _git_commit(self, message: str, paths: list[str] | None = None) -> str | None:
        if not (self.memory.root / ".git").exists():
            return None
        if shutil.which("git") is None:
            raise DreamError("memory git commit failed: git is unavailable for the existing repository")
        git = ["git", "-C", str(self.memory.root), "-c", "user.name=Lavender", "-c", "user.email=lavender@localhost"]
        try:
            selected = ["--", *paths] if paths else []
            subprocess.run([*git, "add", *selected] if paths else [*git, "add", "-A"],
                           check=True, capture_output=True, timeout=30)
            diff = subprocess.run([*git, "diff", "--cached", "--quiet", *selected], capture_output=True, timeout=30)
            if diff.returncode == 0:
                return None
            if diff.returncode != 1:
                raise DreamError("memory git diff failed")
            # --only excludes unrelated staged changes as well as unstaged ones.
            subprocess.run([*git, "commit", "-q", "-m", message,
                            *(["--only", *selected] if paths else [])],
                           check=True, capture_output=True, timeout=30)
            return subprocess.run([*git, "rev-parse", "--short", "HEAD"], check=True, capture_output=True,
                                  text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            raise DreamError("memory git commit failed") from exc

    async def run(self, reason: str = "manual") -> dict:
        async with self._lock:
            try:
                result = await self._run(reason)
            except ProviderWaitCancelled:
                self._auto_block = None
                local = utcnow().astimezone(ZoneInfo(constants.DREAM_TIMEZONE))
                self._auto_cancel_until = (local + timedelta(days=1)).replace(
                    hour=constants.DREAM_NIGHT_HOUR, minute=0, second=0, microsecond=0,
                )
                raise
            except (BudgetBlocked, TaskUsagePaused) as exc:
                self._auto_block = exc
                raise
            self._auto_block = self._auto_cancel_until = None
            return result

    def profile_revert_target(self):
        events = self.repo.events(conversation_id="dreaming")
        reverted = {e.payload.get("change_event_id") for e in events
                    if e.kind == "memory.profile_reverted" and e.trust == "user_typed"}
        return next((e for e in reversed(events) if e.kind == "memory.profile_changed"
                     and e.trust == "core" and e.id not in reverted), None)

    def profile_revert_event_id(self) -> int | None:
        target = self.profile_revert_target()
        if target is not None and self.memory.profile() == target.payload.get("after"):
            return target.id
        return None

    async def revert_profile(self, expected_event_id: int):
        # Serialize with Dreaming, including its model call: undo the committed
        # latest change, never a half-computed profile. Topics/watermarks stay put.
        async with self._lock:
            target = self.profile_revert_target()
            if target is None:
                raise ValueError("No profile change to revert")
            if expected_event_id != target.id:
                raise ValueError("Profile change is stale; refresh the Inbox")
            before, after = target.payload.get("before"), target.payload.get("after")
            if not isinstance(before, str) or not isinstance(after, str):
                raise ValueError("Profile change has no restorable content")
            if self.memory.profile() != after:
                raise ValueError("Profile was edited after this change; refusing to overwrite it")
            commit = self._apply({"PROFILE.md": before}, f"revert profile change {target.id}",
                                 commit_paths=["PROFILE.md"])
            return self.repo.append_event("dreaming", "memory.profile_reverted", {
                "change_event_id": target.id, "run_id": target.payload.get("run_id"),
                "before": after, "after": before, "commit": commit,
            }, trust="user_typed")

    async def _run(self, reason: str) -> dict:
        run_id = new_id()
        threads = []
        try:
            self.memory.ensure()
            after = self._watermark_id()
            messages = self._user_messages(after)
            latest = self._latest_event_id()
            previous = self.memory.watermark()
            threads, thread_cursors = self._thread_input(previous, latest)
            summaries = self.pending_summaries(self._summary_watermark_id(), latest)
            watermark = {**self.memory.watermark(), "last_event_id": latest,
                         "last_summary_event_id": summaries[-1]["rolled_event_id"] if summaries
                         else self._summary_watermark_id(),
                         "last_run_id": run_id, "last_run_at": utcnow().isoformat()}
            if thread_cursors or "thread_cursors" in previous:
                watermark["thread_cursors"] = thread_cursors
            watermark.pop("partial_message", None)
            if messages:
                last = messages[-1]
                watermark["last_event_id"] = last["event_id"] if last["complete"] else last["event_id"] - 1
                if not last["complete"]:
                    watermark["partial_message"] = {"event_id": last["event_id"], "offset": last["end_offset"]}
            if reason == "nightly":
                watermark["last_nightly"] = utcnow().astimezone(ZoneInfo(constants.DREAM_TIMEZONE)).date().isoformat()
            self.repo.append_event("dreaming", "dream.started", {"run_id": run_id, "reason": reason,
                                                                 "summaries": len(summaries), "messages": len(messages)})
            result, files, dropped = None, {}, []
            if summaries or messages or threads:
                feedback = None
                for attempt in range(constants.DREAM_ATTEMPTS):
                    try:
                        response = await self.model.chat(self._request(run_id, summaries, messages, feedback,
                                                                       threads=threads))
                        result = self._parse(response)
                        files, dropped = self._prepare(result, messages, run_id)
                        break
                    except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
                        raise
                    except Exception as exc:
                        feedback = f"Previous attempt rejected: {exc}"
                        if attempt == constants.DREAM_ATTEMPTS - 1:
                            raise
            old_notes = self.memory.thread_notes()
            by_event = {note["event_id"]: note for note in [*old_notes, *threads]
                        if note["thread_id"] in thread_cursors}
            notes = [by_event[event_id] for event_id in sorted(by_event)[-thread_memory.RETAIN_LIMIT:]]
            if notes != old_notes:
                files[thread_memory.FILE] = json.dumps(notes, ensure_ascii=False, indent=2) + "\n"
            return self._finish(run_id, reason, watermark, result, files, dropped, summaries,
                                thread_input=bool(threads))
        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
            details = exc.details() if isinstance(exc, BudgetBlocked) else {"code": exc.code}
            self.repo.append_event("dreaming", "dream.deferred", {"run_id": run_id, **details})
            raise
        except Exception as exc:
            message = "Dreaming could not save the private thread batch" if threads else str(exc)
            self.repo.append_event("dreaming", "dream.failed", {"run_id": run_id, "reason": message})
            raise DreamError(message) from exc

    def _prepare(self, result: dict, messages: list[dict], run_id: str) -> tuple[dict[str, str], list[str]]:
        """Validate the final merged contents before touching any memory file."""
        files, dropped = {}, []
        topics = {name: self.memory.topic(name) for name in self.memory.list_topics()}
        split = {name: _split_experiences(content) for name, content in topics.items()}
        updates = {}
        for topic in result["topics"]:
            name = topic["name"]
            # The on-disk managed section is authoritative, even if the model echoes it.
            body, _, _ = _split_experiences(topic["content"])
            old_body, _, _ = split.get(name, ("", {}, []))
            if _legacy_experiences(body) != _legacy_experiences(old_body):
                raise DreamError("Use experiences for new experience entries; leave existing experience sections unchanged")
            updates[name] = body
        for item in result["experiences"]:
            name, claim = item["topic"], item["text"].strip()
            body, entries, _ = split.setdefault(name, (f"# {name}", {}, []))
            updates.setdefault(name, body)
            event_id = item.get("confirmation_event_id")
            if self._confirmed_experience(name, claim, event_id, messages):
                entries[claim] = f"用户确认，事件 #{event_id}"
            else:
                # A supplied run_id (even a real, delivered Run) does not prove that
                # the archive independently supports this exact claim. Record only
                # our own provenance until the archive can prove that relationship.
                entries.setdefault(claim, f"推断，run {run_id}")
        for name, body in updates.items():
            old_body, entries, extra_lines = split.get(name, ("", {}, []))
            new_lines = set(body.splitlines()) - set(old_body.splitlines())
            if any(line.strip().removeprefix("- ") in entries or EXPERIENCE_LINE.fullmatch(line.strip())
                   for line in new_lines):
                raise DreamError("Keep experience entries out of ordinary topic content; use experiences instead")
            content = body.rstrip()
            if entries or extra_lines:
                lines = [EXPERIENCE_HEADING, *(f"- （{receipt}） {claim}" for claim, receipt in entries.items()),
                         *extra_lines]
                content += ("\n\n" if content else "") + "\n".join(lines)
            content += "\n"
            if len(content) > constants.TOPIC_LIMIT:
                raise DreamError(f"topic {name} exceeds limit {constants.TOPIC_LIMIT}")
            topics[name] = content
            files[f"topics/{name}.md"] = content
        if result["profile"] is not None:
            experience_claims = {claim for _, entries, _ in split.values() for claim in entries}
            profile, dropped = self.clean_profile(result["profile"], messages, experience_claims=experience_claims)
            if len(profile) > constants.PROFILE_LIMIT:
                raise DreamError(f"PROFILE exceeds limit {constants.PROFILE_LIMIT}")
            if profile.strip() != self.memory.profile().strip():
                files["PROFILE.md"] = profile
        index = self.build_index(topics)
        if len(index) > constants.INDEX_LIMIT:
            raise DreamError(f"INDEX is {len(index)} chars, limit {constants.INDEX_LIMIT}: "
                             "use shorter topic headings or fewer new topics")
        files["INDEX.md"] = index
        return {name: content for name, content in files.items()
                if not (self.memory.root / name).exists()
                or (self.memory.root / name).read_text(encoding="utf-8") != content}, dropped

    def _apply(self, files: dict[str, str], message: str, *, commit_paths: list[str] | None = None) -> str | None:
        for name in files:
            if not writable(name):
                raise DreamError(f"Dreaming may not write {name}")
        # A sibling staging directory stays on the same filesystem and outside git add -A.
        stage = Path(tempfile.mkdtemp(prefix=".lavender-dream-", dir=self.memory.root.parent))
        backups, applied = {}, []
        index_path = None
        cleanup = True
        try:
            for number, (name, content) in enumerate(files.items()):
                path = self.memory.root / name
                backup = stage / f"old-{number}"
                if path.exists():
                    shutil.copy2(path, backup)
                    backups[path] = backup
                else:
                    backups[path] = None
                (stage / f"new-{number}").write_text(content, encoding="utf-8")
            git_dir = self.memory.root / ".git"
            if git_dir.is_file():
                git_dir = (self.memory.root / git_dir.read_text(encoding="utf-8").strip().removeprefix("gitdir: ")).resolve()
            if git_dir.is_dir():
                index_path = git_dir / "index"
                backup = stage / "git-index"
                if index_path.exists():
                    shutil.copy2(index_path, backup)
                    backups[index_path] = backup
                else:
                    backups[index_path] = None
            for number, name in enumerate(files):
                path = self.memory.root / name
                (stage / f"new-{number}").replace(path)
                applied.append(path)
            if index_path is not None:
                applied.append(index_path)
            return self._git_commit(message, commit_paths)
        except Exception:
            errors = []
            for path in reversed(applied):
                try:
                    if backups[path] is None:
                        path.unlink(missing_ok=True)
                    else:
                        backups[path].replace(path)
                except OSError as exc:
                    errors.append(str(exc))
            if errors:
                cleanup = False
                raise DreamError(f"memory rollback failed; backups retained at {stage}: {'; '.join(errors)}")
            raise
        finally:
            if cleanup:
                shutil.rmtree(stage)

    def _finish(self, run_id, reason, watermark, result, files, dropped, summaries, *, thread_input=False) -> dict:
        old_profile = self.memory.profile()
        changed = [name for name in files if name != thread_memory.FILE]
        files[".dream_watermark.json"] = json.dumps(watermark, indent=2) + "\n"
        commit = self._apply(files, f"dream {run_id}: {reason}")
        now = utcnow().isoformat()
        for summary in summaries:
            self.repo.connection.execute("UPDATE epoch_summaries SET digested_at = ? WHERE id = ?", (now, summary["id"]))
        self.repo.connection.commit()
        payload = {"run_id": run_id, "reason": reason, "changed": changed,
                   "dropped_profile_lines": [] if thread_input else dropped,
                   "commit": commit, "watermark": watermark["last_event_id"],
                   "notes": result["notes"] if result and not thread_input else ""}
        self.repo.append_event("dreaming", "dream.finished", payload)
        if "PROFILE.md" in changed:
            # Inbox undo uses these exact contents, even without a memory git repo.
            self.repo.append_event("dreaming", "memory.profile_changed",
                                   {"run_id": run_id, "commit": commit, "before": old_profile,
                                    "after": self.memory.profile()})
        return payload

    # Background loop ----------------------------------------------------------

    async def _serve(self) -> None:
        while True:
            await asyncio.sleep(constants.DREAM_CHECK_S)
            try:
                now = utcnow()
                if self._auto_cancel_until is not None and now < self._auto_cancel_until:
                    continue
                blocked = self._auto_block
                if blocked is not None:
                    reset = blocked.reset_at if isinstance(blocked, BudgetBlocked) else None
                    if reset is None or now < reset:
                        continue  # Explicit manual run can still try again.
                reason = self.due(now)
                if reason:
                    await self.run(reason)
            except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
                pass  # run() recorded the defer outcome and set the backoff.
            except Exception as exc:  # never let Dreaming take the core down
                log.warning("dreaming failed: %s", exc)

    def start(self) -> None:
        if self._runner is None:
            self._runner = asyncio.create_task(self._serve(), name="dreaming")

    async def close(self) -> None:
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None
