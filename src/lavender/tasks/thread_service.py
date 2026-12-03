"""Shared registered-thread operations, independent of HTTP and Router tools."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from subprocess import TimeoutExpired

from lavender.folder_registry import validate_folder_root
from lavender.models import Approval, Task
from lavender.models.api import (
    ThreadApprovalView, ThreadCancelResponse, ThreadCreateRequest, ThreadDetail, ThreadHistoryResponse,
    ThreadPromptRequest, ThreadPromptResponse, ThreadSettings, ThreadUsageView, ThreadView, ThreadsResponse,
)
from lavender.redaction import redact_output
from lavender.router.security import load_policy, user_only

from .thread_backends import CLAUDE, CODEX

REASONING_EFFORTS = {
    "pi_rpc": ("off", "minimal", "low", "medium", "high", "xhigh"),
    CODEX: ("none", "minimal", "low", "medium", "high", "xhigh"),
    CLAUDE: ("low", "medium", "high", "max"),
}


class ThreadError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def validate_settings(adapter: str, settings: ThreadSettings) -> None:
    if settings.model is not None:
        if adapter not in REASONING_EFFORTS:
            raise ThreadError(422, "This runtime does not support model selection")
        if any(not part or not part[0].isalnum() for part in settings.model.split("/")):
            raise ThreadError(422, "Invalid model identifier")
    if settings.reasoning_effort is not None and settings.reasoning_effort not in REASONING_EFFORTS.get(adapter, ()):
        raise ThreadError(422, "Unsupported reasoning_effort for this runtime")


def worktree_sandbox_reason(adapter: str) -> str | None:
    from lavender.worker.external import sandbox_enabled

    if os.name != "nt" or sandbox_enabled():
        return None
    if adapter == "pi_rpc" and os.environ.get("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED") == "1":
        return None
    return "Windows 沙箱配置不允许此运行时使用独立 worktree。"


class ThreadService:
    def __init__(self, repo, scheduler, workspace, memory, router_workspace):
        self.repo, self.scheduler = repo, scheduler
        self.workspace = Path(workspace)
        self.memory, self.router_workspace = memory, router_workspace
        self._file_slots = asyncio.Semaphore(2)

    def folder_root(self, value: str) -> str:
        db = self.workspace / "core.db" if self.repo.db_path == ":memory:" else Path(self.repo.db_path)
        try:
            return validate_folder_root(value, workspace=self.workspace, db_path=db, memory=self.memory,
                                        router_workspace=self.router_workspace,
                                        policy=load_policy(self.workspace, create=False))
        except (OSError, RuntimeError, ValueError) as exc:
            raise ThreadError(422, str(exc) if isinstance(exc, ValueError)
                              else "Folder root is not an accessible directory") from None

    async def worktree_base(self, root: str, adapter: str) -> str:
        from .worktree import capture_base_commit

        if adapter not in {"pi_rpc", CODEX}:
            raise ThreadError(422, "此运行时不支持独立 worktree。")
        if reason := worktree_sandbox_reason(adapter):
            raise ThreadError(422, reason)
        try:
            return await asyncio.to_thread(capture_base_commit, root, workspace=self.workspace)
        except (OSError, ValueError, RuntimeError, TimeoutExpired):
            raise ThreadError(422, "独立 worktree 需要有效的 Git 仓库根目录和至少一次提交。") from None

    def get(self, thread_id: str, *, conversation_id: str | None = None) -> tuple[dict, Task]:
        try:
            thread = self.repo.registered_thread(thread_id)
            task = self.repo.get(Task, thread["task_id"])
        except KeyError:
            raise ThreadError(404, "Thread not found") from None
        if conversation_id is not None and task.conversation_id != conversation_id:
            raise ThreadError(404, "Thread not found")
        return thread, task

    def list(self, *, state=None, include_archived=False, conversation_id=None) -> ThreadsResponse:
        rows = self.repo.thread_statuses(conversation_id=conversation_id)
        return ThreadsResponse(threads=[ThreadView.model_validate(row) for row in rows
                                        if (state is None or row["state"] == state)
                                        and (include_archived or not row["archived"])])

    def approvals(self, thread: dict, task: Task) -> list[ThreadApprovalView]:
        return [ThreadApprovalView.model_validate(self.repo.thread_approval_view(thread, approval))
                for approval in self.repo.list(Approval, task_id=task.id, conversation_id=task.conversation_id)]

    def detail(self, thread_id: str, *, conversation_id=None) -> ThreadDetail:
        from .worker_runner import worker_capabilities

        thread, task = self.get(thread_id, conversation_id=conversation_id)
        caps = worker_capabilities(thread["adapter"])
        return ThreadDetail.model_validate({
            **self.repo.thread_statuses(thread_id)[0],
            "root_path": thread["root_path"], "has_session": thread["session_id"] is not None,
            "directory_mode": thread["directory_mode"], "capabilities": dict(caps) if caps else None,
            "approvals": self.approvals(thread, task), "settings": self.repo.thread_settings(thread_id, task),
            "supported_reasoning_efforts": REASONING_EFFORTS.get(thread["adapter"], ()),
            "supports_model_selection": thread["adapter"] in REASONING_EFFORTS,
        })

    async def create(self, body: ThreadCreateRequest, *, speaker="user") -> ThreadDetail:
        from .runtime_probe import runtime_available

        validate_settings(body.adapter, body)
        if "adapter" in body.model_fields_set and body.adapter != "gemini_acp" and not runtime_available(body.adapter):
            raise ThreadError(409, f"{body.adapter} CLI is unavailable")
        try:
            root = self.folder_root(self.repo.registered_folder(body.folder_id)["root_path"])
        except KeyError:
            raise ThreadError(404, "Folder not found") from None
        worktree_repo = worktree_base = None
        if body.directory_mode == "worktree":
            worktree_repo = str(Path(root).resolve())
            worktree_base = await self.worktree_base(worktree_repo, body.adapter)
        try:
            thread_id = self.repo.create_thread(
                body.folder_id, goal=body.goal or body.message, role=body.role, conversation_id=body.conversation_id,
                adapter=body.adapter, directory_mode=body.directory_mode, worktree_repo=worktree_repo,
                worktree_base=worktree_base, speaker=speaker, message=body.message,
                settings=body.model_dump(include={"model", "reasoning_effort"}, exclude_none=True),
            )
        except KeyError:
            raise ThreadError(404, "Folder not found") from None
        return self.detail(thread_id)

    def prompt(self, thread_id: str, body: ThreadPromptRequest, *, speaker="user", conversation_id=None):
        _, task = self.get(thread_id, conversation_id=conversation_id)
        try:
            mode, run_id = self.scheduler.prompt_thread(task.id, body.text, speaker=speaker, mode=body.mode)
        except ValueError as exc:
            raise ThreadError(409, str(exc)) from None
        return ThreadPromptResponse(mode=mode, run_id=run_id)

    async def stop(self, thread_id: str, *, whole=False, speaker="user", conversation_id=None):
        _, task = self.get(thread_id, conversation_id=conversation_id)
        try:
            if whole:
                await self.scheduler.cancel_task(task.id, trust="user_typed" if speaker == "user" else "core")
                cancelled = True
            else:
                cancelled = await self.scheduler.cancel_run(task.id)
        except ValueError as exc:
            raise ThreadError(409, str(exc)) from None
        return ThreadCancelResponse(cancelled=cancelled, cancel_thread=whole)

    def decide(self, thread_id: str, approval_id: str, decision: str, *, speaker="user", conversation_id=None):
        thread, task = self.get(thread_id, conversation_id=conversation_id)
        try:
            approval = self.repo.get(Approval, approval_id)
        except KeyError:
            raise ThreadError(404, "Approval not found") from None
        if approval.task_id != task.id or approval.conversation_id != task.conversation_id:
            raise ThreadError(404, "Approval not found")
        if decision not in {"approved", "denied"}:
            raise ThreadError(422, "Expected approved or denied")
        try:
            if speaker == "R":
                if user_only(approval):
                    raise ThreadError(403, "This approval is user-only: the user has to decide it themselves.")
                updated = self.scheduler.decide_thread_approval_on_behalf(approval, decision)
            else:
                updated = self.scheduler.decide_thread_approval(approval, decision)
        except ThreadError:
            raise
        except ValueError as exc:
            raise ThreadError(409, str(exc)) from None
        return ThreadApprovalView.model_validate(self.repo.thread_approval_view(thread, updated))

    def history(self, thread_id: str, *, limit=20, final_only=False, mark_read=True, speaker="user", conversation_id=None):
        thread, task = self.get(thread_id, conversation_id=conversation_id)
        def read():
            entries = self.repo.thread_history(thread, task, limit=limit, final_only=final_only)
            state = self.repo.thread_statuses(thread_id)[0]
            if mark_read and state["state"] == "done_unread" and any(
                item["kind"] == "result" and item["run_id"] == state["latest_run"]["id"] for item in entries
            ):
                self.repo._event(task.conversation_id, "thread.read", {
                    "thread_id": thread_id, "task_id": task.id, "run_id": state["latest_run"]["id"], "speaker": speaker,
                }, "user_typed" if speaker == "user" else "core")
                state["state"] = "idle"
            return ThreadHistoryResponse(entries=entries, state=state["state"])
        if mark_read:
            with self.repo.task_creation_transaction():
                return read()
        return read()

    def settings(self, thread_id: str, body: ThreadSettings, *, speaker="user", conversation_id=None) -> ThreadSettings:
        thread, task = self.get(thread_id, conversation_id=conversation_id)
        with self.repo.task_creation_transaction():
            before = self.repo.thread_settings(thread_id, task)
            merged = ThreadSettings.model_validate({**before, **body.model_dump(exclude_unset=True)})
            validate_settings(thread["adapter"], merged)
            if merged.model_dump() != before:
                self.repo._event(task.conversation_id, "thread.settings_changed", {
                    "thread_id": thread_id, "task_id": task.id, **merged.model_dump(),
                }, "user_typed" if speaker == "user" else "core")
        return merged

    def archive(self, thread_id: str, *, speaker="user", conversation_id=None) -> ThreadView:
        thread, task = self.get(thread_id, conversation_id=conversation_id)
        try:
            self.repo.archive_thread(thread, task, trust="user_typed" if speaker == "user" else "core")
        except ValueError as exc:
            raise ThreadError(409, str(exc)) from None
        return ThreadView.model_validate(self.repo.thread_statuses(thread_id)[0])

    def usage(self, thread_id: str, *, conversation_id=None) -> ThreadUsageView:
        _, task = self.get(thread_id, conversation_id=conversation_id)
        rows = self.repo.connection.execute("""
            SELECT runs.id, runs.usage, EXISTS (SELECT 1 FROM events WHERE conversation_id = :conversation
                AND kind = 'worker.usage' AND json_extract(payload, '$.run_id') = runs.id) AS observed
            FROM runs WHERE task_id = :task
        """, {"task": task.id, "conversation": task.conversation_id}).fetchall()
        from lavender.models.common import Usage

        usage = [Usage.model_validate_json(row["usage"]) for row in rows]
        observed = [value for value, row in zip(usage, rows, strict=True)
                    if row["observed"] or value != Usage()]
        price_rows = self.repo.connection.execute("""
            SELECT run_id, SUM(cost_nanos) AS cost, COUNT(*) - COUNT(cost_nanos) AS unknown
            FROM model_usage_requests WHERE task_id = ? AND sent = 1 GROUP BY run_id
        """, (task.id,)).fetchall()
        by_run = {row["run_id"]: row for row in price_rows}
        costs, unpriced = [], 0
        for row, value in zip(rows, usage, strict=True):
            priced = by_run.get(row["id"])
            if priced is not None:
                if priced["cost"] is not None:
                    costs.append(priced["cost"] / 1e9)
                unpriced += bool(priced["unknown"])
            elif value.cost_usd > 0:
                costs.append(value.cost_usd)
            else:
                unpriced += 1
        return ThreadUsageView(
            **{key: sum(getattr(value, key) for value in observed) if observed else None
               for key in ("input_tokens", "cached_tokens", "output_tokens")},
            cost_usd=sum(costs) if costs else None,
            observed_runs=len(observed), unobserved_runs=len(rows) - len(observed), unpriced_runs=unpriced,
        )

    async def _inspect(self, thread_id: str, inspect, *args, conversation_id=None):
        thread, _ = self.get(thread_id, conversation_id=conversation_id)
        root = self.folder_root(thread["root_path"])
        if Path(root) != Path(thread["root_path"]):
            raise ThreadError(409, "Registered folder root has changed")
        if self._file_slots.locked():
            raise ThreadError(429, "Thread file reader is busy")
        async with self._file_slots:
            try:
                return await asyncio.to_thread(inspect, thread, Path(root), self.workspace.resolve(), *args)
            except (ValueError, OSError, RuntimeError):
                raise ThreadError(409, "Thread checkout could not be verified") from None

    async def _diff(self, thread_id: str, *, conversation_id=None):
        from .thread_diff import read_thread_diff

        return await self._inspect(thread_id, read_thread_diff, load_policy(self.workspace, create=False),
                                   conversation_id=conversation_id)

    async def diff(self, thread_id: str, *, conversation_id=None, patches=True) -> dict:
        diff = await self._diff(thread_id, conversation_id=conversation_id)
        result = diff.model_dump(mode="json", exclude={"base_commit", "thread_id", "files"})
        remaining = 4000
        files = []
        for index, item in enumerate(diff.files):
            if index >= 12:
                result["truncated"] = True
                break
            row = {"path": redact_output(item.path), "change": item.change}
            if patches:
                row["content"] = item.content
                if item.patch is not None:
                    patch = redact_output(item.patch)
                    row["patch"] = patch[:remaining]
                    result["truncated"] |= len(patch) > remaining
                    remaining -= len(row["patch"])
            files.append(row)
        return {**result, "files": files, "trust": "untrusted"}

    async def files(self, thread_id: str, *, conversation_id=None) -> dict:
        diff = await self._diff(thread_id, conversation_id=conversation_id)
        if diff.scope != "worktree":
            return {"state": "unavailable", "reason": "shared_directory_cannot_attribute_changes",
                    "files": [], "truncated": False}
        return {"state": diff.state, "reason": diff.reason, "truncated": diff.truncated,
                "files": [{"path": redact_output(item.path), "change": item.change} for item in diff.files],
                "trust": "untrusted"}

    async def git(self, thread_id: str, command: str, limit: int, *, conversation_id=None) -> dict:
        if command in {"status", "diff"}:
            return await self.diff(thread_id, conversation_id=conversation_id, patches=command == "diff")
        from .thread_diff import read_thread_log

        if command != "log" or type(limit) is not int or not 1 <= limit <= 20:
            raise ThreadError(422, "Unsupported read-only Git inspection")
        result = await self._inspect(thread_id, read_thread_log, limit, conversation_id=conversation_id)
        for commit in result["commits"]:
            commit["subject"] = redact_output(commit["subject"])
        return {**result, "trust": "untrusted"}
