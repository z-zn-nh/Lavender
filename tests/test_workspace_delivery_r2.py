"""Focused W5ae approval lifecycle regression coverage."""
import asyncio
from contextlib import asynccontextmanager
import pytest
import httpx

from lavender.constants import WORKSPACE_DELIVERY_TOOL
from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.models import Approval, Brief, Run, Task
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.router.workspace import workspace_tools
from lavender.tasks import Scheduler
from lavender.tasks.tools import script_task_tools, worker_task_tools, _cancel_task_without_scheduler
from test_core_budget import HOST, reply, wire
from test_task_usage_guard import events_of
from test_worker_budget import setup, tool_turn

PATH = "reports/findings.md"
CONTENT = "# Findings\naccepted\n"


def build_router(repo, tmp_path, scheduler=None):
    return Router(repo, FakeModelClient([]), [*script_task_tools(), *worker_task_tools(), *workspace_tools({})],
                  workspace=tmp_path, router_workspace=tmp_path / "router-workspace", scheduler=scheduler)


def builtin(repo, tmp_path, monkeypatch):
    scheduler, _, _, _ = setup(repo, tmp_path)
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", HOST)
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "test-key")
    monkeypatch.setenv("LAVENDER_WORKER_MODEL", "worker-model")
    wire(monkeypatch, tool_turn([
        ("write_file", {"path": PATH, "content": CONTENT}),
    ]), reply(call=("finish", {"status": "delivered", "summary": "done", "artifacts": [PATH]})))
    return scheduler


async def create_and_deliver(repo, router):
    scheduler = router.scheduler
    message, _ = repo.receive_message("chat", "Research and save a report")
    tool = router.tools["create_worker_task"]
    args = {"goal": "Research", "proposed_write_paths": [PATH]}
    created = await tool.execute(ToolContext(router, "chat", tool, args, [message.id], TurnState()), args)
    task = repo.get(Task, created["task_id"])
    async with asyncio.timeout(25):
        while repo.get(Task, task.id).status not in {"completed", "waiting_user", "failed"}:
            scheduler.tick()
            await asyncio.sleep(.05)
    assert repo.get(Run, created["run_id"]).status == "delivered"
    return task, repo.get(Run, created["run_id"])


async def test_old_run_delivery_is_rejected_and_resume_closes_pending_approval_core(repo, tmp_path, monkeypatch):
    scheduler = builtin(repo, tmp_path, monkeypatch)
    router = build_router(repo, tmp_path, scheduler)
    try:
        task, old_run = await create_and_deliver(repo, router)
        approval, = repo.list(Approval, task_id=task.id, tool_name=WORKSPACE_DELIVERY_TOOL)
        repo.add(Run(task_id=task.id, brief_id=old_run.brief_id, status="delivered"))
        with pytest.raises(ValueError, match="任务、计划或工作区已变化"):
            router.workspace_delivery._apply(approval)
        assert not (router.router_workspace / PATH).exists()
    finally:
        await router.close()
        await scheduler.close()


async def test_resume_closes_old_workspace_approval_with_core_trust(repo, tmp_path, monkeypatch):
    scheduler = builtin(repo, tmp_path, monkeypatch)
    router = build_router(repo, tmp_path, scheduler)
    try:
        task, _ = await create_and_deliver(repo, router)
        approval, = repo.list(Approval, task_id=task.id, tool_name=WORKSPACE_DELIVERY_TOOL)
        assert repo.queue_dossier_resume(task, repo.current_brief(task.id)) is not None
        assert repo.get(Approval, approval.id).status == "denied"
        decision, = [e for e in events_of(repo, "approval.decided") if e.payload["id"] == approval.id]
        assert decision.trust == "core"
    finally:
        await router.close()
        await scheduler.close()


async def test_cancel_without_scheduler_closes_pending_workspace_approval(repo, tmp_path, monkeypatch):
    scheduler = builtin(repo, tmp_path, monkeypatch)
    router = build_router(repo, tmp_path, scheduler)
    try:
        task, _ = await create_and_deliver(repo, router)
        approval, = repo.list(Approval, task_id=task.id, tool_name=WORKSPACE_DELIVERY_TOOL)
        _cancel_task_without_scheduler(repo, task.id, trust="core")
        assert repo.get(Approval, approval.id).status == "denied"
        decision, = [e for e in events_of(repo, "approval.decided") if e.payload["id"] == approval.id]
        assert decision.trust == "core"
    finally:
        await router.close()
        await scheduler.close()
