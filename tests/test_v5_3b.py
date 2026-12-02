"""Local-only v5 Pi threads, including the adapter subprocess and restart."""

import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import pytest

from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.models import Approval, Brief, Feedback, Message, Run, Task
from lavender.models.common import utcnow
from lavender.router.security import POLICY_NAME
from lavender.router.tools import ToolContext, TurnState
from lavender.server import create_app
from lavender.tasks import Scheduler, worker_capabilities, worker_runner
from lavender.tasks.pi_lifecycle import CHECKPOINT, session_file, unread_facts
from lavender.tasks.tools import _answer_task, _cancel_task, _give_feedback, _retry_task
from lavender.worker import pi_rpc
from conftest import classify
from test_pi_rpc_runner import configure
from test_pi_rpc_worker import FAKE_PI, records
from test_v5_2a_worker_admission import register


@pytest.fixture
def roots(tmp_path):
    core, folder = tmp_path / "c", tmp_path / "f"
    core.mkdir()
    folder.mkdir()
    return core, folder


def local_app(core):
    app = create_app(core / "test.db", FakeModelClient([]), workspace=core)
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301))
    return app, client


@pytest.fixture
def api(roots):
    core, folder = roots
    app, client = local_app(core)
    with patch.object(Scheduler, "start"):
        with client:
            yield app, client, core, folder


def create(client, folder, **kwargs):
    registration = client.post("/folders", json={"root_path": str(folder)})
    assert registration.status_code == 200, registration.text
    response = client.post("/threads", json={"folder_id": registration.json()["id"],
                                            "goal": " inspect files ", **kwargs})
    assert response.status_code == 201, response.text
    return response.json()


def task_thread(repo, folder, **kwargs):
    folder_id = repo.register_folder(str(folder))["id"]
    thread_id = repo.create_thread(folder_id, role="writer", goal="inspect files", conversation_id="default", **kwargs)
    thread = repo.registered_thread(thread_id)
    return thread, repo.list(Run, task_id=thread["task_id"])[0]


def test_local_api_creation_and_projection(api):
    app, client, _, folder = api
    detail = create(client, folder, role="reviewer", conversation_id=" thread-chat ")
    key = detail["id"]
    assert client.get(f"/threads/{key}").json() == detail
    listed, = client.get("/threads").json()["threads"]
    fields = ["id", "folder_id", "task_id", "adapter", "role", "generation",
              "goal", "status", "state", "archived", "active", "pending_approvals", "created_at", "latest_run"]
    assert listed == {name: detail[name] for name in fields}
    assert detail["goal"] == "inspect files" and detail["pending_approvals"] == 0
    assert detail["status"] == "open" and detail["active"] and not detail["has_session"]
    assert detail["latest_run"]["status"] == "pending"
    assert detail["capabilities"] == dict(worker_capabilities("pi_rpc"))
    assert "checkpoint" not in detail and "session_id" not in detail
    task = client.portal.call(app.state.repo.get, Task, detail["task_id"])
    brief = client.portal.call(app.state.repo.current_brief, task.id)
    assert (task.goal, task.kind, task.one_shot, task.conversation_id) == ("inspect files", "single_step", True, "thread-chat")
    assert brief.version == 1 and brief.context["thread"] == {"folder_id": detail["folder_id"], "role": "reviewer"}
    assert not brief.permissions.write_paths and not brief.permissions.actions
    assert client.delete(f"/folders/{detail['folder_id']}").status_code == 409
    assert client.post(f"/threads/{key}/prompt", json={"text": "pending"}).status_code == 409
    remote_peer = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 50301))
    for method, path, body in [("POST", "/threads", {"folder_id": detail["folder_id"], "goal": "valid"}),
                               ("GET", "/threads", None), ("GET", f"/threads/{key}", None),
                               ("POST", f"/threads/{key}/prompt", {"text": "valid"}),
                               ("POST", f"/threads/{key}/cancel", {})]:
        for system, headers in [(client, {"Origin": "https://remote.example"}),
                                (client, {"Host": "remote.example"}), (remote_peer, {})]:
            reply = system.request(method, path, json=body, headers=headers)
            assert reply.status_code == 403, (method, path, headers, reply.text)
    remote_peer.close()
    assert client.get(f"/threads/{key}").json() == detail
    assert client.post("/threads", json={"folder_id": "missing", "goal": "valid"}).status_code == 404
    assert client.get("/threads/missing").status_code == 404
    assert client.post("/threads/missing/prompt", json={"text": "valid"}).status_code == 404
    assert client.post("/threads/missing/cancel", json={}).status_code == 404
    for bad in ({"goal": " \n "}, {"role": "admin"}, {"adapter": "codex"}, {"conversation_id": " \t "}):
        assert client.post("/threads", json={"folder_id": detail["folder_id"], "goal": "valid", **bad}).status_code == 422
    assert client.post(f"/threads/{key}/prompt", json={"text": "  "}).status_code == 422
    folder.rmdir()
    assert client.post("/threads", json={"folder_id": detail["folder_id"], "goal": "valid"}).status_code == 422


