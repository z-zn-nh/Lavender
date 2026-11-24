"""W5ae: real core delivery and Inbox decisions with fake Worker models/CLI."""

import asyncio
from contextlib import asynccontextmanager, closing
import json
import sqlite3
import sys

import httpx
import pytest

from lavender.constants import WORKSPACE_DELIVERY_TOOL
from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.models import Approval, Brief, Result, Run, Task, Ticket
from lavender.router import Router
from lavender.router.security import list_versions, read_version, user_only
from lavender.router.tools import ToolContext, TurnState
from lavender.router.workspace import workspace_tools
from lavender.server import create_app
from lavender.tasks import Scheduler
from lavender.tasks.tools import script_task_tools, worker_task_tools

from test_core_budget import HOST, reply, wire
from test_task_usage_guard import events_of
from test_worker_budget import setup, tool_turn

PATH = "reports/findings.md"
EXTRA = "reports/not-approved.md"
CONTENT = "# Findings\naccepted\n"
FAKE_PI = r'''
import json
from pathlib import Path
import sys

session_dir = Path(sys.argv[sys.argv.index("--session-dir") + 1])
session_dir.joinpath("delivery.jsonl").write_text('{"type":"session","id":"delivery"}\n', encoding="utf-8")


def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)


for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "prompt":
        continue
    emit("response", id=req["id"], command="prompt", success=True, data={"disposition":"started"})
    emit("agent_start")
    emit("turn_start")
    assert "Private artifacts for workspace delivery" in req["message"]
    assert "Do not write the user's workspace" in req["message"]
    Path("reports").mkdir(exist_ok=True)
    Path("reports/findings.md").write_bytes(b"# Findings\naccepted\n")
    Path("reports/not-approved.md").write_bytes(b"private only")
    report = {"status":"delivered", "summary":"found results", "artifacts":["reports/findings.md", "reports/not-approved.md"]}
    msg = {"role":"assistant", "content":[{"type":"text", "text":"LAVENDER_REPORT " + json.dumps(report)}], "stopReason":"stop"}
    emit("message_end", message=msg)
    emit("turn_end", message=msg, toolResults=[])
    emit("agent_end", messages=[msg], willRetry=False)
    emit("agent_settled", aborted=False)
'''


def build_router(repo, tmp_path, scheduler=None):
    return Router(repo, FakeModelClient([]), [*script_task_tools(), *worker_task_tools(), *workspace_tools({})],
                  workspace=tmp_path, router_workspace=tmp_path / "router-workspace", scheduler=scheduler)


@asynccontextmanager
async def inbox(repo, router):
    app = create_app(workspace=router.workspace)
    app.state.repo, app.state.router = repo, router
    app.state.usage_guard = router.scheduler.usage_guard if router.scheduler else None
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        yield client


async def create_and_deliver(repo, router, *, pi=False, multi=False, paths=None):
    scheduler = router.scheduler
    message, _ = repo.receive_message("chat", "Research in the background and save reports/findings.md")
    tool = router.tools["create_multi_step_task" if multi else "create_worker_task"]
    args = {"goal": "Research and produce a report", "proposed_write_paths": paths or [PATH]}
    if pi:
        args["worker_kind"] = "pi_rpc"
    if multi:
        args["steps"] = [{"id": "research", "goal": "Research and write", "write_globs": ["reports/**"]}]
    created = await tool.execute(ToolContext(router, "chat", tool, args, [message.id], TurnState()), args)
    task = repo.get(Task, created["task_id"])
    assert repo.current_mandate(task.id).proposed_write_paths == args["proposed_write_paths"]
    assert repo.current_mandate(task.id).write_paths == repo.get(Brief, created["brief_id"]).permissions.write_paths == []
    async with asyncio.timeout(25):
        while repo.get(Task, task.id).status not in {"completed", "waiting_user", "failed"}:
            scheduler.tick()
            await asyncio.sleep(0.05)
    run = repo.get(Run, created["run_id"])
    assert run.status == "delivered", [e.payload for e in events_of(repo, "run.failed")]
    runs = repo.list(Run, task_id=task.id)
    worker_run = repo.list(Run, task_id=repo.list(Task, parent_task_id=task.id)[0].id)[-1] if multi else runs[-1]
    ticket_path = router.workspace / ".lavender" / "runs" / worker_run.id / "ticket.json"
    ticket = Ticket.model_validate_json(ticket_path.read_bytes())
    assert ticket.permissions.write_paths == ticket.permissions.actions == []
    assert ticket.context["workspace_delivery"]["artifact_paths"] == ([PATH] if paths is None else paths)
    return task, run


