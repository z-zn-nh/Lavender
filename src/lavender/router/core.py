import asyncio
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import stat
import uuid
from zoneinfo import ZoneInfo

from lavender import constants

from lavender.db import Repository
from lavender.memory import MemoryStore
from lavender.model import ChatRequest, ChatResponse, ModelClient, ToolResult
from lavender.model.budget import BudgetBlocked
from lavender.model.openai_compat import ASK_TOOL, CLASSIFY_TOOL
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused
from lavender.automations import AUTOMATION_APPROVAL
from lavender.models import Approval, Event, Handle, Message, Result, Run, Task
from lavender.models.common import utcnow
from lavender.persona import EDIT_TOOL, SoulStore
from lavender.redaction import redact, redact_summary
from lavender.tasks import Scheduler
from lavender.tasks.cooldown_actions import apply_cooldown_switch
from lavender.tasks.delegate import OUTLINE_TOOL, OUTSOURCE_TOOL, apply_outsourcing_approval, resume_outline, user_approved
from lavender.tasks.dossier import dossier_state
from lavender.tasks.tools import PI_STOP_RUN_ARG, can_wait_for_pi_stop, pi_stop_target
from lavender.tasks.workspace_delivery import WorkspaceDelivery

from .activity import Activity, ActivityStream, short_result, summarize
from .handles import HandleManager
from .plugins import LOAD_PLUGIN, PluginRegistry, RouterPlugin, load_plugin_tool
from .security import SecurityGuard, user_only
from .text import chat_text, format_router_error, plain_reply
from .tools import (
    ApprovalRequired, PermissionRevoked, SecurityDenied, Tool, ToolContext,
    TurnState, resource_key,
)
from .watchdog import Observation, TurnAborted, TurnWatchdog, fingerprint, supervise_service
from .workspace import WebTool, router_workspace as default_router_workspace, safe_workspace_path

INBOX_ONLY_EVENTS = {
    "worker.progress", "worker.usage", "worker.side_effect", "worker.report",
    "schedule.skipped", "automation.queued", "automation.waiting",
}
WATCHDOG_NOTICE = "这轮操作已停止，已经执行的操作不会撤销。我不会自动重试；请告诉我下一步怎么做。"
TASK_ACTIVITY_KINDS = {"background", "single_step", "multi_step"}
TASK_ACTIVITY_TERMINAL = {"completed", "failed", "cancelled", "waiting_user"}
APPROVAL_CONTEXT_EVENTS = {
    "approvals.created", "approval.decided", "approval.authorization_proposed",
    "approval.authorization_bound", "approval.authorization_consumed",
}
# The repository holds the full receipts; the model gets only routing/decision fields.
APPROVAL_CONTEXT_FIELDS = {
    "id", "approval_id", "thread_id", "tool_name", "action_tiers", "status", "decision", "decided_by", "user_only",
    "authorizing_message_id", "reply_event_id", "proposal_id", "resume_run_id", "expires_at",
}

# Only a prefilter: the normal classify phase still decides intent and scope.
_POSSIBLE_REVOKE = re.compile(
    r"别|不要|不再|无需|不许|不让|不准|不能|停止|停用|禁用|禁止|取消|撤销|撤回|收回|关闭|不用|"
    r"\b(?:do not|don['’]t|no longer|never|stop|cease|revoke|withdraw|disable|cancel|forbid|"
    r"disallow|turn off|opt out|no more)\b",
    re.IGNORECASE,
)

log = logging.getLogger(__name__)