def test_legacy_task_and_inbox_routes_hide_threads(api):
    app, client, _, folder = api
    repo = app.state.repo
    detail = create(client, folder)
    task_id = detail["task_id"]
    legacy = client.portal.call(repo.add, Task(conversation_id="default", goal="ordinary task"))

    def snapshot():
        return (repo.get(Task, task_id), repo.registered_thread(detail["id"]), repo.list(Brief, task_id=task_id),
                repo.list(Run, task_id=task_id), repo.list(Feedback, task_id=task_id), repo.events())

    before = client.portal.call(snapshot)
    assert [view["task"]["id"] for view in client.get("/tasks").json()["tasks"]] == [legacy.id]
    assert [view["task_id"] for view in client.get("/inbox?all=true").json()["tasks"]] == [legacy.id]
    assert not client.get("/inbox").json()["tasks"]
    for method, path, data in [
        ("GET", f"/tasks/{task_id}", None), ("POST", f"/tasks/{task_id}/viewed", None),
        ("POST", f"/tasks/{task_id}/unarchive", None), ("GET", f"/inbox/{task_id}", None),
        *(("POST", f"/inbox/{task_id}/actions", body) for body in [
            {"action": "retry"}, {"action": "cancel"},
            {"action": "feedback", "mode": "immediate", "text": "change", "goal": "rewrite"},
        ]),
    ]:
        reply = client.request(method, path, json=data)
        assert reply.status_code == 404 and reply.json() == {"detail": "Task not found"}
    assert client.portal.call(snapshot) == before
    assert client.get(f"/tasks/{legacy.id}").status_code == 200
    assert client.get(f"/inbox/{legacy.id}").status_code == 200


def test_router_excludes_threads_from_lookups_and_correction_routing(api, monkeypatch):
    app, client, _, folder = api
    router, repo = app.state.router, app.state.repo
    detail = create(client, folder)
    task_id = detail["task_id"]
    monkeypatch.setattr(router, "_chat", AsyncMock(side_effect=classify("correction")))

    async def check():
        assert not repo.hot_dossiers("default")
        request = router._request("default", "classify", [])
        assert request.context["tasks"] == []
        assert task_id not in request.model_dump_json()
        assert router._approval_task({"task_id": task_id}, "default") is None
        before = (repo.get(Task, task_id), repo.list(Brief), repo.list(Run), repo.events())
        for execute, name, args in [
            (_retry_task, "retry_task", {}), (_cancel_task, "cancel_task", {}),
            (_answer_task, "answer_task", {"answer": "answer"}),
            (_give_feedback, "give_feedback", {"text": "tune", "mode": "immediate", "goal": "rewrite"}),
            (_give_feedback, "give_feedback", {"text": "replace", "level": "overturn"}),
            (router.tools["lookup_task_shared"].execute, "lookup_task_shared", {}),
        ]:
            args = {**args, "task_id": task_id}
            context = ToolContext(router, "default", router.tools[name], args, [], TurnState())
            with pytest.raises(ValueError, match="Unknown task|not visible"):
                await execute(context, args)
        lookup = router.tools["lookup_task_shared"]
        query = {"query": "inspect files"}
        assert not (await lookup.execute(ToolContext(router, "default", lookup, query, [], TurnState()), query))["matches"]
        assert (repo.get(Task, task_id), repo.list(Brief), repo.list(Run), repo.events()) == before
        assert repo.thread_for_task(task_id)["id"] == detail["id"]
        msg, _ = repo.receive_message("default", "actually use the new value")
        await router.classify_unread("default")
        assert repo.get(Message, msg.id).classification == "question"
        assert not any(e.kind in {"correction.routed", "handle.correction"} for e in repo.events())
        repo.append_event("default", "correction.routed", {"message_id": msg.id, "task_id": task_id})
        assert router._routed_correction_targets("default", [msg]) == {}

    client.portal.call(check)