def builtin(repo, tmp_path, monkeypatch):
    scheduler, _, _, _ = setup(repo, tmp_path)
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", HOST)
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "test-key")
    monkeypatch.setenv("LAVENDER_WORKER_MODEL", "worker-model")
    wire(monkeypatch, tool_turn([
        ("write_file", {"path": PATH, "content": CONTENT}),
        ("write_file", {"path": EXTRA, "content": "private only"}),
    ]), reply(call=("finish", {"status": "delivered", "summary": "found results", "artifacts": [PATH, EXTRA]})))
    return scheduler


@pytest.mark.parametrize("mode", ["create", "deny", "overwrite", "conflict", "restart", "source-change", "appeared"])
async def test_workspace_delivery_inbox(repo, tmp_path, monkeypatch, mode):
    scheduler = builtin(repo, tmp_path, monkeypatch)
    router = build_router(repo, tmp_path, scheduler)
    target = router.router_workspace / PATH
    target.parent.mkdir(parents=True)
    if mode in {"overwrite", "conflict"}:
        target.write_bytes(b"old content")
    try:
        task, run = await create_and_deliver(repo, router)
        shared = tmp_path / "tasks" / task.id / "shared" / PATH
        assert shared.read_bytes() == CONTENT.encode()
        assert (tmp_path / "tasks" / task.id / "shared" / EXTRA).is_file()
        assert "工作区尚未写入" in repo.list(Result, task_id=task.id)[-1].summary
        approval, = repo.list(Approval, task_id=task.id, tool_name=WORKSPACE_DELIVERY_TOOL)
        assert user_only(approval)
        assert approval.arguments["run_id"] == run.id
        assert approval.arguments["path"] == PATH
        assert approval.arguments["size"] == len(CONTENT.encode()) and "accepted" in approval.arguments["preview"]
        assert approval.arguments["operation"] == ("overwrite" if target.exists() else "create")
        if mode in {"conflict", "appeared"}:
            target.write_bytes(b"changed before approval")
        if mode == "source-change":
            shared.chmod(0o666)
            shared.write_bytes(b"changed shared file")
        url = f"/inbox/{task.id}/actions"
        action = {"action": "reject" if mode == "deny" else "approve", "approval_id": approval.id}

        async def verify(active_repo, active_router):
            async with inbox(active_repo, active_router) as client:
                assert (await client.get(f"/tasks/{task.id}")).json()["dossier_state"]["state"] == "need_approval"
                assert (await client.get(f"/inbox/{task.id}")).json()["approvals"][0]["id"] == approval.id
                assert (await client.post(url, json=action, headers={"Origin": "https://wrong.invalid"})).status_code == 403
                if mode == "create":
                    response, repeated = await asyncio.gather(client.post(url, json=action), client.post(url, json=action))
                else:
                    response = await client.post(url, json=action)
                    repeated = await client.post(url, json=action)
                assert response.status_code == 200, response.text
                result = response.json()["result"]["delivery"]
                assert result["status"] == {"deny": "denied", "conflict": "conflict", "appeared": "conflict",
                                            "source-change": "conflict"}.get(mode, "written")
                assert repeated.status_code == 200 and repeated.json() == response.json()
                receipt, = events_of(active_repo, "workspace.delivery_finished")
                assert receipt.trust == "core" and receipt.payload == result
                detail = (await client.get(f"/inbox/{task.id}")).json()
                assert detail["approvals"] == []
                assert [e["payload"] for e in detail["events"] if e["kind"] == receipt.kind] == [result]
                notice, = events_of(active_repo, "reply.created")
                assert notice.trust == "core" and notice.payload["text"] == result["summary"]
                assert (await client.get(f"/tasks/{task.id}")).json()["dossier_state"]["state"] == "ready"
                assert not (active_router.router_workspace / EXTRA).exists()
                if result["status"] == "written":
                    assert target.read_bytes() == CONTENT.encode()
                    audit, = events_of(active_repo, "security.action")
                    assert audit.payload["decision"] == "approve"
                    if mode == "overwrite":
                        version, = list_versions(active_router.router_workspace, PATH)
                        assert read_version(active_router.router_workspace, PATH, version["version"]) == b"old content"
                elif mode in {"conflict", "appeared"}:
                    assert target.read_bytes() == b"changed before approval" and "重新提议" in result["summary"]
                else:
                    assert not target.exists() and "未落盘" in result["summary"]
                assert shared.exists()

        if mode == "restart":
            await scheduler.close()
            await router.close()
            with closing(Repository(tmp_path / "core.db")) as reopened:
                recovered = build_router(reopened, tmp_path)
                try:
                    await verify(reopened, recovered)
                finally:
                    await recovered.close()
        else:
            await verify(repo, router)
    finally:
        await router.close()
        await scheduler.close()


