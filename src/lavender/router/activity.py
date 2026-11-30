"""Transient activity feed: what the Router is doing right now.

This is deliberately **not** the Ledger. Nothing here is written to ``core.db``:
an activity is a short-lived display object for the client. It never changes
message state, is never replayed into the model context and is dropped the moment
the core restarts. The one durable thing next to it is the existing
``worker.progress`` event, which the Router maps into the same activity shape.

Delivery: the client already keeps a WebSocket (``GET /ws``) for the Ledger, so
activities are pushed over that same connection as ``{"type": "activity", ...}``
frames. A small in-memory ring buffer (last 500) with a monotonic ``seq`` cursor
backs both ``GET /activity?after=`` and reconnects; it is never persisted.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
import time
from threading import Lock
import urllib.parse
import uuid

from pydantic import JsonValue

from lavender import constants
from lavender.models.common import utcnow
from lavender.redaction import redact

STRING_LIMIT = constants.ACTIVITY_SUMMARY_LIMIT


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "…"


def _argument(arguments: dict, name: str) -> str:
    value = arguments.get(name)
    return value if isinstance(value, str) else ""


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or url
    except ValueError:
        return url


def _argv_text(arguments: dict) -> str:
    raw = arguments.get("argv")
    parts = [part for part in raw if isinstance(part, str) and part] if isinstance(raw, list) else []
    if not parts:
        return "命令"
    program = Path(parts[0]).name
    rest = " ".join(parts[1:])
    return f"{program} {rest}".strip()


def summarize(tool: str, arguments: dict) -> str:
    """A short, human, redacted one-liner. Never carries secrets or file bodies."""
    path = _argument(arguments, "path")
    goal = _argument(arguments, "goal")
    if tool == "ws_write":
        text = f"写入 {path}"
    elif tool == "ws_edit":
        text = f"修改 {path}"
    elif tool == "ws_read":
        text = f"读取 {path}"
    elif tool == "ws_delete":
        raw = arguments.get("paths")
        first = raw[0] if isinstance(raw, list) and raw and isinstance(raw[0], str) else path
        count = len(raw) if isinstance(raw, list) else 0
        text = f"删除 {first}" + (f" 等 {count} 项" if count > 1 else "")
    elif tool == "ws_list":
        text = f"查看目录 {path or '.'}"
    elif tool == "run_command":
        text = f"运行 {_argv_text(arguments)}"
    elif tool == "web_fetch":
        text = f"抓取 {_host(_argument(arguments, 'url'))}"
    elif tool == "web_search":
        text = f"搜索 {_argument(arguments, 'query')}"
    elif tool == "search_archive":
        text = f"查记忆：{_argument(arguments, 'query')}"
    elif tool == "read_topic":
        text = f"读记忆：{_argument(arguments, 'name')}"
    elif tool in {"create_worker_task", "create_script_task", "create_multi_step_task"}:
        text = f"开任务：{goal}"
    elif tool == "run_background":
        text = f"后台：{goal}"
    elif tool == "cancel_task":
        text = "取消任务"
    elif tool == "answer_task":
        text = "回复任务"
    elif tool == "retry_task":
        text = "重试任务"
    elif tool == "give_feedback":
        text = "记录反馈"
    elif tool == "propose_soul_edit":
        text = "改性格"
    else:
        text = tool
    return clip(redact(" ".join(text.split())), STRING_LIMIT)


def _text_value(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""


def short_result(tool: str, value: JsonValue) -> str | None:
    """A compact, redacted result line for the collapsed activity row."""
    if value is None:
        return None
    if tool == "ws_write" and isinstance(value, dict):
        text = f"{value.get('path')} · {value.get('bytes')} 字节"
    elif tool == "ws_edit" and isinstance(value, dict):
        text = f"{value.get('path')} · 替换 {value.get('replaced')} 处"
    elif tool == "ws_delete" and isinstance(value, dict):
        files = value.get("files")
        text = f"删除 {len(files)} 项" if isinstance(files, list) else "已删除"
    elif tool == "run_command" and isinstance(value, dict):
        text = f"退出码 {value.get('exit_code')}" + (" · 超时" if value.get("timeout") else "")
    elif tool == "web_fetch" and isinstance(value, dict):
        text = f"{_host(_text_value(value.get('url')))} · {len(_text_value(value.get('text')))} 字符"
    elif tool == "web_search" and isinstance(value, dict):
        results = value.get("results")
        text = f"{len(results)} 条结果" if isinstance(results, list) else "搜索完成"
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(value)
    return clip(redact(" ".join(text.split())), constants.ACTIVITY_RESULT_LIMIT)


@dataclass
class Activity:
    id: str
    conversation_id: str
    tool: str
    summary: str
    message_ids: list[str]
    started_at: float


def _pieces(text: str, limit: int) -> list[str]:
    """Split text into pieces whose UTF-8 encoding stays within ``limit`` bytes."""
    pieces: list[str] = []
    current, size = "", 0
    for char in text:
        width = len(char.encode("utf-8"))
        if size + width > limit and current:
            pieces.append(current)
            current, size = char, width
        else:
            current += char
            size += width
    if current:
        pieces.append(current)
    return pieces


class ActivityBus:
    """In-memory ring buffer plus the wake-up signal used by the WebSocket."""

    def __init__(self, capacity: int | None = None) -> None:
        self._items: deque[dict] = deque(maxlen=capacity or constants.ACTIVITY_BUFFER)
        self._listeners: set[asyncio.Event] = set()
        self._seq = 0
        self._lock = Lock()

    def subscribe(self) -> asyncio.Event:
        event = asyncio.Event()
        self._listeners.add(event)
        return event

    def unsubscribe(self, event: asyncio.Event) -> None:
        self._listeners.discard(event)

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def publish(self, kind: str, payload: dict) -> dict:
        with self._lock:
            self._seq += 1
            record = {"seq": self._seq, "kind": kind, **payload, "created_at": utcnow().isoformat()}
            self._items.append(record)
        for listener in self._listeners:
            listener.set()
        return record

    def snapshot(self, after: int = 0, limit: int = 500) -> list[dict]:
        records, _ = self.snapshot_with_cursor(after)
        return records[:limit]

    def snapshot_with_cursor(self, after: int) -> tuple[list[dict], int]:
        """Return all retained records after the cursor and their snapshot's high-water mark."""
        with self._lock:
            return [record for record in self._items if record["seq"] > after], self._seq