def test_creation_and_prompt_roll_back_ledger_and_rows(roots, monkeypatch):
    core, folder = roots
    repo = Repository(core / "test.db")
    folder_id = repo.register_folder(str(folder))["id"]
    emit = repo._event

    def fail_run(conv, kind, *args, **kwargs):
        if kind == "runs.created":
            raise RuntimeError("write failed")
        return emit(conv, kind, *args, **kwargs)

    try:
        with monkeypatch.context() as patcher:
            patcher.setattr(repo, "_event", fail_run)
            with pytest.raises(RuntimeError, match="write failed"):
                task_thread(repo, folder)
        assert not repo.list(Task) and not repo.list(Brief) and not repo.list(Run)
        assert not repo.thread_task_ids() and not repo.events()
        assert repo.registered_folder(folder_id)["id"] == folder_id
        thread, run = task_thread(repo, folder)
        repo.finish_run(run.id, "cancelled")
        checkpoint = repo.events()
        with monkeypatch.context() as patcher:
            patcher.setattr(repo, "_event", fail_run)
            with pytest.raises(RuntimeError, match="write failed"):
                repo.queue_thread_prompt(thread["task_id"], "follow up")
        assert not repo.list(Feedback) and repo.events() == checkpoint
        assert len(repo.list(Run)) == 1
    finally:
        repo.close()


def test_late_steer_handoff_commits_with_checkpoint(roots, monkeypatch):
    core, folder = roots
    repo = Repository(core / "test.db")
    try:
        thread, run = task_thread(repo, folder)
        task_id = run.task_id
        repo.start_run(run.id, utcnow() + timedelta(minutes=1))
        repo.update_task(task_id, status="running")
        repo.record_thread_session(run.id, "session", fresh=True)
        steer = repo.append_event("default", "pi.steer", {
            "task_id": task_id, "steer_id": "late", "text": "keep this prompt",
        })
        checkpoint = {"task_id": task_id, "run_id": run.id, "read_through": steer.id - 1, "steer_acks": []}
        finish = repo.finish_run
        emit = repo._event

        def fail_queue(conv, kind, *args, **kwargs):
            if kind == "runs.created":
                raise RuntimeError("queue write failed")
            return emit(conv, kind, *args, **kwargs)

        with monkeypatch.context() as patcher:
            patcher.setattr(repo, "_event", fail_queue)
            with pytest.raises(RuntimeError, match="queue write failed"):
                finish(run.id, "delivered", pi_checkpoint=checkpoint, thread_steer_ids=("late",))
        assert repo.events()[-1] == steer
        assert repo.get(Run, run.id).status == repo.get(Task, task_id).status == "running"
        assert repo.registered_thread(thread["id"])["checkpoint"] is None
        finish(run.id, "delivered", pi_checkpoint=checkpoint, thread_steer_ids=("late",))
        assert [r.status for r in repo.list(Run, task_id=task_id)] == ["delivered", "pending"]
        assert repo.get(Task, task_id).status == "open"
        stored = repo.registered_thread(thread["id"])
        assert (stored["session_id"], stored["generation"], json.loads(stored["checkpoint"])) == ("session", 1, checkpoint)
    finally:
        repo.close()


@pytest.mark.parametrize("change", ["removed", "linked_root", "nested_link", "protected"])
async def test_launch_revalidates_folder(roots, monkeypatch, change):
    core, folder = roots
    repo = Repository(core / "test.db")
    scheduler = Scheduler(repo, core)
    never_spawn = AsyncMock(side_effect=AssertionError("spawned outside validated directory"))
    monkeypatch.setattr(worker_runner, "spawn_process", never_spawn)
    try:
        _, run = task_thread(repo, folder)
        if change == "protected":
            (core / POLICY_NAME).write_text(json.dumps({"protected_paths": [str(folder)]}), encoding="utf-8")
        else:
            if change != "nested_link":
                folder.rmdir()
            if change in {"linked_root", "nested_link"}:
                target = core.parent / "other"
                target.mkdir()
                alias = folder if change == "linked_root" else folder / "link"
                try:
                    alias.symlink_to(target, target_is_directory=True)
                except OSError:
                    pytest.skip("Creating directory links is not permitted")
        scheduler.tick()
        await scheduler.drain()
        assert repo.get(Run, run.id).status == "failed"
        assert not repo.list(Run, task_id=run.task_id, status="running")
        assert len(repo.list(Run, task_id=run.task_id)) == 1
        never_spawn.assert_not_awaited()
    finally:
        await scheduler.close()
        repo.close()


