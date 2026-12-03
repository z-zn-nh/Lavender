"""Single-event-loop repository. Mutations and their events commit together."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import hashlib
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

from pydantic import JsonValue

from lavender.constants import OUTLINE_TOOL, WORKSPACE_DELIVERY_TOOL
from lavender.models import (
    Approval, Attachment, Automation, Brief, Event, Feedback, Handle, Mandate, Message, Result, Run, Schedule,
    SideEffect, StuckReport, Task,
)
from lavender.events.models import (
    EXTERNAL_SOURCE_FACT, EXTERNAL_SOURCE_FIELDS, EventOwner, GitHubBinding, GitHubBindingRequest,
    GitHubPollState, LocalDirPollState, MailPollState, RssBinding, RssBindingRequest, SourceEvent, SourceEventRecord,
    canonical_rss_feed, rss_thread_key, valid_github_thread,
)
from lavender.models.common import Permissions, Trust, lowest_trust, new_id, utcnow
from lavender.models.rows import LATE_TASK_COLUMN_DEFAULTS, Row
from lavender.redaction import redact, redact_summary

from .schema import is_han_bigram

R = TypeVar("R", bound=Row)
TABLES = {
    Task: "tasks", Brief: "briefs", Run: "runs", Approval: "approvals",
    SideEffect: "side_effects", Result: "results", Message: "messages", Handle: "handles",
    Feedback: "feedback",
}
JSON_FIELDS = {
    "verify", "permissions", "budget", "context", "usage", "arguments", "action_tiers",
    "message_ids", "resource_keys", "result", "details", "artifacts", "attachments",
}
TERMINAL_EVENTS = {"handle.completed", "handle.failed", "handle.cancelled",
                   "background.completed", "background.failed"}
APPROVAL_PROPOSAL_TTL = timedelta(minutes=5)


def workspace_delivery_binding(approval: Approval) -> str:
    payload = approval.model_dump(mode="json", exclude={"status"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def replay_messages(events: list[Event]) -> dict[str, Message]:
    ledger = {}
    for event in events:
        if event.kind in {"message.received", "message.updated"}:
            message = Message.model_validate(event.payload["message"])
            ledger[message.id] = message
    return ledger


class _MandateRejected(ValueError):
    def __init__(self, conversation_id: str, payload: dict, trust: Trust) -> None:
        super().__init__(payload["reason"])
        self.conversation_id = conversation_id
        self.payload = payload
        self.trust = trust


class Repository:
    def __init__(self, path: str | Path = "core.db") -> None:
        from .schema import migrate

        self.db_path = str(path)
        self.connection = sqlite3.connect(self.db_path)
        self.connection.row_factory = sqlite3.Row
        migrate(self.connection)
        self._listeners: set[asyncio.Event] = set()
        self._deferred_notifications: dict[asyncio.Task, bool] = {}
        self._source_event_claims: set[int] = set()

    def close(self) -> None:
        self.connection.close()

    def subscribe(self) -> asyncio.Event:
        event = asyncio.Event()
        self._listeners.add(event)
        return event

    def unsubscribe(self, event: asyncio.Event) -> None:
        self._listeners.discard(event)

    def _notify(self) -> None:
        if self._deferred_notifications and (task := asyncio.current_task()) in self._deferred_notifications:
            self._deferred_notifications[task] = True
            return
        for listener in self._listeners:
            listener.set()

    @contextmanager
    def coalesce_notifications(self) -> Iterator[None]:
        """Batch this coroutine's notifications without holding a transaction across awaits."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("coalesce_notifications requires an asyncio task")
        if task in self._deferred_notifications:
            yield
            return
        self._deferred_notifications[task] = False
        try:
            yield
        finally:
            if self._deferred_notifications.pop(task):
                self._notify()

    def _event(self, conversation_id: str, kind: str, payload: dict,
               trust: Trust = "core") -> Event:
        now = utcnow()
        cursor = self.connection.execute(
            "INSERT INTO events(conversation_id, kind, trust, payload, created_at) VALUES (?, ?, ?, ?, ?)",
            (conversation_id, kind, trust, json.dumps(payload), now.isoformat()),
        )
        return Event(id=cursor.lastrowid, conversation_id=conversation_id, kind=kind,
                     trust=trust, payload=payload, created_at=now)

    def _require_no_transaction(self, operation: str) -> None:
        if self.connection.in_transaction:
            raise RuntimeError(f"{operation} cannot commit inside an existing transaction")

    @contextmanager
    def task_creation_transaction(self, *, notify: bool = True) -> Iterator[None]:
        """Commit a dossier as a unit; audit authorization failures after rollback."""
        self._require_no_transaction("task_creation_transaction")
        try:
            with self.connection:
                self.connection.execute("BEGIN IMMEDIATE")
                yield
        except _MandateRejected as rejection:
            with self.connection:
                self._record_mandate_rejection(rejection)
            self._notify()
            raise
        if notify:
            self._notify()

    def _record_mandate_rejection(self, rejection: _MandateRejected) -> None:
        self._event(rejection.conversation_id, "mandate.rejected", rejection.payload, rejection.trust)

    def append_event(self, conversation_id: str, kind: str, payload: dict,
                     trust: Trust = "core", sources: tuple[Trust, ...] = ()) -> Event:
        self._require_no_transaction("append_event")
        with self.connection:
            event = self._event(conversation_id, kind, payload, lowest_trust(trust, *sources))
        self._notify()
        return event

    def latest_event_id(self) -> int:
        return self.connection.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]

    def events(self, after: int = 0, conversation_id: str | None = None,
               limit: int | None = None, *, through: int | None = None) -> list[Event]:
        sql = "SELECT * FROM events WHERE id > ?"
        params: list = [after]
        if through is not None:
            sql += " AND id <= ?"
            params.append(through)
        if conversation_id is not None:
            sql += " AND conversation_id = ?"
            params.append(conversation_id)
        sql += " ORDER BY id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [Event.model_validate({**dict(row), "payload": json.loads(row["payload"])})
                for row in self.connection.execute(sql, params)]

    def thread_events(self, task: Task, *, after: int, limit: int) -> list[Event]:
        rows = self.connection.execute("""
            SELECT * FROM events
            WHERE conversation_id = :conversation AND id > :after AND (
                json_extract(payload, '$.task_id') = :task
                OR json_extract(payload, '$.run_id') IN (SELECT id FROM runs WHERE task_id = :task)
                OR (kind IN ('tasks.created', 'task.updated') AND json_extract(payload, '$.id') = :task)
            ) ORDER BY id LIMIT :limit
        """, {"conversation": task.conversation_id, "after": min(after, 2**63 - 1),
              "task": task.id, "limit": limit})
        return [Event.model_validate({**dict(row), "payload": json.loads(row["payload"])}) for row in rows]

    def queue_subscription_wait(self, state, run: Run) -> None:
        task = self.get(Task, run.task_id)
        parked = task.model_copy(update={"status": "open"})
        with self.connection:
            self._insert(run)
            # The reserved pending Run is gated by the reset, not a user reply.
            self._update(parked)
            self._event(task.conversation_id, "task.updated", parked.model_dump(mode="json"))
            self._event(state["conversation_id"], "subscription.wait", {
                "identity": state["identity"], "episode": state["episode"], "key": state["episode"],
                "task_id": run.task_id, "run_id": run.id, "wait_run_id": run.id,
            })
        self._notify()

    def queue_cooldown_handoff(self, task, brief, episode, choice, worker, *, approval=None):
        context = {**brief.context, "worker": worker, "cooldown_handoff": episode}
        updated = brief.model_copy(update={"id": new_id(), "version": brief.version + 1,
                    "created_at": utcnow(), "parent_version": brief.version, "created_by": "user_typed",
                    "reason": "adapter cooldown handoff", "context": context})
        run = Run(task_id=task.id, brief_id=updated.id)
        with self.connection:
            if approval is not None:
                approved = approval.model_copy(update={"status": "approved"})
                self._update(approved)
                self._event(task.conversation_id, "approval.decided", approved.model_dump(mode="json"), "user_typed")
                # Approval covers one budgeted Run, not recurring API spend.
                self.connection.execute("UPDATE schedules SET enabled = 0, next_fire_at = NULL WHERE task_id = ?", (task.id,))
            self._insert(updated)
            self._event(task.conversation_id, "brief.versioned", updated.model_dump(mode="json"), "user_typed")
            self._insert(run)
            self._update(task.model_copy(update={"status": "open"}))
            self._event(task.conversation_id, "adapter.cooldown_chosen", {
                "episode": episode, "task_id": task.id, "run_id": run.id, "brief_id": updated.id,
                "choice": choice, "approval_id": approval.id if approval else None,
            }, "user_typed")
        self._notify()
        return run

    def subscription_events(self, *, run_id=None, identity=None) -> list[Event]:
        sql = "SELECT * FROM events WHERE kind GLOB 'subscription.*' AND trust = 'core'"
        params = []
        if run_id is not None:
            sql += " AND json_extract(payload, '$.run_id') = ?"
            params.append(run_id)
        if identity is not None:
            sql += " AND json_extract(payload, '$.identity') = ?"
            params.append(json.dumps(identity, separators=(",", ":")))
        return [Event.model_validate({**dict(row), "payload": json.loads(row["payload"])})
                for row in self.connection.execute(sql + " ORDER BY id", params)]

    def subscription_event_once(self, conversation_id, kind, key, payload) -> Event | None:
        with self.connection:
            cursor = self.connection.execute("""
                INSERT INTO events(conversation_id, kind, trust, payload, created_at)
                SELECT ?, ?, 'core', ?, ? WHERE NOT EXISTS (
                    SELECT 1 FROM events WHERE kind = ? AND trust = 'core'
                    AND json_extract(payload, '$.key') = ?)
                """, (conversation_id, kind, json.dumps({**payload, "key": key}), utcnow().isoformat(), kind, key))
            if cursor.rowcount == 0:
                return None
            row = self.connection.execute("SELECT * FROM events WHERE id = ?", (cursor.lastrowid,)).fetchone()
        self._notify()
        return Event.model_validate({**dict(row), "payload": json.loads(row["payload"])})

    @contextmanager
    def model_usage_transaction(self) -> Iterator[None]:
        """Lock before checking USD headroom, not only when inserting the hold."""
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            yield

    def model_usage_request(self, request_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT * FROM model_usage_requests WHERE request_id = ?", (request_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def save_model_usage(self, row: dict, kind: str, source: str, payload: dict,
                         *, created_at: str) -> None:
        """Update the projection and append its evidence inside the caller's transaction."""
        request_id = row["request_id"]
        self.connection.execute("""
            INSERT INTO model_usage_requests (
                request_id, started_at, provider, model, billing, conversation_id,
                task_id, run_id, session_id, background, input_tokens, cached_tokens,
                output_tokens, cost_nanos, price_version, prices, reserved_nanos, sent, released
            ) VALUES (
                :request_id, :started_at, :provider, :model, :billing, :conversation_id,
                :task_id, :run_id, :session_id, :background, :input_tokens, :cached_tokens,
                :output_tokens, :cost_nanos, :price_version, :prices, :reserved_nanos, :sent, :released
            ) ON CONFLICT (request_id) DO UPDATE SET
                provider = excluded.provider, model = excluded.model, billing = excluded.billing,
                conversation_id = excluded.conversation_id, task_id = excluded.task_id,
                run_id = excluded.run_id, session_id = excluded.session_id,
                background = excluded.background, input_tokens = excluded.input_tokens,
                cached_tokens = excluded.cached_tokens, output_tokens = excluded.output_tokens,
                cost_nanos = excluded.cost_nanos, price_version = excluded.price_version,
                prices = excluded.prices, sent = excluded.sent, released = excluded.released
            """, row)
        self.connection.execute("""
            INSERT INTO model_usage_audit(request_id, kind, source, payload, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (request_id, kind, source, payload) DO NOTHING
            """, (request_id, kind, source, json.dumps(payload, sort_keys=True), created_at))

    def model_usage_commitments(self, start: str, end: str) -> tuple[int, int]:
        row = self.connection.execute("""
            SELECT COALESCE(SUM(COALESCE(cost_nanos, reserved_nanos)), 0),
                   COUNT(*) - COUNT(COALESCE(cost_nanos, reserved_nanos))
            FROM model_usage_requests
            WHERE started_at >= ? AND started_at < ? AND billing = 'metered' AND released = 0
            """, (start, end)).fetchone()
        return row[0], row[1]

    def model_usage_totals(self, start: str, end: str, *, group_by: str) -> list[dict]:
        dimensions = {
            "provider_model": "provider, model",
            "provider": "provider",
            "global": "",
        }[group_by]
        select = f"{dimensions}, " if dimensions else ""
        group = f"GROUP BY {dimensions} ORDER BY {dimensions}" if dimensions else ""
        return [dict(row) for row in self.connection.execute(f"""
            SELECT {select} COUNT(*) AS requests,
                   SUM(input_tokens) AS input_tokens,
                   SUM(cached_tokens) AS cached_tokens,
                   SUM(output_tokens) AS output_tokens,
                   COUNT(*) - COUNT(input_tokens) AS unknown_input_requests,
                   COUNT(*) - COUNT(cached_tokens) AS unknown_cache_requests,
                   COUNT(*) - COUNT(output_tokens) AS unknown_output_requests,
                   SUM(cost_nanos) AS cost_nanos,
                   COUNT(CASE WHEN (billing IS NULL OR billing = 'metered') AND cost_nanos IS NULL
                              THEN 1 END) AS unknown_cost_requests
            FROM model_usage_requests
            WHERE started_at >= ? AND started_at < ? AND sent = 1
            {group}
            """, (start, end))]

    def usage_guard_totals(self, start: str, end: str, *, task_id: str | None = None) -> tuple[int, int | None]:
        task_filter = " AND task_id = ?" if task_id is not None else ""
        params = (start, end, task_id) if task_id is not None else (start, end)
        row = self.connection.execute(f"""
            SELECT COUNT(*), SUM(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0))
                FILTER (WHERE input_tokens IS NOT NULL OR output_tokens IS NOT NULL)
            FROM model_usage_requests
            WHERE started_at >= ? AND started_at < ? AND sent = 1{task_filter}
            """, params).fetchone()
        return row[0], row[1]

    def task_usage_guard(self, task_id: str) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM task_usage_guard WHERE task_id = ?", (task_id,),
        ).fetchone()

    def task_usage_stops(self) -> list[str]:
        return [row[0] for row in self.connection.execute(
            "SELECT task_id FROM task_usage_guard WHERE state = 'stopping'",
        )]

    def save_task_usage_guard(self, task: Task, state: str, episode: str | None,
                              continued_at: str | None, kind: str, payload: dict,
                              *, trust: Trust = "core") -> None:
        """Write the decision and its event within the caller's transaction."""
        self.connection.execute("""
            INSERT INTO task_usage_guard VALUES (?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET state = excluded.state,
                episode = excluded.episode, continued_at = excluded.continued_at
            """, (task.id, state, episode, continued_at))
        self._event(task.conversation_id, kind, {**payload, "task_id": task.id}, trust)

    def save_daily_usage_reminder(self, day: str, payload: dict) -> bool:
        inserted = self.connection.execute(
            "INSERT OR IGNORE INTO model_usage_daily_reminders(day) VALUES (?)", (day,),
        )
        if not inserted.rowcount:
            return False
        self._event("__usage_guard__", "usage_guard.daily_warning", {**payload, "day": day})
        return True

    def daily_usage_reminded(self, day: str) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM model_usage_daily_reminders WHERE day = ?", (day,),
        ).fetchone() is not None

    def publish_usage_guard_changes(self) -> None:
        self._notify()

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
        if isinstance(row, Task):
            # Task.model_dump omits default-valued late columns (TASK-28 F); an
            # UPDATE must still be able to reset them when the column exists.
            columns = {r[1] for r in self.connection.execute("PRAGMA table_info(tasks)")}
            for key in LATE_TASK_COLUMN_DEFAULTS:
                if key in columns and key not in values:
                    value = getattr(row, key)
                    values[key] = value.isoformat() if isinstance(value, datetime) else value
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
        values = dict(row)
        if model is Approval:
            # Provenance is available separately, never in the legacy DTO.
            values = {key: value for key, value in values.items() if key in Approval.model_fields}
        return model.model_validate({key: json.loads(value) if key in JSON_FIELDS else value
                                     for key, value in values.items()})

    def list(self, model: type[R], **filters) -> list[R]:
        if not filters.keys() <= model.model_fields.keys():
            raise ValueError("Unknown filter column")
        where = " AND ".join(key + " IS ?" for key in filters)
        sql = f"SELECT * FROM {TABLES[model]}" + (" WHERE " + where if where else "")
        return [self._decode(model, row) for row in self.connection.execute(
            sql + " ORDER BY rowid", list(filters.values()))]

    def add(self, row: R) -> R:
        """Create a non-ledger row, retaining a creation event."""
        self._require_no_transaction("add")
        if isinstance(row, Feedback):
            return self.record_feedback(row)
        with self.connection:
            self.connection.execute("BEGIN")
            self._add_in_transaction(row)
        self._notify()
        return row

    def _add_in_transaction(self, row: R) -> R:
        if not self.connection.in_transaction:
            raise RuntimeError("_add_in_transaction requires an active transaction")
        if isinstance(row, (Message, Handle, Feedback)):
            raise ValueError("Use receive_message/start_handle/record_feedback for ledger rows")
        conversation_id = (row.conversation_id if hasattr(row, "conversation_id")
                           else self.get(Task, row.task_id).conversation_id)
        trust = "untrusted" if isinstance(row, (Approval, SideEffect)) else "core"
        self._insert(row)
        self._event(conversation_id, f"{TABLES[type(row)]}.created", row.model_dump(mode="json"), trust)
        return row

    def create_worker_dossier(
        self, task: Task, brief: Brief, run: Run, *, source_message_ids: list[str],
        proposed_write_paths: list[str], require_mandate: bool,
    ) -> None:
        with self.task_creation_transaction():
            self._add_in_transaction(task)
            self._add_in_transaction(brief)
            unanchored_rejection = None
            try:
                self._pin_mandate_in_transaction(
                    task.id, source_message_ids=source_message_ids, goal_summary=task.goal,
                    proposed_write_paths=proposed_write_paths, created_by="user_typed",
                    source_trust="user_typed",
                )
            except _MandateRejected as rejection:
                if require_mandate or source_message_ids:
                    raise
                # Keep the audit with the unanchored dossier, not after a business rollback.
                unanchored_rejection = rejection
            self._add_in_transaction(run)
            if unanchored_rejection is not None:
                self._record_mandate_rejection(unanchored_rejection)

    def queue_worker_trigger(self, worker_id: str, *, due_at: datetime | None = None,
                             source_event_id: int | None = None) -> Run:
        """Queue a previously authorized occurrence or return its original Run."""
        if (due_at is None) == (source_event_id is None):
            raise ValueError("A Worker trigger needs exactly one due time or source receipt")
        if due_at is not None:
            if due_at.utcoffset() is None:
                raise ValueError("Worker trigger due time must be timezone-aware")
            due_key = due_at.astimezone(UTC).isoformat()
            kind = "schedule"
        else:
            if type(source_event_id) is not int or not 0 < source_event_id <= 2**63 - 1:
                raise ValueError("Invalid source receipt ID")
            due_key = None
            kind = "subscribe"

        self._require_no_transaction("queue_worker_trigger")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            worker = self.connection.execute(
                "SELECT kind, task_id, status FROM workers WHERE id = ?", (worker_id,),
            ).fetchone()
            if worker is None:
                raise KeyError(worker_id)
            if worker["kind"] != kind:
                raise ValueError("Trigger does not match Worker kind")
            if due_key is not None:
                receipt = self.connection.execute(
                    "SELECT run_id FROM worker_triggers WHERE worker_id = ? AND due_at = ?", (worker_id, due_key),
                ).fetchone()
            else:
                receipt = self.connection.execute(
                    "SELECT run_id FROM worker_triggers WHERE worker_id = ? AND source_event_id = ?",
                    (worker_id, source_event_id),
                ).fetchone()
            if receipt is not None:
                return self.get(Run, receipt["run_id"])
            if worker["status"] == "paused":
                raise ValueError("Worker is paused")
            if source_event_id is not None and self.connection.execute(
                "SELECT 1 FROM source_events WHERE id = ? AND stage <> 'dropped'"
                " AND NOT EXISTS (SELECT 1 FROM source_event_pending WHERE source_event_id = ?)",
                (source_event_id, source_event_id),
            ).fetchone() is None:
                raise ValueError("Worker trigger needs a finalized source receipt")
            brief = self.current_brief(worker["task_id"])
            if brief is None:
                raise ValueError("Worker Task has no Brief")
            run = self._add_in_transaction(Run(task_id=brief.task_id, brief_id=brief.id))
            self.connection.execute(
                "INSERT INTO worker_triggers(worker_id, due_at, source_event_id, run_id) VALUES (?, ?, ?, ?)",
                (worker_id, due_key, source_event_id, run.id),
            )
        self._notify()
        return run

    def record_feedback(self, feedback: Feedback, *, wake_stuck_run_id: str | None = None) -> Feedback:
        conversation_id = self.get(Task, feedback.task_id).conversation_id
        with self.connection:
            self._insert(feedback)
            self._event(conversation_id, "feedback.created", feedback.model_dump(mode="json"), feedback.trust)
            if wake_stuck_run_id is not None:
                self._event(conversation_id, "feedback.wake_requested", {
                    "task_id": feedback.task_id, "feedback_id": feedback.id, "run_id": wake_stuck_run_id,
                })
        self._notify()
        return feedback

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

    @staticmethod
    def _decode_mandate(row: sqlite3.Row) -> Mandate:
        data = dict(row)
        for field in ("source_message_ids", "read_paths", "write_paths",
                      "proposed_write_paths", "account_bounds", "field_trust"):
            data[field] = json.loads(data[field])
        return Mandate.model_validate(data)

    def _insert_mandate(self, mandate: Mandate) -> None:
        self.connection.execute(
            "INSERT INTO mandates(task_id, version, created_at, source_message_ids, original_quote,"
            " goal, goal_summary, read_paths, write_paths, proposed_write_paths,"
            " account_bounds, security_level, field_trust, created_by)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                mandate.task_id,
                mandate.version,
                mandate.created_at.isoformat(),
                json.dumps(mandate.source_message_ids),
                mandate.original_quote,
                mandate.goal,
                mandate.goal_summary,
                json.dumps(mandate.read_paths),
                json.dumps(mandate.write_paths),
                json.dumps(mandate.proposed_write_paths),
                json.dumps(mandate.account_bounds),
                mandate.security_level,
                json.dumps(mandate.field_trust),
                mandate.created_by,
            ),
        )

    def _reject_mandate(
        self,
        task: Task,
        *,
        reason: str,
        event_trust: Trust,
        created_by: str,
        effective_trust: str,
        effective_origin: str,
        source_message_ids: list[str],
        source_event_id: int | None,
        attempted_goal: str | None = None,
    ) -> None:
        payload: dict = {
            "task_id": task.id,
            "created_by": created_by,
            "source_trust": effective_trust,
            "origin": effective_origin,
            "source_message_ids": source_message_ids,
            "reason": reason,
        }
        if source_event_id is not None:
            payload["source_event_id"] = source_event_id
        if attempted_goal is not None:
            payload["goal"] = attempted_goal
        rejection = _MandateRejected(task.conversation_id, payload, event_trust)
        if not self.connection.in_transaction:
            self.append_event(task.conversation_id, "mandate.rejected", payload, trust=event_trust)
        raise rejection

    def _verify_user_anchor(
        self,
        task: Task,
        *,
        source_message_ids,
        source_event_id: int | None,
        created_by: str,
        effective_trust: str,
        effective_origin: str,
        attempted_goal: str | None = None,
    ) -> tuple[list[str], str, list[int]]:
        raw_ids = [mid for mid in dict.fromkeys(source_message_ids or ())]

        def fail(reason: str, event_trust: Trust = "untrusted") -> None:
            self._reject_mandate(
                task,
                reason=reason,
                event_trust=event_trust,
                created_by=created_by,
                effective_trust=effective_trust,
                effective_origin=effective_origin,
                source_message_ids=[str(m) for m in raw_ids],
                source_event_id=source_event_id,
                attempted_goal=attempted_goal,
            )

        verified: dict[str, tuple[str, int]] = {}

        if source_event_id is not None:
            if isinstance(source_event_id, bool) or not isinstance(source_event_id, int):
                fail("source_event_id must be an integer event id")
            ev_row = self.connection.execute(
                "SELECT id, conversation_id, kind, trust, payload FROM events WHERE id = ?",
                (source_event_id,),
            ).fetchone()
            if ev_row is None:
                fail(f"source_event_id {source_event_id!r} does not exist")
            if ev_row["conversation_id"] != task.conversation_id:
                fail(f"source_event_id {source_event_id!r} belongs to another conversation")
            if ev_row["kind"] != "message.received":
                fail(
                    f"source_event_id {source_event_id!r} has kind {ev_row['kind']!r}, expected 'message.received'",
                    event_trust="core" if ev_row["trust"] == "core" else "untrusted",
                )
            if ev_row["trust"] != "user_typed":
                fail(
                    f"source_event_id {source_event_id!r} has trust {ev_row['trust']!r}, expected 'user_typed'",
                    event_trust="core" if ev_row["trust"] == "core" else "untrusted",
                )
            payload = json.loads(ev_row["payload"])
            ev_msg = payload.get("message") if isinstance(payload, dict) else None
            if (not isinstance(ev_msg, dict) or not isinstance(ev_msg.get("id"), str)
                    or ev_msg.get("conversation_id") != task.conversation_id
                    or not isinstance(ev_msg.get("content"), str)):
                fail(f"source_event_id {source_event_id!r} has invalid message payload")
            msg_row = self.connection.execute(
                "SELECT id, conversation_id, content, classification FROM messages WHERE id = ?",
                (ev_msg["id"],),
            ).fetchone()
            if (msg_row is None or msg_row["conversation_id"] != task.conversation_id
                    or msg_row["content"] != ev_msg["content"]):
                fail(f"source_event_id {source_event_id!r} message record mismatch")
            if msg_row["classification"] == "revoke":
                fail(f"source_message_id {ev_msg['id']!r} is classified as 'revoke' and cannot authorize a Mandate")
            verified[ev_msg["id"]] = (ev_msg["content"], int(ev_row["id"]))

        for mid in raw_ids:
            if not isinstance(mid, str) or not mid:
                fail(f"Invalid source_message_id {mid!r}")
            msg_row = self.connection.execute(
                "SELECT id, conversation_id, content, classification FROM messages WHERE id = ?",
                (mid,),
            ).fetchone()
            if msg_row is None:
                fail(f"source_message_id {mid!r} does not exist")
            if msg_row["conversation_id"] != task.conversation_id:
                fail(f"source_message_id {mid!r} belongs to another conversation")
            if msg_row["classification"] == "revoke":
                fail(f"source_message_id {mid!r} is classified as 'revoke' and cannot authorize a Mandate")
            ev_row = self.connection.execute(
                "SELECT id, conversation_id, trust, payload FROM events"
                " WHERE kind = 'message.received' AND json_extract(payload, '$.message.id') = ?"
                " ORDER BY id ASC LIMIT 1",
                (mid,),
            ).fetchone()
            if ev_row is None:
                fail(f"source_message_id {mid!r} was not recorded by receive_message")
            if ev_row["conversation_id"] != task.conversation_id:
                fail(f"source_message_id {mid!r} event belongs to another conversation")
            if ev_row["trust"] != "user_typed":
                fail(
                    f"source_message_id {mid!r} has trust {ev_row['trust']!r}, expected 'user_typed'",
                    event_trust="core" if ev_row["trust"] == "core" else "untrusted",
                )
            payload = json.loads(ev_row["payload"])
            ev_msg = payload.get("message") if isinstance(payload, dict) else None
            if (not isinstance(ev_msg, dict) or ev_msg.get("id") != mid
                    or ev_msg.get("conversation_id") != task.conversation_id
                    or not isinstance(ev_msg.get("content"), str)
                    or ev_msg["content"] != msg_row["content"]):
                fail(f"source_message_id {mid!r} failed message ledger verification")
            verified[mid] = (ev_msg["content"], int(ev_row["id"]))

        if not verified:
            anchor_trust: Trust = (
                "core"
                if (created_by == "core" and effective_trust in {"core", "user_typed"}
                    and effective_origin in {"user", "user_typed", "core"})
                else "untrusted"
            )
            fail("Mandate requires at least one verified user_typed source message", event_trust=anchor_trust)

        ids = list(verified.keys())
        quote = "\n".join(item[0] for item in verified.values())
        event_ids = [item[1] for item in verified.values()]
        return ids, quote, event_ids

    def verify_user_messages(
        self,
        conversation_id: str,
        source_message_ids: list[str] | tuple[str, ...],
    ) -> tuple[list[str], str]:
        """Verify message_ids against real user_typed message.received ledger events."""
        raw_ids = [mid for mid in dict.fromkeys(source_message_ids or ())]
        if not raw_ids:
            raise ValueError("At least one verified user_typed source message is required")
        verified_ids: list[str] = []
        quotes: list[str] = []
        for mid in raw_ids:
            if not isinstance(mid, str) or not mid:
                raise ValueError(f"Invalid source_message_id {mid!r}")
            msg_row = self.connection.execute(
                "SELECT id, conversation_id, content, classification FROM messages WHERE id = ?",
                (mid,),
            ).fetchone()
            if msg_row is None:
                raise ValueError(f"source_message_id {mid!r} does not exist")
            if msg_row["conversation_id"] != conversation_id:
                raise ValueError(f"source_message_id {mid!r} belongs to another conversation")
            if msg_row["classification"] == "revoke":
                raise ValueError(f"source_message_id {mid!r} is classified as 'revoke' and cannot be used")
            ev_row = self.connection.execute(
                "SELECT id, conversation_id, trust, payload FROM events"
                " WHERE kind = 'message.received' AND json_extract(payload, '$.message.id') = ?"
                " ORDER BY id ASC LIMIT 1",
                (mid,),
            ).fetchone()
            if ev_row is None:
                raise ValueError(f"source_message_id {mid!r} was not recorded by receive_message")
            if ev_row["conversation_id"] != conversation_id:
                raise ValueError(f"source_message_id {mid!r} event belongs to another conversation")
            if ev_row["trust"] != "user_typed":
                raise ValueError(f"source_message_id {mid!r} has trust {ev_row['trust']!r}, expected 'user_typed'")
            payload = json.loads(ev_row["payload"])
            ev_msg = payload.get("message") if isinstance(payload, dict) else None
            if (not isinstance(ev_msg, dict) or ev_msg.get("id") != mid
                    or payload.get("role", "user") != "user" or ev_msg.get("role", "user") != "user"
                    or ev_msg.get("conversation_id") != conversation_id
                    or not isinstance(ev_msg.get("content"), str)
                    or ev_msg["content"] != msg_row["content"]):
                raise ValueError(f"source_message_id {mid!r} failed message ledger verification")
            verified_ids.append(mid)
            quotes.append(ev_msg["content"])
        return verified_ids, "\n".join(quotes)

    def _validate_mandate_source(
        self,
        task: Task,
        *,
        source_message_ids,
        source_event_id: int | None,
        created_by: str,
        source_trust: str | None,
        origin: str,
        worker_origin: bool,
        attempted_goal: str | None = None,
    ) -> tuple[list[str], str, list[int]]:
        effective_trust = created_by if source_trust is None else source_trust
        effective_origin = "worker" if worker_origin else origin
        if (created_by != "user_typed" or effective_trust != "user_typed"
                or effective_origin not in {"user", "user_typed"}):
            reason = (
                f"Mandate changes require user_typed input "
                f"(got created_by={created_by!r}, source_trust={effective_trust!r}, origin={effective_origin!r})"
            )
            event_trust: Trust = (
                "untrusted"
                if (created_by not in {"user_typed", "core"}
                    or effective_trust not in {"user_typed", "core"}
                    or effective_origin not in {"user", "user_typed", "core"})
                else "core"
            )
            self._reject_mandate(
                task,
                reason=reason,
                event_trust=event_trust,
                created_by=created_by,
                effective_trust=effective_trust,
                effective_origin=effective_origin,
                source_message_ids=[str(m) for m in (source_message_ids or ())],
                source_event_id=source_event_id,
                attempted_goal=attempted_goal,
            )
        return self._verify_user_anchor(
            task,
            source_message_ids=source_message_ids,
            source_event_id=source_event_id,
            created_by=created_by,
            effective_trust=effective_trust,
            effective_origin=effective_origin,
            attempted_goal=attempted_goal,
        )

    def _check_mandate_watermark(
        self,
        task: Task,
        history: list[Mandate],
        verified_ids: list[str],
        verified_event_ids: list[int],
        *,
        created_by: str,
        source_trust: str | None,
        origin: str,
        worker_origin: bool,
        source_event_id: int | None = None,
        attempted_goal: str | None = None,
    ) -> None:
        used_message_ids = {mid for row in history for mid in row.source_message_ids}
        max_prior_event_id = 0
        for prior_mid in used_message_ids:
            ev_row = self.connection.execute(
                "SELECT id FROM events WHERE kind = 'message.received'"
                " AND json_extract(payload, '$.message.id') = ? ORDER BY id ASC LIMIT 1",
                (prior_mid,),
            ).fetchone()
            if ev_row is not None and int(ev_row["id"]) > max_prior_event_id:
                max_prior_event_id = int(ev_row["id"])

        for mid, ev_id in zip(verified_ids, verified_event_ids):
            if mid in used_message_ids or ev_id <= max_prior_event_id:
                self._reject_mandate(
                    task,
                    reason=(
                        f"Mandate anchor {mid!r} (event {ev_id}) already used or not newer than "
                        f"prior watermark {max_prior_event_id}"
                    ),
                    event_trust="untrusted",
                    created_by=created_by,
                    effective_trust=created_by if source_trust is None else source_trust,
                    effective_origin="worker" if worker_origin else origin,
                    source_message_ids=verified_ids,
                    source_event_id=source_event_id,
                    attempted_goal=attempted_goal,
                )

    def validate_overturn_anchor(
        self,
        task_id: str,
        *,
        source_message_ids: list[str] | tuple[str, ...] = (),
        source_event_id: int | None = None,
        created_by: str = "user_typed",
        source_trust: str | None = "user_typed",
        origin: str = "user",
        worker_origin: bool = False,
        attempted_goal: str | None = None,
    ) -> tuple[list[str], str]:
        task = self.get(Task, task_id)
        verified_ids, verified_quote, verified_event_ids = self._validate_mandate_source(
            task,
            source_message_ids=source_message_ids,
            source_event_id=source_event_id,
            created_by=created_by,
            source_trust=source_trust,
            origin=origin,
            worker_origin=worker_origin,
            attempted_goal=attempted_goal,
        )
        history = self.mandates(task.id)
        if history:
            self._check_mandate_watermark(
                task,
                history,
                verified_ids,
                verified_event_ids,
                created_by=created_by,
                source_trust=source_trust,
                origin=origin,
                worker_origin=worker_origin,
                source_event_id=source_event_id,
                attempted_goal=attempted_goal,
            )
        else:
            created_row = self.connection.execute(
                "SELECT id FROM events WHERE kind = 'tasks.created'"
                " AND json_extract(payload, '$.id') = ? ORDER BY id ASC LIMIT 1",
                (task.id,),
            ).fetchone()
            watermark_id = int(created_row["id"]) if created_row is not None else 0
            if watermark_id == 0:
                brief_row = self.connection.execute(
                    "SELECT id FROM events WHERE kind = 'briefs.created'"
                    " AND json_extract(payload, '$.task_id') = ? ORDER BY id ASC LIMIT 1",
                    (task.id,),
                ).fetchone()
                if brief_row is not None:
                    watermark_id = int(brief_row["id"])
            for mid, ev_id in zip(verified_ids, verified_event_ids):
                if ev_id <= watermark_id:
                    self._reject_mandate(
                        task,
                        reason=(
                            f"Overturn anchor {mid!r} (event {ev_id}) must be strictly newer than "
                            f"task creation watermark {watermark_id}"
                        ),
                        event_trust="untrusted",
                        created_by=created_by,
                        effective_trust=created_by if source_trust is None else source_trust,
                        effective_origin="worker" if worker_origin else origin,
                        source_message_ids=verified_ids,
                        source_event_id=source_event_id,
                        attempted_goal=attempted_goal,
                    )
        return verified_ids, verified_quote

    def current_mandate(self, task_id: str) -> Mandate | None:
        row = self.connection.execute(
            "SELECT * FROM mandates WHERE task_id = ? ORDER BY version DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        return None if row is None else self._decode_mandate(row)

    def mandates(self, task_id: str) -> list[Mandate]:
        rows = self.connection.execute(
            "SELECT * FROM mandates WHERE task_id = ? ORDER BY version ASC",
            (task_id,),
        ).fetchall()
        return [self._decode_mandate(row) for row in rows]

    def pin_mandate(self, task_id: str, **fields) -> Mandate:
        with self.task_creation_transaction():
            return self._pin_mandate_in_transaction(task_id, **fields)

    def _pin_mandate_in_transaction(
        self,
        task_id: str,
        *,
        source_message_ids: list[str] | tuple[str, ...] = (),
        source_event_id: int | None = None,
        goal: str | None = None,
        goal_summary: str = "",
        read_paths: list[str] | tuple[str, ...] | None = None,
        write_paths: list[str] | tuple[str, ...] | None = None,
        proposed_write_paths: list[str] | tuple[str, ...] = (),
        account_bounds: list[str] | tuple[str, ...] | None = None,
        security_level: str | None = None,
        created_by: str = "core",
        source_trust: str | None = None,
        origin: str = "user",
        worker_origin: bool = False,
    ) -> Mandate:
        if not self.connection.in_transaction:
            raise RuntimeError("_pin_mandate_in_transaction requires an active transaction")
        task = self.get(Task, task_id)
        verified_ids, verified_quote, _verified_event_ids = self._validate_mandate_source(
            task,
            source_message_ids=source_message_ids,
            source_event_id=source_event_id,
            created_by=created_by,
            source_trust=source_trust,
            origin=origin,
            worker_origin=worker_origin,
            attempted_goal=goal if goal is not None else goal_summary or None,
        )
        if self.current_mandate(task.id) is not None:
            raise ValueError(f"Mandate already exists for task {task.id}")
        field_trust: dict[str, Trust] = {
            "original_quote": "user_typed",
            "goal": "user_typed",
            "read_paths": "core" if read_paths is None else "user_typed",
            "write_paths": "core" if write_paths is None else "user_typed",
            "account_bounds": "core" if account_bounds is None else "user_typed",
            "security_level": "core" if security_level is None else "user_typed",
            "goal_summary": "untrusted",
            "proposed_write_paths": "untrusted",
        }
        mandate = Mandate(
            task_id=task.id,
            version=1,
            source_message_ids=verified_ids,
            original_quote=verified_quote,
            goal=verified_quote if goal is None else goal,
            goal_summary=goal_summary,
            read_paths=[] if read_paths is None else list(read_paths),
            write_paths=[] if write_paths is None else list(write_paths),
            proposed_write_paths=list(dict.fromkeys(proposed_write_paths)),
            account_bounds=[] if account_bounds is None else list(account_bounds),
            security_level="standard" if security_level is None else security_level,
            field_trust=field_trust,
            created_by="user_typed",
        )
        self._insert_mandate(mandate)
        self._event(task.conversation_id, "mandates.created",
                    mandate.model_dump(mode="json"), "user_typed")
        return mandate

    def version_mandate(
        self,
        target: Mandate | str,
        *,
        source_message_ids: list[str] | tuple[str, ...] = (),
        source_event_id: int | None = None,
        goal: str | None = None,
        goal_from_quote: bool = False,
        goal_summary: str | None = None,
        read_paths: list[str] | tuple[str, ...] | None = None,
        write_paths: list[str] | tuple[str, ...] | None = None,
        proposed_write_paths: list[str] | tuple[str, ...] | None = None,
        account_bounds: list[str] | tuple[str, ...] | None = None,
        security_level: str | None = None,
        created_by: str = "core",
        source_trust: str | None = None,
        origin: str = "user",
        worker_origin: bool = False,
    ) -> Mandate:
        task_id = target.task_id if isinstance(target, Mandate) else target
        task = self.get(Task, task_id)
        verified_ids, verified_quote, verified_event_ids = self._validate_mandate_source(
            task,
            source_message_ids=source_message_ids,
            source_event_id=source_event_id,
            created_by=created_by,
            source_trust=source_trust,
            origin=origin,
            worker_origin=worker_origin,
            attempted_goal=goal,
        )
        history = self.mandates(task.id)
        if not history:
            raise ValueError(f"Task {task.id} has no Mandate")
        current = history[-1]

        self._check_mandate_watermark(
            task,
            history,
            verified_ids,
            verified_event_ids,
            created_by=created_by,
            source_trust=source_trust,
            origin=origin,
            worker_origin=worker_origin,
            source_event_id=source_event_id,
            attempted_goal=goal,
        )

        if isinstance(target, Mandate) and target.version != current.version:
            raise ValueError(f"Stale mandate version {target.version}; current is {current.version}")

        resolved_goal = (
            verified_quote if (goal is None and goal_from_quote)
            else (current.goal if goal is None else goal)
        )
        field_trust = dict(current.field_trust)
        field_trust["original_quote"] = "user_typed"
        if goal is not None or goal_from_quote:
            field_trust["goal"] = "user_typed"
        if read_paths is not None:
            field_trust["read_paths"] = "user_typed"
        if write_paths is not None:
            field_trust["write_paths"] = "user_typed"
        if account_bounds is not None:
            field_trust["account_bounds"] = "user_typed"
        if security_level is not None:
            field_trust["security_level"] = "user_typed"
        field_trust["goal_summary"] = "untrusted"
        field_trust["proposed_write_paths"] = "untrusted"
        updated = Mandate(
            task_id=task.id,
            version=current.version + 1,
            source_message_ids=verified_ids,
            original_quote=verified_quote,
            goal=resolved_goal,
            goal_summary=current.goal_summary if goal_summary is None else goal_summary,
            read_paths=list(current.read_paths if read_paths is None else read_paths),
            write_paths=list(current.write_paths if write_paths is None else write_paths),
            proposed_write_paths=(
                list(current.proposed_write_paths)
                if proposed_write_paths is None
                else list(dict.fromkeys(proposed_write_paths))
            ),
            account_bounds=list(current.account_bounds if account_bounds is None else account_bounds),
            security_level=current.security_level if security_level is None else security_level,
            field_trust=field_trust,
            created_by="user_typed",
        )
        event_payload = {
            **updated.model_dump(mode="json"),
            "initial_original_quote": history[0].original_quote,
        }
        with self.connection:
            self._insert_mandate(updated)
            self._event(task.conversation_id, "mandate.versioned",
                        event_payload, "user_typed")
        self._notify()
        return updated

    def inbox_cursor(
        self,
        task_id: str,
        *,
        task: Task | None = None,
        events: Sequence[Event] | None = None,
    ) -> int:
        """Return the per-dossier inbox cursor (Pi checkpoint or dossier checkpoint)."""
        target = self.get(Task, task_id) if task is None else task
        conv_events = self.events(conversation_id=target.conversation_id) if events is None else events
        cursor = 0
        for event in conv_events:
            if event.trust != "core" or event.payload.get("task_id") != target.id:
                continue
            if event.kind not in {"pi.session_checkpoint", "dossier.inbox_checkpoint"}:
                continue
            read_through = event.payload.get("read_through")
            if isinstance(read_through, int) and not isinstance(read_through, bool) and read_through > cursor:
                cursor = read_through
        return cursor

    def advance_inbox_cursor(self, task_id: str, read_through: int, *, run_id: str | None = None) -> Event:
        if isinstance(read_through, bool) or not isinstance(read_through, int) or read_through < 0:
            raise ValueError("read_through must be a non-negative integer")
        task = self.get(Task, task_id)
        payload: dict = {"task_id": task.id, "read_through": read_through}
        if run_id is not None:
            payload["run_id"] = run_id
        return self.append_event(task.conversation_id, "dossier.inbox_checkpoint", payload, "core")

    def inbox(
        self,
        task_id: str,
        after_cursor: int | None = None,
        *,
        task: Task | None = None,
        events: Sequence[Event] | None = None,
        unconsumed_feedback: Sequence[Feedback] | None = None,
    ) -> list[dict]:
        """Merge feedback, answers, applied approvals, subscription updates, steers, and Router quotes."""
        target = self.get(Task, task_id) if task is None else task
        if after_cursor is None:
            cursor = self.inbox_cursor(target.id, task=target, events=events)
        else:
            if isinstance(after_cursor, bool) or not isinstance(after_cursor, int) or after_cursor < 0:
                raise ValueError("after_cursor must be a non-negative integer")
            cursor = after_cursor
        fb_list = self.unconsumed_feedback(target.id) if unconsumed_feedback is None else unconsumed_feedback
        unconsumed_feedback_ids = {fb.id for fb in fb_list}
        source_events = (
            self.events(after=cursor, conversation_id=target.conversation_id)
            if events is None
            else (e for e in events if e.id > cursor)
        )
        items: list[dict] = []
        for event in source_events:
            if event.payload.get("task_id") != target.id:
                continue
            item: dict = {
                "id": event.id,
                "event_id": event.id,
                "kind": event.kind,
                "trust": event.trust,
                "created_at": event.created_at.isoformat(),
            }
            if event.kind == "feedback.created":
                fid = event.payload.get("id")
                if fid not in unconsumed_feedback_ids:
                    continue
                item["kind"] = "feedback"
                item["feedback_id"] = fid
                item["text"] = event.payload.get("text", "")
                if "mode" in event.payload:
                    item["mode"] = event.payload["mode"]
                if event.payload.get("goal") is not None:
                    item["goal"] = event.payload["goal"]
            elif event.kind == "task.answer":
                item["answer"] = event.payload.get("answer")
            elif event.kind == "pi.approval_applied":
                if event.trust != "core":
                    continue
                item["approval_id"] = event.payload.get("approval_id")
                item["outcome"] = event.payload.get("outcome")
                if "generation" in event.payload and "thread_id" in event.payload:
                    for key in ("decided_by", "generation", "run_id", "thread_id", "authorizing_message_id"):
                        if key in event.payload:
                            item[key] = event.payload[key]
            elif event.kind == "pi.subscription_update":
                if event.trust != "core":
                    continue
                item["scheduled_for"] = event.payload.get("scheduled_for")
            elif event.kind in {"pi.steer", "external.tune"}:
                if event.trust != "core":
                    continue
                item["text"] = event.payload.get("text")
                if "steer_id" in event.payload:
                    item["steer_id"] = event.payload["steer_id"]
            elif event.kind == "router.quote":
                if event.trust == "user_typed":
                    for key in ("level", "quote", "source_message_ids", "mandate_version", "goal"):
                        if key in event.payload:
                            item[key] = event.payload[key]
                    raw_summary = event.payload.get("router_summary")
                    if isinstance(raw_summary, dict) and raw_summary.get("trust") == "untrusted":
                        item["router_summary"] = dict(raw_summary)
                else:
                    for key in ("level", "text", "source_message_ids", "mandate_version", "goal", "router_summary"):
                        if key in event.payload:
                            item[key] = event.payload[key]
            elif event.kind == EXTERNAL_SOURCE_FACT and event.trust == "untrusted":
                item.update({key: event.payload[key] for key in EXTERNAL_SOURCE_FIELDS})
            elif event.kind == "delegate.result":
                if event.trust != "core":
                    continue
                for key in (
                    "request_id",
                    "parent_task_id",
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
                ):
                    if key in event.payload:
                        item[key] = event.payload[key]
            else:
                continue
            items.append(item)
        return items

    def queue_dossier_resume(self, task: Task, brief: Brief) -> Run | None:
        """Commit the scheduler's resume decision and its ledger entries together."""
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            task = self.get(Task, task.id)
            if task.archived_at is not None or task.status not in {"waiting_user", "completed", "open"}:
                return None
            runs = self.list(Run, task_id=task.id)
            if any(run.status in {"pending", "running"} for run in runs):
                return None
            if task.status == "waiting_user":
                if runs and runs[-1].status != "stuck":
                    return None
            elif not runs or runs[-1].status != "delivered":
                return None
            self._close_workspace_delivery_approvals_in_transaction(task)
            run = Run(task_id=task.id, brief_id=brief.id, status="pending")
            self._insert(run)
            self._event(task.conversation_id, "runs.created", run.model_dump(mode="json"))
            if task.status != "open":
                opened = task.model_copy(update={"status": "open", "unarchived_at": None})
                self._update(opened)
                self._event(task.conversation_id, "task.updated", opened.model_dump(mode="json"))
        self._notify()
        return run

    def close_workspace_delivery_approvals(self, task: Task) -> None:
        """Close pending workspace approvals in a standalone transaction."""
        if self.connection.in_transaction:
            raise RuntimeError("Workspace approval closure requires its own transaction")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self._close_workspace_delivery_approvals_in_transaction(task)
        self._notify()

    def _close_workspace_delivery_approvals_in_transaction(self, task: Task) -> None:
        """Close pending legacy workspace approvals; the caller commits and notifies."""
        if self.thread_for_task(task.id) is not None:
            return
        for approval in self.list(Approval, task_id=task.id, conversation_id=task.conversation_id,
                                  status="pending", tool_name=WORKSPACE_DELIVERY_TOOL):
            decided = Approval.model_validate({**approval.model_dump(), "status": "denied"})
            self._update(decided)
            self._event(task.conversation_id, "approval.decided", decided.model_dump(mode="json"), "core")

    def wake_stuck_run(self, task: Task, brief: Brief, *, fact_kind: str | None = None,
                       fact: dict | None = None, trust: Trust = "core") -> Run | None:
        runs = self.list(Run, task_id=task.id)
        task = self.get(Task, task.id)
        if task.status != "waiting_user" or not runs or runs[-1].status != "stuck":
            return None
        run = Run(task_id=task.id, brief_id=brief.id)
        with self.connection:
            self._close_workspace_delivery_approvals_in_transaction(task)
            self._insert(run)
            self._update(task.model_copy(update={"status": "open"}))
            if fact_kind is not None:
                self._event(task.conversation_id, fact_kind, {**(fact or {}), "task_id": task.id,
                            "run_id": run.id}, trust)
        self._notify()
        return run

    def unconsumed_feedback(self, task_id: str) -> list[Feedback]:
        return self.list(Feedback, task_id=task_id, consumed_by_run_id=None)

    def consume_feedback(self, task_id: str, run_id: str) -> None:
        with self.connection:
            for feedback in self.unconsumed_feedback(task_id):
                self._update(Feedback.model_validate({
                    **feedback.model_dump(), "consumed_by_run_id": run_id,
                }))
        self._notify()

    def decide_approval(self, approval_id: str, status: str, trust: Trust = "user_typed", *,
                        thread_resume: bool | None = None) -> Approval:
        if status not in {"approved", "denied"}:
            raise ValueError(f"Invalid approval status {status}")
        self._require_no_transaction("decide_approval")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            approval = self.get(Approval, approval_id)
            thread = self.thread_for_task(approval.task_id) if approval.task_id is not None else None
            if thread is not None and trust != "user_typed":
                raise ValueError("Thread approvals require a direct user decision")
            if thread is not None and approval.arguments.get("live_adapter") and not self._live_thread_approval(approval, thread):
                raise ValueError("The live thread approval is no longer active")
            receipt = None
            resumed = None
            if thread_resume is not None:
                if thread is None:
                    raise ValueError("Approval does not belong to a registered thread")
                task = self.get(Task, thread["task_id"])
                if task.conversation_id != approval.conversation_id:
                    raise ValueError("Approval does not belong to this conversation")
                if thread_resume and approval.status == "pending":
                    resumed = self._thread_approval_resume(task, thread, approval)
                receipt = {
                    "approval_id": approval.id, "thread_id": thread["id"], "decided_by": "user",
                    "generation": approval.arguments.get("generation", thread["generation"]),
                    "resume_run_id": resumed.id if resumed is not None else None,
                    "authorizing_message_id": None, "authorizing_quote": None, "consumed_at": None,
                    "proposal_id": None,
                }
            updated = self._decide_approval_in_transaction(approval, status, trust, receipt=receipt)
            if trust == "user_typed":
                self.connection.execute("UPDATE approvals SET decided_by = 'user' WHERE id = ?", (approval_id,))
            if resumed is not None:
                self._queue_thread_approval_resume(updated, resumed, receipt)
        self._notify()
        return updated

    def _queue_thread_approval_resume(self, approval: Approval, run: Run, receipt: dict) -> None:
        if not self.list(Run, id=run.id):
            self._add_in_transaction(run)
        self._update_task_in_transaction(run.task_id, status="open")
        self._event(approval.conversation_id, "pi.approval_applied", {
            "approval_id": approval.id, "task_id": run.task_id, "run_id": run.id,
            "thread_id": receipt["thread_id"], "generation": receipt["generation"],
            "decided_by": receipt["decided_by"], "authorizing_message_id": receipt["authorizing_message_id"],
            "outcome": "applied" if approval.status == "approved" else "denied",
        })

    def _thread_approval_resume(self, task: Task, thread: dict, approval: Approval) -> Run | None:
        from lavender.tasks.pi_lifecycle import pi_brief, pi_owner_unconfirmed

        args = approval.arguments
        if (task.status != "waiting_user" or task.archived_at is not None or thread["adapter"] != "pi_rpc"
                or args.get("thread_id") != thread["id"] or args.get("generation") != thread["generation"]
                or pi_owner_unconfirmed(self, task)):
            return None
        runs = self.list(Run, task_id=task.id)
        pending = [run for run in runs if run.status == "pending"]
        prior = [run for run in runs if run.status != "pending"]
        if (not prior or prior[-1].status != "stuck" or prior[-1].id != args.get("run_id")
                or any(run.status == "running" for run in runs) or len(pending) > 1):
            return None
        brief = self.current_brief(task.id)
        if not pi_brief(brief):
            return None
        if pending:
            return pending[0] if self.thread_queued_inputs(task, pending[0].id) else None
        return Run(task_id=task.id, brief_id=brief.id)

    def _decide_approval_in_transaction(self, approval: Approval, status: str, trust: Trust, *,
                                        receipt: dict | None = None) -> Approval:
        if approval.status != "pending":
            raise ValueError("Approval is not pending")
        updated = Approval.model_validate({**approval.model_dump(), "status": status})
        self._update(updated)
        self._event(updated.conversation_id, "approval.decided", {
            **updated.model_dump(mode="json"), **(receipt or {}),
        }, trust)
        # Close waiting messages atomically with the decision.
        for message_id in updated.message_ids:
            try:
                message = self.get(Message, message_id)
            except KeyError:
                continue
            if message.conversation_id == updated.conversation_id and message.state == "waiting_user":
                self._message_update(message, state="answered", waiting_handle_id=None)
        if (status == "denied" and trust == "user_typed"
                and updated.tool_name == OUTLINE_TOOL and updated.task_id is not None
                and self.thread_for_task(updated.task_id) is None):
            task = self.get(Task, updated.task_id)
            if task.conversation_id == updated.conversation_id and task.status in {"waiting_user", "open"}:
                # A denied outline is terminal. Preserve the paused Run as history.
                cancelled = task.model_copy(update={"status": "cancelled", "unarchived_at": None})
                self._update(cancelled)
                for run in self.list(Run, task_id=task.id, status="pending"):
                    self._update(run.model_copy(update={"status": "cancelled", "lease_until": None}))
                self._event(task.conversation_id, "task.updated", cancelled.model_dump(mode="json"))
                self._event(task.conversation_id, "task.cancelled", {"task_id": task.id}, trust)
        return updated

    def approval_decision_metadata(self, approval_id: str) -> dict:
        """Internal projection, excluded from the legacy Approval model and API."""
        row = self.connection.execute(
            "SELECT decided_by, authorizing_message_id, params_digest, session_generation, expires_at,"
            " authorized_status, consumed_at FROM approvals WHERE id = ?", (approval_id,),
        ).fetchone()
        if row is None:
            raise KeyError(approval_id)
        return dict(row)

    def _approval_authorization_binding(self, approval: Approval) -> tuple[str, int]:
        from lavender.router.security import THREAD_PROXY_READ_TOOLS, user_only
        from lavender.tasks.thread_backends import LIVE_SESSIONLESS_APPROVALS
        if approval.status != "pending":
            raise ValueError("Approval is not pending")
        if approval.tool_name not in THREAD_PROXY_READ_TOOLS or user_only(approval):
            raise ValueError("This approval requires a direct user decision")
        thread = self.thread_for_task(approval.task_id) if approval.task_id is not None else None
        if thread is None:
            raise ValueError("Approval has no active thread session")
        live_adapter = approval.arguments.get("live_adapter")
        binding_id = approval.arguments.get("run_id") if live_adapter in LIVE_SESSIONLESS_APPROVALS else thread["session_id"]
        if not binding_id:
            raise ValueError("Approval has no active thread session")
        if self.get(Task, thread["task_id"]).conversation_id != approval.conversation_id:
            raise ValueError("Approval does not belong to this conversation")
        generation = thread["generation"]
        if (approval.arguments.get("thread_id", thread["id"]) != thread["id"]
                or approval.arguments.get("generation", generation) != generation):
            raise ValueError("Approval belongs to a different thread or session generation")
        if live_adapter and not self._live_thread_approval(approval, thread):
            raise ValueError("The live thread approval is no longer active")
        payload = [workspace_delivery_binding(approval), thread["id"], thread["adapter"], binding_id]
        return hashlib.sha256(json.dumps(payload).encode()).hexdigest(), generation

    def approval_authorization_binding(self, approval_id: str) -> tuple[str, int]:
        """Snapshot the parameters and thread identity for a trusted consent proposal."""
        return self._approval_authorization_binding(self.get(Approval, approval_id))

    def _pending_approval_proposals(self, conversation_id: str, now: datetime) -> list[dict]:
        return [json.loads(row[0]) for row in self.connection.execute(
            "SELECT events.payload FROM events JOIN approvals ON approvals.id = json_extract(events.payload, '$.approval_id')"
            " WHERE events.conversation_id = ? AND events.kind = 'approval.authorization_proposed'"
            " AND events.trust = 'core' AND approvals.status = 'pending'"
            " AND json_extract(events.payload, '$.expires_at') > ? ORDER BY events.id",
            (conversation_id, now.isoformat()),
        )]

    def _has_chat_message_since(self, conversation_id: str, after: int, *, before: int | None = None) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM events WHERE conversation_id = ? AND id > ? AND (? IS NULL OR id < ?)"
            " AND kind = 'message.received' LIMIT 1", (conversation_id, after, before, before),
        ).fetchone() is not None

    def _has_unclassified_chat(self, conversation_id: str, confirmation_id: str) -> bool:
        # The confirmation itself can bind at receipt, before the Router classifies it.
        return self.connection.execute(
            "SELECT 1 FROM messages WHERE conversation_id = ? AND id <> ? AND classification IS NULL LIMIT 1",
            (conversation_id, confirmation_id),
        ).fetchone() is not None

    def pending_authorization_states(self, conversation_id: str, approvals: Sequence[Approval]) -> dict[str, str]:
        """Read usable V5 approval states without exposing consent or session bindings."""
        if not approvals or self.revoked_scopes(conversation_id):
            return {}
        now = utcnow()
        latest_reply = self.connection.execute(
            "SELECT max(id) FROM events WHERE conversation_id = ? AND kind = 'reply.created'", (conversation_id,),
        ).fetchone()[0]
        proposals = {p["approval_id"]: p for p in self._pending_approval_proposals(conversation_id, now)
                     if p["reply_event_id"] == latest_reply
                     and not self._has_chat_message_since(conversation_id, p["reply_event_id"])}
        states = {}
        for approval in approvals:
            try:
                binding = self._approval_authorization_binding(approval)
            except ValueError:
                continue
            metadata = self.approval_decision_metadata(approval.id)
            if (confirmation_id := metadata["authorizing_message_id"]) is not None:
                if (metadata["expires_at"] and now < datetime.fromisoformat(metadata["expires_at"])
                        and metadata["consumed_at"] is None and metadata["decided_by"] is None
                        and binding == (metadata["params_digest"], metadata["session_generation"])
                        and not self._has_unclassified_chat(conversation_id, confirmation_id)):
                    states[approval.id] = "bound"
            elif (proposal := proposals.get(approval.id)) is not None:
                if binding == (proposal["params_digest"], proposal["session_generation"]):
                    states[approval.id] = "proposed"
        return states

    def propose_approval_authorization(self, conversation_id: str, approval_id: str,
                                       status: str, summary: str, *, message_ids: Sequence[str] = ()) -> dict:
        if status not in ("approved", "denied") or not isinstance(summary, str) or not summary.strip():
            raise ValueError("A decision and a one-line proposal summary are required")
        summary = redact(" ".join(summary.split()))
        if len(summary) > 500:
            raise ValueError("Proposal summary is too long")
        with self.task_creation_transaction():
            approval = self.get(Approval, approval_id)
            if approval.conversation_id != conversation_id:
                raise ValueError("Approval does not belong to this conversation")
            digest, generation = self.approval_authorization_binding(approval_id)
            if self.revoked_scopes(conversation_id):
                raise ValueError("Conversation has a permission revocation; require a direct decision")
            if self.approval_decision_metadata(approval_id)["authorizing_message_id"] is not None:
                raise ValueError("Approval already has an authorization; it cannot be replaced")
            now = utcnow()
            proposals = self._pending_approval_proposals(conversation_id, now)
            if proposals:
                raise ValueError("Another proposal is awaiting resolution; use direct approval or wait for expiry")
            thread = self.thread_for_task(approval.task_id)
            messages = [self.get(Message, mid) for mid in dict.fromkeys(message_ids)]
            if any(message.conversation_id != conversation_id for message in messages):
                raise ValueError("Proposal cannot cover messages in another conversation")
            proposal = {
                "proposal_id": new_id(), "approval_id": approval.id, "thread_id": thread["id"],
                "decision": status, "summary": summary, "params_digest": digest, "session_generation": generation,
                "created_at": now.isoformat(), "expires_at": (now + APPROVAL_PROPOSAL_TTL).isoformat(),
            }
            # Do not rely on a second model reply to accurately present the decision.
            decision_label = "批准" if status == "approved" else "拒绝"
            text = (f"我提议替你{decision_label}线程 {thread['id']} 的 {approval.tool_name} 审批"
                    f"（{approval.id}）；同意这项代批请在有效期内回复「好」。")
            reply = self.send_gate(conversation_id, text, [message.id for message in messages],
                                   trust="core", send_key=f"approval-proposal:{proposal['proposal_id']}")
            proposal["reply_event_id"] = reply.id
            self._event(conversation_id, "approval.authorization_proposed", proposal)
        return proposal

    def _verify_approval_confirmation(self, approval: Approval, message_id: str) -> str:
        _, quote = self.verify_user_messages(approval.conversation_id, [message_id])
        message = self.get(Message, message_id)
        if message.created_at <= approval.created_at or quote.strip() != "\u597d" or message.attachments:
            raise ValueError("Approval requires an explicit user confirmation after creation")
        if self.revoked_scopes(approval.conversation_id):
            raise ValueError("Conversation has a permission revocation; require a direct decision")
        return redact(quote)

    def bind_approval_authorization(self, approval_id: str, status: str, *, authorizing_message_id: str,
                                    params_digest: str, session_generation: int, expires_at: datetime) -> None:
        """Low-level V5-1b binding for trusted callers; never exposed as a model tool or API."""
        with self.task_creation_transaction():
            self._bind_approval_authorization_in_transaction(
                approval_id, status, authorizing_message_id=authorizing_message_id,
                params_digest=params_digest, session_generation=session_generation, expires_at=expires_at,
            )

    def _bind_approval_authorization_in_transaction(
        self, approval_id: str, status: str, *, authorizing_message_id: str,
        params_digest: str, session_generation: int, expires_at: datetime, proposal_id: str | None = None,
    ) -> None:
        if status not in {"approved", "denied"}:
            raise ValueError(f"Invalid approval status {status}")
        if expires_at.utcoffset() is None or type(session_generation) is not int:
            raise ValueError("Authorization requires an aware expiry and integer generation")
        if expires_at <= utcnow():
            raise ValueError("Approval authorization has expired")
        approval = self.get(Approval, approval_id)
        if self._approval_authorization_binding(approval) != (params_digest, session_generation):
            raise ValueError("Approval parameters or session have changed")
        self._verify_approval_confirmation(approval, authorizing_message_id)
        if self.connection.execute(
            "SELECT 1 FROM approvals WHERE id = ? AND authorizing_message_id IS NOT NULL"
            " OR authorizing_message_id = ?", (approval_id, authorizing_message_id),
        ).fetchone():
            raise ValueError("Approval or confirmation is already bound")
        expiry = expires_at.isoformat()
        self.connection.execute(
            "UPDATE approvals SET authorizing_message_id = ?, params_digest = ?, session_generation = ?,"
            " expires_at = ?, authorized_status = ? WHERE id = ?",
            (authorizing_message_id, params_digest, session_generation, expiry, status, approval_id),
        )
        thread = self.thread_for_task(approval.task_id)
        self._event(approval.conversation_id, "approval.authorization_bound", {
            "approval_id": approval_id, "thread_id": thread["id"], "decision": status,
            "authorizing_message_id": authorizing_message_id, "proposal_id": proposal_id,
            "params_digest": params_digest, "session_generation": session_generation, "expires_at": expiry,
        })

    def _bind_received_approval_confirmation(self, message: Message, event_id: int) -> None:
        proposals = self._pending_approval_proposals(message.conversation_id, message.created_at)
        if len(proposals) != 1:
            return
        proposal, = proposals
        if message.created_at <= datetime.fromisoformat(proposal["created_at"]):
            return
        # The bare reply must answer the visible proposal, not a later question from R.
        last_reply = self.connection.execute(
            "SELECT id FROM events WHERE conversation_id = ? AND kind = 'reply.created' ORDER BY id DESC LIMIT 1",
            (message.conversation_id,),
        ).fetchone()
        if last_reply is None or last_reply["id"] != proposal.get("reply_event_id"):
            return
        # An earlier message might withdraw consent; a bare confirmation must directly answer the proposal.
        if self._has_chat_message_since(message.conversation_id, last_reply["id"], before=event_id):
            return
        try:
            self._bind_approval_authorization_in_transaction(
                proposal["approval_id"], proposal["decision"], authorizing_message_id=message.id,
                params_digest=proposal["params_digest"], session_generation=proposal["session_generation"],
                expires_at=datetime.fromisoformat(proposal["expires_at"]), proposal_id=proposal["proposal_id"],
            )
        except ValueError:
            # A stale, already-bound or revoked proposal doesn't stop ordinary chat.
            return

    def _bound_proposal_id(self, approval: Approval, message_id: str) -> str | None:
        row = self.connection.execute(
            "SELECT json_extract(payload, '$.proposal_id') FROM events"
            " WHERE conversation_id = ? AND kind = 'approval.authorization_bound' AND trust = 'core'"
            " AND json_extract(payload, '$.approval_id') = ?"
            " AND json_extract(payload, '$.authorizing_message_id') = ? ORDER BY id DESC LIMIT 1",
            (approval.conversation_id, approval.id, message_id),
        ).fetchone()
        return row[0] if row is not None else None

    def consume_approval_authorization(self, approval_id: str, status: str, *,
                                       thread_resume: bool | None = None) -> Approval:
        """Record one decision; the scheduler path also requires a Core proposal and may queue delivery."""
        with self.task_creation_transaction():
            approval = self.get(Approval, approval_id)
            binding = self._approval_authorization_binding(approval)
            metadata = self.approval_decision_metadata(approval_id)
            message_id = metadata["authorizing_message_id"]
            if (status not in {"approved", "denied"} or status != metadata["authorized_status"]
                    or not message_id or not metadata["expires_at"] or metadata["decided_by"] is not None
                    or metadata["consumed_at"] is not None
                    or binding != (metadata["params_digest"], metadata["session_generation"])):
                raise ValueError("No matching approval authorization")
            now = utcnow()
            if now >= datetime.fromisoformat(metadata["expires_at"]):
                raise ValueError("Approval authorization has expired")
            quote = self._verify_approval_confirmation(approval, message_id)
            proposal_id = self._bound_proposal_id(approval, message_id)
            if thread_resume is not None:
                if not proposal_id:
                    raise ValueError("Authorization was not bound to a Core proposal")
                if self._has_unclassified_chat(approval.conversation_id, message_id):
                    raise ValueError("Wait for the Router to classify intervening chat before using authorization")
            thread = self.thread_for_task(approval.task_id)
            resumed = (self._thread_approval_resume(self.get(Task, approval.task_id), thread, approval)
                       if thread_resume else None)
            receipt = {
                "approval_id": approval_id, "thread_id": thread["id"], "decided_by": "router_on_behalf",
                "generation": binding[1], "resume_run_id": resumed.id if resumed is not None else None,
                "authorizing_message_id": message_id, "authorizing_quote": quote, "consumed_at": now.isoformat(),
                "proposal_id": proposal_id,
            }
            updated = self._decide_approval_in_transaction(approval, status, "core", receipt=receipt)
            self.connection.execute(
                "UPDATE approvals SET decided_by = 'router_on_behalf', consumed_at = ? WHERE id = ?",
                (receipt["consumed_at"], approval_id),
            )
            self._event(approval.conversation_id, "approval.authorization_consumed", {
                "approval_id": approval_id, "thread_id": thread["id"], "decision": status,
                "authorizing_message_id": message_id, "consumed_at": receipt["consumed_at"],
                "proposal_id": proposal_id, "resume_run_id": receipt["resume_run_id"],
            })
            if resumed is not None:
                self._queue_thread_approval_resume(updated, resumed, receipt)
        return updated

    def update_task(self, task_id: str, **changes) -> Task:
        self._require_no_transaction("update_task")
        with self.connection:
            self.connection.execute("BEGIN")
            updated = self._update_task_in_transaction(task_id, **changes)
        self._notify()
        return updated

    def _update_task_in_transaction(self, task_id: str, **changes) -> Task:
        if not self.connection.in_transaction:
            raise RuntimeError("_update_task_in_transaction requires an active transaction")
        task = self.get(Task, task_id)
        if ("status" in changes and changes["status"] != task.status
                and "unarchived_at" not in changes):
            # TASK-30: a subsequent status transition ends the manual unarchive
            # exemption so archive_due evaluates the new lifecycle state normally.
            changes["unarchived_at"] = None
        updated = Task.model_validate({**task.model_dump(), **changes})
        self._update(updated)
        self._event(updated.conversation_id, "task.updated", updated.model_dump(mode="json"))
        return updated

    def add_schedule(self, schedule: Schedule) -> Schedule:
        self._require_no_transaction("add_schedule")
        with self.connection:
            self.connection.execute("BEGIN")
            self._add_schedule_in_transaction(schedule)
        self._notify()
        return schedule

    def _add_schedule_in_transaction(self, schedule: Schedule) -> None:
        if not self.connection.in_transaction:
            raise RuntimeError("_add_schedule_in_transaction requires an active transaction")
        self.connection.execute(
            "INSERT INTO schedules(task_id, next_fire_at, last_fire_at, enabled) VALUES (?, ?, ?, ?)",
            (schedule.task_id,
             schedule.next_fire_at.isoformat() if schedule.next_fire_at else None,
             schedule.last_fire_at.isoformat() if schedule.last_fire_at else None,
             int(schedule.enabled)),
        )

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

    # TASK-28 C: automations live outside the generic TABLES map (no owning
    # conversation, no ledger event); JSON columns are handled explicitly here.

    @staticmethod
    def _automation(row: sqlite3.Row) -> Automation:
        data = dict(row)
        data["trigger"] = json.loads(data["trigger"])
        data["action"] = json.loads(data["action"])
        return Automation.model_validate(data)

    def add_automation(self, automation: Automation, *, user_configured: bool = False) -> Automation:
        with self.connection:
            self.connection.execute(
                "INSERT INTO automations(id, name, created_at, enabled, trigger_kind, trigger,"
                " action_kind, action, output_kind, next_fire_at, last_fired_at, archived_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (automation.id, automation.name, automation.created_at.isoformat(),
                 int(automation.enabled), automation.trigger_kind, json.dumps(automation.trigger),
                 automation.action_kind, json.dumps(automation.action), automation.output_kind,
                 automation.next_fire_at.isoformat() if automation.next_fire_at else None,
                 automation.last_fired_at.isoformat() if automation.last_fired_at else None,
                 automation.archived_at.isoformat() if automation.archived_at else None))
            if automation.action_kind == "rss_watch":
                self._sync_rss_panel_worker(automation)
            if user_configured:
                self._record_automation_setting(automation)
        self._notify()
        return automation

    def save_automation(self, automation: Automation, *, user_configured: bool = False) -> Automation:
        with self.connection:
            cursor = self.connection.execute(
                "UPDATE automations SET name = ?, enabled = ?, trigger_kind = ?, trigger = ?,"
                " action_kind = ?, action = ?, output_kind = ?, next_fire_at = ?,"
                " last_fired_at = ?, archived_at = ? WHERE id = ?",
                (automation.name, int(automation.enabled), automation.trigger_kind,
                 json.dumps(automation.trigger), automation.action_kind,
                 json.dumps(automation.action), automation.output_kind,
                 automation.next_fire_at.isoformat() if automation.next_fire_at else None,
                 automation.last_fired_at.isoformat() if automation.last_fired_at else None,
                 automation.archived_at.isoformat() if automation.archived_at else None,
                 automation.id))
            if cursor.rowcount and automation.action_kind == "rss_watch":
                self._sync_rss_panel_worker(automation)
            if user_configured:
                self._record_automation_setting(automation)
        self._notify()
        return automation

    def _sync_rss_panel_worker(self, watch: Automation) -> None:
        status = "open" if watch.enabled and watch.archived_at is None else "paused"
        cursor = self.connection.execute(
            "UPDATE workers SET status = CASE WHEN status = 'active' AND ? = 'open' THEN status ELSE ? END"
            " WHERE kind = 'subscribe' AND executor = 'rss_panel' AND trigger_ref = ?",
            (status, status, watch.id),
        )
        if not cursor.rowcount:
            task = Task(conversation_id="rss-panels", goal="RSS panel", kind="background")
            self._insert(task)
            self._insert(Brief(task_id=task.id, version=1, goal=task.goal))
            self.connection.execute(
                "INSERT INTO workers(id, kind, executor, status, trigger_ref, budget, output_target, task_id)"
                " VALUES (?, 'subscribe', 'rss_panel', ?, ?, '{}', ?, ?)",
                (task.id, status, watch.id, f"panel:{watch.id}", task.id),
            )

    def _record_rss_panel_delivery(self, feed_url: str, source_event_id: int) -> None:
        watch = self.rss_watch_automation(feed_url)
        if watch is None or not watch.enabled or watch.archived_at is not None:
            return
        worker = self.connection.execute(
            "SELECT id, task_id FROM workers WHERE kind = 'subscribe' AND executor = 'rss_panel'"
            " AND status IN ('open', 'active') AND trigger_ref = ?", (watch.id,),
        ).fetchone()
        if worker is None:
            return
        brief = self.current_brief(worker["task_id"])
        if brief is None:
            raise RuntimeError("RSS panel Worker lacks its internal Brief")
        # This DB-only projection executes atomically, without an external runner.
        run = self._add_in_transaction(Run(task_id=brief.task_id, brief_id=brief.id, status="delivered"))
        self.connection.execute(
            "INSERT INTO worker_triggers(worker_id, source_event_id, run_id) VALUES (?, ?, ?)",
            (worker["id"], source_event_id, run.id),
        )

    def rss_panels(self, panel_id: str | None = None) -> list[dict]:
        workers = self.connection.execute("""
            SELECT automations.id AS panel_id, workers.id, workers.status,
                   automations.enabled, automations.archived_at
            FROM workers JOIN automations ON automations.id = workers.trigger_ref
            WHERE workers.kind = 'subscribe' AND workers.executor = 'rss_panel'
              AND automations.action_kind = 'rss_watch' AND (? IS NULL OR automations.id = ?)
            ORDER BY automations.id
        """, (panel_id, panel_id))
        panels = []
        for worker in workers:
            rows = self.connection.execute(
                "SELECT source_events.id AS source_event_id, source_events.received_at,"
                " substr(coalesce(json_extract(source_events.payload, '$.title'), ''), 1, 600) AS title"
                " FROM worker_triggers JOIN source_events ON source_events.id = worker_triggers.source_event_id"
                " WHERE worker_triggers.worker_id = ? AND worker_triggers.source_event_id IS NOT NULL"
                " ORDER BY source_events.id DESC LIMIT 50", (worker["id"],),
            )
            panels.append({
                "id": worker["panel_id"], "worker_id": worker["id"], "kind": "rss",
                "enabled": bool(worker["enabled"] and worker["archived_at"] is None
                                and worker["status"] in {"open", "active"}),
                "items": [{**dict(row), "trust": "untrusted"} for row in rows],
            })
        return panels

    def rss_panel(self, panel_id: str) -> dict | None:
        return next(iter(self.rss_panels(panel_id)), None)

    def registered_folder(self, folder_id: str) -> dict:
        row = self.connection.execute("SELECT id, root_path FROM folders WHERE id = ?", (folder_id,)).fetchone()
        if row is None:
            raise KeyError(folder_id)
        return dict(row)

    def register_folder(self, root_path: str) -> dict:
        """Persist a root already validated by the local registration boundary."""
        self._require_no_transaction("register_folder")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.execute(
                "INSERT INTO folders(id, root_path) VALUES (?, ?) ON CONFLICT(root_path) DO NOTHING",
                (new_id(), root_path),
            )
            row = self.connection.execute("SELECT id, root_path FROM folders WHERE root_path = ?", (root_path,))
            return dict(row.fetchone())

    def remove_folder(self, folder_id: str) -> None:
        self._require_no_transaction("remove_folder")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.registered_folder(folder_id)
            if self.connection.execute("SELECT 1 FROM threads WHERE folder_id = ? LIMIT 1", (folder_id,)).fetchone():
                raise ValueError("Folder still has registered threads")
            self.connection.execute(
                "DELETE FROM local_dir_poll_state WHERE watch_key = ("
                "SELECT 'managed:' || id || ':' || generation FROM local_dir_watches WHERE folder_id = ?)", (folder_id,))
            self.connection.execute("DELETE FROM folders WHERE id = ?", (folder_id,))

    def create_thread(self, folder_id: str, *, goal: str, role: str, conversation_id: str,
                      adapter: str = "pi_rpc", directory_mode: str = "auto",
                      worktree_repo: str | None = None, worktree_base: str | None = None,
                      speaker: str = "user", message: str | None = None, settings: dict | None = None) -> str:
        from lavender.tasks.pi_lifecycle import thread_permissions
        from lavender.tasks.thread_backends import LIVE_THREAD_BACKENDS, THREAD_BACKENDS

        if adapter not in THREAD_BACKENDS:
            raise ValueError("Unsupported thread adapter")
        if directory_mode not in {"auto", "shared", "worktree"}:
            raise ValueError("Unsupported thread directory mode")
        if directory_mode == "worktree" and (adapter == "claude_agent_sdk" or not worktree_repo or not worktree_base):
            raise ValueError("A supported Git runtime and pinned repository are required for a worktree")
        if directory_mode != "worktree" and (worktree_repo is not None or worktree_base is not None):
            raise ValueError("Only worktree threads may store a repository base")
        permissions = thread_permissions(role)
        if adapter in LIVE_THREAD_BACKENDS:
            permissions = thread_permissions("reviewer")

        trust = "user_typed" if speaker == "user" else "core"
        task = Task(conversation_id=conversation_id, goal=goal, kind="single_step", one_shot=True)
        brief = Brief(task_id=task.id, version=1, goal=goal, created_by=trust,
                      permissions=Permissions(**permissions),
                      context={"worker": {"kind": adapter}, "thread": {"folder_id": folder_id, "role": role}})
        thread_id = new_id()
        with self.task_creation_transaction():
            self.registered_folder(folder_id)
            self._add_in_transaction(task)
            self._add_in_transaction(brief)
            self.connection.execute(
                "INSERT INTO threads(id, folder_id, task_id, adapter, role, directory_mode, worktree_repo, worktree_base)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (thread_id, folder_id, task.id, adapter, role, directory_mode, worktree_repo, worktree_base),
            )
            self._event(conversation_id, "threads.created", {
                "id": thread_id, "folder_id": folder_id, "task_id": task.id,
                "adapter": adapter, "role": role, "generation": 0,
                "directory_mode": directory_mode,
                "worktree_base": worktree_base,
            }, trust)
            run = self._add_in_transaction(Run(task_id=task.id, brief_id=brief.id))
            feedback = (Feedback(task_id=task.id, text=redact(message), trust=trust)
                        if message is not None and message != goal else None)
            self._event(conversation_id, "thread.message", {
                "thread_id": thread_id, "task_id": task.id, "run_id": run.id,
                "speaker": speaker, "text": redact(message if message is not None else goal),
                **({"feedback_id": feedback.id} if feedback is not None else {}),
            }, trust)
            if feedback is not None:
                self._insert(feedback)
                self._event(conversation_id, "feedback.created", feedback.model_dump(mode="json"), trust)
            if settings:
                self._event(conversation_id, "thread.settings_changed", {
                    "thread_id": thread_id, "task_id": task.id, **settings,
                }, trust)
        return thread_id

    def registered_thread(self, thread_id: str) -> dict:
        row = self.connection.execute(
            "SELECT threads.*, folders.root_path FROM threads JOIN folders ON folders.id = threads.folder_id"
            " WHERE threads.id = ?", (thread_id,),
        ).fetchone()
        if row is None:
            raise KeyError(thread_id)
        return dict(row)

    def thread_for_task(self, task_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT threads.*, folders.root_path FROM threads JOIN folders ON folders.id = threads.folder_id"
            " WHERE threads.task_id = ?", (task_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def thread_approval_view(self, thread: dict, approval: Approval) -> dict:
        from lavender.router.security import user_only

        metadata = self.approval_decision_metadata(approval.id)
        decision = None
        if approval.status != "pending":
            decision = self.connection.execute(
                "SELECT created_at, json_extract(payload, '$.resume_run_id') AS resume_run_id,"
                " json_extract(payload, '$.authorizing_quote') AS authorizing_quote,"
                " json_extract(payload, '$.proposal_id') AS proposal_id FROM events"
                " WHERE conversation_id = ? AND kind = 'approval.decided' AND trust IN ('core', 'user_typed')"
                " AND json_extract(payload, '$.id') = ?"
                " ORDER BY id DESC LIMIT 1", (approval.conversation_id, approval.id),
            ).fetchone()
        proxy = metadata["decided_by"] == "router_on_behalf" and metadata["consumed_at"] is not None
        return {
            **approval.model_dump(mode="json", exclude={"message_ids", "handle_id"}),
            "thread_id": thread["id"], "folder_id": thread["folder_id"], "role": thread["role"],
            "generation": approval.arguments.get("generation", thread["generation"]),
            "user_only": user_only(approval), "decided_by": metadata["decided_by"],
            "decided_at": decision["created_at"] if decision is not None else None,
            "resume_run_id": decision["resume_run_id"] if decision is not None else None,
            "authorizing_message_id": metadata["authorizing_message_id"] if proxy else None,
            "authorizing_quote": decision["authorizing_quote"] if proxy and decision is not None else None,
            "consumed_at": metadata["consumed_at"] if proxy else None,
            "proposal_id": decision["proposal_id"] if proxy and decision is not None else None,
        }

    def conversation_threads(self, conversation_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute("""
            SELECT threads.id, threads.task_id, threads.folder_id, folders.root_path,
                   threads.adapter, threads.role, tasks.status,
                   (SELECT runs.status FROM runs WHERE runs.task_id = tasks.id ORDER BY rowid DESC LIMIT 1) AS run_status,
                   coalesce(
                       (SELECT json_extract(payload, '$.summary') FROM events
                        WHERE conversation_id = tasks.conversation_id AND kind = 'thread.turn_summary'
                        AND json_extract(payload, '$.thread_id') = threads.id ORDER BY events.id DESC LIMIT 1),
                       (SELECT summary FROM results WHERE results.task_id = tasks.id ORDER BY rowid DESC LIMIT 1)
                   ) AS latest_summary
            FROM threads JOIN folders ON folders.id = threads.folder_id JOIN tasks ON tasks.id = threads.task_id
            WHERE tasks.conversation_id = ? ORDER BY threads.id
        """, (conversation_id,))]

    def thread_task_ids(self) -> set[str]:
        return {row[0] for row in self.connection.execute("SELECT task_id FROM threads")}

    def thread_run_ids(self) -> set[str]:
        return {row[0] for row in self.connection.execute(
            "SELECT runs.id FROM runs JOIN threads ON threads.task_id = runs.task_id"
        )}

    def queue_thread_prompt(self, task_id: str, text: str, *, after_run_id: str | None = None,
                            speaker: str = "user") -> Run:
        from lavender.tasks.pi_lifecycle import pi_owner_unconfirmed

        trust = "user_typed" if speaker == "user" else "core"
        if not text.strip():
            raise ValueError("text must not be blank")
        with self.task_creation_transaction():
            task = self.get(Task, task_id)
            thread = self.thread_for_task(task_id)
            if thread is None or task.status == "cancelled":
                raise ValueError("Thread cannot accept prompts")
            if pi_owner_unconfirmed(self, task):
                raise ValueError("Pi process ownership is unconfirmed")
            runs = self.list(Run, task_id=task_id)
            if after_run_id is not None:
                if ([r.id for r in runs if r.status == "running"] != [after_run_id]
                        or any(r.status == "pending" for r in runs)):
                    raise ValueError("Cannot queue a prompt behind this Run")
                brief = self.current_brief(task_id)
                queued = self._add_in_transaction(Run(task_id=task_id, brief_id=brief.id))
                self._event(task.conversation_id, "thread.prompt_queued", {
                    "thread_id": thread["id"], "task_id": task_id, "run_id": queued.id,
                    "text": redact(text), "speaker": speaker,
                }, trust)
                return queued
            if any(run.status in {"pending", "running"} for run in runs):
                raise ValueError("This thread already has an active Run")
            if runs and runs[-1].status == "stuck" and any(
                approval.arguments.get("thread_id") == thread["id"] and approval.arguments.get("run_id") == runs[-1].id
                for approval in self.list(Approval, task_id=task_id, status="pending")
            ):
                raise ValueError("Decide the pending thread approval before prompting")
            brief = self.current_brief(task_id)
            self._close_workspace_delivery_approvals_in_transaction(task)
            if task.archived_at is not None:
                self.connection.execute("UPDATE threads SET checkpoint = NULL WHERE task_id = ?", (task.id,))
            feedback = Feedback(task_id=task_id, text=redact(text), trust=trust)
            self._insert(feedback)
            self._event(task.conversation_id, "feedback.created", feedback.model_dump(mode="json"), feedback.trust)
            opened = task.model_copy(update={"status": "open", "archived_at": None,
                                             "unarchived_at": utcnow() if task.archived_at else None})
            if opened != task:
                self._update(opened)
                self._event(task.conversation_id, "task.updated", opened.model_dump(mode="json"))
            run = self._add_in_transaction(Run(task_id=task_id, brief_id=brief.id))
            self._event(task.conversation_id, "thread.message", {
                "thread_id": thread["id"], "task_id": task_id, "run_id": run.id,
                "text": feedback.text, "speaker": speaker, "feedback_id": feedback.id,
            }, trust)
        return run

    def thread_statuses(self, thread_id: str | None = None, *, conversation_id: str | None = None) -> list[dict]:
        """Project sidebar state in one query, without reading folders or adapter checkpoints."""
        rows = self.connection.execute("""
            SELECT threads.id, threads.folder_id, threads.task_id, threads.adapter, threads.role, threads.generation,
                   tasks.goal, tasks.status, tasks.created_at, tasks.archived_at IS NOT NULL AS archived,
                   EXISTS (SELECT 1 FROM events WHERE conversation_id = tasks.conversation_id
                           AND kind = 'thread.read' AND trust IN ('core', 'user_typed')
                           AND json_extract(payload, '$.task_id') = tasks.id
                           AND json_extract(payload, '$.run_id') = latest.id) AS result_read,
                   EXISTS (SELECT 1 FROM events WHERE conversation_id = tasks.conversation_id
                           AND kind = 'pi.owner_unconfirmed' AND trust = 'core'
                           AND json_extract(payload, '$.task_id') = tasks.id) AS owner_unconfirmed,
                   EXISTS (SELECT 1 FROM runs WHERE task_id = tasks.id AND status IN ('pending', 'running')) AS active,
                   (SELECT count(*) FROM approvals WHERE task_id = tasks.id AND status = 'pending'
                    AND conversation_id = tasks.conversation_id) AS pending_approvals,
                   latest.id AS run_id, latest.status AS run_status, latest.created_at AS run_created_at
            FROM threads JOIN tasks ON tasks.id = threads.task_id
            LEFT JOIN runs AS latest ON latest.rowid = (
                SELECT rowid FROM runs WHERE task_id = tasks.id ORDER BY rowid DESC LIMIT 1
            )
            WHERE (? IS NULL OR threads.id = ?) AND (? IS NULL OR tasks.conversation_id = ?)
            ORDER BY threads.folder_id, threads.id
        """, (thread_id, thread_id, conversation_id, conversation_id))
        entries = []
        for row in rows:
            owner_unconfirmed = row["owner_unconfirmed"]
            entry = self._status_with_latest_run(row)
            archived = entry["archived"] = bool(entry["archived"])
            entry["active"] |= bool(owner_unconfirmed)
            if archived or entry["status"] == "cancelled":
                state = "idle"
            elif entry["pending_approvals"] or owner_unconfirmed:
                state = "needs_you"
            elif entry["active"]:
                state = "working"
            elif row["run_status"] in {"failed", "stuck"}:
                state = "needs_you"
            elif row["run_status"] == "delivered" and not row["result_read"]:
                state = "done_unread"
            else:
                state = "idle"
            entry.pop("result_read")
            entry.pop("owner_unconfirmed")
            entries.append({**entry, "state": state})
        return entries

    def thread_queued_inputs(self, task: Task, run_id: str) -> list[dict]:
        return [json.loads(row[0]) for row in self.connection.execute("""
            SELECT payload FROM events WHERE conversation_id = ? AND kind = 'thread.prompt_queued'
            AND trust IN ('core', 'user_typed') AND json_extract(payload, '$.task_id') = ?
            AND json_extract(payload, '$.run_id') = ? ORDER BY id
        """, (task.conversation_id, task.id, run_id))]

    @staticmethod
    def _status_with_latest_run(row: sqlite3.Row) -> dict:
        entry = dict(row)
        run_id = entry.pop("run_id")
        run_status = entry.pop("run_status")
        run_created_at = entry.pop("run_created_at")
        entry["active"] = bool(entry["active"])
        entry["latest_run"] = (
            {"id": run_id, "status": run_status, "created_at": run_created_at} if run_id is not None else None
        )
        return entry

    def thread_settings(self, thread_id: str, task: Task) -> dict:
        row = self.connection.execute("""
            SELECT payload FROM events WHERE conversation_id = ? AND kind = 'thread.settings_changed'
            AND trust IN ('core', 'user_typed') AND json_extract(payload, '$.task_id') = ?
            AND json_extract(payload, '$.thread_id') = ? ORDER BY id DESC LIMIT 1
        """, (task.conversation_id, task.id, thread_id)).fetchone()
        payload = json.loads(row[0]) if row else {}
        return {key: payload.get(key) for key in ("model", "reasoning_effort")}

    def thread_history(self, thread: dict, task: Task, *, limit: int, final_only: bool) -> list[dict]:
        rows = self.connection.execute("""
            SELECT id, kind, trust, payload, created_at,
                CASE WHEN kind = 'thread.turn_summary' THEN (
                    SELECT substr(summary, 1, 8000) FROM results WHERE task_id = :task
                    AND run_id = json_extract(events.payload, '$.run_id') ORDER BY rowid DESC LIMIT 1
                ) END AS final_text
            FROM events WHERE conversation_id = :conversation AND json_extract(payload, '$.task_id') = :task
            AND ((kind = 'thread.turn_summary' AND trust = 'untrusted')
                 OR (:final = 0 AND ((kind IN ('thread.message', 'thread.prompt_queued', 'pi.steer', 'thread.steer')
                                     AND trust IN ('core', 'user_typed'))
                                    OR (kind = 'thread.state_changed' AND trust = 'core'
                                        AND json_extract(payload, '$.reason') = 'question'))))
            AND (:final = 0 OR json_extract(payload, '$.run_id') = (
                SELECT id FROM runs WHERE task_id = :task ORDER BY rowid DESC LIMIT 1))
            ORDER BY id DESC LIMIT :limit
        """, {"conversation": task.conversation_id, "task": task.id, "final": final_only, "limit": 1 if final_only else limit})
        entries = []
        for row in rows:
            payload = json.loads(row["payload"])
            if row["kind"] == "thread.turn_summary":
                kind = "error" if payload["status"] == "failed" else "result"
                speaker, text = "adapter", row["final_text"] or payload["summary"]
            elif row["kind"] == "thread.state_changed":
                kind, speaker, text = "question", "adapter", payload.get("summary", "")
            else:
                kind, speaker, text = "message", payload.get("speaker", "user"), payload.get("text", "")
            entries.append(dict(event_id=row["id"], kind=kind, speaker=speaker, run_id=payload.get("run_id"),
                                created_at=row["created_at"], text=redact(text)[:8000]))
        return entries[::-1]

    def archive_thread(self, thread: dict, task: Task, *, trust: Trust) -> None:
        with self.task_creation_transaction():
            view = self.thread_statuses(thread["id"])[0]
            if view["active"] or view["pending_approvals"]:
                raise ValueError("Stop the thread and resolve pending approvals before archiving")
            if not view["archived"]:
                self._update_task_in_transaction(task.id, archived_at=utcnow())
                self._event(task.conversation_id, "thread.archived", {"thread_id": thread["id"], "task_id": task.id}, trust)

    def _thread_state_transition(self, thread: dict, task: Task, run: Run, previous: str, *,
                                 reason: str, summary: str = "") -> None:
        state = self.thread_statuses(thread["id"])[0]["state"]
        if state in {"needs_you", "done_unread"} and state != previous:
            self._event(task.conversation_id, "thread.state_changed", {
                "thread_id": thread["id"], "task_id": task.id, "run_id": run.id,
                "state": state, "reason": reason, "summary": redact_summary(summary),
            })

    def set_worker_paused(self, worker_id: str, *, paused: bool) -> dict:
        from lavender.automations import parse_time_trigger
        from lavender.tasks.schedule import next_fire

        with self.task_creation_transaction():
            worker = self.connection.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
            if worker is None:
                raise KeyError(worker_id)
            if worker["kind"] == "subscribe" and worker["executor"] == "rss_panel":
                watch = self.get_automation(worker["trigger_ref"])
                if not paused and watch.archived_at is not None:
                    raise ValueError("Cannot resume an archived RSS watch")
                next_at = None if paused else (
                    watch.next_fire_at if watch.enabled and watch.next_fire_at is not None
                    else next_fire(parse_time_trigger(watch.trigger), utcnow())
                )
                self.connection.execute(
                    "UPDATE automations SET enabled = ?, next_fire_at = ? WHERE id = ?",
                    (int(not paused), next_at.isoformat() if next_at else None, watch.id),
                )
            self.connection.execute("UPDATE workers SET status = ? WHERE id = ?",
                                    ("paused" if paused else "active", worker_id))
            return self.worker_statuses(worker_id=worker_id)[0]

    def worker_statuses(self, conversation_id: str | None = None, *, worker_id: str | None = None) -> list[dict]:
        """Read registration and Run state from one SQLite snapshot."""
        rows = self.connection.execute("""
            WITH registered AS (
                SELECT workers.* FROM workers JOIN tasks ON tasks.id = workers.task_id
                WHERE (? IS NULL OR tasks.conversation_id = ?) AND (? IS NULL OR workers.id = ?)
            ), run_state AS (
                SELECT runs.task_id, max(runs.rowid) AS latest_rowid,
                       max(runs.status IN ('pending', 'running')) AS active
                FROM runs JOIN registered ON registered.task_id = runs.task_id
                GROUP BY runs.task_id
            )
            SELECT registered.id, registered.task_id, registered.kind, registered.executor, registered.status,
                   registered.output_target, coalesce(run_state.active, 0) AS active,
                   latest.id AS run_id, latest.status AS run_status, latest.created_at AS run_created_at
            FROM registered LEFT JOIN run_state ON run_state.task_id = registered.task_id
            LEFT JOIN runs AS latest ON latest.rowid = run_state.latest_rowid
            ORDER BY registered.id
        """, (conversation_id, conversation_id, worker_id, worker_id))
        workers = []
        for row in rows:
            entry = self._status_with_latest_run(row)
            if conversation_id is None:
                entry.pop("task_id")  # Preserve the public Worker status contract.
            workers.append(entry)
        return workers

    def rss_panel_task_ids(self) -> set[str]:
        return {row[0] for row in self.connection.execute(
            "SELECT task_id FROM workers WHERE kind = 'subscribe' AND executor = 'rss_panel'",
        )}

    def _record_automation_setting(self, automation: Automation) -> None:
        from lavender.automations import _conversation_id, rule_snapshot

        raw_ids = automation.action.get("source_message_ids")
        source_ids, quote = self.automation_user_source(automation, raw_ids) or ([], "")
        self._event(_conversation_id(automation), "automation.configured", {
            "rule": rule_snapshot(automation), "enabled": automation.enabled,
            "source_message_ids": source_ids, "quote": quote,
        }, "core")

    def automation_user_source(self, automation: Automation, ids) -> tuple[list[str], str] | None:
        from lavender.automations import _conversation_id

        if not isinstance(ids, list) or not ids or not all(isinstance(mid, str) for mid in ids):
            return None
        try:
            verified = self.verify_user_messages(_conversation_id(automation), ids)
        except ValueError:
            return None
        return verified if verified[1].strip() else None

    def _latest_automation_setting(self, automation_id: str) -> Event | None:
        row = self.connection.execute(
            "SELECT * FROM events WHERE kind = 'automation.configured' AND trust = 'core'"
            " AND json_extract(payload, '$.rule.id') = ? ORDER BY id DESC LIMIT 1",
            (automation_id,)).fetchone()
        return None if row is None else Event.model_validate({**dict(row), "payload": json.loads(row["payload"])})

    def automation_setting(self, automation: Automation) -> Event | None:
        from lavender.automations import _conversation_id, rule_snapshot

        event = self._latest_automation_setting(automation.id)
        if (event is not None and event.conversation_id == _conversation_id(automation)
                and event.payload.get("rule") == rule_snapshot(automation)):
            return event
        return None

    def automation_mandate_source(self, automation: Automation, setting: Event | None) -> tuple[list[str], str] | None:
        if setting is None:
            return None
        source = self.automation_user_source(automation, setting.payload.get("source_message_ids"))
        return source if source and source[1] == setting.payload.get("quote") else None

    def latest_user_anchor(self, conversation_id: str) -> tuple[str, str] | None:
        row = self.connection.execute(
            "SELECT json_extract(payload, '$.message.id') AS message_id"
            " FROM events WHERE kind = 'message.received' AND trust = 'user_typed'"
            " AND conversation_id = ? ORDER BY id DESC LIMIT 1", (conversation_id,)).fetchone()
        if row is None or not row["message_id"]:
            return None
        try:
            ids, quote = self.verify_user_messages(conversation_id, [row["message_id"]])
        except ValueError:
            return None
        return (ids[0], quote) if quote.strip() else None

    def automation_block_reason(self, automation: Automation) -> str | None:
        if automation.action_kind != "router_work" or automation.archived_at is not None:
            return None
        setting = self.automation_setting(automation)
        if self.automation_mandate_source(automation, setting) is None:
            return "缺少可验证的用户设定，不能启动档案袋。可重新绑定原用户消息，或改为纯提醒。"
        return None

    def latest_automation_block(self, automation_id: str) -> Event | None:
        row = self.connection.execute(
            "SELECT * FROM events WHERE kind = 'automation.blocked' AND trust = 'core'"
            " AND json_extract(payload, '$.automation_id') = ? ORDER BY id DESC LIMIT 1",
            (automation_id,)).fetchone()
        return None if row is None else Event.model_validate(
            {**dict(row), "payload": json.loads(row["payload"])})

    def blocked_automation_due(self, rule: Automation) -> datetime | None:
        from lavender.automations import _conversation_id, automation_trigger_key, rule_snapshot

        if (rule.enabled or rule.next_fire_at is not None or rule.trigger_kind != "time"
                or not self.automation_block_reason(rule)):
            return None
        block = self.latest_automation_block(rule.id)
        setting = self._latest_automation_setting(rule.id)
        blocked_snapshot = block.payload.get("rule") if block is not None else None
        current_snapshot = rule_snapshot(rule)
        if isinstance(blocked_snapshot, dict):
            blocked_snapshot = {**blocked_snapshot,
                                "action": {key: value for key, value in blocked_snapshot.get("action", {}).items()
                                           if key != "source_message_ids"}}
        current_snapshot = {**current_snapshot,
                            "action": {key: value for key, value in current_snapshot.get("action", {}).items()
                                       if key != "source_message_ids"}}
        if (block is None or block.conversation_id != _conversation_id(rule)
                or blocked_snapshot != current_snapshot
                or (setting is not None and setting.id >= block.id)):
            return None
        raw_due = block.payload.get("due_at")
        if not isinstance(raw_due, str):
            return None
        try:
            due = datetime.fromisoformat(raw_due)
        except ValueError:
            return None
        if due.utcoffset() is None or (rule.last_fired_at is not None and due <= rule.last_fired_at):
            return None
        key = automation_trigger_key(rule, due_at=due)
        return due if block.payload.get("trigger_key") == key and not self._automation_queued(key) else None

    def _automation_queued(self, trigger_key: str) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM events WHERE kind = 'automation.queued'"
            " AND json_extract(payload, '$.trigger_key') = ?", (trigger_key,),
        ).fetchone() is not None

    def fire_time_automation(self, rule: Automation, fired_at: datetime,
                             next_at: datetime | None) -> bool:
        from lavender.automations import automation_trigger_key

        due_at = rule.next_fire_at
        if due_at is None or due_at > fired_at or rule.trigger_kind != "time":
            return False
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if self.get_automation(rule.id) != rule or not rule.enabled or rule.archived_at is not None:
                return False
            blocked_reason = self.automation_block_reason(rule)
            replayed = rule.action_kind == "router_work" and self._automation_queued(
                automation_trigger_key(rule, due_at=due_at))
            if blocked_reason:
                self._block_automation(rule, blocked_reason, due_at=due_at)
                fired = False
            else:
                fired = not replayed and (rule.action_kind == "rss_watch" or
                                          self._apply_automation_action(rule, due_at=due_at))
                if fired or replayed:
                    self.connection.execute(
                        "UPDATE automations SET last_fired_at = ?, next_fire_at = ?, enabled = ? WHERE id = ?",
                        (fired_at.isoformat() if fired else rule.last_fired_at.isoformat() if rule.last_fired_at else None,
                         next_at.isoformat() if next_at else None, int(next_at is not None), rule.id))
                    if rule.action_kind == "rss_watch" and next_at is None:
                        self._sync_rss_panel_worker(rule.model_copy(update={"enabled": False}))
        if fired or replayed or blocked_reason is not None:
            self._notify()
        return fired

    def get_automation(self, automation_id: str) -> Automation:
        row = self.connection.execute(
            "SELECT * FROM automations WHERE id = ?", (automation_id,)).fetchone()
        if row is None:
            raise KeyError(automation_id)
        return self._automation(row)

    def automations(self) -> list[Automation]:
        return [self._automation(row) for row in self.connection.execute(
            "SELECT * FROM automations ORDER BY rowid")]

    # TASK-28 D: source_events rows come from the event pipeline; the payload
    # column holds the full untrusted SourceEvent JSON.

    @staticmethod
    def _source_event_record(row: sqlite3.Row) -> SourceEventRecord:
        data = dict(row)
        data["payload"] = json.loads(data["payload"])
        data.pop("state", None)  # Internal routing state is not part of the public record.
        data.pop("rss_feed", None)
        return SourceEventRecord.model_validate(data)

    def _insert_source_event(self, event: SourceEvent, *, stage: str, verdict: str,
                             owner_task_id: str | None = None,
                             automation_id: str | None = None, rss_feed: str | None = None) -> SourceEventRecord:
        payload = event.model_dump(mode="json", exclude={"thread_key"} if event.thread_key is None else None)
        columns = "source, external_id, received_at, payload, stage, verdict, owner_task_id, automation_id"
        values = (event.source, event.external_id, event.received_at.isoformat(),
                  json.dumps(payload), stage, verdict, owner_task_id, automation_id)
        if rss_feed is not None:
            columns += ", rss_feed"
            values += (rss_feed,)
        placeholders = ", ".join("?" for _ in values)
        cursor = self.connection.execute(f"INSERT INTO source_events({columns}) VALUES ({placeholders})", values)
        return SourceEventRecord(
            id=cursor.lastrowid, source=event.source, external_id=event.external_id,
            received_at=event.received_at, payload=payload,
            stage=stage, verdict=verdict, owner_task_id=owner_task_id,
            automation_id=automation_id)

    def record_source_event(self, event: SourceEvent, *, stage: str, verdict: str,
                            owner_task_id: str | None = None,
                            automation_id: str | None = None) -> SourceEventRecord:
        with self.connection:
            record = self._insert_source_event(event, stage=stage, verdict=verdict,
                                               owner_task_id=owner_task_id,
                                               automation_id=automation_id)
        self._notify()
        return record

    def receive_source_event(self, event: SourceEvent, *,
                             rss_feed: str | None = None,
                             github_thread: str | None = None) -> tuple[SourceEventRecord, str | None]:
        """Reserve a stable delivery key before routing. No state means terminal."""
        source = event.source.strip().lower()
        if not source or not event.external_id.strip():
            raise ValueError("source and external_id must not be blank")
        if rss_feed is not None and (source != "rss" or canonical_rss_feed(rss_feed) != rss_feed):
            raise ValueError("invalid RSS connector identity")
        if github_thread is not None and (source != "github" or rss_feed is not None
                or not valid_github_thread(github_thread) or event.thread_key != github_thread
                or not event.external_id.startswith(github_thread + ":")):
            raise ValueError("invalid GitHub connector identity")
        if event.thread_key is not None and github_thread is None and (rss_feed is None or
                event.thread_key != rss_thread_key(rss_feed, event.external_id)):
            raise ValueError("thread_key does not match trusted connector metadata")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            # An unscoped historical RSS receipt could already have fired for
            # this feed. Never infer its feed or resume its legacy effects here.
            rows = self.connection.execute(
                "SELECT e.*, p.state FROM source_events e LEFT JOIN source_event_pending p"
                " ON p.source_event_id = e.id WHERE e.external_id = ?"
                " AND (e.rss_feed IS NULL OR e.rss_feed = ?) ORDER BY e.rss_feed IS NULL, e.id",
                (event.external_id, rss_feed))
            for row in rows:
                if row["source"].strip().lower() == source:
                    state = None if rss_feed is not None and row["rss_feed"] is None else row["state"]
                    return self._source_event_record(row), state
            record = self._insert_source_event(event.model_copy(update={"source": source}),
                                               stage="ignored", verdict="awaiting routing", rss_feed=rss_feed)
            self.connection.execute(
                "INSERT INTO source_event_pending(source_event_id, state) VALUES (?, 'received')",
                (record.id,))
        return record, "received"

    @contextmanager
    def claim_source_event(self, delivery_key: int) -> Iterator[bool]:
        """In-process claim only; never holds a SQLite transaction across awaits."""
        if delivery_key in self._source_event_claims:
            yield False
            return
        self._source_event_claims.add(delivery_key)
        try:
            yield True
        finally:
            self._source_event_claims.remove(delivery_key)

    def source_event_judgments(self, delivery_key: int) -> dict[str, tuple[dict | None, str]]:
        rows = self.connection.execute(
            "SELECT automation_id, approved, reason FROM source_event_judgments"
            " WHERE source_event_id = ? ORDER BY rowid", (delivery_key,))
        return {row["automation_id"]: (json.loads(row["approved"]) if row["approved"] is not None else None,
                                       row["reason"]) for row in rows}

    def advance_source_event(self, delivery_key: int, previous: str, state: str,
                             *, plan: dict | None = None,
                             judgment: tuple[str, dict | None, str] | None = None) -> None:
        with self.connection:
            changed = self.connection.execute(
                "UPDATE source_event_pending SET state = ?, plan = ?"
                " WHERE source_event_id = ? AND state = ?",
                (state, json.dumps(plan) if plan is not None else None, delivery_key, previous))
            if changed.rowcount != 1:
                raise RuntimeError("source event state changed before routing")
            if judgment is not None:
                automation_id, approved, reason = judgment
                self.connection.execute(
                    "INSERT INTO source_event_judgments(source_event_id, automation_id, approved, reason)"
                    " VALUES (?, ?, ?, ?)",
                    (delivery_key, automation_id, json.dumps(approved) if approved is not None else None, reason))

    def _block_automation(self, rule: Automation, reason: str, *, due_at: datetime | None = None,
                          source_event_id: int | None = None) -> None:
        from lavender.automations import _conversation_id, automation_trigger_key, rule_snapshot

        self._event(_conversation_id(rule), "automation.blocked", {
            "automation_id": rule.id, "rule": rule_snapshot(rule), "reason": reason,
            "trigger_key": automation_trigger_key(rule, due_at=due_at, source_event_id=source_event_id),
            "due_at": due_at.isoformat() if due_at else None, "source_event_id": source_event_id,
        })
        self.connection.execute("UPDATE automations SET enabled = 0, next_fire_at = NULL WHERE id = ?",
                                (rule.id,))

    def _apply_automation_action(self, automation: Automation, *, due_at: datetime | None = None,
                                 source_event_id: int | None = None) -> bool:
        from lavender.automations import _conversation_id, automation_trigger_key, rule_snapshot

        # Both trigger paths own the surrounding transaction and notify on commit.
        conversation_id = _conversation_id(automation)
        if automation.action_kind == "remind":
            text = automation.action["text"].strip()
            key = automation_trigger_key(automation, due_at=due_at, source_event_id=source_event_id)
            self.send_gate(
                conversation_id, f"⏰ {automation.name}：{text}", trust="core",
                source_event_ids=(source_event_id,) if source_event_id is not None else (),
                send_key=f"automation-reminder:{key}",
            )
        elif automation.action_kind == "router_work":
            setting = self.automation_setting(automation)
            if setting is None or setting.payload.get("enabled") is not True:
                return False
            key = automation_trigger_key(automation, due_at=due_at, source_event_id=source_event_id)
            if self._automation_queued(key):
                return False
            self._event(conversation_id, "automation.queued", {
                "trigger_key": key, "rule": rule_snapshot(automation),
                "setting_event_id": setting.id,
                "due_at": due_at.isoformat() if due_at else None, "source_event_id": source_event_id,
            }, "untrusted" if source_event_id is not None else "core")
        else:
            return False
        return True

    def automation_work(self, conversation_id: str) -> Event | None:
        """Return the first unsettled occurrence, without applying Router timing."""
        return next((event for event, _ in self.automation_occurrences(conversation_id, limit=1)), None)

    def automation_occurrences(self, conversation_id: str, *, limit: int = -1) -> Iterator[tuple[Event, bool]]:
        """Yield dispatchable W5o facts and whether they already have an approval path."""
        rows = self.connection.execute("""
            SELECT q.*, w.id AS waiting_event_id FROM events q
            LEFT JOIN events w ON w.conversation_id = q.conversation_id
                AND w.kind = 'automation.waiting' AND w.trust = 'core'
                AND json_extract(w.payload, '$.queued_event_id') = q.id
            LEFT JOIN approvals a ON a.id = json_extract(w.payload, '$.approval_id')
            WHERE q.conversation_id = ? AND q.kind = 'automation.queued'
            AND a.status IS NOT 'pending' AND NOT EXISTS (
                SELECT 1 FROM events f WHERE f.conversation_id = q.conversation_id
                AND f.kind = 'automation.finished' AND f.trust = 'core'
                AND json_extract(f.payload, '$.queued_event_id') = q.id
            ) ORDER BY q.id LIMIT ?
            """, (conversation_id, limit))
        for row in rows:
            values = dict(row)
            has_approval = values.pop("waiting_event_id") is not None
            values["payload"] = json.loads(values["payload"])
            yield Event.model_validate(values), has_approval

    def automation_approval(self, queued: Event) -> Approval | None:
        row = self.connection.execute(
            "SELECT json_extract(payload, '$.approval_id') FROM events"
            " WHERE conversation_id = ? AND kind = 'automation.waiting' AND trust = 'core'"
            " AND json_extract(payload, '$.queued_event_id') = ?",
            (queued.conversation_id, queued.id)).fetchone()
        return self.get(Approval, row[0]) if row else None

    def automation_approval_anchor(self, approval: Approval) -> int | None:
        row = self.connection.execute(
            "SELECT id, payload FROM events WHERE conversation_id = ? AND kind = 'approval.decided'"
            " AND trust = 'user_typed' AND json_extract(payload, '$.id') = ? ORDER BY id DESC LIMIT 1",
            (approval.conversation_id, approval.id)).fetchone()
        return row["id"] if row and approval.status == "approved" and (
            json.loads(row["payload"]) == approval.model_dump(mode="json")) else None

    def automation_approval_arguments(self, queued: Event, rule: Automation, quote: str) -> dict:
        return {"queued_event_id": queued.id, "trigger_key": queued.payload["trigger_key"],
                "goal": rule.action["prompt"], "user_setting": quote}

    def _automation_launch_source(self, queued: Event) -> tuple[Automation, Event, list[str], str] | None:
        from lavender.automations import _conversation_id, automation_trigger_key, rule_snapshot

        payload = queued.payload
        snapshot = payload.get("rule")
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("id"), str):
            return None
        try:
            rule = self.get_automation(snapshot["id"])
            raw_due = payload.get("due_at")
            due_at = datetime.fromisoformat(raw_due) if raw_due is not None else None
            source_id = payload.get("source_event_id")
            if ((due_at is not None and due_at.utcoffset() is None)
                    or (source_id is not None and (type(source_id) is not int or source_id <= 0))):
                return None
            key = automation_trigger_key(rule, due_at=due_at, source_event_id=source_id)
        except (KeyError, TypeError, ValueError):
            return None
        spent_once = (due_at is not None and rule.trigger.get("kind") == "once"
                      and rule.next_fire_at is None and rule.last_fired_at is not None
                      and rule.last_fired_at >= due_at)
        if (rule.action_kind != "router_work" or rule.archived_at is not None
                or not (rule.enabled or spent_once) or rule_snapshot(rule) != payload["rule"]
                or queued.conversation_id != _conversation_id(rule) or payload.get("trigger_key") != key
                or queued.trust != ("core" if due_at is not None else "untrusted")):
            return None
        setting = self.automation_setting(rule)
        if setting is None or setting.id != payload.get("setting_event_id") or setting.payload["enabled"] is not True:
            return None
        source = self.automation_mandate_source(rule, setting)
        if (source is None or "*" in self.revoked_scopes(queued.conversation_id)
                or self.revoked_scopes(queued.conversation_id) & {"automation", "router_work"}):
            return None
        return rule, setting, *source

    def settle_automation_work(self, queued: Event, *, launch: bool) -> bool:
        return self._settle_automation_occurrences([(queued, launch)])

    def settle_automation_batch(self, batch: Sequence[Event]) -> bool:
        # These are pre-approval facts only; every occurrence still gets its own
        # verification, approval or inbox settlement. No group-wide receipt.
        return self._settle_automation_occurrences([(queued, False) for queued in batch])

    def _settle_automation_occurrences(self, work: Sequence[tuple[Event, bool]]) -> bool:
        with self.task_creation_transaction(notify=False):
            changed = False
            for queued, launch in work:
                changed = self._settle_automation_occurrence(queued, launch=launch) or changed
        if changed:
            self._notify()
        return changed

    def _settle_automation_occurrence(self, queued: Event, *, launch: bool) -> bool:
        """Revalidate the persisted occurrence, setting and decision under the write lock."""
        from lavender.automations import AUTOMATION_APPROVAL
        from lavender.tasks.tools import automation_dossier

        conversation_id = queued.conversation_id
        row = self.connection.execute("SELECT * FROM events WHERE id = ? AND kind = 'automation.queued'",
                                      (queued.id,)).fetchone()
        if row is None or Event.model_validate({**dict(row), "payload": json.loads(row["payload"])}) != queued:
            return False
        if self.connection.execute(
            "SELECT 1 FROM events WHERE conversation_id = ? AND kind = 'automation.finished' AND trust = 'core'"
            " AND json_extract(payload, '$.queued_event_id') = ?", (conversation_id, queued.id),
        ).fetchone():
            return False
        details = {"queued_event_id": queued.id}
        trigger_key = queued.payload.get("trigger_key")
        if isinstance(trigger_key, str):
            details["trigger_key"] = trigger_key
        approval = self.automation_approval(queued)
        waiting = self.connection.execute(
            "SELECT 1 FROM events WHERE conversation_id = ? AND kind = 'automation.waiting' AND trust = 'core'"
            " AND json_extract(payload, '$.queued_event_id') = ? LIMIT 1", (conversation_id, queued.id),
        ).fetchone()
        if (approval is None and waiting is not None) or (approval is None) == launch \
                or (approval is not None and approval.status == "pending"):
            return False  # A repeated call cannot create another card or launch before the decision.
        verified = self._automation_launch_source(queued)
        if verified is None:
            # A stale or malformed occurrence says nothing about the current rule.
            self._event(conversation_id, "automation.finished", {**details, "reason": "setting unavailable"})
            self._return_external_work_to_inbox(queued)
        else:
            rule, setting, ids, quote = verified
            arguments = self.automation_approval_arguments(queued, rule, quote)
            if not launch:
                if approval is not None:
                    return False
                approval = Approval(conversation_id=conversation_id, tool_name=AUTOMATION_APPROVAL,
                                    action_tiers=[], arguments=arguments)
                self._insert(approval)
                self._event(conversation_id, "approvals.created", approval.model_dump(mode="json"), "untrusted")
                self._event(conversation_id, "automation.waiting", {**details, "approval_id": approval.id})
            else:
                anchor = self.automation_approval_anchor(approval)
                if (anchor is None or approval.conversation_id != conversation_id or approval.task_id is not None
                        or approval.tool_name != AUTOMATION_APPROVAL or approval.arguments != arguments
                        or approval.action_tiers):
                    details["reason"] = "approval was not verified"
                else:
                    task, brief, mandate, run = automation_dossier(rule, queued, ids, quote)
                    if (task.id != mandate.task_id or task.conversation_id != conversation_id
                            or task.kind != "single_step" or not task.one_shot or task.parent_task_id is not None
                            or task.goal != rule.action["prompt"].strip()
                            or brief.task_id != task.id or brief.goal != task.goal
                            or brief.context.get("source_message_ids") != ids
                            or run.task_id != task.id or run.brief_id != brief.id
                            or run.status != "pending" or mandate.source_message_ids != ids
                            or mandate.original_quote != quote or mandate.goal != quote
                            or mandate.read_paths or mandate.write_paths or mandate.proposed_write_paths
                            or mandate.account_bounds or mandate.security_level != "standard"
                            or mandate.field_trust != {
                                "original_quote": "user_typed", "goal": "user_typed",
                                "read_paths": "core", "write_paths": "core",
                                "account_bounds": "core", "security_level": "core",
                                "goal_summary": "untrusted", "proposed_write_paths": "untrusted",
                            }
                            or mandate.created_by != "user_typed"
                            or brief.permissions.tools != ["read_file", "list_dir"]
                            or brief.permissions.write_paths or brief.permissions.actions):
                        raise ValueError("Automation dossier does not match its verified read-only mandate")
                    checked_ids, checked_quote, _ = self._validate_mandate_source(
                        task, source_message_ids=mandate.source_message_ids, source_event_id=None,
                        created_by="user_typed", source_trust="user_typed", origin="user",
                        worker_origin=False, attempted_goal=mandate.goal)
                    if checked_ids != ids or checked_quote != quote:
                        raise ValueError("Automation mandate source changed before commit")
                    self._insert(task)
                    self._event(conversation_id, "tasks.created", task.model_dump(mode="json"))
                    self._insert_mandate(mandate)
                    self._event(conversation_id, "mandates.created", mandate.model_dump(mode="json"), "user_typed")
                    for item in (brief, run):
                        self._insert(item)
                        self._event(conversation_id, f"{TABLES[type(item)]}.created", item.model_dump(mode="json"))
                    if (source_id := queued.payload.get("source_event_id")) is not None:
                        source = self.connection.execute("SELECT payload FROM source_events WHERE id = ?",
                                                         (source_id,)).fetchone()
                        if source is not None:
                            event = SourceEvent.model_validate_json(source["payload"])
                            self._event(conversation_id, EXTERNAL_SOURCE_FACT, {
                                "task_id": task.id, "source_event_id": source_id,
                                **{key: getattr(event, key) for key in EXTERNAL_SOURCE_FIELDS},
                            }, "untrusted")
                    details.update(task_id=task.id, reason="authorized dossier created",
                                   setting_event_id=setting.id, approval_event_id=anchor)
                self._event(conversation_id, "automation.finished", details)
                if "task_id" not in details:
                    self._return_external_work_to_inbox(queued)
        return True

    def _return_external_work_to_inbox(self, queued: Event) -> None:
        key = queued.payload.get("source_event_id")
        snapshot = queued.payload.get("rule")
        if queued.trust != "untrusted" or type(key) is not int or not isinstance(snapshot, dict):
            return
        rule_id = snapshot.get("id")
        if isinstance(rule_id, str):
            self._external_inbox_fact(key, [rule_id])



    def allow_main_event_screening(self) -> bool:
        row = self.connection.execute(
            "SELECT payload FROM events WHERE conversation_id = 'events'"
            " AND kind = 'settings.event_screening' AND trust = 'user_typed' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row is not None and json.loads(row["payload"]).get("allow_main_model") is True

    def set_main_event_screening(self, enabled: bool) -> None:
        if enabled != self.allow_main_event_screening():
            self.append_event("events", "settings.event_screening", {"allow_main_model": enabled}, "user_typed")

    def _external_inbox_fact(self, delivery_key: int, candidates: list[str], *, deferred: bool = False) -> None:
        payload = {"source_event_id": delivery_key, "candidate_rule_ids": sorted(set(candidates))}
        if deferred:
            payload["deferred"] = True
        self._event("events", "external.inbox_pending", payload, "untrusted")

    def _resolve_deferred_inbox(self, delivery_key: int) -> None:
        permanent = self.connection.execute(
            "SELECT 1 FROM events WHERE conversation_id = 'events' AND kind = 'external.inbox_pending'"
            " AND trust = 'untrusted' AND json_extract(payload, '$.source_event_id') = ?"
            " AND json_extract(payload, '$.deferred') IS NOT 1 LIMIT 1", (delivery_key,)).fetchone()
        if permanent is None:
            self._event("events", "external.inbox_resolved", {"source_event_id": delivery_key})

    def defer_source_event_screening(self, delivery_key: int, reason: str, candidates: list[str]) -> None:
        """Keep the accepted item available for an explicit (never automatic) retry."""
        with self.connection:
            cursor = self.connection.execute(
                "UPDATE source_event_pending SET state = 'rules' WHERE source_event_id = ? AND state = 'judge_started'",
                (delivery_key,))
            if cursor.rowcount != 1:
                raise RuntimeError("source event state changed before deferral")
            self.connection.execute("UPDATE source_events SET verdict = ? WHERE id = ?", (reason, delivery_key))
            self._external_inbox_fact(delivery_key, candidates, deferred=True)
        self._notify()

    def external_inbox(self, delivery_key: int | None = None) -> list[tuple[SourceEventRecord, bool, str | None]]:
        rows = self.connection.execute("""
            WITH latest AS (
                SELECT json_extract(payload, '$.source_event_id') AS source_id, max(id) AS event_id
                FROM events WHERE conversation_id = 'events' AND kind IN ('external.inbox_pending', 'external.inbox_resolved')
                AND ((kind = 'external.inbox_pending' AND trust = 'untrusted')
                  OR (kind = 'external.inbox_resolved' AND trust = 'core'))
                GROUP BY source_id
            )
            SELECT s.*, p.state FROM latest
            JOIN events e ON e.id = latest.event_id
            JOIN source_events s ON s.id = latest.source_id
            LEFT JOIN source_event_pending p ON p.source_event_id = s.id
            WHERE e.kind = 'external.inbox_pending' AND (? IS NULL OR s.id = ?)
            ORDER BY s.received_at DESC, s.id DESC
            """, (delivery_key, delivery_key))
        return [(self._source_event_record(row), row["state"] == "rules", row["rss_feed"]) for row in rows]

    def _apply_event_rules(self, key: int, plan: dict, candidates: list[str]) -> list[str]:
        from lavender.automations import deterministic_rule

        fired_at = datetime.fromisoformat(plan["fired_at"])
        fired = []
        for snapshot in plan["approved"]:
            try:
                current = self.get_automation(snapshot["id"])
            except KeyError:
                continue
            if (not current.enabled or current.archived_at is not None
                    or current.model_dump(mode="json", exclude={"last_fired_at"}) != snapshot):
                continue  # Never apply a changed or disabled rule from an old snapshot.
            if current.action_kind == "router_work":
                setting = self.automation_setting(current)
                deterministic = deterministic_rule(current)
                settings_key = "direct_settings" if deterministic else "screened_settings"
                if (not plan.get("w5o") or setting is None or setting.payload.get("enabled") is not True
                        or setting.id != plan.get(settings_key, {}).get(current.id)
                        or (not plan.get("w5aa") and (not deterministic
                            or self.automation_mandate_source(current, setting) is None))):
                    candidates.append(current.id)
                    continue  # A legacy judge receipt cannot authorize W5o execution.
            if self._apply_automation_action(current, source_event_id=key):
                if current.last_fired_at is None or fired_at > current.last_fired_at:
                    self.connection.execute("UPDATE automations SET last_fired_at = ? WHERE id = ?",
                                            (fired_at.isoformat(), current.id))
                fired.append(current.id)
        return fired

    def start_source_event_screening(self, key: int, direct: dict) -> None:
        """Persist zero-token effects and the pre-call marker before any model wait."""
        with self.connection:
            cursor = self.connection.execute(
                "UPDATE source_event_pending SET state = 'judge_started' WHERE source_event_id = ? AND state = 'rules'",
                (key,))
            if cursor.rowcount != 1:
                raise RuntimeError("source event state changed before screening")
            fired = self._apply_event_rules(key, direct, [])
            if fired:
                self.connection.execute("UPDATE source_events SET stage = 'routed', automation_id = ? WHERE id = ?",
                                        (fired[0], key))
        if fired:
            self._notify()

    def finish_source_event(self, delivery_key: int, state: str, *, stage: str = "ignored",
                            verdict: str = "", owner_task_id: str | None = None,
                            source_fact: tuple[Task, SourceEvent] | None = None,
                            discard_plan: bool = False, inbox: bool = False) -> SourceEventRecord:
        """Consume the delivery key, apply its local actions and confirm atomically."""
        with self.connection:
            pending = self.connection.execute(
                "DELETE FROM source_event_pending WHERE source_event_id = ? AND state = ? RETURNING plan",
                (delivery_key, state)).fetchone()
            if pending is None:
                terminal = self.connection.execute(
                    "SELECT * FROM source_events e WHERE id = ? AND NOT EXISTS"
                    " (SELECT 1 FROM source_event_pending p WHERE p.source_event_id = e.id)",
                    (delivery_key,)).fetchone()
                if terminal is None:
                    raise RuntimeError("source event state changed before delivery")
                return self._source_event_record(terminal)

            if source_fact is not None:
                task, event = source_fact
                self._event(task.conversation_id, EXTERNAL_SOURCE_FACT, {
                    "task_id": task.id, "source_event_id": delivery_key,
                    **{key: getattr(event, key) for key in EXTERNAL_SOURCE_FIELDS},
                }, "untrusted")
            earlier = self.connection.execute("SELECT automation_id FROM source_events WHERE id = ?",
                                              (delivery_key,)).fetchone()[0]
            automation_id = earlier
            if earlier is not None:
                stage = "routed"
            if state == "ready" and not discard_plan:
                plan = json.loads(pending["plan"])
                candidate_ids = set(plan.get("inbox_candidates", []))
                candidates = sorted(candidate_ids)
                fired = self._apply_event_rules(delivery_key, plan, candidates)
                rejected = plan["rejections"]
                if candidates or not (fired or earlier):
                    self._external_inbox_fact(delivery_key, candidates)
                elif self.external_inbox(delivery_key):
                    self._resolve_deferred_inbox(delivery_key)
                if fired or earlier:
                    stage, automation_id = "routed", earlier or fired[0]
                    verdict = ("routed to automation(s) before screening" if earlier else
                               f"routed to {len(fired)} automation(s)")
                    if rejected:
                        verdict += f"; judge ignored {len(rejected)}: " + " | ".join(rejected)
                elif candidates:
                    verdict = plan.get("screening_reason") or "awaiting candidate screening"
                elif plan["approved"]:
                    verdict = "approved automations changed before delivery"
                elif rejected:
                    verdict = "judge ignored: " + " | ".join(rejected)
                else:
                    verdict = "no automation matched"
            elif inbox:
                self._external_inbox_fact(delivery_key, [])

            row = self.connection.execute(
                "UPDATE source_events SET stage = ?, verdict = ?, owner_task_id = ?, automation_id = ?"
                " WHERE id = ? RETURNING *",
                (stage, verdict, owner_task_id, automation_id, delivery_key)).fetchone()
            if row["rss_feed"] is not None and stage == "routed" and source_fact is not None:
                self._record_rss_panel_delivery(row["rss_feed"], delivery_key)
            record = self._source_event_record(row)
        self._notify()
        return record

    def _source_owner_task(self, task_id: str, *, now: datetime | None = None) -> Task:
        from lavender.tasks.lifecycle import stage

        task = self.get(Task, task_id)
        if (task.kind != "single_step" or task.parent_task_id is not None
                or task.status in {"cancelled", "failed"}
                or (task.archived_at is not None and task.status != "completed")
                or self.current_brief(task.id) is None or stage(self, task, now) == "cold"):
            raise ValueError("Binding target must be an available Lead dossier with a Brief")
        return task

    def set_rss_binding(self, request: RssBindingRequest, *, now: datetime | None = None) -> RssBinding:
        """Local-user management only; never called from routing or model tools."""
        feed_url = canonical_rss_feed(request.feed_url)
        item_id = request.item_id.strip() if request.item_id is not None else ""
        if (request.scope == "item" and not item_id) or (request.scope == "feed" and request.item_id is not None):
            raise ValueError("Select either an exact upstream item ID or an explicit whole feed")
        now = now or utcnow()
        task = self._source_owner_task(request.task_id, now=now)
        with self.connection:
            previous = self.connection.execute(
                "SELECT task_id, created_at FROM rss_bindings WHERE feed_url = ? AND item_id = ?",
                (feed_url, item_id)).fetchone()
            binding = RssBinding(feed_url=feed_url, scope=request.scope, item_id=item_id or None,
                                 task_id=task.id, created_at=now)
            if previous is not None and previous["task_id"] == task.id:
                return binding.model_copy(update={"created_at": datetime.fromisoformat(previous["created_at"])})
            self.connection.execute(
                "INSERT INTO rss_bindings(feed_url, item_id, task_id, created_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(feed_url, item_id) DO UPDATE SET task_id = excluded.task_id,"
                " created_at = excluded.created_at", (feed_url, item_id, task.id, now.isoformat()))
            self._event(task.conversation_id, "rss.binding_set", binding.model_dump(mode="json"), "user_typed")
        self._notify()
        return binding

    def rss_watch_automation(self, feed_url: str) -> Automation | None:
        row = self.connection.execute(
            "SELECT * FROM automations WHERE action_kind = 'rss_watch' AND json_extract(action, '$.feed_url') = ?",
            (feed_url,)).fetchone()
        return self._automation(row) if row is not None else None

    def rss_poll_state(self, feed_url: str) -> sqlite3.Row | None:
        return self.connection.execute("SELECT * FROM rss_poll_state WHERE feed_url = ?", (feed_url,)).fetchone()

    def begin_rss_poll(self, feed_url: str, now: datetime) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO rss_poll_state(feed_url, attempted_at, status) VALUES (?, ?, 'interrupted')"
                " ON CONFLICT(feed_url) DO UPDATE SET attempted_at = excluded.attempted_at, status = excluded.status",
                (feed_url, now.isoformat()))

    def finish_rss_poll(self, feed_url: str, status: str, *, baseline: set[str] | None = None,
                        validators: tuple[str | None, str | None, str | None] | None = None) -> None:
        with self.connection:
            self.connection.execute("UPDATE rss_poll_state SET status = ? WHERE feed_url = ?", (status, feed_url))
            if baseline is not None:
                self.connection.execute("UPDATE rss_poll_state SET baseline = ? WHERE feed_url = ?",
                                        (json.dumps(sorted(baseline)), feed_url))
            if validators is not None:
                self.connection.execute(
                    "UPDATE rss_poll_state SET validator_url = ?, etag = ?, last_modified = ? WHERE feed_url = ?",
                    (*validators, feed_url))

    def rss_bindings(self) -> list[RssBinding]:
        return [RssBinding(feed_url=row["feed_url"], scope="item" if row["item_id"] else "feed",
                           item_id=row["item_id"] or None, task_id=row["task_id"], created_at=row["created_at"])
                for row in self.connection.execute("SELECT * FROM rss_bindings ORDER BY feed_url, item_id")]

    def route_rss_source_event(self, delivery_key: int, *, now: datetime | None = None) -> SourceEventRecord | None:
        """Match connector identity only. No await before committing delivery."""
        row = self.connection.execute(
            "SELECT rss_feed, payload FROM source_events WHERE id = ?", (delivery_key,)).fetchone()
        if row is None or row["rss_feed"] is None:
            return self.finish_source_event(delivery_key, "received", verdict="missing trusted RSS feed identity")
        feed_url = row["rss_feed"]
        event = SourceEvent.model_validate_json(row["payload"])
        has_key = event.thread_key == rss_thread_key(feed_url, event.external_id)
        if not has_key:
            feed_binding = self.connection.execute(
                "SELECT task_id FROM rss_bindings WHERE feed_url = ? AND item_id = ''", (feed_url,)
            ).fetchone()
            if feed_binding is None:
                return self.finish_source_event(delivery_key, "received", verdict="missing verified RSS item key", inbox=True)
            binding = feed_binding
        else:
            binding = self.connection.execute(
                "SELECT task_id FROM rss_bindings WHERE feed_url = ? AND item_id IN (?, '')"
                " ORDER BY item_id DESC LIMIT 1", (feed_url, event.external_id)).fetchone()
        if binding is None:
            if self.connection.execute("SELECT 1 FROM rss_bindings WHERE feed_url = ? LIMIT 1",
                                       (feed_url,)).fetchone() is None:
                return None  # Unbound manual polling may continue through rules/judge.
            return self.finish_source_event(delivery_key, "received", verdict="no binding for RSS item", inbox=True)
        return self._deliver_to_source_owner(delivery_key, binding["task_id"], event, "RSS", now=now)

    def _deliver_to_source_owner(self, delivery_key: int, task_id: str, event: SourceEvent,
                                 label: str, *, now: datetime | None) -> SourceEventRecord:
        try:
            task = self._source_owner_task(task_id, now=now)
        except (KeyError, ValueError):
            return self.finish_source_event(delivery_key, "received",
                                            verdict=f"{label} binding target is unavailable", inbox=True)
        return self.finish_source_event(delivery_key, "received", stage="routed",
                                        verdict=f"delivered to {label} owner dossier", owner_task_id=task.id,
                                        source_fact=(task, event))

    def github_poll_state(self, participating: bool) -> GitHubPollState:
        row = self.connection.execute("SELECT state FROM github_poll_state WHERE participating = ?",
                                      (participating,)).fetchone()
        return GitHubPollState.model_validate_json(row["state"]) if row is not None else GitHubPollState()

    def save_github_poll_state(self, participating: bool, state: GitHubPollState) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO github_poll_state(participating, state) VALUES (?, ?)"
                " ON CONFLICT(participating) DO UPDATE SET state = excluded.state",
                (participating, state.model_dump_json()))

    def local_dir_poll_state(self, watch_key: str) -> LocalDirPollState:
        row = self.connection.execute("SELECT state FROM local_dir_poll_state WHERE watch_key = ?",
                                      (watch_key,)).fetchone()
        return LocalDirPollState.model_validate_json(row["state"]) if row is not None else LocalDirPollState()

    def save_local_dir_poll_state(self, watch_key: str, state: LocalDirPollState) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO local_dir_poll_state(watch_key, state) VALUES (?, ?)"
                " ON CONFLICT(watch_key) DO UPDATE SET state = excluded.state",
                (watch_key, state.model_dump_json()))

    def local_dir_watches(self, *, enabled_only: bool = False) -> list[dict]:
        rows = self.connection.execute(
            "SELECT w.*, f.root_path FROM local_dir_watches w JOIN folders f ON f.id = w.folder_id "
            "WHERE (? = 0 OR w.enabled = 1) ORDER BY w.alias", (int(enabled_only),))
        return [{**dict(row), "enabled": bool(row["enabled"])} for row in rows]

    def set_local_dir_watch(self, folder_id: str, alias: str, *, enabled: bool, interval_seconds: int) -> dict:
        self.registered_folder(folder_id)
        existing = self.connection.execute("SELECT * FROM local_dir_watches WHERE folder_id = ?", (folder_id,)).fetchone()
        conflict = self.connection.execute("SELECT 1 FROM local_dir_watches WHERE alias = ? AND folder_id <> ?",
                                            (alias, folder_id)).fetchone()
        if conflict:
            raise ValueError("Directory watch alias is already in use")
        now = utcnow().isoformat()
        identifier = existing["id"] if existing is not None else new_id()
        changed = existing is not None and (alias, interval_seconds, int(enabled)) != (
            existing["alias"], existing["interval_seconds"], existing["enabled"])
        with self.connection:
            if changed:
                self.connection.execute("DELETE FROM local_dir_poll_state WHERE watch_key = ?",
                                        (f"managed:{identifier}:{existing['generation']}",))
            self.connection.execute(
                "INSERT INTO local_dir_watches(id, folder_id, alias, interval_seconds, enabled, generation, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 0, ?, ?) ON CONFLICT(folder_id) DO UPDATE SET"
                " generation = local_dir_watches.generation + CASE WHEN local_dir_watches.alias <> excluded.alias"
                " OR local_dir_watches.interval_seconds <> excluded.interval_seconds OR local_dir_watches.enabled <> excluded.enabled"
                " THEN 1 ELSE 0 END, alias = excluded.alias, interval_seconds = excluded.interval_seconds,"
                " enabled = excluded.enabled, updated_at = excluded.updated_at",
                (identifier, folder_id, alias, interval_seconds, int(enabled), now, now))
        row = self.connection.execute(
            "SELECT w.*, f.root_path FROM local_dir_watches w JOIN folders f ON f.id = w.folder_id WHERE w.id = ?",
            (identifier,)).fetchone()
        return {**dict(row), "enabled": bool(row["enabled"])}

    def local_dir_watch_active(self, watch_id: str, generation: int) -> bool:
        row = self.connection.execute(
            "SELECT enabled FROM local_dir_watches WHERE id = ? AND generation = ?", (watch_id, generation)).fetchone()
        return row is not None and bool(row["enabled"])

    def mail_poll_state(self) -> MailPollState:
        row = self.connection.execute("SELECT state FROM mail_poll_state WHERE slot = 1").fetchone()
        return MailPollState.model_validate_json(row["state"]) if row is not None else MailPollState()

    def save_mail_poll_state(self, state: MailPollState) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO mail_poll_state(slot, state) VALUES (1, ?)"
                " ON CONFLICT(slot) DO UPDATE SET state = excluded.state",
                (state.model_dump_json(),))

    def github_bindings(self) -> list[GitHubBinding]:
        return [GitHubBinding.model_validate(dict(row)) for row in self.connection.execute(
            "SELECT * FROM github_bindings ORDER BY thread_id")]

    def set_github_binding(self, request: GitHubBindingRequest, *, now: datetime | None = None) -> GitHubBinding:
        now = now or utcnow()
        task = self._source_owner_task(request.task_id, now=now)
        binding = GitHubBinding(thread_id=request.thread_id, task_id=task.id, created_at=now)
        with self.connection:
            previous = self.connection.execute("SELECT * FROM github_bindings WHERE thread_id = ?",
                                               (binding.thread_id,)).fetchone()
            if previous is not None and previous["task_id"] == task.id:
                return GitHubBinding.model_validate(dict(previous))
            self.connection.execute(
                "INSERT INTO github_bindings(thread_id, task_id, created_at) VALUES (?, ?, ?)"
                " ON CONFLICT(thread_id) DO UPDATE SET task_id = excluded.task_id, created_at = excluded.created_at",
                (binding.thread_id, task.id, now.isoformat()))
            self._event(task.conversation_id, "github.binding_set", binding.model_dump(mode="json"), "user_typed")
        self._notify()
        return binding

    def route_github_source_event(self, delivery_key: int, event: SourceEvent, *, thread_id: str,
                                  now: datetime | None = None) -> SourceEventRecord | None:
        if event.thread_key != thread_id:
            return self.finish_source_event(delivery_key, "received", verdict="missing verified GitHub thread", inbox=True)
        row = self.connection.execute("SELECT task_id FROM github_bindings WHERE thread_id = ?", (thread_id,)).fetchone()
        if row is None:
            return None
        return self._deliver_to_source_owner(delivery_key, row["task_id"], event, "GitHub", now=now)

    # Legacy event_owners are retained for history and the rebind list only.

    @staticmethod
    def _event_owner(row: sqlite3.Row) -> EventOwner:
        return EventOwner.model_validate(dict(row))

    def register_event_owner(self, task_id: str, source: str, thread_key: str) -> EventOwner:
        if not source.strip() or not thread_key.strip():
            raise ValueError("source and thread_key must not be blank")
        owner = EventOwner(task_id=task_id, source=source, thread_key=thread_key,
                           created_at=utcnow())
        with self.connection:
            self.connection.execute(
                "INSERT INTO event_owners(task_id, source, thread_key, created_at)"
                " VALUES (?, ?, ?, ?)",
                (owner.task_id, owner.source, owner.thread_key,
                 owner.created_at.isoformat()))
        self._notify()
        return owner

    def find_event_owner(self, source: str, thread_key: str) -> EventOwner | None:
        row = self.connection.execute(
            "SELECT * FROM event_owners WHERE source = ? AND thread_key = ?",
            (source, thread_key)).fetchone()
        return self._event_owner(row) if row is not None else None

    def event_owners(self, task_id: str | None = None) -> list[EventOwner]:
        sql = "SELECT * FROM event_owners"
        params: list = []
        if task_id is not None:
            sql += " WHERE task_id = ?"
            params.append(task_id)
        sql += " ORDER BY source, thread_key"
        return [self._event_owner(row) for row in self.connection.execute(sql, params)]

    def find_source_event(self, source: str, external_id: str, *, feed_url: str | None = None) -> SourceEventRecord | None:
        row = self.connection.execute(
            "SELECT * FROM source_events e WHERE source = ? AND external_id = ? AND (? IS NULL OR rss_feed = ?)"
            " AND NOT EXISTS (SELECT 1 FROM source_event_pending p WHERE p.source_event_id = e.id)"
            " ORDER BY id LIMIT 1",
            (source, external_id, feed_url, canonical_rss_feed(feed_url) if feed_url is not None else None)).fetchone()
        return self._source_event_record(row) if row is not None else None

    def source_events(self) -> list[SourceEventRecord]:
        return [self._source_event_record(row) for row in self.connection.execute(
            "SELECT * FROM source_events e WHERE NOT EXISTS"
            " (SELECT 1 FROM source_event_pending p WHERE p.source_event_id = e.id) ORDER BY id")]

    def start_run(self, run_id: str, lease_until) -> Run:
        with self.task_creation_transaction():
            run = self.get(Run, run_id)
            if run.status != "pending":
                raise ValueError(f"Run {run.id} is not pending")
            task = self.get(Task, run.task_id)
            if self.thread_for_task(task.id) is not None:
                from lavender.tasks.pi_lifecycle import pi_owner_unconfirmed

                if (task.status == "cancelled" or pi_owner_unconfirmed(self, task)
                        or self.list(Run, task_id=task.id, status="running")):
                    raise ValueError("Thread cannot start another Run")
            started = Run.model_validate({**run.model_dump(), "status": "running", "lease_until": lease_until})
            self._update(started)
            self._event(task.conversation_id, "run.started", {"task_id": run.task_id, "run_id": run.id})
        return started

    def update_run(self, run_id: str, **changes) -> Run:
        """Update mutable run state such as usage or snapshot_ref."""
        run = self.get(Run, run_id)
        updated = Run.model_validate({**run.model_dump(), **changes})
        with self.connection:
            self._update(updated)
        self._notify()
        return updated

    def record_thread_session(self, run_id: str, session_id: str, *, fresh: bool) -> None:
        """Bind a confirmed adapter session to its active Run before approvals can use it."""
        with self.task_creation_transaction():
            run = self.get(Run, run_id)
            if run.status != "running":
                raise ValueError("Only an active Run can establish a thread session")
            changed = self.connection.execute(
                "UPDATE threads SET session_id = ?, generation = generation + 1, checkpoint = NULL"
                " WHERE task_id = ? AND (session_id IS NOT ? OR ?)",
                (session_id, run.task_id, session_id, fresh),
            ).rowcount
            if changed:
                thread = self.thread_for_task(run.task_id)
                task = self.get(Task, run.task_id)
                self._event(task.conversation_id, "thread.session_established", {
                    "task_id": task.id, "run_id": run.id, "thread_id": thread["id"],
                    "generation": thread["generation"],
                })

    def clear_missing_claude_session(self, run_id: str, session_id: str) -> None:
        """Forget only the binding that this active Run could not resume."""
        from lavender.tasks.thread_backends import CLAUDE

        with self.task_creation_transaction():
            run = self.get(Run, run_id)
            if run.status != "running":
                raise ValueError("Only an active Run can clear a missing session")
            changed = self.connection.execute(
                "UPDATE threads SET session_id = NULL, checkpoint = NULL"
                " WHERE task_id = ? AND adapter = ? AND session_id = ?",
                (run.task_id, CLAUDE, session_id),
            ).rowcount
            if not changed:
                raise ValueError("The missing session no longer belongs to this thread")
            thread = self.thread_for_task(run.task_id)
            task = self.get(Task, run.task_id)
            self._event(task.conversation_id, "thread.session_lost", {
                "task_id": task.id, "run_id": run.id, "thread_id": thread["id"],
                "generation": thread["generation"],
            })
    def clear_missing_thread_session(self, run_id: str, session_id: str, *, adapter: str) -> None:
        """Forget a Gemini binding rejected by ACP before starting a fresh session."""
        from lavender.tasks.thread_backends import GEMINI
        if adapter != GEMINI:
            raise ValueError("Unsupported missing-session adapter")
        with self.task_creation_transaction():
            run = self.get(Run, run_id)
            if run.status != "running":
                raise ValueError("Only an active Run can clear a missing session")
            changed = self.connection.execute(
                "UPDATE threads SET session_id = NULL, checkpoint = NULL"
                " WHERE task_id = ? AND adapter = ? AND session_id = ?",
                (run.task_id, adapter, session_id),
            ).rowcount
            if not changed:
                raise ValueError("The missing session no longer belongs to this thread")
            thread = self.thread_for_task(run.task_id)
            task = self.get(Task, run.task_id)
            self._event(task.conversation_id, "thread.session_lost", {
                "task_id": task.id, "run_id": run.id, "thread_id": thread["id"],
                "generation": thread["generation"],
            })

    def _live_thread_approval(self, approval: Approval, thread: dict) -> bool:
        from lavender.tasks.thread_backends import LIVE_SESSIONLESS_APPROVALS

        args = approval.arguments
        if (args.get("live_adapter") != thread["adapter"] or args.get("thread_id") != thread["id"]
                or args.get("generation") != thread["generation"]
                or (thread["adapter"] not in LIVE_SESSIONLESS_APPROVALS and not thread["session_id"])
                or not isinstance(args.get("run_id"), str)):
            return False
        try:
            run = self.get(Run, args["run_id"])
        except KeyError:
            return False
        return (run.task_id == thread["task_id"] and run.status == "running"
                and self.get(Task, run.task_id).status == "running")

    def create_live_thread_approval(self, run_id: str, report: StuckReport) -> Approval:
        from lavender.tasks.thread_backends import LIVE_SESSIONLESS_APPROVALS, LIVE_THREAD_BACKENDS
        with self.task_creation_transaction():
            run = self.get(Run, run_id)
            task = self.get(Task, run.task_id)
            thread = self.thread_for_task(task.id)
            if (run.status != "running" or task.status != "running" or thread is None
                    or thread["adapter"] not in LIVE_THREAD_BACKENDS
                    or (thread["adapter"] not in LIVE_SESSIONLESS_APPROVALS and not thread["session_id"])):
                raise ValueError("Cannot create a live approval outside its owning Run")
            previous = self.thread_statuses(thread["id"])[0]["state"]
            approval = self._forward_thread_approval(run, task, report, live_adapter=thread["adapter"])
            self._thread_state_transition(thread, task, run, previous, reason="approval")
            return approval

    def withdraw_live_thread_approval(self, run_id: str, approval_id: str) -> None:
        with self.task_creation_transaction():
            approval = self.get(Approval, approval_id)
            thread = self.thread_for_task(approval.task_id) if approval.task_id is not None else None
            if (approval.status != "pending" or approval.arguments.get("run_id") != run_id
                    or thread is None or not self._live_thread_approval(approval, thread)):
                return
            self._decide_approval_in_transaction(approval, "denied", "core", receipt={
                "approval_id": approval.id, "reason": "Adapter resolved the request before a decision",
            })

    def record_thread_submission(self, run_id: str, cursor: int, feedback_ids: list[str]) -> None:
        """Reserve inputs before a transport sends a non-idempotent turn."""
        with self.task_creation_transaction():
            run = self.get(Run, run_id)
            if run.status != "running":
                raise ValueError("Cannot submit a turn outside its active Run")
            task = self.get(Task, run.task_id)
            for feedback in self.unconsumed_feedback(task.id):
                if feedback.id in feedback_ids:
                    self._update(feedback.model_copy(update={"consumed_by_run_id": run_id}))
            self._event(task.conversation_id, "dossier.inbox_checkpoint", {
                "task_id": task.id, "run_id": run_id, "read_through": cursor,
            })

    def _forward_thread_approval(self, run: Run, task: Task, report: StuckReport, *,
                                 live_adapter: str | None = None) -> Approval:
        from lavender.redaction import redact, redact_line
        from lavender.router.security import operation_tiers, user_only

        thread = self.thread_for_task(task.id)
        if thread is None or report.need not in {"approval", "permission"}:
            raise ValueError("Invalid thread approval request")
        # Worker arguments are descriptive data. Only Core supplies the binding fields.
        arguments = json.loads(redact_line(json.dumps(report.arguments)))
        arguments.pop("user_only", None)
        arguments.pop("live_adapter", None)
        if live_adapter is not None:
            arguments["live_adapter"] = live_adapter
        arguments.update(thread_id=thread["id"], folder_id=thread["folder_id"], role=thread["role"],
                         generation=thread["generation"], run_id=run.id, need=report.need,
                         question=redact(report.question))
        name = report.tool_name or f"thread_{report.need}"
        approval = Approval(conversation_id=task.conversation_id, task_id=task.id, tool_name=name,
                            action_tiers=sorted(set(report.action_tiers) | operation_tiers(name, arguments)),
                            arguments=arguments)
        self._insert(approval)
        self._event(task.conversation_id, "approvals.created", {
            **approval.model_dump(mode="json"), "approval_id": approval.id,
            "thread_id": thread["id"], "folder_id": thread["folder_id"], "role": thread["role"],
            "generation": thread["generation"], "run_id": run.id, "question": arguments["question"],
            "user_only": user_only(approval),
        }, "untrusted")
        if live_adapter is None:
            self._update_task_in_transaction(task.id, status="waiting_user")
        return approval

    def finish_run(self, run_id: str, status: str, *, pi_checkpoint: dict | None = None,
                   inbox_cursor: int | None = None,
                   feedback_ids: tuple[str, ...] | list[str] = (),
                   outline: Approval | None = None, outline_retry: tuple[Run, str] | None = None,
                   workspace_delivery: tuple[Result, dict, list[Approval]] | None = None,
                   pi_owner_lost: bool = False, thread_steer_ids: tuple[str, ...] = (),
                   thread_approval: StuckReport | None = None,
                   thread_result: tuple[Result, dict] | None = None, failure_reason: str | None = None,
                   thread_question: str | None = None) -> Run:
        if status not in {"delivered", "stuck", "failed", "cancelled"}:
            raise ValueError(f"Invalid terminal run status {status}")
        with self.connection:
            if thread_approval is not None or status in {"delivered", "failed"}:
                # Read the terminal transition under the write lock; a replay cannot emit another summary.
                self.connection.execute("BEGIN IMMEDIATE")
            run = self.get(Run, run_id)
            thread = self.thread_for_task(run.task_id)
            previous = self.thread_statuses(thread["id"])[0]["state"] if thread is not None else None
            if thread_result is not None:
                result, _ = thread_result
                if (thread is None or status != "delivered" or workspace_delivery is not None
                        or result.task_id != run.task_id or result.run_id != run.id):
                    raise ValueError("Result does not belong to this thread Run")
            if thread is not None and status in {"delivered", "failed"} and run.status == status:
                return run
            if thread_approval is not None:
                task = self.get(Task, run.task_id)
                if status != "stuck":
                    raise ValueError("Thread approval requires a stuck Run")
                if task.status == "cancelled" or run.status == "stuck":
                    return run
            if run.status not in {"pending", "running"}:
                raise ValueError(f"Invalid run transition {run.status} -> {status}")
            finished = Run.model_validate({**run.model_dump(), "status": status, "lease_until": None})
            self._update(finished)
            if run.status == "running":
                for approval in self.list(Approval, task_id=run.task_id, status="pending"):
                    if approval.arguments.get("live_adapter") and approval.arguments.get("run_id") == run.id:
                        self._decide_approval_in_transaction(approval, "denied", "core", receipt={
                            "approval_id": approval.id, "reason": "Owning Run ended before a decision",
                        })
            if pi_owner_lost:
                task = self.get(Task, run.task_id)
                self._event(task.conversation_id, "pi.owner_unconfirmed", {"task_id": task.id, "run_id": run.id})
            if outline is not None:
                task = self.get(Task, run.task_id)
                if (status != "stuck" or outline.task_id != task.id
                        or outline.conversation_id != task.conversation_id or outline.status != "pending"
                        or task.status != "running"):
                    raise ValueError("Cannot pause this Run for outline approval")
                waiting = task.model_copy(update={"status": "waiting_user", "unarchived_at": None})
                self._update(waiting)
                self._event(task.conversation_id, "task.updated", waiting.model_dump(mode="json"))
                self._insert(outline)
                self._event(task.conversation_id, "approvals.created", outline.model_dump(mode="json"), "untrusted")
            if outline_retry is not None:
                retry, reason = outline_retry
                task = self.get(Task, run.task_id)
                if (status != "failed" or task.status != "running" or retry.task_id != task.id
                        or retry.status != "pending" or retry.retry_count != run.retry_count + 1):
                    raise ValueError("Cannot queue an outline correction for this Run")
                opened = task.model_copy(update={"status": "open"})
                self._update(opened)
                self._event(task.conversation_id, "task.updated", opened.model_dump(mode="json"))
                self._insert(retry)
                self._event(task.conversation_id, "runs.created", retry.model_dump(mode="json"))
                self._event(task.conversation_id, "worker.outline_correction_queued", {
                    "task_id": task.id, "run_id": run.id, "correction_run_id": retry.id,
                    "outline_error": reason,
                })
            if workspace_delivery is not None:
                result, result_payload, approvals = workspace_delivery
                task = self.get(Task, run.task_id)
                if (status != "delivered" or run.status != "running" or task.status != "running"
                        or not task.one_shot or result.task_id != task.id or result.run_id != run.id):
                    raise ValueError("Cannot propose workspace delivery for this Run")
                self._close_workspace_delivery_approvals_in_transaction(task)
                self._insert(result)
                self._event(task.conversation_id, "result.created", result_payload, "untrusted")
                completed = task.model_copy(update={"status": "completed", "unarchived_at": None})
                self._update(completed)
                self._event(task.conversation_id, "task.updated", completed.model_dump(mode="json"))
                for approval in approvals:
                    if (approval.tool_name != WORKSPACE_DELIVERY_TOOL or approval.task_id != task.id
                            or approval.conversation_id != task.conversation_id or approval.status != "pending"
                            or approval.arguments.get("run_id") != run.id):
                        raise ValueError("Workspace approval does not belong to this Run")
                    self._insert(approval)
                    payload = approval.model_dump(mode="json")
                    self._event(task.conversation_id, "workspace.delivery_proposed", {
                        "task_id": task.id, "run_id": run.id, "approval_id": approval.id,
                        "binding": workspace_delivery_binding(approval),
                    })
                    self._event(task.conversation_id, "approvals.created", payload, "untrusted")
            if pi_checkpoint is not None or inbox_cursor is not None:
                task = self.get(Task, run.task_id)
                for feedback in self.unconsumed_feedback(task.id):
                    if feedback.id in feedback_ids:
                        self._update(feedback.model_copy(update={"consumed_by_run_id": run.id}))
                if pi_checkpoint is not None:
                    session_saved = self.connection.execute(
                        "UPDATE threads SET checkpoint = ? WHERE task_id = ? AND session_id IS NOT NULL",
                        (json.dumps(pi_checkpoint), task.id),
                    ).rowcount
                    self._event(task.conversation_id, "pi.session_checkpoint", pi_checkpoint)
                    if (thread_approval is None and session_saved and status in {"delivered", "stuck"}
                            and task.status == "running"):
                        from lavender.tasks.pi_lifecycle import pi_owner_unconfirmed

                        # Late live steers are already durable facts; only enqueue a Run, not new feedback.
                        unacked = set(thread_steer_ids).difference(pi_checkpoint.get("steer_acks", ()))
                        follow_up = unacked and not pi_owner_lost and not pi_owner_unconfirmed(self, task)
                        if follow_up and not self.list(Run, task_id=task.id, status="pending"):
                            brief = self.current_brief(task.id)
                            self._add_in_transaction(Run(task_id=task.id, brief_id=brief.id))
                        next_status = "open" if follow_up else ("completed" if status == "delivered" else "waiting_user")
                        self._update_task_in_transaction(task.id, status=next_status)
                if inbox_cursor is not None:
                    self._event(task.conversation_id, "dossier.inbox_checkpoint", {
                        "task_id": task.id, "run_id": run.id, "read_through": inbox_cursor,
                    })
            if thread_approval is not None:
                self._forward_thread_approval(run, self.get(Task, run.task_id), thread_approval)
            if thread is not None and status in {"delivered", "failed"}:
                task = self.get(Task, run.task_id)
                text = (failure_reason or "Thread turn failed.") if status == "failed" else None
                if thread_result is not None:
                    result, payload = thread_result
                    self._insert(result)
                    self._event(task.conversation_id, "result.created", payload, "untrusted")
                    if pi_checkpoint is None and task.status not in {"completed", "cancelled"}:
                        self._update_task_in_transaction(task.id, status="completed")
                    text = result.summary
                elif status == "delivered":
                    results = self.list(Result, task_id=task.id, run_id=run.id)
                    text = results[-1].summary if results else None
                summary = redact_summary(text or "")
                if status == "delivered" or summary:
                    self._event(task.conversation_id, "thread.turn_summary", {
                        "thread_id": thread["id"], "folder_id": thread["folder_id"], "role": thread["role"],
                        "task_id": task.id, "run_id": run.id, "status": status, "source": "thread_turn",
                        "summary": summary or "Thread turn delivered.",
                    }, "untrusted")
            if thread is not None:
                task = self.get(Task, run.task_id)
                reason = "approval" if thread_approval is not None else "question" if status == "stuck" else status
                self._thread_state_transition(thread, task, run, previous, reason=reason,
                                              summary=thread_question or failure_reason or "")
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

    def save_attachment(self, attachment: Attachment) -> Attachment:
        self._require_no_transaction("save_attachment")
        touched = attachment.last_touched or attachment.created_at
        with self.connection:
            self.connection.execute(
                "INSERT INTO attachments(id, created_at, last_touched, conversation_id, filename, mime, size, sha256, storage_path)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (attachment.id, attachment.created_at.isoformat(), touched.isoformat(),
                 attachment.conversation_id, attachment.filename, attachment.mime,
                 attachment.size, attachment.sha256, attachment.storage_path),
            )
        return attachment.model_copy(update={"last_touched": touched})

    def touch_attachment(self, attachment_id: str, *, now: datetime | None = None) -> Attachment:
        self._require_no_transaction("touch_attachment")
        touched_at = (now or utcnow()).isoformat()
        with self.connection:
            cursor = self.connection.execute(
                "UPDATE attachments SET last_touched = ? WHERE id = ?",
                (touched_at, attachment_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(attachment_id)
        return self.get_attachment(attachment_id)

    def get_attachment(self, attachment_id: str) -> Attachment:
        row = self.connection.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,),
        ).fetchone()
        if row is None:
            raise KeyError(attachment_id)
        return Attachment.model_validate(dict(row))

    def attachments_root(self, workspace: str | Path | None = None) -> Path:
        if self.db_path == ":memory:":
            base = Path(workspace).resolve() if workspace is not None else Path.cwd().resolve()
        else:
            base = Path(self.db_path).resolve().parent
        return (base / "attachments").resolve()

    def _referenced_attachment_ids(self) -> set[str]:
        referenced: set[str] = set()
        for row in self.connection.execute(
            "SELECT attachments FROM messages WHERE attachments IS NOT NULL AND attachments != '[]'",
        ):
            try:
                items = json.loads(row["attachments"])
            except (TypeError, ValueError):
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
                    referenced.add(item["id"])
        return referenced

    def is_attachment_referenced(self, attachment_id: str) -> bool:
        return attachment_id in self._referenced_attachment_ids()

    def delete_attachment(self, attachment_id: str) -> Attachment:
        """Delete an unreferenced attachment row. Raises KeyError if missing, ValueError if referenced by a message."""
        self._require_no_transaction("delete_attachment")
        with self.connection:
            row = self.connection.execute(
                "SELECT * FROM attachments WHERE id = ?", (attachment_id,),
            ).fetchone()
            if row is None:
                raise KeyError(attachment_id)
            if attachment_id in self._referenced_attachment_ids():
                raise ValueError("Attachment is referenced by a message and cannot be deleted")
            self.connection.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
        return Attachment.model_validate(dict(row))

    def cleanup_orphan_attachments(
        self,
        attachments_root: Path | None = None,
        *,
        workspace: str | Path | None = None,
        max_age_hours: float = 24.0,
        now: datetime | None = None,
    ) -> int:
        root = (attachments_root or self.attachments_root(workspace)).resolve()
        cutoff = (now or utcnow()) - timedelta(hours=max_age_hours)

        referenced = self._referenced_attachment_ids()

        stale: list[tuple[str, str]] = []
        for row in self.connection.execute("SELECT id, created_at, last_touched, storage_path FROM attachments"):
            att_id = row["id"]
            if att_id in referenced:
                continue
            raw_ts = row["last_touched"] or row["created_at"]
            try:
                last_touched = datetime.fromisoformat(raw_ts)
            except (TypeError, ValueError):
                continue
            if last_touched <= cutoff:
                stale.append((att_id, row["storage_path"]))

        if stale:
            with self.connection:
                self.connection.executemany(
                    "DELETE FROM attachments WHERE id = ?",
                    [(att_id,) for att_id, _ in stale],
                )
            for att_id, storage_path in stale:
                target_dir = (root / att_id).resolve()
                if target_dir != root and target_dir.is_relative_to(root):
                    shutil.rmtree(target_dir, ignore_errors=True)
                target_file = (root / storage_path).resolve()
                if target_file != root and target_file.is_relative_to(root) and target_file.is_file():
                    target_file.unlink(missing_ok=True)

        # Also sweep any leftover .tmp-* partial upload files older than max_age_hours.
        if root.is_dir():
            cutoff_ts = cutoff.timestamp()
            for entry in root.iterdir():
                if not entry.name.startswith(".tmp-"):
                    continue
                try:
                    if entry.lstat().st_mtime <= cutoff_ts:
                        if entry.is_dir() and not entry.is_symlink():
                            shutil.rmtree(entry, ignore_errors=True)
                        else:
                            entry.unlink(missing_ok=True)
                except OSError:
                    continue

        return len(stale)

    def receive_message(self, conversation_id: str, content: str,
                        attachments: Sequence[dict[str, JsonValue]] | None = None, *,
                        local_chat: bool = False) -> tuple[Message, Event]:
        attachment_items = [dict(item) for item in (attachments or ())]
        may_confirm = local_chat and not attachment_items and content.strip() == "\u597d"
        self._require_no_transaction("receive_message")
        with self.connection:
            if may_confirm:
                # Order against proposals from other connections and bind before the Router is notified.
                self.connection.execute("BEGIN IMMEDIATE")
            message = Message(conversation_id=conversation_id, content=content, attachments=attachment_items)
            self._insert(message)
            event = self._event(conversation_id, "message.received",
                                {"message": message.model_dump(mode="json")}, "user_typed")
            if may_confirm:
                self._bind_received_approval_confirmation(message, event.id)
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
        if kind == "revoke":
            self.verify_user_messages(message.conversation_id, [message.id])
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

    def send_gate(self, conversation_id: str, text: str | None = None, message_ids: Sequence[str] = (),
                  *, decision: str = "send", reason: str | None = None, waiting_user: bool = False,
                  preserve_wait: bool = False, trust: Trust = "untrusted",
                  source_event_ids: Sequence[int] = (), send_key: str | None = None) -> Event:
        """The sole Ledger entry point for R's user-facing sends and deliberate silence."""
        if decision not in {"send", "silent"}:
            raise ValueError("send_gate decision must be send or silent")
        ids = list(dict.fromkeys(message_ids))
        sources = sorted(set(source_event_ids))
        if any(type(event_id) is not int or event_id <= 0 for event_id in sources):
            raise ValueError("send_gate source event IDs must be positive integers")
        if send_key is not None and (not isinstance(send_key, str) or not send_key.strip()):
            raise ValueError("send_gate send_key must be a non-empty string")
        if decision == "silent" and ids:
            raise ValueError("A user message cannot pass the send gate silently")
        if decision == "silent" and not (sources or send_key):
            raise ValueError("A silent send-gate decision requires a source event or send key")
        if decision == "send" and (not isinstance(text, str) or not text.strip()):
            raise ValueError("A send-gate reply must contain text")
        if waiting_user and decision != "send":
            raise ValueError("A silent send-gate decision cannot wait for the user")

        in_transaction = self.connection.in_transaction
        if in_transaction:
            event = self._send_gate_transaction(
                conversation_id, text, ids, sources, decision=decision, reason=reason,
                waiting_user=waiting_user, preserve_wait=preserve_wait, trust=trust, send_key=send_key,
            )
        else:
            with self.connection:
                event = self._send_gate_transaction(
                    conversation_id, text, ids, sources, decision=decision, reason=reason,
                    waiting_user=waiting_user, preserve_wait=preserve_wait, trust=trust, send_key=send_key,
                )
            self._notify()
        return event

    def _send_gate_transaction(self, conversation_id: str, text: str | None, message_ids: list[str],
                               source_event_ids: list[int], *, decision: str, reason: str | None,
                               waiting_user: bool, preserve_wait: bool, trust: Trust,
                               send_key: str | None) -> Event:
        prior = [event for event in self.events(conversation_id=conversation_id)
                 if event.kind in {"reply.created", "reply.suppressed"}]
        for event in reversed(prior):
            payload = event.payload
            same_key = send_key is not None and payload.get("send_key") == send_key
            same_sources = send_key is None and bool(source_event_ids) and set(source_event_ids) == set(payload.get("source_event_ids", []))
            same_messages = set(message_ids) <= set(payload.get("message_ids", []))
            if (same_key or same_sources) and same_messages:
                return event

        messages = [self.get(Message, mid) for mid in message_ids]
        if any(message.conversation_id != conversation_id for message in messages):
            raise ValueError("Reply cannot cover another conversation")
        active = [message for message in messages if message.state != "answered"]
        if messages and not active and send_key is None and not source_event_ids:
            covered = {message.covered_by for message in messages}
            if len(covered) == 1 and None not in covered:
                row = self.connection.execute("SELECT * FROM events WHERE id = ?", (next(iter(covered)),)).fetchone()
                if row is not None and row["kind"] == "reply.created":
                    return Event.model_validate({**dict(row), "payload": json.loads(row["payload"])})
            raise ValueError("The user message has already been answered")
        if decision == "silent":
            return self._event(conversation_id, "reply.suppressed", {
                "source_event_ids": source_event_ids, "reason": (reason or "not_useful")[:200],
                **({"send_key": send_key} if send_key else {}),
            }, trust)

        covered_messages = active or messages
        covered_ids = [message.id for message in covered_messages]
        payload = {"text": text, "message_ids": covered_ids, "waiting_user": waiting_user}
        if source_event_ids:
            payload["source_event_ids"] = source_event_ids
        if send_key:
            payload["send_key"] = send_key
        event = self._event(conversation_id, "reply.created", payload, trust)
        for message in covered_messages:
            state = (message.state if preserve_wait and message.state == "waiting_handle"
                     else "waiting_user" if waiting_user else "answered")
            self._message_update(message, covered_by=event.id, state=state,
                                 waiting_handle_id=message.waiting_handle_id if state == "waiting_handle" else None)
        return event

    def reply(self, conversation_id: str, text: str, message_ids: list[str],
              *, waiting_user: bool = False, preserve_wait: bool = False,
              trust: Trust = "untrusted", source_event_ids: Sequence[int] = ()) -> Event:
        """Compatibility wrapper. New production call sites use the unified send gate."""
        return self.send_gate(conversation_id, text, message_ids, waiting_user=waiting_user,
                              preserve_wait=preserve_wait, trust=trust, source_event_ids=source_event_ids)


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
        thread_tasks = self.thread_task_ids()
        return [event for event in events if event.id not in consumed and (
            event.kind in TERMINAL_EVENTS
            or (event.kind == "result.created" and event.payload.get("task_id") not in thread_tasks)
            or (event.kind == "thread.state_changed" and event.trust == "core"
                and event.payload.get("state") in {"done_unread", "needs_you"})
            or (event.kind in {"approvals.created", "approval.decided"} and event.payload.get("thread_id"))
        )]

    def pending_thread_summaries(self, conversation_id: str) -> list[Event]:
        rows = self.connection.execute("""
            SELECT * FROM events AS summary
            WHERE summary.conversation_id = ? AND summary.kind = 'thread.turn_summary'
              AND summary.trust = 'untrusted' AND NOT EXISTS (
                SELECT 1 FROM events AS review, json_each(review.payload, '$.summary_event_ids') AS reviewed
                WHERE review.conversation_id = summary.conversation_id AND review.id > summary.id
                  AND review.kind = 'thread.summary_reviewed' AND review.trust = 'core' AND reviewed.value = summary.id
              )
            ORDER BY summary.id
        """, (conversation_id,))
        return [Event.model_validate({**dict(row), "payload": json.loads(row["payload"])}) for row in rows]

    def prior_chat_instructions(self, conversation_id: str, *, limit: int = 50) -> list[Event]:
        """Bound the independent reviewer to main-chat user messages, even after epoch rollup."""
        rows = self.connection.execute(
            "SELECT * FROM events WHERE conversation_id = ? AND kind = 'message.received' AND trust = 'user_typed'"
            " ORDER BY id DESC LIMIT ?", (conversation_id, limit),
        ).fetchall()
        return [Event.model_validate({**dict(row), "payload": json.loads(row["payload"])}) for row in reversed(rows)]

    def review_thread_summaries(self, conversation_id: str, summary_ids: Sequence[int], *,
                                outcome: str, conflict: str = "", standalone: bool = False,
                                completion_ids: Sequence[int] = (), tool_results: int = 0) -> None:
        """Settle the read-only notification batch and any reply in one Ledger transaction."""
        if not summary_ids and not completion_ids:
            return
        with self.task_creation_transaction():
            if standalone and self.list(Message, conversation_id=conversation_id, state="open"):
                return  # A user turn arrived during review; let it take precedence.
            pending = {event.id for event in self.pending_thread_summaries(conversation_id)}
            ids = sorted(pending.intersection(summary_ids))
            completion_set = set(completion_ids)
            if completion_set and not completion_set <= {e.id for e in self.pending_completions(conversation_id)}:
                return
            if (not ids and not completion_set) or (conflict and len(ids) != len(summary_ids)):
                return
            receipt = {"summary_event_ids": ids, "spoke": bool(conflict), "outcome": outcome}
            source_ids = sorted(set(ids) | completion_set)
            send_event = self.send_gate(
                conversation_id, conflict or None, decision="send" if conflict else "silent",
                reason=outcome, source_event_ids=source_ids, trust="untrusted" if conflict else "core",
            )
            if conflict:
                receipt["reply_event_id"] = send_event.id
            if ids:
                self._event(conversation_id, "thread.summary_reviewed", receipt)
            if completion_set:
                self._event(conversation_id, "turn.finished", {
                    "message_ids": [], "completion_event_ids": sorted(completion_set),
                    "summary_event_ids": ids, "tool_results": tool_results,
                    "notification_outcome": outcome,
                })

    # Memory aliases (managed by the local operator, not by Router tools).

    def add_memory_alias(self, conversation_id: str, alias: str, target_kind: str, target: str) -> None:
        from lavender.memory.store import TOPIC_NAME

        alias, target = alias.strip().casefold(), target.strip()
        if not conversation_id.strip() or not alias or not target or "\0" in alias or "\0" in target:
            raise ValueError("Conversation, alias and target must be non-empty; alias and target cannot contain NUL")
        if target_kind not in ("topic", "query"):
            raise ValueError("Target kind must be topic or query")
        if target_kind == "topic" and not TOPIC_NAME.fullmatch(target):
            raise ValueError("Invalid topic name")
        with self.connection:
            cursor = self.connection.execute(
                "INSERT INTO memory_aliases(conversation_id, alias, target_kind, target) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(conversation_id, alias) DO NOTHING",
                (conversation_id, alias, target_kind, target),
            )
            if not cursor.rowcount:
                raise ValueError("Memory alias already exists in this conversation")
            self._event(conversation_id, "memory_alias.added",
                        {"alias": alias, "target_kind": target_kind, "target": target})
        self._notify()

    def remove_memory_alias(self, conversation_id: str, alias: str) -> None:
        alias = alias.strip().casefold()
        with self.connection:
            cursor = self.connection.execute(
                "DELETE FROM memory_aliases WHERE conversation_id = ? AND alias = ?", (conversation_id, alias))
            if not cursor.rowcount:
                raise ValueError("No such memory alias in this conversation")
            self._event(conversation_id, "memory_alias.removed", {"alias": alias})
        self._notify()

    def resolve_memory_alias(self, conversation_id: str, alias: str, target_kind: str) -> str | None:
        row = self.connection.execute(
            "SELECT target FROM memory_aliases WHERE conversation_id = ? AND alias = ? AND target_kind = ?",
            (conversation_id, alias.strip().casefold(), target_kind),
        ).fetchone()
        return row[0] if row is not None else None

    # Archive (raw level) and Epoch summaries (summary level).

    def search_archive(self, query: str, conversation_id: str | None = None,
                       limit: int = 10) -> list[dict]:
        query = query.strip()
        if not query:
            return []
        limit = max(1, min(int(limit), 50))
        archive, order = "archive_fts", "created_at DESC"
        if is_han_bigram(query):
            # Drive the query from the postings, then fetch the original archive rows.
            archive = "archive_bigrams CROSS JOIN archive_fts ON archive_fts.rowid = archive_bigrams.archive_rowid"
            order += ", archive_fts.rowid"  # Match the legacy LIKE scan on timestamp ties.
            where, params = "archive_bigrams.term = ?", [query]
        elif len(query) >= 3:
            # A quoted phrase is a literal for FTS5; doubled quotes escape user quotes.
            where, params = "archive_fts MATCH ?", ['"' + query.replace('"', '""') + '"']
        else:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where, params = "text LIKE ? ESCAPE '\\'", [f"%{escaped}%"]
        if conversation_id is not None:
            where += " AND conversation_id = ?"
            params.append(conversation_id)
        rows = self.connection.execute(
            f"SELECT text, conversation_id, source, ref_id, created_at FROM {archive} "
            f"WHERE {where} ORDER BY {order} LIMIT ?", [*params, limit])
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

    def hot_dossiers(self, conversation_id: str, *, now: datetime | None = None) -> list[Task]:
        """Return top-level legacy dossiers in ``conversation_id`` currently in stage ``hot``."""
        from lavender.tasks.lifecycle import bucket_events, group_by_task_id, stage

        thread_tasks = self.thread_task_ids()
        tasks = [
            task for task in self.list(Task, conversation_id=conversation_id)
            if task.id not in thread_tasks and task.parent_task_id is None
            and task.kind != "background" and task.status != "cancelled"
        ]
        if not tasks:
            return []
        current = now or utcnow()
        events = self.events(conversation_id=conversation_id)
        by_task, by_payload = bucket_events(events)
        sub_events = self.subscription_events()
        runs_by_task = group_by_task_id(self.list(Run))
        results_by_task = group_by_task_id(self.list(Result))
        feedback_by_task = group_by_task_id(self.list(Feedback, consumed_by_run_id=None))
        approvals_by_task: dict[str, list[Approval]] = {}
        for approval in self.list(Approval, conversation_id=conversation_id, status="pending"):
            if approval.task_id is not None:
                approvals_by_task.setdefault(approval.task_id, []).append(approval)
        return [
            task
            for task in tasks
            if stage(
                self,
                task,
                current,
                task_events=by_task.get(task.id, []),
                fact_events=by_payload.get(task.id, []),
                subscription_events=sub_events,
                runs=runs_by_task.get(task.id, []),
                results=results_by_task.get(task.id, []),
                pending_approvals=approvals_by_task.get(task.id, []),
                unconsumed_feedback=feedback_by_task.get(task.id, []),
            ) == "hot"
        ]
