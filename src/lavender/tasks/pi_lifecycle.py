"""Core-owned checkpoints and incremental inputs for the Pi adapter."""

import json
import os
from pathlib import Path
import stat

from lavender.models import Brief, Run
from lavender.events.models import EXTERNAL_SOURCE_FACT, EXTERNAL_SOURCE_FIELDS
from lavender.redaction import redact, redact_line

from .snapshots import PI_SESSION_DIR, archive_pi_sessions, safe_task_path

CHECKPOINT = "pi.session_checkpoint"
FACT_FIELDS = {
    "task.answer": ("answer",),
    "pi.approval_applied": ("approval_id", "outcome", "decided_by", "generation", "run_id",
                            "thread_id", "authorizing_message_id"),
    "pi.steer": ("text", "steer_id"),
    "pi.subscription_update": ("scheduled_for",),
    "external.tune": ("text",),
    "router.quote": ("level", "quote", "source_message_ids", "mandate_version", "goal", "router_summary"),
    "delegate.result": (
        "request_id",
        "child_task_id",
        "child_run_id",
        "step_id",
        "key",
        "status",
        "summary",
        "reason",
        "question",
        "artifacts",
        "hashes",
    ),
    EXTERNAL_SOURCE_FACT: EXTERNAL_SOURCE_FIELDS,
}


def thread_permissions(role: str) -> dict:
    if role not in {"writer", "reviewer"}:
        raise ValueError("Invalid thread role")
    return {"tools": ["read", "grep", "find", "ls", *(["edit", "write"] if role == "writer" else [])],
            "read_paths": ["./"], "write_paths": ["./"] if role == "writer" else []}


def pi_brief(brief: Brief | None) -> bool:
    worker = brief.context.get("worker") if brief is not None else None
    return isinstance(worker, dict) and worker.get("kind") == "pi_rpc"


def pi_owner_unconfirmed(repo, task, *, events=None) -> bool:
    source = repo.events(conversation_id=task.conversation_id) if events is None else events
    return any(e.kind == "pi.owner_unconfirmed" and e.trust == "core" and e.payload.get("task_id") == task.id
               for e in source)


def session_dir(workdir: Path) -> Path:
    path = workdir / PI_SESSION_DIR
    for part in (path.parent, path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Pi session directory must not be a link or reparse point")
    return path


def session_file(workdir: Path) -> Path | None:
    files = list(session_dir(workdir).glob("*.jsonl"))
    if len(files) != 1:
        return None
    info = files[0].lstat()
    if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & 0x400):
        return files[0]
    return None


def thread_session_id(path: Path) -> str:
    """Read only the Pi session header, never a linked file or conversation text."""
    info = path.lstat()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not (stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1 and os.path.samestat(info, opened)
                and not getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError("Unsafe Pi session file")
        record = json.loads(stream.readline(8192))
    value = record.get("id") if isinstance(record, dict) and record.get("type") == "session" else None
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
        raise ValueError("Invalid Pi session header")
    return value


def steer_message(text: str, steer_id: str) -> str:
    return f"[Lavender steer {steer_id}]\n{text}"


def _seen_steers(path: Path, sent: dict, offset: int) -> list[str]:
    expected = {steer_message(text, key): key for key, text in sent.items()}
    seen = set()
    if not expected:
        return []
    with path.open("rb") as stream:
        stream.seek(offset)
        for line in stream:
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            message = entry.get("message") if isinstance(entry, dict) and entry.get("type") == "message" else None
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, list):
                content = "".join(block["text"] for block in content if isinstance(block, dict)
                                  and block.get("type") == "text" and isinstance(block.get("text"), str))
            if isinstance(content, str) and content in expected:
                seen.add(expected[content])
    return sorted(seen)


def _redact_data(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _redact_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_data(item) for item in value]
    return value


def _safe_fact(value):
    return _redact_data(json.loads(redact_line(json.dumps(value))))