def fake_thread_pi(tmp, monkeypatch, mode, *, sandbox=True):
    source = FAKE_PI.replace("session.parent.parent.parent == Path.cwd()", "session.parent == session_dir")
    source = source.replace('elif mode == "incomplete-events":',
                            'elif mode == "thread-write":\n'
                            '            Path("doc.txt").write_text("changed in Pi cwd", encoding="utf-8")\n'
                            '            turn("changed")\n'
                            '        elif mode == "thread-settle-stuck" and "--session" not in args:\n'
                            '            turn(\'LAVENDER_REPORT {"status":"stuck","question":"Continue?"}\')\n'
                            '        elif mode == "incomplete-events":')
    source = source.replace('if mode == "nonzero":',
                            'if mode.startswith("thread-settle-"):\n'
                            '    Path("settled-exit").touch()  # stdin closed after agent_settled\n'
                            'if mode == "nonzero":')
    configure(tmp, monkeypatch, mode, source=source)
    monkeypatch.setenv("LAVENDER_PI_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-key")
    if not sandbox:
        # Fake-Pi lifecycle tests are not Low-IL tests. Production stays fail-closed.
        monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
        monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")


async def tick_and_drain(scheduler):
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 60)


def run_next(client, app):
    client.portal.call(tick_and_drain, app.state.scheduler)
    assert app.state.scheduler.last_error is None


def test_plain_thread_reuses_checkpoint_after_restart_and_increments_on_loss(roots, monkeypatch):
    core, folder = roots
    fake_thread_pi(core.parent, monkeypatch, "thread-write", sandbox=False)
    with patch.object(Scheduler, "start"):
        app, client = local_app(core)
        with client:
            detail = create(client, folder)
            path = f"/threads/{detail['id']}"
            run_next(client, app)
            original = client.portal.call(app.state.repo.registered_thread, detail["id"])
            assert original["session_id"] == "fake-session" and original["generation"] == 1
            assert json.loads(original["checkpoint"])["run_id"] == detail["latest_run"]["id"]
            assert client.get(path).json()["latest_run"]["status"] == "delivered"
            assert (folder / "doc.txt").read_text(encoding="utf-8") == "changed in Pi cwd"
            assert not (folder / ".lavender").exists()
            launch, = records(folder, "session-launches.jsonl")
            assert not launch["resumed"] and Path(launch["path"]).is_relative_to(core / "tasks")
            assert "bash" not in launch["argv"][launch["argv"].index("--tools") + 1].split(",")
            approval = client.portal.call(app.state.repo.add, Approval(
                conversation_id="default", task_id=detail["task_id"], tool_name="read_file", action_tiers=[]))
            binding = client.portal.call(app.state.repo.approval_authorization_binding, approval.id)
        app, client = local_app(core)
        with client:
            assert client.portal.call(app.state.repo.registered_thread, detail["id"]) == original
            reply = client.post(path + "/prompt", json={"text": "follow-up in reopened session"})
            assert reply.status_code == 200 and reply.json()["mode"] == "queued_run"
            run_next(client, app)
            feedback, = client.portal.call(lambda: app.state.repo.list(Feedback, task_id=detail["task_id"]))
            assert feedback.trust == "user_typed" and feedback.consumed_by_run_id == reply.json()["run_id"]
            resumed = client.portal.call(app.state.repo.registered_thread, detail["id"])
            assert resumed["generation"] == 1 and resumed["session_id"] == original["session_id"]
            assert client.portal.call(app.state.repo.approval_authorization_binding, approval.id) == binding
            assert json.loads(resumed["checkpoint"])["run_id"] == reply.json()["run_id"]
            _, latest = records(folder, "session-launches.jsonl")
            assert latest["resumed"] and latest["path"] == launch["path"]
            Path(latest["path"]).unlink()
            reply = client.post(path + "/prompt", json={"text": "fresh continuation"})
            assert reply.status_code == 200
            run_next(client, app)
            fresh = client.get(path).json()
            assert fresh["generation"] == 2 and fresh["has_session"] and not fresh["active"]
            assert fresh["latest_run"]["status"] == "delivered"
            assert client.portal.call(app.state.repo.approval_authorization_binding, approval.id)[1] == 2
            assert not records(folder, "session-launches.jsonl")[-1]["resumed"]


