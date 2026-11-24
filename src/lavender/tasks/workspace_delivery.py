"""Core-only delivery from accepted shared artifacts to exact workspace paths."""

from __future__ import annotations

import hashlib
import ntpath
import os
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from lavender.artifacts import internal_path
from lavender.constants import WORKSPACE_DELIVERY_TOOL
from lavender.db.repository import workspace_delivery_binding
from lavender.models import Approval, Brief, Run, Task
from lavender.redaction import redact

from .snapshots import safe_task_path, validate_relative_subpath

if TYPE_CHECKING:
    from lavender.router.core import Router

PATHS_KEY = "workspace_delivery_paths"
MAX_PATHS = 20
MAX_BYTES = 16 * 1024 * 1024
PREVIEW_BYTES = 2048
_WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])", re.I)


def delivery_paths(raw: object) -> list[str]:
    if not isinstance(raw, list) or len(raw) > MAX_PATHS:
        raise ValueError(f"proposed_write_paths must be a list of at most {MAX_PATHS} exact workspace-relative file paths")
    seen: set[str] = set()
    for path in raw:
        if (not isinstance(path, str) or not path or len(path) > 512 or ntpath.splitdrive(path)[0]
                or any(ch in '\\:*?"<>|[]' or ord(ch) < 32 or ord(ch) == 127 for ch in path)
                or internal_path(path) or any(
                    not part or part != part.strip() or part.endswith(".")
                    or _WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0].rstrip())
                    for part in path.split("/"))):
            raise ValueError("proposed_write_paths must contain exact workspace-relative POSIX file paths, not globs")
        # Do not allow Windows aliases or a file and its own subdirectory.
        folded = path.casefold()
        if any(folded == other or folded.startswith(other + "/") or other.startswith(folded + "/")
               for other in seen):
            raise ValueError("proposed_write_paths contains duplicate or overlapping paths")
        seen.add(folded)
    return list(raw)


def run_paths(repo, task: Task, brief: Brief) -> list[str]:
    """Only opt-in top-level briefs, not legacy step write_globs or child context."""
    paths = (brief.context.get("extra", {}).get(PATHS_KEY) if task.kind == "multi_step"
             else brief.context.get(PATHS_KEY))
    if not paths or not task.one_shot or task.parent_task_id is not None or task.kind not in {"single_step", "multi_step"}:
        return []
    mandate = repo.current_mandate(task.id)
    if mandate is None or mandate.proposed_write_paths != paths:
        return []
    return delivery_paths(paths)


class DeliveryConflict(ValueError):
    pass


@dataclass(frozen=True)
class DeliveryFile:
    digest: str
    size: int
    data: bytes