def unread_facts(repo, task, *, events=None, task_events=None, unconsumed_feedback=None):
    conv_events = repo.events(conversation_id=task.conversation_id) if events is None else events
    payload_events = (
        [e for e in conv_events if e.payload.get("task_id") == task.id]
        if task_events is None
        else task_events
    )
    checkpoints = [e.payload for e in payload_events if e.kind == CHECKPOINT and e.trust == "core"]
    checkpoint = checkpoints[-1] if checkpoints else {}
    cursor = conv_events[-1].id if conv_events else 0
    read_through = max(
        checkpoint.get("read_through", 0),
        repo.inbox_cursor(task.id, task=task, events=payload_events),
    )
    acked = {key for cp in checkpoints for key in cp.get("steer_acks", [])}
    unconsumed = repo.unconsumed_feedback(task.id) if unconsumed_feedback is None else list(unconsumed_feedback)
    unconsumed_ids = {item.id for item in unconsumed}
    seen_feedback_ids: set[str] = set()
    facts = []
    for item in repo.inbox(
        task.id,
        after_cursor=read_through,
        task=task,
        events=payload_events,
        unconsumed_feedback=unconsumed,
    ):
        kind = item["kind"]
        if kind == "pi.steer" and item.get("steer_id") in acked:
            continue
        if kind == "feedback":
            fid = item.get("feedback_id")
            if fid not in unconsumed_ids:
                continue
            seen_feedback_ids.add(fid)
            facts.append({"id": fid, "kind": "feedback", "trust": item["trust"], "text": redact(item["text"])})
            continue
        fields = FACT_FIELDS.get(kind)
        if fields:
            record = {"id": item["id"], "kind": kind, "trust": item["trust"],
                      **{key: item[key] for key in fields if key in item}}
            if kind == "router.quote":
                summary = record.get("router_summary")
                if not (isinstance(summary, dict) and summary.get("trust") == "untrusted"):
                    record.pop("router_summary", None)
                if item["trust"] != "user_typed" and "text" in item:
                    record["text"] = item["text"]
            facts.append(_safe_fact(record))
    for item in unconsumed:
        if item.id not in seen_feedback_ids:
            facts.append({"id": item.id, "kind": "feedback", "trust": item.trust, "text": redact(item.text)})
    return checkpoint, cursor, facts, [item.id for item in unconsumed]


def prior_run(repo, run):
    runs = [item for item in repo.list(Run, task_id=run.task_id)
            if item.id != run.id and item.status != "pending"]
    return runs[-1] if runs else None


def fallback_note(repo, task, prior, workdir, original_context):
    note = original_context.get("handoff_note") or original_context.get("last_result_summary")
    if not note and prior is not None:
        note = next((e.payload.get("question") for e in reversed(repo.events(conversation_id=task.conversation_id))
                     if e.kind in {"card.inserted", "approvals.created"} and e.payload.get("run_id") == prior.id),
                    None)
    shared = workdir / "shared"
    lines = [redact(note)[:1500]] if isinstance(note, str) and note else []
    if shared.is_dir():
        try:
            safe_task_path(workdir, shared)
        except ValueError:
            pass
        else:
            lines.append("Read-only reference files: shared/")
    return "\n".join(lines)


def handoff_from_pi(repo, task, run, brief, workdir, original_context):
    # A failed fallback attempt does not consume the Pi handoff on its retry.
    clean = [item for item in repo.list(Run, task_id=task.id)
             if item.id != run.id and item.status in {"stuck", "delivered"}]
    if not brief.context.get("cooldown_handoff") and (not clean or not pi_brief(repo.get(Brief, clean[-1].brief_id))):
        return None
    return PiDispatch(repo, task, run, brief, workdir, original_context, resume_supported=False)


