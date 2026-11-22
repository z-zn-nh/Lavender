"""Core-owned checkpoints and incremental inputs for the Pi adapter."""

import json
from pathlib import Path
import stat

from lavender.models import Brief, Run
from lavender.events.models import EXTERNAL_SOURCE_FACT, EXTERNAL_SOURCE_FIELDS
from lavender.redaction import redact, redact_line

from .snapshots import PI_SESSION_DIR, archive_pi_sessions, safe_task_path

CHECKPOINT = "pi.session_checkpoint"
FACT_FIELDS = {
    "task.answer": ("answer",),
    "pi.approval_applied": ("approval_id", "outcome"),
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
                     if e.kind == "card.inserted" and e.payload.get("run_id") == prior.id), None)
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
                 archive: Path | None = None):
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
        path = session_file(workdir)
        resume = (not run.retry_count and prior is not None and prior.status in {"stuck", "delivered"}
                  and prior.id == checkpoint.get("run_id") and path is not None
                  and path.relative_to(workdir).as_posix() == checkpoint.get("session_ref"))
        self.session_ref = checkpoint["session_ref"] if resume else ""
        self.offset = path.stat().st_size if resume else 0
        if not resume and session_dir(workdir).exists():
            if archive is None:
                raise ValueError("Missing private Pi session archive")
            archive_pi_sessions(workdir, archive)
        self.context = {"pi_session_ref": self.session_ref, "pi_facts": facts}
        if "mandate" in original_context:
            self.context["mandate"] = original_context["mandate"]
        if "shared" in original_context:
            self.context["shared"] = original_context["shared"]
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

    def checkpoint(self, control, now) -> dict:
        path = session_file(self.workdir) if self.resume_supported else None
        return {"task_id": self.task.id, "run_id": self.run.id, "brief_id": self.run.brief_id,
                "session_ref": path.relative_to(self.workdir).as_posix() if path is not None else None,
                "read_through": self.cursor, "last_active_at": now.isoformat(),
                "steer_acks": _seen_steers(path, control.steers, self.offset) if path is not None else []}
