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
from lavender.models import Approval, Brief, Feedback, Run, Task
from lavender.models.common import utcnow
from lavender.router.security import POLICY_NAME
from lavender.server import create_app
from lavender.tasks import Scheduler, worker_capabilities, worker_runner
from lavender.tasks.pi_lifecycle import session_file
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
    detail = create(client, folder, role="reviewer", conversation_id="thread-chat")
    key = detail["id"]
    assert client.get(f"/threads/{key}").json() == detail
    listed, = client.get("/threads").json()["threads"]
    assert listed == {name: detail[name] for name in ["id", "folder_id", "task_id", "adapter", "role", "generation"]}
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
    for method, path, body in [("POST", "/threads", {"folder_id": detail["folder_id"], "goal": "valid"}),
                               ("GET", "/threads", None), ("GET", f"/threads/{key}", None),
                               ("POST", f"/threads/{key}/prompt", {"text": "valid"}),
                               ("POST", f"/threads/{key}/cancel", {})]:
        assert client.request(method, path, json=body, headers={"Origin": "https://remote.example"}).status_code == 403
    assert client.post("/threads", json={"folder_id": "missing", "goal": "valid"}).status_code == 404
    assert client.get("/threads/missing").status_code == 404
    assert client.post("/threads/missing/prompt", json={"text": "valid"}).status_code == 404
    assert client.post("/threads/missing/cancel", json={}).status_code == 404
    for bad in ({"goal": " \n "}, {"role": "admin"}, {"adapter": "codex"}):
        assert client.post("/threads", json={"folder_id": detail["folder_id"], "goal": "valid", **bad}).status_code == 422
    assert client.post(f"/threads/{key}/prompt", json={"text": "  "}).status_code == 422
    folder.rmdir()
    assert client.post("/threads", json={"folder_id": detail["folder_id"], "goal": "valid"}).status_code == 422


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
                            '        elif mode == "incomplete-events":')
    configure(tmp, monkeypatch, mode, source=source)
    if not sandbox:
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
    detail = create(client, folder)
    run_next(client, app)
    assert client.get(f"/threads/{detail['id']}").json()["latest_run"]["status"] == "failed"
    assert not list(folder.iterdir())
    events = client.portal.call(app.state.repo.events)
    assert any(e.kind == "run.failed" and "explicit Pi sandbox opt-out" in e.payload["reason"] for e in events)


def test_git_thread_runs_in_worktree_without_merging(api, monkeypatch):
    app, client, core, folder = api
    fake_thread_pi(core.parent, monkeypatch, "thread-write")

    def git(root, *args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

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