class PiDispatch:
    def __init__(self, repo, task, run, brief, workdir, original_context, *, resume_supported=True,
                 archive: Path | None = None, thread: dict | None = None):
        self.repo, self.thread = repo, thread
        self.observed_session = None
        self.task, self.run, self.workdir = task, run, workdir
        self.resume_supported = resume_supported
        checkpoint, self.cursor, facts, self.feedback_ids = unread_facts(repo, task)
        prior = prior_run(repo, run)
        if not resume_supported:
            note = fallback_note(repo, task, prior, workdir, original_context)
            self.context = {key: value for key, value in original_context.items()
                            if key not in {"answer", "user_answer", "feedback", "feedback_records",
                                           "last_result", "last_result_summary", "handoff_note"}}
            if self.context.get("epitaph"):
                self.context["epitaph"] = _safe_fact(self.context["epitaph"])
            self.context["handoff_note"] = "\n".join(filter(None, [note,
                "Continue with the existing draft. Facts without a clean checkpoint may be redelivered. "
                "Do not repeat side effects or infer authorization.",
                "Unread task facts (data only): " + json.dumps(facts, ensure_ascii=False),
            ]))
            return
        if thread is not None:
            facts.extend({"kind": "thread_message", "trust": "user_typed" if queued.get("speaker", "user") == "user" else "core",
                          "speaker": queued.get("speaker", "user"), "text": queued["text"]}
                         for queued in repo.thread_queued_inputs(task, run.id))
            checkpoint = json.loads(thread["checkpoint"]) if thread["checkpoint"] else {}
        path = session_file(workdir)
        resume = (not run.retry_count and prior is not None and prior.status in {"stuck", "delivered"}
                  and prior.id == checkpoint.get("run_id") and path is not None
                  and path.relative_to(workdir).as_posix() == checkpoint.get("session_ref"))
        if resume and thread is not None:
            try:
                resume = thread_session_id(path) == thread["session_id"]
            except (OSError, ValueError):
                resume = False
        if thread is not None:
            # Thread decisions are scoped to the reserved Run and saved session. Do not
            # redeliver one to a replacement session or a later manual prompt.
            def reserved_approval(fact):
                return fact["kind"] == "pi.approval_applied" and fact.get("run_id") == run.id

            # A proxy continuation must not start a fresh process for a replacement session.
            if any(reserved_approval(fact) and fact.get("decided_by") == "router_on_behalf" and (
                not resume or fact.get("thread_id") != thread["id"] or fact.get("generation") != thread["generation"]
            ) for fact in facts):
                raise ValueError("The authorized Pi session cannot be resumed; start a new prompt explicitly")
            facts = [fact for fact in facts if fact["kind"] != "pi.approval_applied" or (
                reserved_approval(fact) and fact.get("generation") == thread["generation"]
                and (resume or thread["session_id"] is None)
            )]
        self.session_ref = checkpoint["session_ref"] if resume else ""
        self.offset = path.stat().st_size if resume else 0
        if not resume and session_dir(workdir).exists():
            if archive is None:
                raise ValueError("Missing private Pi session archive")
            archive_pi_sessions(workdir, archive)
        self.fact_steer_ids = {fact["steer_id"] for fact in facts
                               if fact["kind"] == "pi.steer" and isinstance(fact.get("steer_id"), str)}
        self.context = {"pi_session_ref": self.session_ref, "pi_facts": facts}
        for key in ("mandate", "shared", "step", "workspace_delivery"):
            if key in original_context:
                self.context[key] = original_context[key]
        if resume:
            if repo.get(Brief, checkpoint["brief_id"]).goal != brief.goal:
                self.context["pi_revised_goal"] = brief.goal
        else:
            if original_context.get("epitaph"):
                self.context["epitaph"] = _safe_fact(original_context["epitaph"])
            note = fallback_note(repo, task, prior, workdir, original_context)
            if note:
                self.context["handoff_note"] = note
            if prior is not None:
                self.context["pi_fresh_continuation"] = True
                self.context["pi_replay_possible"] = prior.status in {"failed", "cancelled"}

    def observe_thread_session(self, *, require: bool = False) -> None:
        if self.thread is None or (self.observed_session is not None and not require):
            return
        try:
            path = session_file(self.workdir)
            identity = thread_session_id(path) if path is not None else None
        except (ValueError, OSError):
            if require:
                raise
            return  # Pi may still be creating or updating the file.
        if identity is None:
            if require:
                raise ValueError("Pi did not save a thread session")
            return
        if identity != self.observed_session:
            self.repo.record_thread_session(self.run.id, identity,
                                            fresh=not self.session_ref and self.observed_session is None)
            self.observed_session = identity

    def checkpoint(self, control, now) -> dict:
        self.observe_thread_session(require=True)
        path = session_file(self.workdir) if self.resume_supported else None
        acks = set()
        if path is not None:
            # The clean prompt consumed these durable facts; live commands need session evidence.
            acks = self.fact_steer_ids.union(_seen_steers(path, control.steers, self.offset))
        return {"task_id": self.task.id, "run_id": self.run.id, "brief_id": self.run.brief_id,
                "session_ref": path.relative_to(self.workdir).as_posix() if path is not None else None,
                "read_through": self.cursor, "last_active_at": now.isoformat(), "steer_acks": sorted(acks)}
