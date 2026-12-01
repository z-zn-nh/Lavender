"""Project selected thread Ledger events into bounded private memory."""

from collections.abc import Mapping
import json
import re

from lavender.redaction import redact_summary

FILE = ".dream_thread_notes.json"
ADAPTERS = ("pi_rpc", "codex_app_server", "claude_agent_sdk")
BATCH_LIMIT = 32
RETAIN_LIMIT = 64
TEXT_LIMIT = 240
_FENCE = re.compile(r"(`{3,}|~{3,}).*?(?:\1|\Z)", re.S)
_KINDS = {
    "threads.created": "intent", "thread.prompt_queued": "intent", "feedback.created": "intent",
    "approvals.created": "pending_decision", "approval.decided": "decision", "thread.turn_summary": "result",
}


def live_threads(repo) -> set[str]:
    return {row[0] for row in repo.connection.execute(
        "SELECT id FROM threads WHERE adapter IN (?, ?, ?)", ADAPTERS)}


def _compact(value) -> str:
    return redact_summary(_FENCE.sub("[code omitted]", value), TEXT_LIMIT) if isinstance(value, str) else ""


def collect(repo, watermarks, upto: int) -> tuple[list[dict], dict[str, int]]:
    """Only the allowlisted projection leaves SQLite. No CLI session files are read."""
    saved = watermarks if isinstance(watermarks, Mapping) else {}
    live = live_threads(repo)
    if not live:
        return [], {}
    cursors = {tid: value for tid in live if type(value := saved.get(tid)) is int and 0 <= value <= upto}
    floor = min(cursors.values(), default=0) if len(cursors) == len(live) else 0
    sql = """
        WITH source AS (
            SELECT id, conversation_id, kind, trust,
                   CASE WHEN json_valid(payload) THEN payload ELSE '{}' END AS data,
                   CASE kind WHEN 'thread.turn_summary' THEN '$.summary'
                             WHEN 'approvals.created' THEN '$.tool_name'
                             WHEN 'approval.decided' THEN '$.tool_name'
                             ELSE '$.text' END AS path
            FROM events WHERE id > ? AND id <= ?
            AND kind IN ('threads.created', 'feedback.created', 'thread.prompt_queued',
                         'thread.turn_summary', 'approvals.created', 'approval.decided')
        ), candidates AS (
            SELECT s.id, s.kind, th.id AS thread_id, th.adapter,
                   CASE WHEN s.kind = 'threads.created' THEN task.goal
                        WHEN json_type(s.data, s.path) = 'text' THEN json_extract(s.data, s.path) END AS text,
                   json_extract(data, '$.status') AS status
            FROM source s
            JOIN tasks task ON task.id = json_extract(data, '$.task_id')
                           AND task.conversation_id = s.conversation_id
            JOIN threads th ON th.task_id = task.id AND th.adapter IN (?, ?, ?)
            LEFT JOIN json_each(?) w ON w.key = th.id
            WHERE s.id > coalesce(w.value, 0) AND (
                (s.kind = 'threads.created' AND s.trust = 'user_typed' AND json_extract(data, '$.id') = th.id)
                OR (s.kind IN ('feedback.created', 'thread.prompt_queued') AND s.trust = 'user_typed')
                OR (s.kind = 'thread.turn_summary' AND s.trust = 'untrusted'
                    AND json_extract(data, '$.thread_id') = th.id AND json_extract(data, '$.source') = 'thread_turn')
                OR (s.kind = 'approvals.created' AND s.trust IN ('core', 'untrusted'))
                OR (s.kind = 'approval.decided' AND s.trust IN ('core', 'user_typed'))
            )
        )
        SELECT id, kind, thread_id, adapter,
               CASE WHEN typeof(text) = 'text' AND length(text) <= 8192 THEN text END AS text,
               CASE WHEN status IN ('delivered', 'failed', 'approved', 'denied') THEN status END AS status
        FROM candidates ORDER BY id LIMIT ?
    """
    entries = []
    for row in repo.connection.execute(sql, (floor, upto, *ADAPTERS, json.dumps(cursors), BATCH_LIMIT)):
        tid = row["thread_id"]
        cursors[tid] = row["id"]
        text = _compact(row["text"])
        kind = _KINDS[row["kind"]]
        status = row["status"]
        if not text and not status:
            continue
        entry = {"thread_id": tid, "adapter": row["adapter"], "event_id": row["id"],
                 "kind": kind, "text": text}
        if status:
            entry["status"] = status
        entries.append(entry)
    return entries, cursors