def test_live_steer_and_cancel(api, monkeypatch):
    app, client, core, folder = api
    fake_thread_pi(core.parent, monkeypatch, "steer", sandbox=False)
    thread = create(client, folder, role="reviewer")
    path = f"/threads/{thread['id']}"

    async def ready(attempt):
        scheduler = app.state.scheduler
        scheduler.tick()
        log = folder / "rpc-commands.jsonl"
        async with asyncio.timeout(40):
            while True:
                if scheduler.active_pi_run_id(thread["task_id"]) and log.exists():
                    commands = records(folder)
                    if sum(command["type"] == "prompt" for command in commands) >= attempt:
                        return
                await asyncio.sleep(0.05)

    client.portal.call(ready, 1)
    reply = client.post(path + "/prompt", json={"text": "queued change"})
    assert reply.status_code == 200 and reply.json() == {"mode": "queued_steer", "run_id": thread["latest_run"]["id"]}
    client.portal.call(app.state.scheduler.drain)
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
    launch, = records(folder, "session-launches.jsonl")
    assert launch["argv"][launch["argv"].index("--tools") + 1] == "read,grep,find,ls"
    assert client.post(path + "/prompt", json={"text": "start another run"}).status_code == 200
    client.portal.call(ready, 2)
    assert client.post(path + "/cancel").json() == {"cancelled": True, "cancel_thread": False}
    stopped = client.get(path).json()
    assert stopped["status"] == "open" and stopped["latest_run"]["status"] == "cancelled"
    assert client.post(path + "/prompt", json={"text": "queue then cancel"}).status_code == 200
    assert client.post(path + "/cancel", json={"cancel_thread": True}).json()["cancelled"]
    assert client.get(path).json()["status"] == "cancelled"
    assert client.post(path + "/prompt", json={"text": "refused"}).status_code == 409


@pytest.mark.parametrize("first_status", ["delivered", "stuck"])
def test_settled_live_steer_runs_once_in_same_session(api, monkeypatch, first_status):
    app, client, core, folder = api
    fake_thread_pi(core.parent, monkeypatch, f"thread-settle-{first_status}", sandbox=False)
    runner, repo = app.state.scheduler.worker_runner, app.state.repo
    thread = create(client, folder)
    path, task_id = f"/threads/{thread['id']}", thread["task_id"]
    first_id = thread["latest_run"]["id"]
    read_process, drain_owner = runner._read_process, runner._drain_owner
    settling, release_read = asyncio.Event(), asyncio.Event()
    tearing_down, release_drain = asyncio.Event(), asyncio.Event()

    async def hold_settled_report(process, run, *args, **kwargs):
        outcome = await read_process(process, run, *args, **kwargs)
        if run.id == first_id:
            assert outcome.error is None and outcome.report.status == first_status
            assert (folder / "settled-exit").exists()
            settling.set()
            await release_read.wait()
        return outcome

    async def hold_teardown(run_id, process, **kwargs):
        if run_id == first_id:
            tearing_down.set()
            await release_drain.wait()
        await drain_owner(run_id, process, **kwargs)

    async def wait_for(event):
        await asyncio.wait_for(event.wait(), 40)

    monkeypatch.setattr(runner, "_read_process", hold_settled_report)
    monkeypatch.setattr(runner, "_drain_owner", hold_teardown)
    steer_text = "late change after Pi settled"
    try:
        client.portal.call(app.state.scheduler.tick)
        client.portal.call(wait_for, settling)
        reply = client.post(path + "/prompt", json={"text": steer_text})
        assert reply.status_code == 200 and reply.json() == {"mode": "queued_steer", "run_id": first_id}
        client.portal.call(release_read.set)
        client.portal.call(wait_for, tearing_down)
        assert client.post(path + "/prompt", json={"text": "dead handle prompt"}).status_code == 409
        assert not client.portal.call(runner.steer, task_id, "also refused")
    finally:
        client.portal.call(release_read.set)
        client.portal.call(release_drain.set)

    # No second tick: finishing the first Run must schedule the follow-up itself.
    client.portal.call(app.state.scheduler.drain)
    assert app.state.scheduler.last_error is None
    runs = client.portal.call(lambda: repo.list(Run, task_id=task_id))
    assert [run.status for run in runs] == [first_status, "delivered"]
    events = client.portal.call(repo.events)
    steer, = [e.payload for e in events if e.kind == "pi.steer"]
    first, resumed = [e.payload for e in events if e.kind == CHECKPOINT]
    assert first["run_id"] == first_id and first["read_through"] < next(e.id for e in events if e.kind == "pi.steer")
    assert first["steer_acks"] == []
    assert resumed["run_id"] == runs[-1].id and resumed["steer_acks"] == [steer["steer_id"]]
    stored = client.portal.call(repo.registered_thread, thread["id"])
    assert stored["generation"] == 1 and stored["session_id"] == "fake-session"
    start, resume = records(folder, "session-launches.jsonl")
    assert not start["resumed"] and resume["resumed"] and resume["path"] == start["path"]
    assert not any(command["type"] == "steer" for command in records(folder))
    prompts = [c["message"] for c in records(folder) if c["type"] == "prompt"]
    assert len(prompts) == 2 and steer_text not in prompts[0] and prompts[1].count(steer_text) == 1
    assert steer["steer_id"] in prompts[1]
    _, _, facts, _ = client.portal.call(lambda: unread_facts(repo, repo.get(Task, task_id)))
    assert facts == [] and not client.portal.call(lambda: repo.list(Feedback, task_id=task_id))
    assert client.post(path + "/prompt", json={"text": "explicit third prompt"}).status_code == 200
    run_next(client, app)
    prompts = [c["message"] for c in records(folder) if c["type"] == "prompt"]
    assert len(prompts) == 3 and steer_text not in prompts[-1] and steer["steer_id"] not in prompts[-1]