class ActivityStream:
    """Owns the bus and the throttling state of every live activity."""

    def __init__(self, bus: ActivityBus | None = None, *, throttle: float | None = None,
                 chunk_limit: int | None = None, total_limit: int | None = None,
                 clock=time.monotonic) -> None:
        self.bus = bus if bus is not None else ActivityBus()
        self.throttle = constants.ACTIVITY_OUTPUT_THROTTLE_S if throttle is None else throttle
        self.chunk_limit = constants.ACTIVITY_OUTPUT_CHUNK if chunk_limit is None else chunk_limit
        self.total_limit = constants.ACTIVITY_OUTPUT_TOTAL if total_limit is None else total_limit
        self._clock = clock
        self._pending: dict[str, dict[str, list[str]]] = {}
        self._last_emit: dict[str, float] = {}
        self._sent: dict[str, int] = {}
        self._truncated: set[str] = set()
        self._timers: dict[str, asyncio.Task] = {}

    def start(self, *, conversation_id: str, tool: str, summary: str,
              message_ids: list[str] | None = None, arguments: dict | None = None) -> Activity:
        activity = Activity(id=uuid.uuid4().hex, conversation_id=conversation_id, tool=tool,
                            summary=summary, message_ids=list(message_ids or []),
                            started_at=self._clock())
        self._last_emit[activity.id] = activity.started_at
        self.bus.publish("activity.started", {
            "activity_id": activity.id, "conversation_id": conversation_id,
            "message_ids": list(activity.message_ids), "tool": tool, "summary": summary,
            "started_at": utcnow().isoformat(),
        })
        return activity

    def output(self, activity: Activity, stream: str, chunk: str) -> None:
        if not chunk or activity.id in self._truncated:
            return
        text = redact(chunk)
        if not text:
            return
        self._pending.setdefault(activity.id, {}).setdefault(stream, []).append(text)
        now = self._clock()
        if now - self._last_emit.get(activity.id, now) >= self.throttle:
            self._flush(activity.id, now)
        else:
            self._schedule(activity.id)

    def finish(self, activity: Activity, ok: bool, short: str | None = None) -> None:
        self._cancel_timer(activity.id)
        self._flush(activity.id, self._clock())
        self.bus.publish("activity.finished", {
            "activity_id": activity.id, "conversation_id": activity.conversation_id,
            "tool": activity.tool, "ok": bool(ok),
            "duration_ms": max(0, int((self._clock() - activity.started_at) * 1000)),
            "short_result": short,
        })
        self._pending.pop(activity.id, None)
        self._last_emit.pop(activity.id, None)
        self._sent.pop(activity.id, None)
        self._truncated.discard(activity.id)

    def flush(self) -> None:
        """Emit every buffered chunk now (used when shutting the core down)."""
        for activity_id in list(self._pending):
            self._flush(activity_id, self._clock())

    def _schedule(self, activity_id: str) -> None:
        task = self._timers.get(activity_id)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._flush(activity_id, self._clock())
            return
        delay = max(0.0, self.throttle - (self._clock() - self._last_emit.get(activity_id, 0.0)))
        self._timers[activity_id] = loop.create_task(self._delayed_flush(activity_id, delay))

    async def _delayed_flush(self, activity_id: str, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        self._timers.pop(activity_id, None)
        self._flush(activity_id, self._clock())

    def _cancel_timer(self, activity_id: str) -> None:
        task = self._timers.pop(activity_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _flush(self, activity_id: str, now: float) -> None:
        pending = self._pending.pop(activity_id, None)
        self._last_emit[activity_id] = now
        if not pending:
            return
        for stream, parts in pending.items():
            self._emit(activity_id, stream, "".join(parts))

    def _emit(self, activity_id: str, stream: str, text: str) -> None:
        if not text:
            return
        sent = self._sent.get(activity_id, 0)
        if sent >= self.total_limit:
            self._mark_truncated(activity_id)
            return
        for piece in _pieces(text, self.chunk_limit):
            size = len(piece.encode("utf-8"))
            if sent + size > self.total_limit:
                allowed = self.total_limit - sent
                if allowed > 0:
                    head = piece.encode("utf-8")[:allowed].decode("utf-8", "ignore")
                    if head:
                        self._send(activity_id, stream, head)
                        sent += len(head.encode("utf-8"))
                self._sent[activity_id] = sent
                self._mark_truncated(activity_id)
                return
            self._send(activity_id, stream, piece)
            sent += size
        self._sent[activity_id] = sent

    def _send(self, activity_id: str, stream: str, chunk: str) -> None:
        self.bus.publish("activity.output", {
            "activity_id": activity_id, "stream": stream, "chunk": chunk,
        })

    def _mark_truncated(self, activity_id: str) -> None:
        if activity_id in self._truncated:
            return
        self._truncated.add(activity_id)
        self._send(activity_id, "stdout", constants.ACTIVITY_TRUNCATED)
