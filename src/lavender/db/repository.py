"""Single-event-loop repository. Mutations and their events commit together."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import TypeVar

from lavender.models import (
    Approval, Brief, Event, Feedback, Handle, Message, Result, Run, Schedule, SideEffect, Task,
)
from lavender.models.common import Trust, lowest_trust, new_id, utcnow
from lavender.models.rows import Row

R = TypeVar("R", bound=Row)
TABLES = {
    Task: "tasks", Brief: "briefs", Run: "runs", Approval: "approvals",
    SideEffect: "side_effects", Result: "results", Message: "messages", Handle: "handles",
    Feedback: "feedback",
}
JSON_FIELDS = {
    "verify", "permissions", "budget", "context", "usage", "arguments", "action_tiers",
    "message_ids", "resource_keys", "result", "details", "artifacts",
}
TERMINAL_EVENTS = {"handle.completed", "handle.failed", "handle.cancelled",
                   "background.completed", "background.failed"}


def replay_messages(events: list[Event]) -> dict[str, Message]:
    ledger = {}
    for event in events:
        if event.kind in {"message.received", "message.updated"}:
            message = Message.model_validate(event.payload["message"])
            ledger[message.id] = message
    return ledger


class Repository:
    def __init__(self, path: str | Path = "core.db") -> None:
        from .schema import migrate

        self.connection = sqlite3.connect(str(path))
        self.connection.row_factory = sqlite3.Row
        migrate(self.connection)
        self._listeners: set[asyncio.Event] = set()

    def close(self) -> None:
        self.connection.close()

    def subscribe(self) -> asyncio.Event:
        event = asyncio.Event()
        self._listeners.add(event)
        return event

    def unsubscribe(self, event: asyncio.Event) -> None:
        self._listeners.discard(event)

    def _notify(self) -> None:
        for listener in self._listeners:
            listener.set()

    def _event(self, conversation_id: str, kind: str, payload: dict,
               trust: Trust = "core") -> Event:
        now = utcnow()
        cursor = self.connection.execute(
            "INSERT INTO events(conversation_id, kind, trust, payload, created_at) VALUES (?, ?, ?, ?, ?)",
            (conversation_id, kind, trust, json.dumps(payload), now.isoformat()),
        )
        return Event(id=cursor.lastrowid, conversation_id=conversation_id, kind=kind,
                     trust=trust, payload=payload, created_at=now)

    def append_event(self, conversation_id: str, kind: str, payload: dict,
                     trust: Trust = "core", sources: tuple[Trust, ...] = ()) -> Event:
        with self.connection:
            event = self._event(conversation_id, kind, payload, lowest_trust(trust, *sources))
        self._notify()
        return event

    def events(self, after: int = 0, conversation_id: str | None = None,
               limit: int | None = None) -> list[Event]:
        sql = "SELECT * FROM events WHERE id > ?"
        params: list = [after]
        if conversation_id is not None:
            sql += " AND conversation_id = ?"
            params.append(conversation_id)
        sql += " ORDER BY id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [Event.model_validate({**dict(row), "payload": json.loads(row["payload"])})
                for row in self.connection.execute(sql, params)]

    def _values(self, row: Row) -> dict:
        return {key: json.dumps(value) if key in JSON_FIELDS else value
                for key, value in row.model_dump(mode="json").items()}

    def _insert(self, row: Row) -> None:
        values = self._values(row)
        self.connection.execute(
            f"INSERT INTO {TABLES[type(row)]} ({', '.join(values)}) "
            f"VALUES ({', '.join('?' for _ in values)})", list(values.values())
        )

    def _update(self, row: Row) -> None:
        values = self._values(row)
        values.pop("id")
        self.connection.execute(
            f"UPDATE {TABLES[type(row)]} SET {', '.join(key + ' = ?' for key in values)} WHERE id = ?",
            [*values.values(), row.id],
        )

    def get(self, model: type[R], row_id: str) -> R:
        row = self.connection.execute(f"SELECT * FROM {TABLES[model]} WHERE id = ?", (row_id,)).fetchone()
        if row is None:
            raise KeyError(row_id)
        return self._decode(model, row)

    def _decode(self, model: type[R], row: sqlite3.Row) -> R:
        return model.model_validate({key: json.loads(value) if key in JSON_FIELDS else value
                                     for key, value in dict(row).items()})

    def list(self, model: type[R], **filters) -> list[R]:
        if not filters.keys() <= model.model_fields.keys():
            raise ValueError("Unknown filter column")
        where = " AND ".join(key + " IS ?" for key in filters)
        sql = f"SELECT * FROM {TABLES[model]}" + (" WHERE " + where if where else "")
        return [self._decode(model, row) for row in self.connection.execute(
            sql + " ORDER BY rowid", list(filters.values()))]

    def add(self, row: R) -> R:
        """Create a non-ledger row, retaining a creation event."""
        if isinstance(row, (Message, Handle)):
            raise ValueError("Use receive_message/start_handle for ledger rows")
        conversation_id = (row.conversation_id if hasattr(row, "conversation_id")
                           else self.get(Task, row.task_id).conversation_id)
        if isinstance(row, Feedback):
            trust = row.trust
        else:
            trust = "untrusted" if isinstance(row, (Approval, SideEffect)) else "core"
        with self.connection:
            self._insert(row)
            self._event(conversation_id, f"{TABLES[type(row)]}.created", row.model_dump(mode="json"),
                        trust)
        self._notify()
        return row

    def current_brief(self, task_id: str) -> Brief | None:
        row = self.connection.execute(
            "SELECT * FROM briefs WHERE task_id = ? ORDER BY version DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        return None if row is None else self._decode(Brief, row)

    def version_brief(self, current: Brief, *, goal: str | None = None,
                      verify: list[list[str]] | None = None, budget=None,
                      created_by: Trust = "core", reason: str | None = None,
                      source_trust: Trust = "core") -> Brief:
        updated = Brief.model_validate({
            **current.model_dump(),
            "id": current.id,
            "version": current.version + 1,
            "goal": current.goal if goal is None else goal,
            "verify": current.verify if verify is None else verify,
            "budget": current.budget if budget is None else budget,
            "created_by": created_by,
            "reason": reason,
            "parent_version": current.version,
        })
        # A fresh row id and timestamp identify the new immutable version.
        updated = Brief.model_validate({
            **updated.model_dump(),
            "id": new_id(),
            "created_at": utcnow(),
        })
        conversation_id = self.get(Task, current.task_id).conversation_id
        with self.connection:
            self._insert(updated)
            self._event(conversation_id, "brief.versioned", updated.model_dump(mode="json"),
                        lowest_trust(created_by, source_trust))
        self._notify()
        return updated

    def unconsumed_feedback(self, task_id: str) -> list[Feedback]:
        return self.list(Feedback, task_id=task_id, consumed_by_run_id=None)

    def consume_feedback(self, task_id: str, run_id: str) -> None:
        with self.connection:
            for feedback in self.unconsumed_feedback(task_id):
                self._update(Feedback.model_validate({
                    **feedback.model_dump(), "consumed_by_run_id": run_id,
                }))
        self._notify()

    def decide_approval(self, approval_id: str, status: str,
                        trust: Trust = "user_typed") -> Approval:
        if status not in {"approved", "denied"}:
            raise ValueError(f"Invalid approval status {status}")
        approval = self.get(Approval, approval_id)
        if approval.status != "pending":
            raise ValueError("Approval is not pending")
        updated = Approval.model_validate({**approval.model_dump(), "status": status})
        with self.connection:
            self._update(updated)
            self._event(updated.conversation_id, "approval.decided",
                        updated.model_dump(mode="json"), trust)
        self._notify()
        return updated

    def update_task(self, task_id: str, **changes) -> Task:
        task = self.get(Task, task_id)
        updated = Task.model_validate({**task.model_dump(), **changes})
        with self.connection:
            self._update(updated)
            self._event(updated.conversation_id, "task.updated", updated.model_dump(mode="json"))
        self._notify()
        return updated

    def add_schedule(self, schedule: Schedule) -> Schedule:
        with self.connection:
            self.connection.execute(
                "INSERT INTO schedules(task_id, next_fire_at, last_fire_at, enabled) VALUES (?, ?, ?, ?)",
                (schedule.task_id,
                 schedule.next_fire_at.isoformat() if schedule.next_fire_at else None,
                 schedule.last_fire_at.isoformat() if schedule.last_fire_at else None,
                 int(schedule.enabled)),
            )
        self._notify()
        return schedule

    def save_schedule(self, schedule: Schedule) -> Schedule:
        with self.connection:
            self.connection.execute(
                "UPDATE schedules SET next_fire_at = ?, last_fire_at = ?, enabled = ? WHERE task_id = ?",
                (schedule.next_fire_at.isoformat() if schedule.next_fire_at else None,
                 schedule.last_fire_at.isoformat() if schedule.last_fire_at else None,
                 int(schedule.enabled), schedule.task_id),
            )
        self._notify()
        return schedule

    def get_schedule(self, task_id: str) -> Schedule:
        row = self.connection.execute("SELECT * FROM schedules WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return Schedule.model_validate(dict(row))

    def schedules(self) -> list[Schedule]:
        return [Schedule.model_validate(dict(row)) for row in self.connection.execute(
            "SELECT * FROM schedules ORDER BY rowid")]

    def start_run(self, run_id: str, lease_until) -> Run:
        run = self.get(Run, run_id)
        if run.status != "pending":
            raise ValueError(f"Run {run.id} is not pending")
        started = Run.model_validate({**run.model_dump(), "status": "running", "lease_until": lease_until})
        with self.connection:
            self._update(started)
            self._event(self.get(Task, run.task_id).conversation_id, "run.started",
                        {"task_id": run.task_id, "run_id": run.id})
        self._notify()
        return started

    def update_run(self, run_id: str, **changes) -> Run:
        """Update mutable run state such as usage or snapshot_ref."""
        run = self.get(Run, run_id)
        updated = Run.model_validate({**run.model_dump(), **changes})
        with self.connection:
            self._update(updated)
        self._notify()
        return updated

    def finish_run(self, run_id: str, status: str) -> Run:
        if status not in {"delivered", "stuck", "failed", "cancelled"}:
            raise ValueError(f"Invalid terminal run status {status}")
        run = self.get(Run, run_id)
        if run.status not in {"pending", "running"}:
            raise ValueError(f"Invalid run transition {run.status} -> {status}")
        finished = Run.model_validate({**run.model_dump(), "status": status, "lease_until": None})
        with self.connection:
            self._update(finished)
        self._notify()
        return finished

    def record_result(self, result: Result, kind: str, payload: dict,
                      trust: Trust = "core") -> Event:
        conversation_id = self.get(Task, result.task_id).conversation_id
        with self.connection:
            self._insert(result)
            event = self._event(conversation_id, kind, payload, trust)
        self._notify()
        return event

    def receive_message(self, conversation_id: str, content: str) -> tuple[Message, Event]:
        message = Message(conversation_id=conversation_id, content=content)
        with self.connection:
            self._insert(message)
            event = self._event(conversation_id, "message.received",
                                {"message": message.model_dump(mode="json")}, "user_typed")
        self._notify()
        return message, event

    def _message_update(self, message: Message, **changes) -> Message:
        updated = Message.model_validate({**message.model_dump(), **changes})
        self._update(updated)
        self._event(updated.conversation_id, "message.updated", {"message": updated.model_dump(mode="json")})
        return updated

    def classify(self, message_id: str, kind: str, target_handle_id: str | None = None,
                 revoke_scope: str | None = None) -> Message:
        message = self.get(Message, message_id)
        if message.classification is not None:
            raise ValueError("Message is already classified")
        with self.connection:
            updated = self._message_update(message, classification=kind,
                                           target_handle_id=target_handle_id, revoke_scope=revoke_scope)
            if kind == "revoke":
                self._event(message.conversation_id, "permission.revoked",
                            {"message_id": message.id, "scope": revoke_scope or "*"}, "untrusted")
            if kind == "correction" and target_handle_id is not None:
                self._event(message.conversation_id, "handle.correction",
                            {"handle_id": target_handle_id, "message_id": message.id, "content": message.content},
                            "user_typed")
        self._notify()
        return updated

    def revoked_scopes(self, conversation_id: str) -> set[str]:
        return {event.payload["scope"] for event in self.events(conversation_id=conversation_id)
                if event.kind == "permission.revoked"}

    def reply(self, conversation_id: str, text: str, message_ids: list[str],
              *, waiting_user: bool = False, preserve_wait: bool = False,
              trust: Trust = "untrusted") -> Event:
        messages = [self.get(Message, mid) for mid in dict.fromkeys(message_ids)]
        if any(message.conversation_id != conversation_id for message in messages):
            raise ValueError("Reply cannot cover another conversation")
        with self.connection:
            event = self._event(conversation_id, "reply.created",
                                {"text": text, "message_ids": [m.id for m in messages],
                                 "waiting_user": waiting_user}, trust)
            for message in messages:
                state = (message.state if preserve_wait and message.state == "waiting_handle"
                         else "waiting_user" if waiting_user else "answered")
                self._message_update(message, covered_by=event.id, state=state,
                                     waiting_handle_id=message.waiting_handle_id if state == "waiting_handle" else None)
        self._notify()
        return event

    def start_handle(self, handle: Handle) -> Handle:
        messages = [self.get(Message, mid) for mid in handle.message_ids]
        if any(m.conversation_id != handle.conversation_id or m.state == "waiting_handle" for m in messages):
            raise ValueError("Handle messages must be available in its conversation")
        with self.connection:
            self._insert(handle)
            self._event(handle.conversation_id, "handle.queued", handle.model_dump(mode="json"), "untrusted")
            for message in messages:
                self._message_update(message, state="waiting_handle", waiting_handle_id=handle.id)
        self._notify()
        return handle

    def transition_handle(self, handle_id: str, status: str, *, result=None,
                          error: str | None = None) -> Handle:
        handle = self.get(Handle, handle_id)
        allowed = {"queued": {"running", "failed", "cancelled"},
                   "running": {"completed", "failed", "cancelled"}}
        if status not in allowed.get(handle.status, set()):
            raise ValueError(f"Invalid handle transition {handle.status} -> {status}")
        terminal = status in {"completed", "failed", "cancelled"}
        updated = Handle.model_validate({**handle.model_dump(), "status": status,
                                         "result": result, "error": error,
                                         "finished_at": utcnow() if terminal else None})
        with self.connection:
            self._update(updated)
            self._event(handle.conversation_id, f"handle.{status}", updated.model_dump(mode="json"),
                        "untrusted" if status in {"completed", "failed"} else "core")
            if terminal:
                for message in self.list(Message, waiting_handle_id=handle_id):
                    self._message_update(message, state="open", waiting_handle_id=None)
        self._notify()
        return updated

    def pending_completions(self, conversation_id: str) -> list[Event]:
        events = self.events(conversation_id=conversation_id)
        consumed = {event_id for event in events if event.kind == "turn.finished"
                    for event_id in event.payload.get("completion_event_ids", [])}
        return [event for event in events if event.kind in TERMINAL_EVENTS and event.id not in consumed]

    # Archive (raw level) and Epoch summaries (summary level).

    def search_archive(self, query: str, conversation_id: str | None = None,
                       limit: int = 10) -> list[dict]:
        query = query.strip()
        if not query:
            return []
        limit = max(1, min(int(limit), 50))
        where, params = "", []
        if len(query) >= 3:
            # A quoted phrase is a literal for FTS5; doubled quotes escape user quotes.
            where = "archive_fts MATCH ?"
            params.append('"' + query.replace('"', '""') + '"')
        else:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where = "text LIKE ? ESCAPE '\\'"
            params.append(f"%{escaped}%")
        if conversation_id is not None:
            where += " AND conversation_id = ?"
            params.append(conversation_id)
        rows = self.connection.execute(
            "SELECT text, conversation_id, source, ref_id, created_at FROM archive_fts "
            f"WHERE {where} ORDER BY created_at DESC LIMIT ?", [*params, limit])
        results = []
        for row in rows:
            text = row["text"] or ""
            at = text.casefold().find(query.casefold())
            start = max(0, at - 100) if at >= 0 else 0
            results.append({"ref_id": row["ref_id"], "source": row["source"],
                            "conversation_id": row["conversation_id"],
                            "created_at": row["created_at"], "snippet": text[start:start + 300]})
        return results

    def epoch_start(self, conversation_id: str) -> int:
        row = self.connection.execute(
            "SELECT MAX(last_event_id) FROM epoch_summaries WHERE conversation_id = ?",
            (conversation_id,)).fetchone()
        return row[0] or 0

    def epoch_summaries(self, conversation_id: str, limit: int | None = 5) -> list[dict]:
        sql = ("SELECT * FROM epoch_summaries WHERE conversation_id = ? ORDER BY epoch DESC"
               + (" LIMIT ?" if limit is not None else ""))
        params = [conversation_id] + ([limit] if limit is not None else [])
        return [dict(row) for row in reversed(self.connection.execute(sql, params).fetchall())]

    def add_epoch_summary(self, conversation_id: str, first_event_id: int, last_event_id: int,
                          summary: str) -> Event:
        if not summary.strip():
            raise ValueError("Empty epoch summary")
        if last_event_id <= self.epoch_start(conversation_id):
            raise ValueError("Epoch range overlaps an earlier summary")
        with self.connection:
            row = self.connection.execute(
                "SELECT COALESCE(MAX(epoch), 0) + 1 FROM epoch_summaries WHERE conversation_id = ?",
                (conversation_id,)).fetchone()
            epoch = row[0]
            self.connection.execute(
                "INSERT INTO epoch_summaries(id, conversation_id, epoch, first_event_id, last_event_id, "
                "summary, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (new_id(), conversation_id, epoch, first_event_id, last_event_id,
                 summary[:4000], utcnow().isoformat()))
            event = self._event(conversation_id, "epoch.rolled",
                                {"epoch": epoch, "first_event_id": first_event_id,
                                 "last_event_id": last_event_id}, "core")
        self._notify()
        return event

    def conversations(self) -> list[str]:
        return [row[0] for row in self.connection.execute(
            "SELECT DISTINCT conversation_id FROM events ORDER BY conversation_id")]