@pytest.mark.parametrize("stale_status", [False, True], ids=["confirmed-shutdown", "older-db"])
def test_shutdown_restart_does_not_replay_thread(roots, monkeypatch, stale_status):
    core, folder = roots
    fake_thread_pi(core.parent, monkeypatch, "stop", sandbox=False)
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        scheduler, repo = app.state.scheduler, app.state.repo
        thread = create(client, folder)
        path, task_id = f"/threads/{thread['id']}", thread["task_id"]
        run_id = thread["latest_run"]["id"]
        drain_owner = AsyncMock(wraps=scheduler.worker_runner._drain_owner)
        monkeypatch.setattr(scheduler.worker_runner, "_drain_owner", drain_owner)

        async def wait_for_prompt():
            scheduler.tick()
            async with asyncio.timeout(40):
                while not (repo.registered_thread(thread["id"])["session_id"]
                           and scheduler.active_pi_run_id(task_id) == run_id):
                    await asyncio.sleep(0.02)

        client.portal.call(wait_for_prompt)
        assert client.get(path).json()["status"] == "running"
        client.portal.call(scheduler.close)
        assert drain_owner.await_args_list[0].kwargs["confirm_tree"] is True
        stopped = client.get(path).json()
        assert stopped["status"] == "open" and not stopped["active"]
        assert stopped["latest_run"]["status"] == "cancelled"
        if stale_status:
            client.portal.call(lambda: repo.update_task(task_id, status="running"))

    fake_thread_pi(core.parent, monkeypatch, "thread-write", sandbox=False)
    app, client = local_app(core)
    with client:
        repo = app.state.repo
        recovered = client.get(path).json()
        assert recovered["status"] == "open" and not recovered["active"]
        assert recovered["latest_run"]["id"] == run_id and recovered["latest_run"]["status"] == "cancelled"
        assert [r.id for r in client.portal.call(lambda: repo.list(Run, task_id=task_id))] == [run_id]
        reply = client.post(path + "/prompt", json={"text": "explicit continuation"})
        assert reply.status_code == 200 and reply.json()["mode"] == "queued_run"
        run_next(client, app)
        assert client.get(path).json()["latest_run"]["status"] == "delivered"
        prompts = [c["message"] for c in records(folder) if c["type"] == "prompt"]
        assert len(prompts) == 2 and "explicit continuation" in prompts[-1]