class Router:
    def __init__(self, repo: Repository, model: ModelClient, tools: list[Tool] = (),
                 workspace: str | Path = ".", scheduler: Scheduler | None = None,
                 memory: MemoryStore | None = None,
                 router_workspace: str | Path | None = None, *,
                 plugins: Iterable[RouterPlugin] = ()) -> None:
        self.repo = repo
        self.model = model
        self.tools = {tool.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("Duplicate tool name")
        if LOAD_PLUGIN in self.tools:
            raise ValueError(f"Reserved Router tool: {LOAD_PLUGIN}")
        self._plugins = PluginRegistry(plugins, reserved_names=set(self.tools) | {
            LOAD_PLUGIN, ASK_TOOL, CLASSIFY_TOOL, OUTLINE_TOOL, OUTSOURCE_TOOL, EDIT_TOOL, AUTOMATION_APPROVAL,
            constants.WORKSPACE_DELIVERY_TOOL,
        })
        self._plugin_loader = load_plugin_tool(self._plugins) if self._plugins.index else None
        self.workspace = Path(workspace).resolve()
        # Persistent, confined home for the Router's own files; never under the
        # tasks directory and never touched by task cleanup.
        self.router_workspace = (Path(router_workspace).resolve() if router_workspace is not None
                                 else default_router_workspace(self.workspace))
        # Task tools refuse to run without an attached Scheduler; never invent an
        # unstarted one here, it would silently diverge from the running processes.
        self.handles = HandleManager(self)
        self._scheduler: Scheduler | None = None
        # TASK-22: policy file, trash/versions, breaker window and audit ids.
        self.security = SecurityGuard(self.workspace, self.router_workspace)
        self.workspace_delivery = WorkspaceDelivery(self)
        self.scheduler = scheduler
        # Read-only here; the store is created and versioned by the server (ensure()).
        self.memory = memory if memory is not None else MemoryStore.from_env(self.workspace)
        # The editable persona lives in the memory directory; the repo holds the default.
        self.soul = SoulStore(self.memory.root)
        self.soul.ensure()
        self.epoch_high_water_tokens = constants.EPOCH_HIGH_WATER_TOKENS
        self._classification_locks = defaultdict(asyncio.Lock)
        self._turn_lock = asyncio.Lock()
        self._preemptible: asyncio.Task | None = None
        self._preempted: asyncio.Task | None = None
        self._turns: dict[str, asyncio.Task] = {}
        self._runner: asyncio.Task | None = None
        self._closing = False
        # TASK-20: transient, in-memory live activity (never the Ledger).
        self.activity = ActivityStream()
        self._activity_cursor = 0
        self._activity_ready = False
        self._task_activities: dict[str, Activity] = {}
        self._purge_task: asyncio.Task | None = None

    @property
    def scheduler(self) -> Scheduler | None:
        return self._scheduler

    @scheduler.setter
    def scheduler(self, value: Scheduler | None) -> None:
        self._scheduler = value
        if value is not None:
            if getattr(value, "handles", None) is None:
                value.handles = self.handles
            worker_runner = getattr(value, "worker_runner", None)
            if worker_runner is not None:
                if getattr(worker_runner, "handles", None) is None:
                    worker_runner.handles = value.handles
                worker_runner.workspace_delivery = self.workspace_delivery

    def _epoch_events(self, conversation_id: str, *, selected: list[Event] | None = None) -> list[Event]:
        thread_tasks = self.repo.thread_task_ids()
        thread_runs = self.repo.thread_run_ids()
        visible = []
        for event in (self.repo.events(self.repo.epoch_start(conversation_id), conversation_id)
                      if selected is None else selected):
            payload = event.payload
            if event.kind in APPROVAL_CONTEXT_EVENTS:
                fields = {key: value for key, value in payload.items() if key in APPROVAL_CONTEXT_FIELDS}
                if "tool_name" in fields:
                    fields["tool_name"] = self._untrusted(fields["tool_name"], 80)
                if event.kind == "approvals.created":
                    fields["parameter_summary"] = self._approval_args_summary(payload.get("arguments"))
                event = event.model_copy(update={"payload": fields})
            elif event.kind == "thread.state_changed":
                if event.trust != "core" or payload.get("state") not in {"done_unread", "needs_you"}:
                    continue
                event = event.model_copy(update={"payload": {
                    "thread_id": payload.get("thread_id"), "state": payload["state"],
                    "reason": self._untrusted(payload.get("reason"), 80),
                    "summary": self._untrusted(payload.get("summary")),
                }})
            elif event.kind != "thread.turn_summary" and (
                event.kind in INBOX_ONLY_EVENTS or event.kind == "thread.summary_reviewed"
                or self._is_thread_task(payload.get("task_id"), thread_tasks)
                or self._is_thread_task(payload.get("run_id"), thread_runs)
                or (event.kind in {"tasks.created", "task.updated"} and self._is_thread_task(payload.get("id"), thread_tasks))
                or (event.kind.startswith("handle.") and isinstance(payload.get("arguments"), dict)
                    and self._is_thread_task(payload["arguments"].get("task_id"), thread_tasks))
                or (event.kind == "security.action" and payload.get("decision") == "deny")
            ):
                continue
            if event.kind in {"tasks.created", "task.updated", "results.created", "result.created",
                              "background.completed", "background.failed", "handle.queued", "handle.running"}:
                payload = dict(event.payload)
                for key in ("goal", "summary", "reason"):
                    if isinstance(payload.get(key), str):
                        payload[key] = self._untrusted(payload[key])
                if event.kind == "result.created":
                    for key in ("result", "card"):
                        item = payload.get(key)
                        if isinstance(item, dict) and isinstance(item.get("summary"), str):
                            payload[key] = {**item, "summary": self._untrusted(item["summary"])}
                if event.kind in {"handle.queued", "handle.running"}:
                    payload.pop("arguments", None)  # Active-handle previews live in the background block.
                event = event.model_copy(update={"payload": payload})
            visible.append(event)
        return visible

    @staticmethod
    def _is_thread_task(task_id, thread_tasks: set[str]) -> bool:
        return isinstance(task_id, str) and task_id in thread_tasks

    @staticmethod
    def _untrusted(value, limit: int = 200) -> str:
        return "[untrusted] " + redact_summary(value if isinstance(value, str) else "", limit)

    @classmethod
    def _approval_args_summary(cls, arguments) -> str:
        # Preview only operation/path fields. Never include bodies, argv, session IDs or credentials.
        fields = (f"{key}={arguments[key]}" for key in ("path", "source_path", "target_path", "action", "operation")
                  if isinstance(arguments, dict) and isinstance(arguments.get(key), str))
        return cls._untrusted(" | ".join(fields) or "(no displayable parameters)")

    def _memory_context(self, conversation_id: str) -> dict:
        context = {
            "soul": self.soul.text(),
            "profile": self.memory.profile(),
            "index": self.memory.index(),
            "summaries": [
                {"epoch": row["epoch"], "first_event_id": row["first_event_id"],
                 "last_event_id": row["last_event_id"], "summary": row["summary"]}
                for row in self.repo.epoch_summaries(conversation_id, constants.EPOCH_SUMMARIES_IN_CONTEXT)
            ],
        }
        notes = self.memory.thread_notes()
        if notes:
            # Keep recalled thread facts inside their registered conversation.
            ids = {row[0] for row in self.repo.connection.execute(
                "SELECT threads.id FROM threads JOIN tasks ON tasks.id = threads.task_id "
                "WHERE tasks.conversation_id = ?", (conversation_id,))}
            context["thread_notes_untrusted"] = [note for note in notes if note["thread_id"] in ids][-12:]
        return context

    def _now(self) -> datetime:
        return self.scheduler._now() if self.scheduler is not None else utcnow()

    def _desk_status(self, conversation_id: str) -> tuple[bool, list[Task]]:
        """Return (non_empty_desk, hot_dossiers) reusing W4d lifecycle staging."""
        hot_dossiers = self.repo.hot_dossiers(conversation_id, now=self._now())
        has_active_handle = any(
            handle.status in {"queued", "running"}
            for handle in self.repo.list(Handle, conversation_id=conversation_id)
        )
        has_pending_approval = bool(
            self.repo.list(Approval, conversation_id=conversation_id, status="pending")
        )
        return bool(hot_dossiers or has_active_handle or has_pending_approval), hot_dossiers

    @staticmethod
    def _compact_card_text(value: str, limit: int) -> str:
        return redact_summary(value, limit)

    def _fact_cards(self, conversation_id: str, hot_dossiers: list[Task]) -> list[dict[str, str]]:
        """Read-only projection of hot dossiers (no internal IDs, no Mandate/wake side effects)."""
        conv_events = self.repo.events(conversation_id=conversation_id)
        sub_events = self.repo.subscription_events()
        pending_approvals = self.repo.list(Approval, conversation_id=conversation_id, status="pending")
        cards: list[dict[str, str]] = []
        for task in hot_dossiers:
            results = self.repo.list(Result, task_id=task.id)
            cell = dossier_state(
                self.repo,
                task,
                events=conv_events,
                subscription_events=sub_events,
                results=results,
                pending_approvals=pending_approvals,
            )
            latest_result = (
                self._compact_card_text(results[-1].summary, constants.ACTIVITY_RESULT_LIMIT)
                if results else ""
            )
            cards.append({
                "title": self._compact_card_text(task.goal, 120),
                "dossier_state": cell.state,
                "latest_result": latest_result,
            })
        return cards

    def _v5_summary(self, conversation_id: str, tasks: list[Task], hot_ids: set[str], handles: list[Handle]) -> dict:
        approvals = self.repo.list(Approval, conversation_id=conversation_id, status="pending")
        auth_states = self.repo.pending_authorization_states(conversation_id, approvals)
        registered = self.repo.conversation_threads(conversation_id)
        threads_by_task = {row["task_id"]: row["id"] for row in registered}
        states = {row["id"]: row for row in self.repo.thread_statuses(conversation_id=conversation_id)}
        threads = []
        for row in registered:
            view = states[row["id"]]
            if view["archived"]:
                continue
            state = view["state"]
            threads.append({
                "thread_id": row["id"], "folder_id": row["folder_id"],
                "folder_name": self._untrusted(Path(row["root_path"]).name),
                "folder_path": self._untrusted(row["root_path"], 260),
                "adapter": self._untrusted(row["adapter"], 80), "role": row["role"],
                "status": state, "latest_summary": self._untrusted(row["latest_summary"]),
            })
        workers = {row["task_id"]: row for row in self.repo.worker_statuses(conversation_id)}
        background = []
        for task in tasks:
            worker = workers.get(task.id)
            if worker is None and task.id not in hot_ids and task.status not in {"open", "running", "waiting_user"}:
                continue
            results = self.repo.list(Result, task_id=task.id)
            item = {"type": "task", "task_id": task.id, "kind": task.kind, "status": task.status,
                    "goal": self._untrusted(task.goal),
                    "latest_summary": self._untrusted(results[-1].summary if results else "")}
            if worker is not None:
                item.update(type="worker", worker_id=worker["id"], kind=worker["kind"], status=worker["status"],
                            executor=self._untrusted(worker["executor"], 80), active=worker["active"])
            background.append(item)
        for handle in handles:
            if handle.status in {"queued", "running"}:
                background.append({"type": "handle", "handle_id": handle.id,
                                   "tool_name": self._untrusted(handle.tool_name, 80), "status": handle.status,
                                   "goal": self._untrusted(handle.arguments.get("goal"))})
        return {
            "threads": threads,
            "background_activity": background,
            "pending_approvals": [{
                "approval_id": approval.id, "thread_id": threads_by_task.get(approval.task_id),
                "tool_name": self._untrusted(approval.tool_name, 80), "action_tiers": approval.action_tiers,
                "user_only": (user_only(approval) if approval.task_id in threads_by_task else
                              user_only(approval, workspace=self.router_workspace, policy=self.security.policy)),
                "parameter_summary": self._approval_args_summary(approval.arguments),
                "authorization_state": auth_states.get(approval.id, "none"),
            } for approval in approvals],
        }

    def _stage_message_attachments(self, messages: list[Message]) -> list[Message]:
        att_root = self.repo.attachments_root(self.workspace)
        staged_messages: list[Message] = []
        for message in messages:
            if not message.attachments:
                staged_messages.append(message)
                continue
            updated_atts: list[dict] = []
            for att in message.attachments:
                if not isinstance(att, dict):
                    continue
                item = {
                    k: v
                    for k, v in att.items()
                    if k in {"id", "filename", "mime", "size"}
                }
                aid = item.get("id")
                if isinstance(aid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", aid):
                    try:
                        record = self.repo.get_attachment(aid)
                        src = (att_root / record.storage_path).resolve()
                        src_lstat = src.lstat() if src.exists() else None
                        if (
                            src.is_relative_to(att_root)
                            and src_lstat is not None
                            and stat.S_ISREG(src_lstat.st_mode)
                            and not stat.S_ISLNK(src_lstat.st_mode)
                        ):
                            safe_name = Path(record.filename.replace("\\", "/")).name.strip(". ") or "attachment.bin"
                            rel = f"attachments/{aid}/{safe_name}"
                            dest = safe_workspace_path(self.router_workspace, rel)
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            need_copy = True
                            if dest.is_file() and not dest.is_symlink():
                                try:
                                    if dest.stat().st_size == record.size:
                                        need_copy = False
                                except OSError:
                                    need_copy = True
                            if need_copy:
                                tmp_dest = dest.parent / f".stage-{uuid.uuid4().hex}.tmp"
                                try:
                                    with src.open("rb") as rf, tmp_dest.open("wb") as wf:
                                        shutil.copyfileobj(rf, wf, 65536)
                                    if dest.exists() and not dest.is_symlink():
                                        os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
                                    os.replace(tmp_dest, dest)
                                finally:
                                    tmp_dest.unlink(missing_ok=True)
                            os.chmod(dest, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
                            item["path"] = rel
                    except (KeyError, OSError, ValueError):
                        pass
                updated_atts.append(item)
            staged_messages.append(message.model_copy(update={"attachments": updated_atts}))
        return staged_messages

    def _request(self, conversation_id: str, phase: str, messages: list[Message],
                 results: list[ToolResult] = (), *, tools: Iterable[Tool] | None = None,
                 plugin_count: int = 0) -> ChatRequest:
        non_empty_desk, hot_dossiers = self._desk_status(conversation_id)
        hot_ids = {task.id for task in hot_dossiers}
        thread_tasks = self.repo.thread_task_ids()
        tasks = [task for task in self.repo.list(Task, conversation_id=conversation_id) if task.id not in thread_tasks]
        handles = [handle for handle in self.repo.list(Handle, conversation_id=conversation_id)
                   if not self._is_thread_task(handle.arguments.get("task_id"), thread_tasks)]
        events = self._epoch_events(conversation_id)
        # Pending summaries are not lost if rolled out of the active epoch before review.
        epoch_start = self.repo.epoch_start(conversation_id)
        if epoch_start:
            events = [event for event in self.repo.pending_thread_summaries(conversation_id) if event.id <= epoch_start] + events
        if phase == "act" and messages:
            messages = self._stage_message_attachments(messages)
        context: dict = {
            "memory": self._memory_context(conversation_id),
            "tasks": [{"task_id": task.id, "goal": redact_summary(task.goal), "status": task.status}
                      for task in tasks if task.status not in {"completed", "cancelled"} or task.id in hot_ids],
            "v5_summary": self._v5_summary(conversation_id, tasks, hot_ids, handles),
            "created_tasks": self._created_tasks(conversation_id, results),
            "clock": {
                "local_time": self._now().astimezone(ZoneInfo(constants.DREAM_TIMEZONE)).isoformat(timespec="seconds"),
                "timezone": constants.DREAM_TIMEZONE,
            },
        }
        if non_empty_desk and hot_dossiers:
            context["fact_cards"] = self._fact_cards(conversation_id, hot_dossiers)
        if phase == "act" and self._plugins.index:
            context["router_plugin_index"] = list(self._plugins.index)
            context["router_plugin_tool_count"] = plugin_count
        if messages and self._turns and asyncio.current_task() in self._turns.values():
            context["foreground_chat"] = True
        return ChatRequest(
            phase=phase, conversation_id=conversation_id, messages=messages,
            handles=handles, events=events,
            tools=[tool.describe() for tool in (self.tools.values() if tools is None else tools)],
            tool_results=list(results), revoked_scopes=sorted(self.repo.revoked_scopes(conversation_id)),
            context=context,
        )

    def _created_tasks(self, conversation_id: str, results: list[ToolResult]) -> list[dict]:
        states = []
        for result in results:
            if (result.error or result.name not in {
                    "create_worker_task", "create_script_task", "create_multi_step_task"}
                    or not isinstance(result.value, dict) or not result.value.get("task_id")):
                continue
            task = self.repo.get(Task, result.value["task_id"])
            if task.conversation_id == conversation_id:
                runs = self.repo.list(Run, task_id=task.id)
                states.append({"task_id": task.id, "status": task.status,
                               "run_id": runs[-1].id if runs else None,
                               "run_status": runs[-1].status if runs else None})
        return states

    def _task_status_updates(self, request: ChatRequest, results: list[ToolResult]) -> str:
        previous = {item["task_id"]: item["status"] for item in request.context["created_tasks"]}
        labels = {"completed": "已经做完了", "failed": "没能做完",
                  "cancelled": "已经取消了", "waiting_user": "需要你来确认下一步"}
        multiple = len(previous) > 1
        return "\n".join(
            f"刚看了下，{'第' + str(index) + '个任务' if multiple else '这个任务'}{labels[item['status']]}。"
            for index, item in enumerate(self._created_tasks(request.conversation_id, results), 1)
            if item["task_id"] in previous and item["status"] in labels
            and item["status"] != previous[item["task_id"]]
        )

    def _user_text(self, conversation_id: str) -> str:
        messages = self.repo.list(Message, conversation_id=conversation_id)
        return messages[-1].content if messages else ""

    def _say(self, conversation_id: str, chinese: str, english: str) -> str:
        return chat_text(self._user_text(conversation_id), chinese, english)

    @staticmethod
    def _tokens(events: list) -> int:
        chars = sum(len(json.dumps(event.payload, ensure_ascii=False)) for event in events)
        return math.ceil(chars / constants.CHARS_PER_TOKEN)

    async def maybe_roll_epoch(self, conversation_id: str) -> bool:
        """End-of-turn check: summarize the oldest part of the Epoch past the high water mark."""
        events = self._epoch_events(conversation_id)
        if len(events) < 2 or self._tokens(events) <= self.epoch_high_water_tokens:
            return False
        batch = events[:max(1, math.ceil(len(events) * constants.EPOCH_SUMMARIZE_FRACTION))]
        request = ChatRequest(phase="summarize", conversation_id=conversation_id, messages=[],
                              events=batch, context={"memory": self._memory_context(conversation_id)})
        try:
            response = await self._read_only_chat(request)
            summary = (response.text or "").strip()
            if not summary:
                raise ValueError("Model returned an empty summary")
            self.repo.add_epoch_summary(conversation_id, batch[0].id, batch[-1].id, summary)
        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
            details = exc.details() if isinstance(exc, BudgetBlocked) else {"code": exc.code}
            self.repo.append_event(conversation_id, "epoch.deferred", details)
            return False
        except Exception as exc:
            self.repo.append_event(conversation_id, "epoch.failed",
                                   {"reason": str(exc), "first_event_id": batch[0].id,
                                    "last_event_id": batch[-1].id})
            return False
        return True

    def _clip_output(self, value, turn: TurnState):
        """Truncate a tool result before it enters context; keep the full text on disk."""
        text = json.dumps(value, ensure_ascii=False)
        size = len(text)
        turn.output_chars += size
        over_turn = turn.output_exhausted or turn.output_chars > constants.ROUTER_TURN_OUTPUT_LIMIT
        turn.output_exhausted = turn.output_chars >= constants.ROUTER_TURN_OUTPUT_LIMIT
        if size <= constants.ROUTER_TOOL_OUTPUT_LIMIT and not over_turn:
            return value
        folder = self.workspace / ".lavender" / "tool-outputs"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{uuid.uuid4().hex}.json"
        path.write_text(text, encoding="utf-8")
        if over_turn:
            return {"truncated": True, "full": str(path)}
        clipped = (text[:constants.TOOL_OUTPUT_HEAD] + f"…[truncated, full: {path}]…"
                   + text[-constants.TOOL_OUTPUT_TAIL:])
        return clipped

    def _tool_output(self, value, context: ToolContext):
        # The read already happened, even if serialization or spill-to-disk fails.
        if context.tool.read_path_arg and self._outside(context.arguments[context.tool.read_path_arg]):
            context.turn.read_outside_workspace = True
        return self._clip_output(value, context.turn)

    async def _chat(self, request: ChatRequest) -> ChatResponse:
        response = await self.model.chat(request)
        receipt = response.usage.model_dump(mode="json")
        if response.request_id is not None:
            receipt["request_id"] = response.request_id
        self.repo.append_event(request.conversation_id, "model.usage", receipt, "untrusted")
        return response

    async def _read_only_chat(self, request: ChatRequest) -> ChatResponse:
        task = asyncio.current_task()
        if task not in self._turns.values():
            return await self._chat(request)
        self._preemptible = task
        try:
            response = await self._chat(request)
            if self._preempted is task:
                raise asyncio.CancelledError
            return response
        finally:
            self._preemptible = None

    def _clarify_hot_dossiers_text(self, conversation_id: str, hot_candidates: list[Task]) -> str:
        titles: list[str] = []
        for task in hot_candidates:
            title = self._compact_card_text(task.goal, 120)
            if title:
                titles.append(title)
        listed = "\n".join(f"({index}) {title}" for index, title in enumerate(titles, 1))
        chinese = f"你想改的是哪件事？\n{listed}" if listed else "你想改的是哪件事？"
        english = (f"Which piece of work would you like to change?\n{listed}"
                   if listed else "Which piece of work would you like to change?")
        return self._say(conversation_id, chinese, english)

    def _forwarded_correction_ids(self, conversation_id: str, messages: list[Message]) -> set[str]:
        present = {message.id: message for message in messages}
        forwarded: set[str] = set()
        for event in self.repo.events(conversation_id=conversation_id):
            if event.trust != "core" or event.kind != "correction.forwarded":
                continue
            original_id = event.payload.get("message_id")
            answer_id = event.payload.get("answer_message_id")
            if (isinstance(original_id, str) and isinstance(answer_id, str)
                    and original_id in present and answer_id in present):
                original = present[original_id]
                if (original.state == "waiting_user" and original.classification == "correction"
                        and original.target_handle_id is None):
                    forwarded.add(original_id)
        return forwarded

    def _routed_correction_targets(self, conversation_id: str, messages: list[Message]) -> dict[str, str]:
        present = {message.id for message in messages}
        thread_tasks = self.repo.thread_task_ids()
        routed: dict[str, str] = {}
        for event in self.repo.events(conversation_id=conversation_id):
            if event.trust != "core" or event.kind != "correction.routed":
                continue
            message_id = event.payload.get("message_id")
            task_id = event.payload.get("task_id")
            if (isinstance(message_id, str) and isinstance(task_id, str)
                    and message_id in present and task_id not in thread_tasks):
                routed[message_id] = task_id
        return routed

    def _user_message(self, message: Message) -> bool:
        try:
            self.repo.verify_user_messages(message.conversation_id, [message.id])
        except ValueError:
            return False
        return True

    def _unclassified(self, conversation_id: str) -> list[Message]:
        unread = self.repo.list(Message, conversation_id=conversation_id, classification=None)
        if any(m.state == "waiting_user" for m in unread):
            paused_by = self._watchdog_reply_ids(conversation_id)
            return [m for m in unread if m.covered_by not in paused_by]
        return unread

    async def classify_unread(self, conversation_id: str) -> None:
        async with self._classification_locks[conversation_id]:
            while True:
                unread = self._unclassified(conversation_id)
                if not unread:
                    return
                response = await self._chat(self._request(conversation_id, "classify", unread))
                classifications = {item.message_id: item for item in response.classifications}
                if (set(classifications) != {message.id for message in unread}
                        or len(classifications) != len(response.classifications)):
                    raise ValueError("Model must classify every unread message exactly once")
                thread_tasks = self.repo.thread_task_ids()
                active = [handle for handle in self.repo.list(Handle, conversation_id=conversation_id)
                          if handle.status in {"queued", "running"} and handle.arguments.get("task_id") not in thread_tasks]
                hot_candidates = self.repo.hot_dossiers(conversation_id, now=self._now())
                hot_ids = {task.id for task in hot_candidates}
                unbound_active = [
                    handle for handle in active
                    if handle.arguments.get("task_id") not in hot_ids
                ]
                already_forwarded = {
                    event.payload.get("message_id")
                    for event in self.repo.events(conversation_id=conversation_id)
                    if event.trust == "core"
                    and event.kind == "correction.forwarded"
                    and isinstance(event.payload.get("message_id"), str)
                }
                seen_forward_ids: set[str] = set()
                # Validate the entire batch before applying any decision.
                decisions = []
                for message in unread:
                    item = classifications[message.id]
                    kind = "correction" if item.kind == "ambiguous" else item.kind
                    if kind == "revoke" and not self._user_message(message):
                        decisions.append((message, item, "question", None, "fallback_question"))
                        continue
                    if item.cancel_task_ids:
                        if kind not in {"new_work", "question"} or any(
                                self._approval_task({"task_id": tid}, conversation_id) is None
                                for tid in item.cancel_task_ids):
                            raise ValueError("Cancellation requests must name Tasks in this conversation on an actionable message")
                    if item.forward_message_id is not None:
                        if item.forward_message_id in seen_forward_ids or item.forward_message_id in already_forwarded:
                            raise ValueError("forward_message_id has already been forwarded")
                        original = self.repo.get(Message, item.forward_message_id)
                        if (kind not in {"correction", "new_work", "question"}
                                or original.conversation_id != conversation_id
                                or original.state != "waiting_user" or original.classification != "correction"
                                or original.target_handle_id is not None):
                            raise ValueError("forward_message_id must name a pending ambiguous correction")
                        seen_forward_ids.add(item.forward_message_id)
                    target = None
                    route_mode = kind
                    if kind == "correction":
                        if item.target_handle_id:
                            target = next((handle.id for handle in active if handle.id == item.target_handle_id), None)
                            if target is not None:
                                route_mode = "handle_correction"
                            else:
                                route_mode = "ask_handle"
                        elif (
                            (len(unbound_active) == 1 and not hot_candidates)
                            or (
                                len(active) == 1
                                and len(hot_candidates) == 1
                                and active[0].arguments.get("task_id") == hot_candidates[0].id
                            )
                        ):
                            target = active[0].id
                            route_mode = "handle_correction"
                        elif item.forward_message_id is not None and len(active) < 2:
                            route_mode = "forward_to_act"
                        elif len(hot_candidates) >= 2:
                            route_mode = "clarify_dossier"
                        elif len(unbound_active) + len(hot_candidates) >= 2:
                            route_mode = "ask_handle"
                        elif len(active) >= 2:
                            route_mode = "ask_handle"
                        elif len(hot_candidates) == 1:
                            route_mode = "silent_dossier"
                        else:
                            route_mode = "fallback_question"
                    elif item.forward_message_id is not None:
                        if len(active) >= 2 and not hot_candidates:
                            route_mode = "ask_handle"
                        else:
                            route_mode = "forward_to_act"
                    decisions.append((message, item, kind, target, route_mode))
                # Apply revokes before correction acknowledgments or any tool action.
                for message, item, kind, target, route_mode in decisions:
                    if route_mode == "revoke":
                        self.repo.classify(message.id, kind, revoke_scope=self._revoke_scope(item.revoke_scope))
                clarify_dossier_ids: list[str] = []
                ask_handle_ids: list[str] = []
                for message, item, kind, target, route_mode in decisions:
                    if route_mode == "revoke":
                        self.repo.reply(conversation_id, self._say(conversation_id, "好，你不允许的操作我会停下。", "Got it, I’ll stop the actions you no longer allow."),
                                        [message.id], trust="core")
                    elif route_mode == "handle_correction":
                        self.repo.classify(message.id, "correction",
                                           target_handle_id=None if item.forward_message_id else target)
                        if item.forward_message_id:
                            original = self.repo.get(Message, item.forward_message_id)
                            self.repo.append_event(conversation_id, "handle.correction",
                                                   {"handle_id": target, "message_id": original.id,
                                                    "content": original.content}, "user_typed")
                            self.repo.reply(conversation_id, self._say(conversation_id, "好，接下来按你刚说的改。", "Got it, I’ll use your correction from here."),
                                            [message.id, original.id], trust="core")
                        else:
                            self.repo.reply(conversation_id, self._say(conversation_id, "好，接下来按你刚说的改。", "Got it, I’ll use your correction from here."),
                                            [message.id], trust="core")
                    elif route_mode == "forward_to_act":
                        classified_kind = "new_work" if kind == "correction" else kind
                        self.repo.classify(message.id, classified_kind, target_handle_id=None)
                        if item.cancel_task_ids:
                            self.repo.append_event(conversation_id, "task.cancel_requested", {
                                "message_id": message.id, "task_ids": list(dict.fromkeys(item.cancel_task_ids)),
                            }, "untrusted")
                        original = self.repo.get(Message, item.forward_message_id)
                        self.repo.append_event(conversation_id, "correction.forwarded",
                                               {"message_id": original.id, "answer_message_id": message.id}, "core")
                    elif route_mode == "clarify_dossier":
                        self.repo.classify(message.id, "correction", target_handle_id=None)
                        clarify_dossier_ids.append(message.id)
                    elif route_mode == "ask_handle":
                        self.repo.classify(message.id, "correction", target_handle_id=None)
                        ask_handle_ids.append(message.id)
                    elif route_mode == "silent_dossier":
                        self.repo.classify(message.id, "new_work", target_handle_id=None)
                        self.repo.append_event(
                            conversation_id,
                            "correction.routed",
                            {"message_id": message.id, "task_id": hot_candidates[0].id},
                            "core",
                        )
                    elif route_mode == "fallback_question":
                        self.repo.classify(message.id, "question", target_handle_id=None)
                    else:
                        self.repo.classify(message.id, kind, target_handle_id=None)
                        if item.cancel_task_ids:
                            self.repo.append_event(conversation_id, "task.cancel_requested", {
                                "message_id": message.id, "task_ids": list(dict.fromkeys(item.cancel_task_ids)),
                            }, "untrusted")
                if clarify_dossier_ids:
                    self.repo.reply(
                        conversation_id,
                        self._clarify_hot_dossiers_text(conversation_id, hot_candidates),
                        clarify_dossier_ids,
                        waiting_user=True,
                        trust="core",
                    )
                if ask_handle_ids:
                    self.repo.reply(
                        conversation_id,
                        self._say(conversation_id, "你想改的是哪件事？", "Which piece of work would you like to change?"),
                        ask_handle_ids,
                        waiting_user=True,
                        trust="core",
                    )
                # Messages arriving during classification are read before proceeding.

    def _path(self, value: str) -> Path:
        path = Path(value)
        return (path if path.is_absolute() else self.workspace / path).resolve()

    def _outside(self, value: str) -> bool:
        return not self._path(value).is_relative_to(self.workspace)

    def _revoke_scope(self, value: str | None) -> str:
        scope = value or "*"
        return resource_key(scope, self.workspace) if scope.startswith("file:") else scope

    def resource_keys(self, tool: Tool, arguments: dict) -> list[str]:
        keys = list(tool.resources(arguments))
        for arg in (tool.read_path_arg, tool.write_path_arg):
            if arg is not None:
                keys.append("file:" + str(self._path(arguments[arg])))
        return sorted({resource_key(key, self.workspace) for key in keys})

    def _tiers(self, context: ToolContext) -> set[str]:
        tiers = set(context.tool.action_tiers)
        if context.network and context.turn.read_outside_workspace:
            tiers.add("send")
        arg = context.tool.write_path_arg
        if arg and self._outside(context.arguments[arg]):
            tiers.add("write_outside_workspace")
        return tiers

    async def check_revocations(self, context: ToolContext) -> None:
        await self.classify_unread(context.conversation_id)
        scopes = self.repo.revoked_scopes(context.conversation_id)
        actions = {context.tool.name, *self._tiers(context),
                   *self.resource_keys(context.tool, context.arguments)}
        if context.network:
            actions.add("send")
        if "*" in scopes or scopes & actions:
            self.repo.append_event(context.conversation_id, "tool.blocked",
                                   {"tool_name": context.tool.name, "reason": "permission_revoked",
                                    "handle_id": context.handle_id})
            raise PermissionRevoked(f"Permission revoked for {context.tool.name}")

    async def gate(self, context: ToolContext) -> None:
        await self.check_revocations(context)
        outcome = self.security.inspect(context)
        if outcome.decision == "deny":
            self.security.record_denied(context, outcome)
            hit = ", ".join(outcome.matches) or ", ".join(outcome.paths)
            severe_kind = "protected_path" if outcome.reason == "protected" else None
            raise SecurityDenied(f"Refused by the security policy ({hit})", severe_kind=severe_kind)
        plugin_id = self._plugins.owner(context.tool.name)
        if plugin_id is not None:
            # Approval must cover BOTH the policy outcome and the tool's action tiers.
            tiers = self._tiers(context) | set(outcome.tiers)
            if not tiers <= context.approved_tiers:
                if context.tool.approval_preview is not None and outcome.reason == "browser_action":
                    outcome.details["browser"] = await context.tool.approval_preview(context)
                    await self.check_revocations(context)
                self._block_for_approval(context, tiers, outcome, plugin_id=plugin_id)
            return
        if outcome.decision == "approve":
            self._block_for_approval(context, self._tiers(context) | set(outcome.tiers), outcome)
        tiers = self._tiers(context)
        if tiers:
            self._block_for_approval(context, tiers, outcome)

    def _block_for_approval(self, context: ToolContext, tiers, outcome, *, plugin_id: str | None = None) -> None:
        security_check = outcome.decision == "approve"
        arguments = self.security.approval_arguments(context, outcome) if security_check else context.arguments
        approval = self.repo.add(Approval(
            conversation_id=context.conversation_id, tool_name=context.tool.name,
            arguments=arguments, action_tiers=sorted(tiers),
            message_ids=context.message_ids, handle_id=context.handle_id,
            task_id=self._approval_task(context.arguments, context.conversation_id),
        ))
        receipt = {"tool_name": context.tool.name, "reason": "approval_required", "approval_id": approval.id}
        if plugin_id is not None:
            receipt.update(plugin_id=plugin_id, security_check=security_check,
                           approval_digest=fingerprint(approval.model_dump(mode="json", exclude={"status"})).hex())
        self.repo.append_event(context.conversation_id, "tool.blocked", receipt)
        if security_check:
            raise ApprovalRequired(f"Approval {approval.id} required for {', '.join(outcome.categories)}",
                                   notice=self._security_notice(context.conversation_id, outcome.reason))
        raise ApprovalRequired(f"Approval {approval.id} required for {', '.join(sorted(tiers))}")

    def _security_notice(self, conversation_id: str, reason: str | None) -> str | None:
        if reason not in {"bulk", "dangerous", "breaker", "taint", "browser_action"}:
            return None
        messages = {
            "bulk": ("要删的东西有点多，我先列出来，你确认一下再删。",
                     "That's a lot to delete — please confirm before I go ahead."),
            "dangerous": ("这条命令看着有破坏性，需要你确认。",
                          "That command looks destructive, so I need your confirmation."),
            "breaker": ("短时间内删改太频繁了，我先停一下，需要你确认才继续。",
                        "Too many changes in a short time — I've paused and need your approval to continue."),
            "browser_action": ("请确认这一步网页操作，审批卡中有页面和目标详情。",
                               "Please confirm this browser action; the card shows the page and target."),
            "taint": ("刚读过外部内容，这一步我先请你确认。",
                      "I just read outside content, so I'd like your confirmation for this step."),
        }
        chinese, english = messages[reason]
        return self._say(conversation_id, chinese, english)

    def _approval_task(self, arguments: dict, conversation_id: str) -> str | None:
        """Only attach approvals to Tasks in the requesting conversation."""
        task_id = arguments.get("task_id")
        if not isinstance(task_id, str) or self.repo.thread_for_task(task_id) is not None:
            return None
        try:
            task = self.repo.get(Task, task_id)
        except KeyError:
            return None
        return task_id if task.conversation_id == conversation_id else None

    async def apply_approval(self, approval: Approval) -> bool:
        """Apply a verified plugin decision or resume an existing core approval.

        Other approval types keep their existing stub behavior.
        """
        if approval.status != "approved" or (approval.task_id is not None
                and self.repo.thread_for_task(approval.task_id) is not None):
            return False
        if approval.tool_name == constants.WORKSPACE_DELIVERY_TOOL:
            try:
                outcome = await self.workspace_delivery.decide(approval)
            except (KeyError, ValueError):
                return False
            return outcome["status"] == "written"
        if approval.tool_name == OUTLINE_TOOL:
            if approval.task_id is None:
                return False
            return resume_outline(self.repo, self.repo.get(Task, approval.task_id), approval)
        if approval.tool_name == OUTSOURCE_TOOL:
            if "cooldown_episode" in approval.arguments:
                return self.scheduler is not None and apply_cooldown_switch(self.scheduler, approval)
            return apply_outsourcing_approval(self.repo, approval, workspace=self.workspace)
        if approval.tool_name == EDIT_TOOL:
            applied = await self._apply_soul_edit(approval)
        elif (plugin_id := self._plugins.owner(approval.tool_name)) is not None:
            applied = await self._apply_plugin_approval(approval, plugin_id)
        elif isinstance(approval.arguments, dict) and isinstance(approval.arguments.get("security"), dict):
            applied = await self._apply_security(approval)
        else:
            return False
        if applied and self.scheduler is not None:
            self.scheduler.wake_pi_approval(approval)
        return applied

    async def _apply_plugin_approval(self, approval: Approval, plugin_id: str) -> bool:
        tool = self._plugins.registered_tool(approval.tool_name)
        try:
            stored = self.repo.get(Approval, approval.id)
        except KeyError:
            return False
        if tool is None or stored != approval or not approval.action_tiers:
            return False
        # Correlate the exact registered action with the core gate receipt and
        # a later, direct user decision. Loading a plugin is not authorization.
        gated = None
        decided = False
        payload = approval.model_dump(mode="json")
        digest = fingerprint({key: value for key, value in payload.items() if key != "status"}).hex()
        for event in self.repo.events(conversation_id=approval.conversation_id):
            fact = event.payload
            if (event.kind == "tool.blocked" and event.trust == "core"
                    and fact.get("approval_id") == approval.id and fact.get("plugin_id") == plugin_id
                    and fact.get("tool_name") == tool.name and fact.get("reason") == "approval_required"
                    and fact.get("approval_digest") == digest):
                gated = fact
            if gated and event.kind == "approval.decided" and event.trust == "user_typed" and fact == payload:
                decided = True
            if (event.kind == "plugin.approval_dispatched" and event.trust == "core"
                    and fact.get("approval_id") == approval.id):
                return False
        if not decided:
            return False
        arguments = dict(approval.arguments)
        preview = None
        if gated.get("security_check"):
            security = arguments.pop("security", None)
            if tool.approval_preview is not None and isinstance(security, dict):
                preview = security.get("browser")
        tiers = frozenset(approval.action_tiers)
        # Claim before awaiting: retries cannot replay an effect or queue it twice.
        self.repo.append_event(approval.conversation_id, "plugin.approval_dispatched",
                               {"approval_id": approval.id, "tool_name": tool.name})
        ids = list(approval.message_ids)
        try:
            if tool.slow:
                self.handles.submit(Handle(conversation_id=approval.conversation_id, tool_name=tool.name,
                                           arguments=arguments, message_ids=ids,
                                           resource_keys=self.resource_keys(tool, arguments)),
                                    tool=tool, approved_tiers=tiers)
                return True
            context = ToolContext(self, approval.conversation_id, tool, arguments, ids, TurnState(),
                                  approved_tiers=tiers)
            context.approved_preview = preview
            await self._execute_plugin_fast(context)
        except Exception as exc:
            log.warning("could not apply the approved plugin tool %s (%s)", tool.name, type(exc).__name__)
            self.repo.send_gate(approval.conversation_id,
                                self._say(approval.conversation_id, "没做成，这一步没有完成。",
                                          "That step did not complete."), ids,
                                waiting_user=isinstance(exc, ApprovalRequired), trust="core",
                                send_key=f"approval-result:{approval.id}:failed")
            return False
        self.repo.send_gate(approval.conversation_id,
                            self._say(approval.conversation_id, "好了，按你说的做完了。",
                                      "Done — that's carried out now."), ids, trust="core",
                            send_key=f"approval-result:{approval.id}:completed")
        return True

    async def _apply_soul_edit(self, approval: Approval) -> bool:
        content = approval.arguments.get("new_content")
        if not isinstance(content, str):
            return False
        try:
            self.soul.write(content)
        except (OSError, ValueError) as exc:
            log.warning("could not apply the persona edit: %s", exc)
            self.repo.send_gate(approval.conversation_id,
                                self._say(approval.conversation_id, "没改成，SOUL 还是原来的。",
                                          "The change didn't go through; SOUL is unchanged."),
                                list(approval.message_ids), trust="core",
                                send_key=f"approval-result:{approval.id}:failed")
            return False
        self.repo.append_event(approval.conversation_id, "persona.updated",
                               {"approval_id": approval.id}, "core")
        self.repo.send_gate(approval.conversation_id,
                            self._say(approval.conversation_id, "改好了，以后我就照这个来。",
                                      "Updated — that's my persona from now on."),
                            list(approval.message_ids), trust="core",
                            send_key=f"approval-result:{approval.id}:completed")
        return True

    async def _apply_security(self, approval: Approval) -> bool:
        """Run an approved security action and write its ``security.action`` event."""
        if any(event.kind == "tool.blocked" and event.trust == "core"
               and event.payload.get("approval_id") == approval.id and "plugin_id" in event.payload
               for event in self.repo.events(conversation_id=approval.conversation_id)):
            return False  # A removed plugin cannot fall back to a same-name core tool.
        tool = self.tools.get(approval.tool_name)
        if tool is None or tool.slow:
            return False
        context = ToolContext(self, approval.conversation_id, tool, approval.arguments,
                              list(approval.message_ids), TurnState(), handle_id=approval.handle_id)
        outcome = self.security.inspect(context)
        if outcome.decision == "deny":
            self.security.record_denied(context, outcome)
            return False
        if (tool.opaque_execution or user_only(approval, workspace=self.router_workspace, policy=self.security.policy)):
            if self.repo.list(Approval, id=approval.id) != [approval] or not user_approved(self.repo, approval):
                return False
        try:
            await self._execute_fast(context, gated=True)
        except Exception as exc:  # noqa: BLE001 - report the failure, keep the core alive
            log.warning("could not apply the approved %s: %s", approval.tool_name, exc)
            self.repo.send_gate(approval.conversation_id,
                                self._say(approval.conversation_id, "没做成，这一步已经取消了。",
                                          "That didn't go through; the step is cancelled."),
                                list(approval.message_ids), trust="core",
                                send_key=f"approval-result:{approval.id}:failed")
            return False
        self.security.reset_breaker()
        self.repo.send_gate(approval.conversation_id,
                            self._say(approval.conversation_id, "好了，按你说的做完了。",
                                      "Done — that's carried out now."),
                            list(approval.message_ids), trust="core",
                            send_key=f"approval-result:{approval.id}:completed")
        return True

    async def apply_soul_edit(self, approval: Approval) -> bool:
        return await self.apply_approval(approval)

    async def promote_handle(self, handle_id: str, *, conversation_id: str = "default") -> dict:
        """Promote a running or queued workspace Handle into a single-step dossier without model calls."""
        return await self.handles.promote(handle_id, conversation_id=conversation_id)

    async def execute_fast(self, context: ToolContext):
        return await self._execute_fast(context)

    async def _execute_plugin_fast(self, context: ToolContext):
        async with self.handles.acquire(self.resource_keys(context.tool, context.arguments)):
            return await self.execute_fast(context)

    async def _execute_fast(self, context: ToolContext, *, gated: bool = False,
                            operation: asyncio.Task | None = None):
        summary = summarize(context.tool.name, context.arguments)
        activity = self.activity.start(
            conversation_id=context.conversation_id, tool=context.tool.name,
            summary=summary, message_ids=list(context.message_ids), arguments=context.arguments)
        context.activity = activity
        step_entered = False
        try:
            if not gated:
                await self.gate(context)
            self.handles.before_fast_step(context)
            step_entered = True
            if operation is None:
                raw = await context.tool.execute(context, context.arguments)
            else:
                raw = await operation
                await self.check_revocations(context)
            result = self._tool_output(raw, context)
            self.security.after(context, raw)
            self.handles.after_fast_step(context, result)
            if context.observe_result:
                context.result_fingerprint = fingerprint(raw)
        except BaseException as exc:
            if step_entered:
                self.handles.fail_fast_step(context, exc)
            self.activity.finish(activity, False)
            raise
        finally:
            context.activity = None
        if context.tool.ledger:
            self.repo.append_event(context.conversation_id, "tool.completed",
                                   {"tool_name": context.tool.name, "result": result}, "untrusted")
        self.activity.finish(activity, True, short_result(context.tool.name, result))
        return result

    async def _start_web_operation(self, context: ToolContext, tool: WebTool) -> asyncio.Task | None:
        """Return a finished transport to the foreground, or transfer it to a Handle."""
        await self.gate(context)
        operation = asyncio.create_task(tool.transport(context.arguments), name=f"transport:{tool.name}")
        try:
            done, _ = await asyncio.wait({operation}, timeout=constants.ROUTER_NETWORK_FRONT_WAIT_S)
            if operation in done:
                return operation
            self.handles.submit(Handle(
                conversation_id=context.conversation_id, tool_name=tool.name,
                arguments=dict(context.arguments), message_ids=context.message_ids,
                resource_keys=self.resource_keys(tool, context.arguments),
            ), tool=tool, adopted_operation=operation)
        except BaseException:
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
            raise
        return None

    def _task_goal(self, task_id) -> tuple[str, str] | None:
        if not isinstance(task_id, str) or not task_id or self.repo.thread_for_task(task_id) is not None:
            return None
        try:
            task = self.repo.get(Task, task_id)
        except KeyError:
            return None
        if task.kind not in TASK_ACTIVITY_KINDS:
            return None
        label = "后台" if task.kind == "background" else "任务"
        return task.conversation_id, f"{label}：{task.goal}"

    def _start_task_activity(self, task_id) -> Activity | None:
        if task_id in self._task_activities:
            return self._task_activities[task_id]
        found = self._task_goal(task_id)
        if found is None:
            return None
        conversation_id, summary = found
        activity = self.activity.start(conversation_id=conversation_id, tool="task", summary=summary,
                                       message_ids=[])
        self._task_activities[task_id] = activity
        return activity

    def _finish_task_activity(self, task_id, ok: bool, short: str | None = None) -> None:
        activity = self._task_activities.pop(task_id, None)
        if activity is not None:
            self.activity.finish(activity, ok, short)

    def _sync_task_activities(self) -> None:
        """Map durable Task/Worker progress into the transient activity feed.

        ``run.started`` opens the activity, ``worker.progress`` feeds it and a
        terminal Task update closes it. A run with no progress event therefore
        still produces a started/finished pair (TASK-20 rule 3).
        """
        thread_tasks = self.repo.thread_task_ids()
        while True:
            events = self.repo.events(self._activity_cursor, limit=1000)
            if not events:
                return
            for event in events:
                self._activity_cursor = event.id
                payload = event.payload
                task_id = payload.get("id" if event.kind == "task.updated" else "task_id")
                if self._is_thread_task(task_id, thread_tasks):
                    continue
                if event.kind == "run.started":
                    self._start_task_activity(payload.get("task_id"))
                elif event.kind == "worker.progress":
                    task_id = payload.get("task_id")
                    activity = self._task_activities.get(task_id) or self._start_task_activity(task_id)
                    if activity is not None:
                        message = payload.get("message")
                        if isinstance(message, str) and message:
                            self.activity.output(activity, "progress", message + "\n")
                elif event.kind in {"background.completed", "background.failed"}:
                    summary = payload.get("summary") or payload.get("reason")
                    self._finish_task_activity(payload.get("task_id"),
                                               event.kind == "background.completed",
                                               summary if isinstance(summary, str) else None)
                elif event.kind == "task.updated" and payload.get("status") in TASK_ACTIVITY_TERMINAL:
                    self._finish_task_activity(payload.get("id"),
                                               payload.get("status") == "completed")
            if len(events) < 1000:
                return

    def _has_chat_work(self, conversation_id: str) -> bool:
        return bool(self.repo.list(Message, conversation_id=conversation_id, state="open")
                    or self.repo.pending_completions(conversation_id)
                    or self.repo.pending_thread_summaries(conversation_id))

    def _chat_deadline(self, conversation_id: str) -> datetime | None:
        open_ids = {m.id for m in self.repo.list(Message, conversation_id=conversation_id, state="open")
                    if m.covered_by is None}
        if not open_ids:
            return None
        events = [e for e in self.repo.events(conversation_id=conversation_id)
                  if e.kind == "message.received" and e.payload["message"]["id"] in open_ids]
        if not events:
            return self._now()
        if any(e.trust == "user_typed" and _POSSIBLE_REVOKE.search(e.payload["message"]["content"])
               for e in events):
            return self._now()
        return min(events[-1].created_at + timedelta(seconds=constants.ROUTER_CHAT_QUIET_S),
                   events[0].created_at + timedelta(seconds=constants.ROUTER_CHAT_MAX_WAIT_S))

    def has_work(self, conversation_id: str) -> bool:
        if self._has_chat_work(conversation_id):
            return True
        immediate, batches, _ = self._automation_plan(conversation_id, self._now())
        return bool(immediate or batches)

    def _watchdog_reply_ids(self, conversation_id: str) -> set[int]:
        return {event.payload["abort"]["reply_event_id"]
                for event in self.repo.events(conversation_id=conversation_id)
                if event.kind == "turn.finished" and event.trust == "core" and "abort" in event.payload}

    async def _classify_turn(self, conversation_id: str) -> None:
        unread = self._unclassified(conversation_id)
        if not unread:
            return
        non_empty_desk, _ = self._desk_status(conversation_id)
        if non_empty_desk or any(
            _POSSIBLE_REVOKE.search(message.content) and self._user_message(message) for message in unread
        ):
            await self.classify_unread(conversation_id)
        else:
            async with self._classification_locks[conversation_id]:
                for message in self._unclassified(conversation_id):
                    self.repo.classify(message.id, "question")

    def _reply_handoff_once(self, conversation_id: str, text: str, message_ids: list[str]) -> None:
        ids = set(message_ids)
        notified_ids = {
            message_id
            for event in self.repo.events(conversation_id=conversation_id)
            if event.kind == "reply.created" and event.payload.get("text") == text
            for message_id in event.payload.get("message_ids", [])
        }
        if ids and ids <= notified_ids:
            return
        self.repo.reply(conversation_id, text, message_ids, preserve_wait=True)

    def _stale_approval_waiting_ids(self, conversation_id: str) -> set[str]:
        approvals = self.repo.list(Approval, conversation_id=conversation_id)
        pending = {message_id for approval in approvals if approval.status == "pending"
                   for message_id in approval.message_ids}
        events = self.repo.events(conversation_id=conversation_id)
        decisions = {
            event.payload.get("id"): event.id
            for event in events
            if event.kind == "approval.decided" and isinstance(event.payload.get("id"), str)
        }
        stale: set[str] = set()
        for approval in approvals:
            if approval.status == "pending":
                continue
            decided_at = decisions.get(approval.id)
            if decided_at is None:
                continue
            # A legacy waiting row is stale only while it still points at the
            # approval prompt reply that preceded this decision. A later
            # clarification reply replaces covered_by and remains resumable.
            prompt = next((event for event in reversed(events)
                           if event.kind == "reply.created" and event.id < decided_at
                           and event.payload.get("waiting_user") is True
                           and set(approval.message_ids) & set(event.payload.get("message_ids", []))), None)
            if prompt is not None:
                for message_id in approval.message_ids:
                    try:
                        message = self.repo.get(Message, message_id)
                    except KeyError:
                        continue
                    if message.state == "waiting_user" and message.covered_by == prompt.id:
                        stale.add(message_id)
        return stale - pending

    def _abort_turn(self, conversation_id: str, messages: list[Message], finished: dict,
                    code: str | None, text: str) -> None:
        stale_approval_ids = self._stale_approval_waiting_ids(conversation_id)
        ids = []
        for message in messages:
            current = self.repo.get(Message, message.id)
            if (current.state == "open" or
                    (current.state == "waiting_user" and current.id not in stale_approval_ids)) \
                    and current.covered_by == message.covered_by:
                ids.append(message.id)
        reply = self.repo.reply(conversation_id, text, ids, waiting_user=True, trust="core")
        if code is not None:
            finished["abort"] = {"code": code, "reply_event_id": reply.id}

    async def _accept_thread_events(self, conversation_id, instructions, summaries, completions) -> tuple[str, str, int]:
        events = self._epoch_events(conversation_id, selected=sorted([*summaries, *completions], key=lambda e: e.id))
        thread_ids = {e.payload['thread_id'] for e in events if e.kind == 'thread.state_changed'
                      and isinstance(e.payload.get('thread_id'), str)}
        tools = {name: tool for name, tool in self.tools.items() if name in constants.THREAD_ACCEPTANCE_TOOLS}
        results = []
        attempts = 0
        exposed = [tool.describe() for tool in tools.values()]
        while True:
            request = ChatRequest(phase='accept_threads', conversation_id=conversation_id, messages=[], background=True,
                                  events=[*instructions, *events], tools=exposed, tool_results=results)
            response = await self._read_only_chat(request)
            if response.classifications or response.waiting_user or response.message_ids:
                return '', 'invalid_response', attempts
            if not response.tool_calls:
                text = (response.text or '').strip()
                break
            if not exposed or attempts + len(response.tool_calls) > constants.THREAD_ACCEPTANCE_MAX_CALLS:
                return '', 'invalid_response', attempts
            if any(call.name not in tools or call.message_ids or not isinstance(call.arguments.get('thread_id'), str)
                   or call.arguments['thread_id'] not in thread_ids for call in response.tool_calls):
                return '', 'invalid_response', attempts
            for call in response.tool_calls:
                if self.repo.list(Message, conversation_id=conversation_id, state='open'):
                    return '', 'deferred', attempts
                args = dict(call.arguments)
                if call.name == 'thread_history':
                    args['mark_read'] = False  # A background review must not clear the user's unread indicator.
                tool = tools[call.name]
                context = ToolContext(self, conversation_id, tool, args, [], TurnState())
                scopes = self.repo.revoked_scopes(conversation_id)
                if "*" in scopes or tool.name in scopes:
                    results.append(ToolResult(name=call.name, error="Read unavailable by policy"))
                else:
                    # Use the tool's own schema and scoped reader; no approval or output spill side effects.
                    value = await tool.execute(context, args)
                    results.append(ToolResult(name=call.name, value={
                        "thread_id": args["thread_id"], "result": value,
                    }))
                attempts += 1
            if attempts >= constants.THREAD_ACCEPTANCE_MAX_CALLS:
                exposed = []
        if text.upper() in {'', 'SILENT', 'NO_CONFLICT'}:
            return '', 'silent', attempts
        # Keep existing citation verification for an explicit conflict claim.
        if text.upper().startswith('CONFLICT #'):
            match = re.fullmatch(r'CONFLICT #([0-9]{1,19}) #([0-9]{1,19}):\s*(.+)', text, flags=re.S)
            if (match and any(e.id == int(match[1]) for e in summaries)
                    and any(e.id == int(match[2]) < int(match[1]) for e in instructions)):
                return redact_summary(match[3], 500), 'conflict', attempts
            return '', 'invalid_response', attempts
        text = plain_reply(redact(text)[:1000], self._user_text(conversation_id))
        return text, 'notified' if text else 'silent', attempts

    async def _review_thread_summaries(self, conversation_id: str, summaries: list[Event],
                                       completions: list[Event] = ()) -> None:
        instructions = self.repo.prior_chat_instructions(conversation_id)
        # Only genuine main-chat text and this batch of untrusted summaries reach the reviewer.
        instructions = [event.model_copy(update={"payload": {"message": {"content": redact_summary(
            (event.payload.get("message") or {}).get("content") or "", 1400,
        )}}}) for event in instructions]
        summary_ids = [event.id for event in summaries]
        if any(e.kind == 'thread.state_changed' for e in completions):
            text, attempts = '', 0
            try:
                text, outcome, attempts = await self._accept_thread_events(
                    conversation_id, instructions, summaries, completions,
                )
            except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
                outcome = 'deferred'
            except Exception:
                outcome = 'model_error'
            self.repo.review_thread_summaries(conversation_id, summary_ids, outcome=outcome, conflict=text,
                                              standalone=True, tool_results=attempts,
                                              completion_ids=[e.id for e in completions])
            return
        if completions:
            request = ChatRequest(phase="act", conversation_id=conversation_id, messages=[], background=True,
                                  events=[*instructions, *self._epoch_events(conversation_id, selected=sorted(
                                      [*summaries, *completions], key=lambda event: event.id))],
                                  context={"event_batch": True, "memory": self._memory_context(conversation_id)})
        else:
            request = ChatRequest(phase="review_threads", conversation_id=conversation_id, messages=[], background=True,
                                  events=sorted([*instructions, *summaries], key=lambda event: event.id))
        conflict = ""
        outcome = "silent"
        try:
            response = await self._read_only_chat(request)
            text = (response.text or "").strip()
            if response.tool_calls or response.classifications or response.waiting_user or response.message_ids:
                outcome = "invalid_response"
            elif completions and text.upper() not in {"", "SILENT", "NO_CONFLICT"}:
                conflict = plain_reply(redact(text)[:1000], self._user_text(conversation_id))
                outcome = "notified"
            elif text.upper() not in {"", "SILENT", "NO_CONFLICT"}:
                match = re.fullmatch(r"CONFLICT #([0-9]{1,19}) #([0-9]{1,19}):\s*(.+)", text, flags=re.S)
                if (match and int(match[1]) in summary_ids
                        and any(event.id == int(match[2]) < int(match[1]) for event in instructions)):
                    conflict = redact_summary(match[3], 500)
                outcome = "conflict" if conflict else "invalid_response"
        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
            outcome = "deferred"
        except Exception:
            outcome = "model_error"
        self.repo.review_thread_summaries(conversation_id, summary_ids, outcome=outcome,
                                          conflict=conflict, standalone=True,
                                          completion_ids=[event.id for event in completions])

    async def run_turn(self, conversation_id: str, *, _served: bool = False) -> bool:
        """Process one batch; a slow tool ends this turn as soon as it is registered."""
        async with self._turn_lock:
            messages = self.repo.list(Message, conversation_id=conversation_id, state="open")
            summaries = self.repo.pending_thread_summaries(conversation_id)
            completions = self.repo.pending_completions(conversation_id)
            if not messages:
                actionable = [e for e in completions if e.kind == 'thread.state_changed']
                if actionable:
                    if _served:
                        actionable, _ = self._result_window(actionable)
                    runs = {(e.payload.get('thread_id'), e.payload.get('run_id')) for e in actionable}

                    def same_run(event):
                        return (event.payload.get('thread_id'), event.payload.get('run_id')) in runs

                    related = [e for e in completions if e.kind in APPROVAL_CONTEXT_EVENTS and same_run(e)]
                    await self._review_thread_summaries(conversation_id, [e for e in summaries if same_run(e)],
                                                        [*actionable, *related])
                    return True
            if not messages and not any(e.kind.startswith("handle.") for e in completions):
                if not summaries and not completions:
                    return False
                if _served:
                    batch, _ = self._result_window([*summaries, *completions])
                    ids = {e.id for e in batch}
                    summaries = [e for e in summaries if e.id in ids]
                    completions = [e for e in completions if e.id in ids]
                await self._review_thread_summaries(conversation_id, summaries, completions)
                return True
            if not messages and not completions:
                return False
            results = []
            prepared = False
            needs_act = False
            handed_off = False
            finished = {"message_ids": [m.id for m in messages],
                        "completion_event_ids": [event.id for event in completions]}
            classifying = True
            try:
                await self._classify_turn(conversation_id)
                classifying = False
                stopped = self.handles.notify_stopped(completions)
                messages = self.repo.list(Message, conversation_id=conversation_id, state="open")
                # Only ordinary clarifications resume with a new message.
                if messages:
                    waiting = self.repo.list(Message, conversation_id=conversation_id, state="waiting_user")
                    if waiting:
                        paused_by = self._watchdog_reply_ids(conversation_id)
                        stale_approval_ids = self._stale_approval_waiting_ids(conversation_id)
                        messages += [
                            m for m in waiting
                            if m.covered_by not in paused_by and m.id not in stale_approval_ids
                        ]
                finished["message_ids"] = [m.id for m in messages]
                prepared = True
                needs_act = bool(messages or any(event.id not in stopped for event in completions))
                if needs_act:
                    handed_off = await self._act(conversation_id, messages, results, TurnState(),
                                                 completion_only=not messages,
                                                 source_ids=[e.id for e in [*summaries, *completions]])
                    if summaries and messages:
                        self.repo.review_thread_summaries(conversation_id, [event.id for event in summaries],
                                                          outcome="chat_turn")
            except TurnAborted as exc:
                self._abort_turn(conversation_id, messages, finished, exc.reason.value, WATCHDOG_NOTICE)
            except asyncio.CancelledError:
                if self._preempted is asyncio.current_task():
                    prepared = False
                elif _served:
                    self._abort_turn(conversation_id, messages, finished, "service_interrupted", WATCHDOG_NOTICE)
                    prepared = True
                raise
            except Exception as exc:
                if not _served:
                    raise
                # Never consume receipts that arrived after this batch was selected.
                details: dict = {"reason": redact(str(exc))[:500] or type(exc).__name__}
                if isinstance(exc, BudgetBlocked):
                    details.update(exc.details())
                elif isinstance(exc, (ProviderWaitCancelled, TaskUsagePaused)):
                    details.update(code=exc.code, retryable=False)
                self.repo.append_event(conversation_id, "router.error", details)
                text = WATCHDOG_NOTICE if results else format_router_error(exc)
                # A failed classification with no decision applied is safe to
                # classify again only when the user sends another message.
                undecided = classifying and messages and all(
                    self.repo.get(Message, m.id).classification is None for m in messages
                )
                self._abort_turn(conversation_id, messages, finished, None if undecided else "turn_failed", text)
                prepared = True
            finally:
                if prepared:
                    self.repo.append_event(conversation_id, "turn.finished", {**finished, "tool_results": len(results)})
            if needs_act and not handed_off and "abort" not in finished:
                try:
                    await self.maybe_roll_epoch(conversation_id)
                except Exception as exc:
                    if not _served:
                        raise
                    log.warning("Router epoch maintenance failed (%s)", type(exc).__name__)
            return True

    async def _act(self, conversation_id: str, messages: list[Message],
                   results: list[ToolResult], turn: TurnState, *, completion_only: bool = False,
                   source_ids: list[int] = ()) -> bool:
        forwarded_ids = self._forwarded_correction_ids(conversation_id, messages)
        routed_targets = self._routed_correction_targets(conversation_id, messages)
        if forwarded_ids:
            by_id = {message.id: message for message in messages}
            messages = [
                by_id[message.id]
                for message in self.repo.list(Message, conversation_id=conversation_id)
                if message.id in by_id
            ]
        available = {message.id for message in messages}
        prior_waiting_routed = {
            message.id for message in messages
            if message.id in routed_targets and message.state == "waiting_user"
        }
        applied_routed: set[str] = set()
        watchdog = TurnWatchdog()
        while True:
            dispatched: set[str] = set()
            # Snapshot the exact advertised tools before calling the model. A
            # load and a guessed action in the same response cannot expand it.
            visible_tools = self.tools.copy()
            plugin_tools = tuple(self._plugins.active_tools(turn.loaded_plugins))
            if self._plugin_loader is not None:
                visible_tools[LOAD_PLUGIN] = self._plugin_loader
                visible_tools.update((t.name, t) for t in plugin_tools)
            request = self._request(conversation_id, "act", messages, results,
                                    tools=visible_tools.values(), plugin_count=len(plugin_tools))
            response = await (self._read_only_chat(request) if completion_only else self._chat(request))
            if not response.tool_calls:
                ids = response.message_ids or list(available)
                if not set(ids) <= available:
                    raise ValueError("Reply references messages outside this turn")
                unapplied_routed = (
                    set()
                    if response.waiting_user
                    else {mid for mid in available if mid in routed_targets and mid not in applied_routed}
                )
                reply_ids = [mid for mid in ids if mid not in unapplied_routed]
                if response.text and (reply_ids or completion_only):
                    text = plain_reply(response.text, "\n".join(m.content for m in messages)
                                       or self._user_text(conversation_id))
                    # No await between this read and reply: a task can finish while
                    # the model is composing. Preserve its answer and append facts.
                    updates = self._task_status_updates(request, results)
                    if updates:
                        text += "\n\n" + updates
                    self.repo.reply(conversation_id, text, reply_ids, waiting_user=response.waiting_user,
                                    source_event_ids=source_ids)
                    available.difference_update(reply_ids)
                # Keep omitted or unapplied newly-routed messages waiting without overwriting prior waits.
                follow_up_ids = [mid for mid in available if mid not in prior_waiting_routed]
                if follow_up_ids:
                    self.repo.reply(conversation_id, self._say(conversation_id, "还差一点信息，能再说具体些吗？", "Could you give me a little more detail?"),
                                    follow_up_ids, waiting_user=True, trust="core")
                return False
            for call in response.tool_calls:
                if call.message_ids:
                    ids = call.message_ids
                else:
                    actionable = [
                        message.id for message in messages
                        if message.id in available
                        and (
                            message.classification not in {"correction", "ambiguous", "revoke"}
                            or message.id in forwarded_ids
                        )
                    ]
                    target_task_id = call.arguments.get("task_id") if call.name == "give_feedback" else None
                    matched_routed = [
                        mid for mid in actionable
                        if target_task_id is not None and routed_targets.get(mid) == target_task_id
                    ]
                    non_routed = [mid for mid in actionable if mid not in routed_targets]
                    if matched_routed:
                        ids = matched_routed
                    elif non_routed:
                        ids = non_routed
                    else:
                        ids = actionable
                if (not set(ids) <= available or not ids
                        or any(
                            self.repo.get(Message, mid).classification in {"correction", "ambiguous", "revoke"}
                            and mid not in forwarded_ids
                            for mid in ids
                        )):
                    raise ValueError("Tool calls must target this turn's actionable messages")
                routed_task_ids = {routed_targets[mid] for mid in ids if mid in routed_targets}
                if routed_task_ids:
                    if (len(routed_task_ids) != 1
                            or call.name != "give_feedback"
                            or call.arguments.get("task_id") not in routed_task_ids
                            or call.arguments.get("level") not in {"tune", "turn", "overturn"}):
                        raise ValueError(
                            "Silently routed corrections must only call give_feedback "
                            "(tune/turn/overturn) on the routed target dossier"
                        )
                signature = watchdog.before_call(call.name, call.arguments)
                tool = visible_tools.get(call.name)
                if tool is None:
                    watchdog.observe(Observation(signature, error=fingerprint("Unknown tool")))
                    results.append(ToolResult(name=call.name, error="Unknown tool"))
                    continue
                context = ToolContext(self, conversation_id, tool, call.arguments, ids, turn)
                context.observe_result = True
                try:
                    is_plugin = self._plugins.owner(tool.name) is not None
                    if is_plugin and "security" in call.arguments:
                        raise ValueError("security is reserved for approval metadata")
                    stop_tool = not is_plugin and can_wait_for_pi_stop(context)
                    target_run_id = pi_stop_target(context) if stop_tool else None
                    gated = tool.slow or stop_tool
                    if gated:
                        await self.gate(context)
                    # Scheduler may start a Pi attempt while the gate yields.
                    if stop_tool and target_run_id is None:
                        target_run_id = pi_stop_target(context)
                    if tool.slow or target_run_id is not None:
                        arguments = dict(call.arguments)
                        arguments.pop(PI_STOP_RUN_ARG, None)
                        if target_run_id is not None:
                            arguments[PI_STOP_RUN_ARG] = target_run_id
                        self.handles.submit(Handle(
                            conversation_id=conversation_id, tool_name=tool.name,
                            arguments=arguments, message_ids=ids,
                            resource_keys=self.resource_keys(tool, call.arguments),
                        ), tool=tool if is_plugin else None)
                        if call.name == "give_feedback":
                            applied_routed.update(mid for mid in ids if mid in routed_targets)
                        text = plain_reply(response.text, "\n".join(m.content for m in messages)) if response.text else self._say(
                            conversation_id, "好，我来处理，有结果就告诉你。", "I’ll take care of it and let you know how it goes.")
                        self._reply_handoff_once(conversation_id, text, ids)
                        return
                    if is_plugin:
                        value = await self._execute_plugin_fast(context)
                    elif isinstance(tool, WebTool):
                        operation = await self._start_web_operation(context, tool)
                        if operation is None:
                            text = plain_reply(response.text, "\n".join(m.content for m in messages)) if response.text else self._say(
                                conversation_id, "我还在处理，完成后会告诉你。", "I’m still working on that and will let you know when it’s done.")
                            self._reply_handoff_once(conversation_id, text, ids)
                            return
                        value = await self._execute_fast(context, gated=True, operation=operation)
                    else:
                        value = await self._execute_fast(context, gated=True) if gated else await self.execute_fast(context)
                except (PermissionRevoked, ApprovalRequired) as exc:
                    if isinstance(exc, ApprovalRequired) and exc.notice:
                        text = exc.notice
                    elif isinstance(exc, ApprovalRequired):
                        text = self._say(conversation_id, "这一步需要你确认后才能继续。",
                                         "I need your approval before I can continue.")
                    else:
                        text = self._say(
                            conversation_id, "这一步你已经不允许了，我先停在这里。",
                            "You’ve withdrawn permission for this step, so I’ll stop here.")
                    self.repo.reply(conversation_id, text, ids, waiting_user=True, trust="core")
                    return
                except (TurnAborted, BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
                    raise
                except SecurityDenied as exc:
                    watchdog.observe(Observation(signature, severe_kind=exc.severe_kind))
                    results.append(ToolResult(name=call.name, error=str(exc)))
                except Exception as exc:
                    error = str(exc)
                    watchdog.observe(Observation(signature, error=fingerprint([type(exc).__name__, error])))
                    results.append(ToolResult(name=call.name, error=error))
                else:
                    watchdog.observe(Observation(signature, state=context.result_fingerprint))
                    results.append(ToolResult(name=call.name, value=value))
                    if ((call.name == "run_background" or (
                            call.name == "create_worker_task" and response.text and not routed_targets))
                            and isinstance(value, dict) and isinstance(value.get("run_id"), str)):
                        dispatched.update(ids)
                    if (call.name == "propose_approval_on_behalf" and isinstance(value, dict)
                            and value.get("proposed") is True):
                        # The Core reply already presents the proposal. End the turn before any more model calls.
                        return
                    if call.name == "give_feedback":
                        applied_routed.update(mid for mid in ids if mid in routed_targets)
            if dispatched:
                reply_ids = [m.id for m in messages if m.id in dispatched or (
                    m.id not in routed_targets and m.classification == "question" and m.id in available)]
                fallback = self._say(conversation_id, "我已交给后台处理，有结果再告诉你。",
                                     "I’ve handed that off. I’ll let you know when there’s a result.")
                text = plain_reply(response.text or fallback, "\n".join(m.content for m in messages))
                self.repo.reply(conversation_id, text, reply_ids, source_event_ids=source_ids)
                return True
            watchdog.finish_response()

    async def _run_served_turn(self, conversation_id: str, listener: asyncio.Event) -> None:
        settled = True
        try:
            await self.run_turn(conversation_id, _served=True)
        except Exception as exc:
            # If even the failure record could not be committed, keep this slot
            # occupied instead of automatically executing uncertain work again.
            settled = False
            log.error("Router could not settle a failed turn (%s)", type(exc).__name__)
        finally:
            if self._preempted is asyncio.current_task():
                self._preempted = None
            if settled:
                self._turns.pop(conversation_id, None)
                listener.set()

    def _dispatch_automation(self, conversation_id: str, *, queued: Event | None = None) -> None:
        """Settle one occurrence. The service supplies an already selected immediate fact."""
        if queued is None:
            queued = self.repo.automation_work(conversation_id)
        if queued is None:
            return
        decision = self.repo.automation_approval(queued)
        self.repo.settle_automation_work(queued, launch=decision is not None)

    @staticmethod
    def _delayable_source(queued: Event) -> bool:
        payload = queued.payload
        rule = payload.get("rule")
        source_id = payload.get("source_event_id")
        return (queued.trust == "untrusted" and type(source_id) is int and source_id > 0
                and payload.get("due_at") is None and isinstance(rule, dict)
                and rule.get("trigger_kind") == "event" and rule.get("action_kind") == "router_work"
                and isinstance(rule.get("action"), dict)
                and not any(rule["action"].get(flag) is True for flag in ("immediate", "sensitive")))

    def _automation_plan(self, conversation_id: str, now: datetime
                         ) -> tuple[list[Event], list[list[Event]], datetime | None]:
        immediate, ready = [], []
        groups: dict[str | None, tuple[list[Event], datetime]] = {}
        quiet = timedelta(seconds=constants.ROUTER_SOURCE_BATCH_QUIET_S)
        max_wait = timedelta(seconds=constants.ROUTER_SOURCE_BATCH_MAX_WAIT_S)
        for queued, has_approval in self.repo.automation_occurrences(conversation_id):
            if has_approval or not self._delayable_source(queued):
                immediate.append(queued)
                continue
            # Only the persisted rule action can name a group or mark priority;
            # the external payload is never consulted for scheduling.
            raw_group = queued.payload["rule"]["action"].get("batch_group")
            group = raw_group.strip() if isinstance(raw_group, str) else None
            group = group or None
            batch, deadline = groups.get(group, ([], queued.created_at))
            if batch and queued.created_at >= deadline:
                # A later arrival cannot reopen a window that expired while the
                # service slept or was down. The old window is ready separately.
                ready.append(batch)
                batch = []
            if not batch:
                deadline = queued.created_at + quiet
            else:
                deadline = min(max(deadline, queued.created_at + quiet), batch[0].created_at + max_wait)
            batch.append(queued)
            groups[group] = batch, deadline
        next_due = None
        for batch, deadline in groups.values():
            if deadline <= now:
                ready.append(batch)
            elif next_due is None or deadline < next_due:
                next_due = deadline
        ready.sort(key=lambda batch: batch[0].id)
        return immediate, ready, next_due

    @staticmethod
    def _result_window(events: list[Event]) -> tuple[list[Event], datetime | None]:
        batch = []
        due = None
        quiet = timedelta(seconds=constants.ROUTER_RESULT_QUIET_S)
        cap = timedelta(seconds=constants.ROUTER_RESULT_MAX_WAIT_S)
        for event in sorted(events, key=lambda e: e.id):
            if due is not None and event.created_at >= due:
                break
            batch.append(event)
            due = min(event.created_at + quiet, batch[0].created_at + cap)
        return batch, due

    async def _wait_for_work(self, listener: asyncio.Event, deadline: datetime | None) -> None:
        if deadline is None:
            await listener.wait()
            return
        try:
            async with asyncio.timeout(max(0, (deadline - self._now()).total_seconds())):
                await listener.wait()
        except TimeoutError:
            pass

    async def _serve(self, listener: asyncio.Event) -> None:
        if not self._activity_ready:
            # Never replay history as live activity; only wake up for new work.
            history = self.repo.events()
            self._activity_cursor = history[-1].id if history else 0
            self._activity_ready = True
        while not self._closing:
            listener.clear()
            self._sync_task_activities()
            now = self._now()
            ready = []
            next_due = None
            foreground = []
            foreground_pending = False
            background = []
            for conversation_id in self.repo.conversations():
                immediate, batches, due = self._automation_plan(conversation_id, now)
                for queued in immediate:
                    self._dispatch_automation(conversation_id, queued=queued)
                chat_due = self._chat_deadline(conversation_id)
                if chat_due is not None:
                    foreground_pending = True
                    if chat_due <= now:
                        foreground.append(conversation_id)
                    elif not self._turns and (next_due is None or chat_due < next_due):
                        next_due = chat_due
                elif not self._turns:
                    completions = self.repo.pending_completions(conversation_id)
                    if (self.repo.list(Message, conversation_id=conversation_id, state="open")
                            or any(e.kind.startswith("handle.") for e in completions)):
                        background.append(conversation_id)
                    else:
                        _, result_due = self._result_window([
                            *completions, *self.repo.pending_thread_summaries(conversation_id)])
                        if result_due is not None:
                            if result_due <= now:
                                background.append(conversation_id)
                            elif next_due is None or result_due < next_due:
                                next_due = result_due
                ready.extend(batches)
                if due is not None and (next_due is None or due < next_due):
                    next_due = due
            if foreground_pending and self._preemptible is not None and self._preempted is None:
                self._preempted = self._preemptible
                self._preemptible.cancel()
            if not self._turns and (choices := foreground or ([] if foreground_pending else background)):
                conversation_id = choices[0]
                self._turns[conversation_id] = asyncio.create_task(
                    self._run_served_turn(conversation_id, listener), name=f"router:{conversation_id}")
            if ready:
                # Let chat/completion turns start first; reconsider if priority
                # work arrived before beginning the next background transaction.
                await asyncio.sleep(0)
                for batch in ready:
                    if listener.is_set():
                        break
                    self.repo.settle_automation_batch(batch)
            # Active turns may legitimately be awaiting a model, tool or permit.
            await self._wait_for_work(listener, next_due)

    async def _supervise(self) -> None:
        listener = self.repo.subscribe()
        try:
            await supervise_service(lambda: self._serve(listener), self._report_service_failure)
        finally:
            self.repo.unsubscribe(listener)

    @staticmethod
    def _report_service_failure(exc: Exception) -> None:
        log.warning("Router dispatch loop failed; attempting bounded recovery (%s)", type(exc).__name__)

    @property
    def service_available(self) -> bool:
        runner = self._runner
        return not self._closing and runner is not None and not runner.done() and not runner.cancelling()

    def stop_serving(self) -> None:
        # Quiesce dispatch before other lifespan components begin draining.
        if self._runner is not None and not self._runner.cancelling():
            self._runner.cancel()

    def start(self) -> None:
        if self._closing or self._runner is not None:
            raise RuntimeError("Router already started or closed")
        self.handles.recover()
        self._runner = asyncio.create_task(self._supervise(), name="router")
        self._purge_task = asyncio.create_task(self._purge_trash(), name="trash-purge")

    async def _purge_trash(self) -> None:
        """Hourly trash sweep; a single Router startup purge already ran."""
        while True:
            await asyncio.sleep(constants.TRASH_PURGE_INTERVAL_S)
            try:
                self.security.purge()
            except OSError as exc:
                log.warning("trash purge failed: %s", exc)

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._purge_task is not None:
            self._purge_task.cancel()
        self.stop_serving()
        turns = list(self._turns.values())
        for turn in turns:
            turn.cancel()
        await asyncio.gather(*(task for task in [self._purge_task, self._runner, *turns] if task is not None),
                             return_exceptions=True)
        self._runner = self._purge_task = None
        self._turns.clear()
        await self.handles.close()