@pytest.mark.parametrize(("pi", "multi"), [(True, False), (True, True), (False, True)])
async def test_worker_kinds_only_propose_accepted_exact_artifact(repo, tmp_path, monkeypatch, pi, multi):
    if pi:
        script = tmp_path / "fake_delivery_pi.py"
        script.write_text(FAKE_PI, encoding="utf-8")
        monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([sys.executable, "-B", str(script)]))
        monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
        monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
        monkeypatch.setenv("LAVENDER_PI_SEED_HOME", str(tmp_path / "empty-seed"))
        for key in ("LAVENDER_PI_PROVIDER", "LAVENDER_PI_MODEL"):
            monkeypatch.delenv(key, raising=False)
        scheduler = Scheduler(repo, tmp_path)
    else:
        scheduler = builtin(repo, tmp_path, monkeypatch)
    router = build_router(repo, tmp_path, scheduler)
    try:
        task, _ = await create_and_deliver(repo, router, pi=pi, multi=multi)
        approval, = repo.list(Approval, tool_name=WORKSPACE_DELIVERY_TOOL)
        assert approval.task_id == task.id and approval.arguments["path"] == PATH
        assert not (router.router_workspace / PATH).exists()
        decided = repo.decide_approval(approval.id, "approved")
        assert await router.apply_approval(decided)
        assert (router.router_workspace / PATH).read_bytes() == CONTENT.encode()
        assert not (router.router_workspace / EXTRA).exists()
    finally:
        await router.close()
        await scheduler.close()


def test_delivery_transaction_rolls_back_all_rows_and_events(repo, tmp_path):
    task = repo.add(Task(conversation_id="chat", goal="Report", kind="single_step", one_shot=True, status="running"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    result = Result(task_id=task.id, run_id=run.id, summary="Report delivered")
    approvals = [Approval(conversation_id=task.conversation_id, task_id=task.id, tool_name=WORKSPACE_DELIVERY_TOOL,
                          action_tiers=[], arguments={"run_id": run.id, "path": path}) for path in (PATH, EXTRA)]
    with repo.connection:
        repo.connection.execute("""
            CREATE TEMP TRIGGER fail_second_delivery BEFORE INSERT ON approvals
            WHEN json_extract(NEW.arguments, '$.path') = 'reports/not-approved.md'
            BEGIN SELECT RAISE(ABORT, 'test: second card insert failed'); END
        """)
    previous_events = repo.events()
    with pytest.raises(sqlite3.IntegrityError, match="second card insert failed"):
        repo.finish_run(run.id, "delivered", workspace_delivery=(result, {}, approvals))

    with closing(Repository(tmp_path / "core.db")) as reopened:
        assert reopened.get(Task, task.id) == task and reopened.get(Run, run.id) == run
        assert not reopened.list(Result, task_id=task.id) and not reopened.list(Approval, task_id=task.id)
        assert reopened.events() == previous_events


async def test_cancel_with_pending_delivery_closes_card_and_refuses_late_approval(repo, tmp_path, monkeypatch):
    scheduler = builtin(repo, tmp_path, monkeypatch)
    router = build_router(repo, tmp_path, scheduler)
    try:
        task, _ = await create_and_deliver(repo, router)
        approval, = repo.list(Approval, task_id=task.id)
        url = f"/inbox/{task.id}/actions"
        async with inbox(repo, router) as client:
            response = await client.post(url, json={"action": "cancel"})
            assert response.status_code == 200, response.text
            task_view = (await client.get(f"/tasks/{task.id}")).json()
            assert task_view["dossier_state"]["state"] == "cancelled"
            detail = (await client.get(f"/inbox/{task.id}")).json()
            assert detail["approvals"] == detail["cards"] == []
            items = (await client.get("/inbox")).json()["tasks"]
            assert not any(item["task_id"] == task.id and item["needs_user"] for item in items)
            response = await client.post(url, json={"action": "approve", "approval_id": approval.id})
            assert response.status_code == 409
        assert repo.get(Approval, approval.id).status == "denied"
        assert not (router.router_workspace / PATH).exists()
        assert (tmp_path / "tasks" / task.id / "shared" / PATH).read_bytes() == CONTENT.encode()
    finally:
        await router.close()
        await scheduler.close()


async def test_delivery_policy_deny_rechecked_on_apply(repo, tmp_path, monkeypatch):
    scheduler = builtin(repo, tmp_path, monkeypatch)
    router = build_router(repo, tmp_path, scheduler)
    try:
        task, _ = await create_and_deliver(repo, router)
        approval, = repo.list(Approval, task_id=task.id)
        (tmp_path / "security-policy.json").write_text('{"actions":{"write":"deny"}}', encoding="utf-8")
        reopened_router = build_router(repo, tmp_path)
        try:
            forged = approval.model_copy(update={"status": "approved"})
            assert not await reopened_router.apply_approval(forged)
            decided = repo.decide_approval(approval.id, "approved")
            assert not await reopened_router.apply_approval(decided)
            assert not (router.router_workspace / PATH).exists()
            assert events_of(repo, "security.action")[-1].payload["decision"] == "deny"
        finally:
            await reopened_router.close()
    finally:
        await router.close()
        await scheduler.close()