def test_unconfirmed_cold_owner_blocks_prompt_cancel_and_dispatch(roots):
    core, folder = roots
    with patch.object(Scheduler, "start"):
        app, client = local_app(core)
        with client:
            thread = create(client, folder)
            key, task_id = thread["id"], thread["task_id"]
            client.portal.call(app.state.repo.start_run, thread["latest_run"]["id"], utcnow() + timedelta(minutes=1))
        app, client = local_app(core)
        with client:
            path = f"/threads/{key}"
            for expired in (False, True):
                if expired:
                    client.portal.call(app.state.scheduler.tick, utcnow() + timedelta(minutes=2))
                assert client.post(path + "/prompt", json={"text": "refused"}).status_code == 409
                for whole in (False, True):
                    assert client.post(path + "/cancel", json={"cancel_thread": whole}).status_code == 409
            events = client.portal.call(app.state.repo.events)
            assert any(e.kind == "pi.owner_unconfirmed" and e.payload["task_id"] == task_id for e in events)
            current = client.get(path).json()
            assert current["status"] != "cancelled" and current["active"]
            duplicate = client.portal.call(app.state.repo.add, Run(
                task_id=task_id, brief_id=client.portal.call(app.state.repo.current_brief, task_id).id))
            client.portal.call(app.state.scheduler.tick)
            assert client.portal.call(app.state.repo.get, Run, duplicate.id).status == "pending"


async def test_threads_and_registered_workers_share_model_slots(roots, monkeypatch):
    core, folder = roots
    repo = Repository(core / "test.db")
    scheduler = Scheduler(repo, core, max_active_workers=5)
    thread, first = task_thread(repo, folder)
    duplicate = repo.add(Run(task_id=first.task_id, brief_id=first.brief_id))
    _, _, worker = register(repo)
    _, last = task_thread(repo, folder)
    runs = [first, duplicate, worker, last]
    entered = {run.id: asyncio.Event() for run in runs}
    release = asyncio.Event()

    async def gated(run):
        repo.start_run(run.id, utcnow() + timedelta(minutes=1))
        entered[run.id].set()
        await release.wait()
        repo.finish_run(run.id, "delivered")

    monkeypatch.setattr(scheduler.worker_runner, "run", gated)
    try:
        scheduler.tick()
        await asyncio.wait_for(asyncio.gather(entered[first.id].wait(), entered[worker.id].wait()), 10)
        assert not entered[duplicate.id].is_set() and not entered[last.id].is_set()
        with pytest.raises(ValueError, match="another Run"):
            repo.start_run(duplicate.id, utcnow() + timedelta(minutes=1))
        with pytest.raises(ValueError):
            repo.queue_thread_prompt(thread["task_id"], "already running")
        release.set()
        await scheduler.drain()
        assert all(repo.get(Run, run.id).status == "delivered" for run in runs)
    finally:
        release.set()
        await scheduler.close()
        repo.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows task sandbox only")
def test_plain_windows_thread_never_silently_disables_sandbox(api, monkeypatch):
    app, client, core, folder = api
    fake_thread_pi(core.parent, monkeypatch, "thread-write")
    monkeypatch.delenv("LAVENDER_PI_THREAD_ALLOW_UNSANDBOXED", raising=False)
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")  # Not sufficient with the global sandbox on.
    detail = create(client, folder)
    run_next(client, app)
    assert client.get(f"/threads/{detail['id']}").json()["latest_run"]["status"] == "failed"
    assert not list(folder.iterdir())
    events = client.portal.call(app.state.repo.events)
    assert any(e.kind == "run.failed" and "LAVENDER_PI_THREAD_ALLOW_UNSANDBOXED=1" in e.payload["reason"]
               for e in events)


@pytest.mark.skipif(os.name != "nt", reason="Windows task sandbox only")
def test_plain_windows_thread_opt_out_runs_in_registered_cwd(api, monkeypatch):
    app, client, core, folder = api
    fake_thread_pi(core.parent, monkeypatch, "thread-write")
    monkeypatch.delenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", raising=False)
    monkeypatch.setenv("LAVENDER_PI_THREAD_ALLOW_UNSANDBOXED", "1")
    detail = create(client, folder)
    run_next(client, app)
    assert client.get(f"/threads/{detail['id']}").json()["latest_run"]["status"] == "delivered"
    assert (folder / "doc.txt").read_text(encoding="utf-8") == "changed in Pi cwd"
    assert not (folder / ".lavender").exists()
    launch, = records(folder, "session-launches.jsonl")
    assert Path(launch["path"]).is_relative_to(core / "tasks" / detail["task_id"] / "thread-state")
    assert launch["argv"][launch["argv"].index("--tools") + 1] == "read,grep,find,ls,edit,write"
    assert os.environ["LAVENDER_EXTERNAL_SANDBOX"] == "1"
    events = client.portal.call(app.state.repo.events)
    assert any(e.kind == "worker.progress" and e.payload["message"] == pi_rpc.UNSANDBOXED_WARNING for e in events)