def _read_file(path: Path, *, content: bool = False) -> DeliveryFile:
    from .worker_runner import _open_nofollow_plain_read

    fd, before = _open_nofollow_plain_read(path)
    preview = bytearray()
    digest = hashlib.sha256()
    size = 0
    with os.fdopen(fd, "rb") as stream:
        if before.st_size > MAX_BYTES:
            raise ValueError("文件超过 16 MiB")
        while chunk := stream.read(64 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError("文件超过 16 MiB")
            digest.update(chunk)
            preview.extend(chunk if content else chunk[:max(0, PREVIEW_BYTES - len(preview))])
        after = os.fstat(stream.fileno())
    if (size, after.st_mtime_ns, after.st_size) != (before.st_size, before.st_mtime_ns, before.st_size):
        raise DeliveryConflict("文件在检查期间发生变化")
    return DeliveryFile(digest.hexdigest(), size, bytes(preview))


def _preview(file: DeliveryFile) -> str:
    try:
        text = file.data.decode("utf-8", errors="strict" if file.size <= PREVIEW_BYTES else "replace")
    except UnicodeDecodeError:
        return "非 UTF-8 文件；请查阅任务共享产物。"
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        return "二进制文件；请查阅任务共享产物。"
    return redact(text) + ("\n…（仅显示开头）" if file.size > PREVIEW_BYTES else "")


class WorkspaceDelivery:
    def __init__(self, router: Router):
        self.router = router
        self.repo = router.repo

    def _target(self, path: str) -> Path:
        from lavender.router.workspace import safe_workspace_path

        root = self.router.router_workspace
        # Also fail closed if the workspace root is replaced or if it overlaps task storage.
        core = self.router.workspace
        target = safe_workspace_path(root, path)
        safe_task_path(root, root / path, allow_missing=True)
        if root == core or any(target.is_relative_to(core / name) for name in ("tasks", ".lavender", "memory")):
            raise ValueError("目标不在独立的工作区内")
        return target

    def _source(self, task: Task, path: str) -> Path:
        root = self.router.workspace / "tasks" / task.id
        shared = safe_task_path(self.router.workspace, root / "shared")
        file, _ = validate_relative_subpath(shared, path)
        return file

    @staticmethod
    def _baseline(target: Path) -> DeliveryFile | None:
        try:
            return _read_file(target)
        except FileNotFoundError:
            return None

    def _security(self, conversation_id: str, path: str):
        from lavender.router.tools import ToolContext, TurnState
        from lavender.router.workspace import workspace_tools

        # This is the built-in ws_write policy, never a model-supplied tool implementation.
        tool = next(tool for tool in workspace_tools({}) if tool.name == "ws_write")
        context = ToolContext(self.router, conversation_id, tool, {"path": path}, [], TurnState())
        gate = self.router.security.inspect(context)
        if gate.decision == "deny":
            self.router.security.record_denied(context, gate)
            raise ValueError("TASK-22 安全策略不允许写入此路径")
        context.security["decision"] = "approve"  # This action always requires a direct user decision.
        return context

    def propose(self, task: Task, run: Run, paths: list[str], promoted: list[dict]) -> tuple[list[Approval], list[str]]:
        files = {item["path"]: item for item in promoted}
        approvals, skipped = [], []
        for path in paths:
            if path not in files:
                skipped.append(path)
                continue
            try:
                target = self._target(path)
                self._security(task.conversation_id, path)
                source = _read_file(self._source(task, path))
                if (source.digest, source.size) != (files[path]["sha256"], files[path]["size"]):
                    raise DeliveryConflict("共享产物已变动")
                baseline = self._baseline(target)
            except (ValueError, OSError):
                skipped.append(path)
                continue
            approvals.append(Approval(conversation_id=task.conversation_id, task_id=task.id,
                                      tool_name=WORKSPACE_DELIVERY_TOOL, action_tiers=[], arguments={
                "run_id": run.id, "path": path, "operation": "overwrite" if baseline else "create",
                "size": source.size, "sha256": source.digest,
                "baseline_sha256": baseline.digest if baseline else None,
                "baseline_size": baseline.size if baseline else None,
                "preview": _preview(source), "workspace": str(self.router.router_workspace),
            }))
        return approvals, skipped

    def _verified(self, approval: Approval, events) -> bool:
        if (approval.task_id is None or self.repo.get(Approval, approval.id) != approval
                or approval.status not in {"approved", "denied"}):
            return False
        payload = approval.model_dump(mode="json")
        binding = workspace_delivery_binding(approval)
        proposed = next((e.id for e in events if e.kind == "workspace.delivery_proposed" and e.trust == "core"
                         and e.payload.get("approval_id") == approval.id and e.payload.get("binding") == binding), None)
        return proposed is not None and any(
            e.id > proposed and e.kind == "approval.decided" and e.trust == "user_typed" and e.payload == payload
            for e in events
        )

    def _outcome(self, approval: Approval, status: str, message: str) -> dict:
        args = approval.arguments
        payload = {"approval_id": approval.id, "task_id": approval.task_id, "run_id": args["run_id"],
                   "path": args["path"], "status": status, "summary": message}
        self.repo.append_event(approval.conversation_id, "workspace.delivery_finished", payload)
        self.repo.reply(approval.conversation_id, message, [], trust="core")
        return payload

    async def decide(self, approval: Approval) -> dict:
        from lavender.router.tools import resource_key

        path = approval.arguments.get("path")
        events = self.repo.events(conversation_id=approval.conversation_id)
        if approval.tool_name != WORKSPACE_DELIVERY_TOOL or not self._verified(approval, events):
            raise ValueError("落盘提议没有可信的用户决定")
        delivery_paths([path])
        key = resource_key("file:" + str(self.router.router_workspace / path), self.router.workspace)
        async with self.router.handles.acquire([key]):
            events = self.repo.events(conversation_id=approval.conversation_id)
            for e in reversed(events):
                if e.trust != "core" or e.payload.get("approval_id") != approval.id:
                    continue
                if e.kind == "workspace.delivery_finished":
                    return e.payload
                if e.kind == "workspace.delivery_claimed":
                    return self._outcome(approval, "interrupted", f"{path} 的上一次落盘中断。请检查工作区后重新提议；不会重复写入。")
            if approval.status == "denied":
                return self._outcome(approval, "denied", f"未落盘：{path}。产物仍保留在任务的共享区。")
            try:
                self._apply(approval)
            except DeliveryConflict as exc:
                return self._outcome(approval, "conflict", f"未落盘：{path}。{exc}，请重新提议。")
            except (KeyError, ValueError, OSError):
                return self._outcome(approval, "blocked", f"未落盘：{path}。路径、权限或写入检查未通过；产物仍在共享区。")
            return self._outcome(approval, "written", f"已落盘到工作区：{path}。")

    def _apply(self, approval: Approval) -> None:
        from lavender.router.security import snapshot_version
        from lavender.router.workspace import safe_workspace_path

        args = approval.arguments
        path = args["path"]
        task = self.repo.get(Task, approval.task_id)
        run = self.repo.get(Run, args["run_id"])
        latest = self.repo.current_brief(task.id)
        runs = self.repo.list(Run, task_id=task.id)
        if (task.status != "completed" or run.task_id != task.id or run.status != "delivered"
                or not runs or runs[-1].id != run.id
                or latest is None or latest.id != run.brief_id or path not in run_paths(self.repo, task, latest)
                or task.conversation_id != approval.conversation_id
                or args["workspace"] != str(self.router.router_workspace)):
            raise DeliveryConflict("任务、计划或工作区已变化")
        scopes = self.repo.revoked_scopes(task.conversation_id)
        # Honor existing conversation revocations without calling a model during approval.
        from lavender.router.tools import resource_key
        target = self._target(path)
        scoped_key = resource_key("file:" + str(target), self.router.workspace)
        if scopes & {"*", "ws_write", WORKSPACE_DELIVERY_TOOL, scoped_key}:
            raise ValueError("写入权限已撤回")
        context = self._security(task.conversation_id, path)
        baseline = self._baseline(target)
        if (baseline.digest if baseline else None) != args["baseline_sha256"]:
            raise DeliveryConflict("目标文件已变化")
        source = _read_file(self._source(task, path), content=True)
        if (source.digest, source.size) != (args["sha256"], args["size"]):
            raise DeliveryConflict("共享产物已变化")
        root = self.router.router_workspace
        if baseline is not None:
            safe_task_path(root, root / ".versions" / path, allow_missing=True)
            safe_workspace_path(root, f".versions/{path}")
        self.repo.append_event(task.conversation_id, "workspace.delivery_claimed", {
            "approval_id": approval.id, "task_id": task.id, "run_id": run.id,
        })
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = None
        try:
            with NamedTemporaryFile(dir=target.parent, prefix=".lavender-delivery-", delete=False) as stream:
                staging = Path(stream.name)
                stream.write(source.data)
                stream.flush()
                os.fsync(stream.fileno())
            def check_baseline():
                current = self._baseline(self._target(path))
                if (current.digest if current else None) != args["baseline_sha256"]:
                    raise DeliveryConflict("目标文件已变化")

            check_baseline()
            if baseline is not None:
                snapshot_version(root, path, target)
                check_baseline()
                os.replace(staging, target)
            elif os.name == "nt":
                try:
                    staging.rename(target)  # Windows rename never replaces an existing target.
                except FileExistsError as exc:
                    raise DeliveryConflict("目标文件已出现") from exc
            else:
                try:
                    target.hardlink_to(staging)  # Atomic creation without clobbering an intervening writer.
                except FileExistsError as exc:
                    raise DeliveryConflict("目标文件已出现") from exc
        finally:
            if staging is not None:
                staging.unlink(missing_ok=True)
        self.router.security.after(context, {"path": path, "bytes": source.size})
        self.router.security.reset_breaker()