@pytest.mark.skipif(os.name != "nt", reason="Windows task sandbox only")
def test_plain_thread_opt_out_does_not_change_managed_sandbox(tmp_path):
    tasks_root = tmp_path / "tasks"
    workspace = tasks_root / "task" / "worktree"
    workspace.mkdir(parents=True)
    with patch.object(pi_rpc, "prepare_workspace") as prepare:
        assert pi_rpc._sandbox_options(workspace, {
            "LAVENDER_TASKS_ROOT": str(tasks_root),
            "LAVENDER_PI_THREAD_ALLOW_UNSANDBOXED": "1",
        }) == {"sandbox_workspace": workspace, "sandbox_tasks_root": tasks_root}
    prepare.assert_called_once_with(workspace)


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def init_git(root):
    git(root, "init", "-b", "main")
    git(root, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "--allow-empty", "-m", "initial")


def test_nested_folder_does_not_use_parent_git_repo(api, monkeypatch):
    app, client, core, folder = api
    fake_thread_pi(core.parent, monkeypatch, "thread-write", sandbox=False)
    init_git(folder)
    child = folder / "subdir"
    child.mkdir()
    (folder / "doc.txt").write_text("parent stays as-is", encoding="utf-8")
    initial_worktrees = git(folder, "worktree", "list", "--porcelain")
    detail = create(client, child)
    run_next(client, app)
    assert client.get(f"/threads/{detail['id']}").json()["latest_run"]["status"] == "delivered"
    assert (child / "doc.txt").read_text(encoding="utf-8") == "changed in Pi cwd"
    assert (folder / "doc.txt").read_text(encoding="utf-8") == "parent stays as-is"
    assert git(folder, "worktree", "list", "--porcelain") == initial_worktrees
    assert not git(folder, "branch", "--list", "lavender/*")
    assert not (core / "tasks" / detail["task_id"] / "worktree").exists()


@pytest.mark.parametrize("git_state", ["empty", "invalid"])
def test_thread_git_root_without_valid_head_fails_closed(api, monkeypatch, git_state):
    app, client, core, folder = api
    if git_state == "empty":
        git(folder, "init", "-b", "main")
    else:
        init_git(folder)
        folder = folder / "invalid-subdir"
        folder.mkdir()
        (folder / ".git").write_text("not valid Git metadata", encoding="utf-8")
    never_spawn = AsyncMock(side_effect=AssertionError("invalid Git root launched Pi"))
    monkeypatch.setattr(worker_runner, "spawn_process", never_spawn)
    detail = create(client, folder)
    run_next(client, app)
    stopped = client.get(f"/threads/{detail['id']}").json()
    assert stopped["latest_run"]["status"] == "failed"
    assert not stopped["active"] and not stopped["has_session"]
    assert not (core / "tasks" / detail["task_id"] / "worktree").exists()
    assert not git(folder if git_state == "empty" else folder.parent, "branch", "--list", "lavender/*")
    never_spawn.assert_not_awaited()


def test_git_thread_runs_in_worktree_without_merging(api, monkeypatch):
    app, client, core, folder = api
    fake_thread_pi(core.parent, monkeypatch, "thread-write", sandbox=False)
    git(folder, "init", "-b", "main")
    (folder / "doc.txt").write_text("main version", encoding="utf-8")
    git(folder, "add", "doc.txt")
    git(folder, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "initial")
    head = git(folder, "rev-parse", "HEAD")
    detail = create(client, folder)
    run_next(client, app)
    worktree = core / "tasks" / detail["task_id"] / "worktree"
    assert client.get(f"/threads/{detail['id']}").json()["latest_run"]["status"] == "delivered"
    assert (worktree / "doc.txt").read_text(encoding="utf-8") == "changed in Pi cwd"
    assert session_file(worktree) is not None
    assert git(worktree, "branch", "--show-current") == f"lavender/{detail['task_id']}"
    assert git(folder, "status", "--porcelain") == "" and git(folder, "rev-parse", "HEAD") == head
    assert (folder / "doc.txt").read_text(encoding="utf-8") == "main version"
