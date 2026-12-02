"""v5 thread approvals: one durable request and receipt for both local surfaces."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from lavender.db import Repository
from lavender.models import Approval, Run, StuckReport, Task
from lavender.models.common import utcnow
from lavender.router.approvals import _approve_on_behalf
from lavender.router.security import user_only
from lavender import server
from lavender.tasks import Scheduler
from lavender.tasks.pi_lifecycle import unread_facts
from test_pi_rpc_runner import configure
from test_pi_rpc_worker import FAKE_PI, records
from test_v5_3b import api, create, local_app, roots, run_next, task_thread  # noqa: F401


def approvals(client, thread):
    path = f"/threads/{thread['id']}"
    listed = client.get(path + "/approvals").json()["approvals"]
    assert client.get(path).json()["approvals"] == listed
    return listed


def paths(thread, approval):
    suffix = f"/approvals/{approval['id']}/actions"
    return f"/threads/{thread['id']}" + suffix, f"/conversations/{approval['conversation_id']}" + suffix


def ledger(client, kind, approval_id=None):
    return [event for event in client.get("/events").json()["events"] if event["kind"] == kind
            and (approval_id is None or event["payload"].get("approval_id") == approval_id)]


def pause(app, client, thread, report=None):
    repo = app.state.repo
    run_id = thread["latest_run"]["id"]

    def stuck():
        run = repo.get(Run, run_id)
        task = repo.get(Task, run.task_id)
        return app.state.scheduler.worker_runner._stuck(run, task, report or StuckReport(
            question="Read this file?", need="permission", tool_name="read_file", arguments={"path": "README.md"},
        ))

    return client.portal.call(stuck)


def fake_pi_approval(tmp_path, monkeypatch, need, report=None):
    report = report or {"status": "stuck", "question": "Confirm the proposed operation?", "need": need,
              "tool_name": "replace_running_binary", "action_tiers": ["replace_running_binary"],
              "arguments": {"path": "app.exe", "token": "fake-secret", "thread_id": "forged", "generation": 99}}
    source = FAKE_PI.replace("session.parent.parent.parent == Path.cwd()", "session.parent == session_dir")
    source = source.replace('elif mode == "incomplete-events":',
                            'elif mode == "thread-approval" and "--session" not in args:\n'
                            f'            turn({("LAVENDER_REPORT " + json.dumps(report))!r})\n'
                            '        elif mode == "incomplete-events":')
    configure(tmp_path, monkeypatch, "thread-approval", source=source)
    monkeypatch.setenv("LAVENDER_PI_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-key")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")


@pytest.mark.parametrize(("need", "action", "status", "outcome", "from_thread", "lose_session"), [
    ("approval", "approve", "approved", "applied", False, False),
    ("permission", "reject", "denied", "denied", True, False),
    ("approval", "approve", "approved", "applied", False, True),
])
def test_pi_forward_decide_and_resume_after_restart(
    roots, monkeypatch, need, action, status, outcome, from_thread, lose_session,
):
    core, folder = roots
    fake_pi_approval(core.parent, monkeypatch, need)
    with patch.object(Scheduler, "start"):
        app, client = local_app(core)
        with client:
            thread = create(client, folder, conversation_id="main")
            path = f"/threads/{thread['id']}"
            assert approvals(client, thread) == []
            run_next(client, app)
            view, = approvals(client, thread)
            assert view["status"] == "pending" and view["decided_by"] is view["decided_at"] is None
            assert view["conversation_id"] == "main" and view["user_only"]
            assert view["generation"] == 1 and view["tool_name"] == "replace_running_binary"
            assert view["action_tiers"] == ["replace_running_binary"]
            assert view["arguments"] == {"path": "app.exe", "token": "[REDACTED]", "thread_id": thread["id"],
                                         "folder_id": thread["folder_id"], "role": "writer", "generation": 1,
                                         "run_id": thread["latest_run"]["id"], "need": need,
                                         "question": "Confirm the proposed operation?"}
            forwarded, = ledger(client, "approvals.created", view["id"])
            assert forwarded["trust"] == "untrusted" and forwarded["conversation_id"] == "main"
            for field in ("id", "thread_id", "folder_id", "role", "generation", "tool_name", "action_tiers",
                          "arguments", "user_only", "status"):
                assert forwarded["payload"][field] == view[field]
            with client.websocket_connect(f"/ws?after={forwarded['id'] - 1}") as ws:
                assert ws.receive_json()["event"] == forwarded
            assert client.get(path).json()["status"] == "waiting_user"
            assert client.post(path + "/prompt", json={"text": "another prompt"}).status_code == 409
            pause(app, client, thread)  # Duplicate completion, even with a changed report, does not add a card.
            assert approvals(client, thread) == [view]
            assert ledger(client, "approvals.created", view["id"]) == [forwarded]

        app, client = local_app(core)
        with client:
            assert approvals(client, thread) == [view]
            client.portal.call(app.state.scheduler.tick, utcnow() + timedelta(days=365))
            assert approvals(client, thread) == [view]
            assert not ledger(client, "approval.decided", view["id"])
            assert not ledger(client, "pi.approval_applied", view["id"])
            thread_action, chat_action = paths(thread, view)
            path_one, path_two = (thread_action, chat_action) if from_thread else (chat_action, thread_action)
            response = client.post(path_one, json={"action": action})
            assert response.status_code == 200, response.text
            receipt = response.json()
            assert approvals(client, thread) == [receipt]
            assert receipt["id"] == view["id"] and receipt["status"] == status
            assert receipt["decided_by"] == "user" and receipt["decided_at"]
            decision, = ledger(client, "approval.decided", view["id"])
            assert decision["trust"] == "user_typed" and decision["conversation_id"] == view["conversation_id"]
            assert decision["created_at"] == receipt["decided_at"]
            for field in ("thread_id", "status", "decided_by", "resume_run_id"):
                assert decision["payload"][field] == receipt[field]
            fact, = ledger(client, "pi.approval_applied", view["id"])
            assert fact["payload"]["outcome"] == outcome and fact["payload"]["decided_by"] == "user"
            assert client.get(path).json()["latest_run"]["id"] == fact["payload"]["run_id"] == receipt["resume_run_id"]
            assert client.get(path).json()["latest_run"]["status"] == "pending"
            for repeat in (path_two, path_one):
                assert client.post(repeat, json={"action": "approve"}).status_code == 409
            assert ledger(client, "approval.decided", view["id"]) == [decision]
            assert ledger(client, "pi.approval_applied", view["id"]) == [fact]

        if lose_session:
            Path(records(folder, "session-launches.jsonl")[-1]["path"]).unlink()
        app, client = local_app(core)
        with client:
            assert approvals(client, thread) == [receipt]
            assert ledger(client, "approval.decided", view["id"]) == [decision]
            run_next(client, app)
            detail = client.get(path).json()
            first, second = records(folder, "session-launches.jsonl")
            assert not first["resumed"]
            _, prompt = [row["message"] for row in records(folder) if row["type"] == "prompt"]
            if lose_session:
                assert not second["resumed"] and detail["generation"] == 2
                assert view["id"] not in prompt
                assert approvals(client, thread)[0] == receipt
            else:
                assert detail["latest_run"]["status"] == "delivered" and detail["generation"] == 1
                assert second["resumed"] and first["path"] == second["path"]
                assert f'"outcome": "{outcome}"' in prompt and f'"approval_id": "{view["id"]}"' in prompt
                assert '"decided_by": "user"' in prompt
            assert ledger(client, "pi.approval_applied", view["id"]) == [fact]


def test_local_sources_and_legacy_router_isolation(api):
    app, client, _, folder = api
    thread = create(client, folder)
    pause(app, client, thread, StuckReport(question="Write?", need="approval", tool_name="ws_write"))
    view, = approvals(client, thread)
    assert view["user_only"]  # A write with no verifiable path requires a direct decision.
    thread_action, chat_action = paths(thread, view)
    with closing(TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.2", 5000))) as remote:
        remote.portal = client.portal  # Run requests on the event loop that owns this SQLite connection.
        for target, headers in [(client, {"Origin": "https://remote.example"}),
                                (client, {"Host": "remote.example"}), (remote, {})]:
            assert target.get(f"/threads/{thread['id']}/approvals", headers=headers).status_code == 403
            for entry in (thread_action, chat_action):
                assert target.post(entry, headers=headers, json={"action": "approve"}).status_code == 403
    assert client.post(f"/inbox/{thread['task_id']}/actions",
                       json={"action": "approve", "approval_id": view["id"]}).status_code == 404
    assert client.post(chat_action.replace("/default/", "/other/"), json={"action": "approve"}).status_code == 409
    another = create(client, folder)
    assert client.post(thread_action.replace(thread["id"], another["id"]),
                       json={"action": "approve"}).status_code == 404
    assert client.post(thread_action, json={"action": "retry"}).status_code == 422
    refused = client.portal.call(_approve_on_behalf, SimpleNamespace(router=app.state.router),
                                 {"approval_id": view["id"], "reason": "approved in chat"})
    assert refused["refused"] and not refused["approved"]
    assert approvals(client, thread) == [view]
    assert not ledger(client, "approval.decided", view["id"])
    repo = app.state.repo
    with pytest.raises(ValueError, match="direct user decision"):
        client.portal.call(repo.decide_approval, view["id"], "approved", "core")
    ordinary = client.portal.call(repo.add, Task(goal="ordinary", conversation_id="default"))
    legacy = client.portal.call(repo.add, Approval(task_id=ordinary.id, conversation_id="default",
                                                    tool_name="ws_write", action_tiers=[]))
    legacy_action = f"/conversations/default/approvals/{legacy.id}/actions"
    assert client.post(legacy_action, json={"action": "approve"}).status_code == 409
    reply = client.portal.call(_approve_on_behalf, SimpleNamespace(router=app.state.router),
                               {"approval_id": legacy.id, "reason": "approved in chat"})
    assert reply["approved"]


@pytest.mark.parametrize(("operation", "tier"), [
    ("spend", "spend"), ("ws_delete", "delete"), ("send_mail", "send"),
    ("write_outside_workspace", "write_outside_workspace"), ("git.push", "push"),
    ("replace_running_program", "replace_running_binary"),
])
def test_pi_report_to_user_only_receipt_and_bound_resume(api, monkeypatch, operation, tier):
    app, client, core, folder = api
    # The RPC fixture only describes a proposed operation. It never executes it.
    fake_pi_approval(core.parent, monkeypatch, "permission", {
        "status": "stuck", "need": "permission", "question": "Confirm this operation?",
        "tool_name": operation, "arguments": {"user_only": False, "thread_id": "forged"},
    })
    thread = create(client, folder)
    run_next(client, app)
    pending, = approvals(client, thread)
    assert pending["action_tiers"] == [tier] and pending["user_only"]
    assert pending["thread_id"] == thread["id"] and pending["generation"] == 1
    assert "user_only" not in pending["arguments"]
    context = SimpleNamespace(router=app.state.router, conversation_id="default", message_ids=[])
    args = {"approval_id": pending["id"], "decision": "approved"}
    for name, extra in (("propose_approval_on_behalf", {"summary": "Confirm"}), ("approve_on_behalf", {}),
                        ("thread_approve", {"thread_id": thread["id"]})):
        execute = app.state.router.tools[name].execute
        assert client.portal.call(execute, context, {**args, **extra})["refused"]
    assert pending == approvals(client, thread)[0]
    receipt = client.post(paths(thread, pending)[0], json={"action": "approve"})
    assert receipt.status_code == 200, receipt.text
    decided = receipt.json()
    assert decided["status"] == "approved" and decided["decided_by"] == "user"
    run_next(client, app)
    applied, = ledger(client, "pi.approval_applied", pending["id"])
    assert applied["payload"]["run_id"] == decided["resume_run_id"]
    assert applied["payload"]["decided_by"] == "user"
    assert pending["id"] in [cmd["message"] for cmd in records(folder) if cmd["type"] == "prompt"][-1]


@pytest.mark.parametrize("tier", ["spend", "delete", "outbound", "write_outside_workspace", "push",
                                  "replace_running_binary"])
def test_user_only_tiers(tier):
    assert user_only(Approval(conversation_id="default", tool_name="ws_edit", action_tiers=[tier]))


@pytest.mark.parametrize(("name", "args"), [("git.push", {}), ("replace_running_program", {}),
    ("run_command", {"argv": ["git", "push"]}), ("ws_edit", {"operation": "replace running binary"})])
def test_user_only_explicit_operations(name, args):
    assert user_only(Approval(conversation_id="default", tool_name=name, arguments=args, action_tiers=[]))


@pytest.mark.parametrize("guard", ["owner", "cancelled", "generation", "active", "stopping"])
def test_user_receipt_without_unsafe_resume(api, guard, monkeypatch):
    app, client, _, folder = api
    thread = create(client, folder)
    run = pause(app, client, thread)
    view, = approvals(client, thread)
    repo = app.state.repo

    def block():
        if guard == "owner":
            repo.append_event("default", "pi.owner_unconfirmed", {"task_id": run.task_id, "run_id": run.id})
        elif guard == "cancelled":
            repo.update_task(run.task_id, status="cancelled")
        elif guard == "active":
            repo.add(Run(task_id=run.task_id, brief_id=run.brief_id))
        elif guard == "generation":
            with repo.connection:
                repo.connection.execute("UPDATE threads SET generation = 2 WHERE id = ?", (thread["id"],))
        elif guard == "stopping":
            monkeypatch.setitem(app.state.scheduler._stopping_tasks, run.task_id, 1)
        return repo.list(Run, task_id=run.task_id)

    before = client.portal.call(block)
    entry, _ = paths(thread, view)
    response = client.post(entry, json={"action": "approve"})
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["status"] == "approved" and receipt["decided_by"] == "user"
    assert receipt["resume_run_id"] is None and receipt["generation"] == view["generation"]
    assert approvals(client, thread) == [receipt]
    assert not ledger(client, "pi.approval_applied", view["id"])
    assert client.portal.call(lambda: repo.list(Run, task_id=run.task_id)) == before
    if guard == "owner":
        client.portal.call(app.state.scheduler.tick, utcnow() + timedelta(days=365))
        assert client.portal.call(lambda: repo.list(Run, task_id=run.task_id)) == before
        assert client.post(f"/threads/{thread['id']}/prompt", json={"text": "retry"}).status_code == 409


def test_attention_keeps_threshold_and_ordinary_approvals(api, monkeypatch):
    app, client, _, folder = api
    thread = create(client, folder)
    pause(app, client, thread)
    view, = approvals(client, thread)
    ordinary = client.portal.call(app.state.repo.add, Approval(conversation_id="default", tool_name="ws_edit",
                                                               action_tiers=[], created_at=utcnow() - timedelta(hours=1)))
    monkeypatch.setenv("LAVENDER_ATTENTION_MINUTES", "30")
    assert [item["id"] for item in client.get("/attention").json()["approvals"]] == [ordinary.id]
    after_threshold = utcnow() + timedelta(minutes=5)
    monkeypatch.setattr(server, "utcnow", lambda: after_threshold)
    monkeypatch.setenv("LAVENDER_ATTENTION_MINUTES", "1")
    items = {item["id"]: item for item in client.get("/attention").json()["approvals"]}
    assert items[ordinary.id]["thread_id"] is None and items[view["id"]]["thread_id"] == thread["id"]


def test_atomic_pause_and_decision_and_concurrent_writers(roots):
    core, folder = roots
    with closing(Repository(core / "race.db")) as repo:
        thread, run = task_thread(repo, folder)
        report = StuckReport(question="Confirm?", need="approval")
        with repo.connection:
            repo.connection.execute("CREATE TEMP TRIGGER fail_create BEFORE INSERT ON events"
                                    " WHEN NEW.kind = 'approvals.created' BEGIN SELECT RAISE(ABORT, 'test'); END")
        with pytest.raises(sqlite3.IntegrityError):
            repo.finish_run(run.id, "stuck", thread_approval=report)
        assert repo.get(Run, run.id).status == "pending" and not repo.list(Approval)
        repo.connection.execute("DROP TRIGGER fail_create")
        repo.finish_run(run.id, "stuck", thread_approval=report)
        approval, = repo.list(Approval)
        assert approval.tool_name == "thread_approval"
        with repo.connection:
            repo.connection.execute("CREATE TEMP TRIGGER fail_delivery BEFORE INSERT ON events"
                                    " WHEN NEW.kind = 'pi.approval_applied' BEGIN SELECT RAISE(ABORT, 'test'); END")
        with pytest.raises(sqlite3.IntegrityError):
            repo.decide_approval(approval.id, "approved", thread_resume=True)
        assert repo.list(Approval) == [approval] and repo.get(Task, run.task_id).status == "waiting_user"
        assert repo.approval_decision_metadata(approval.id)["decided_by"] is None
        assert all(event.kind != "approval.decided" for event in repo.events())
        assert len(repo.list(Run)) == 1
        barrier = Barrier(2, timeout=10)

        def decide(status):
            with closing(Repository(repo.db_path)) as observer:
                barrier.wait()
                try:
                    return Scheduler(observer, core).decide_thread_approval(approval, status).status
                except ValueError as exc:
                    return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            approve, deny = [pool.submit(decide, status) for status in ("approved", "denied")]
            results = {approve.result(timeout=15), deny.result(timeout=15)}
        winner = repo.get(Approval, approval.id).status
        assert results == {"Approval is not pending", winner} and winner != "pending"
        assert len(repo.list(Run, status="pending")) == 1
        assert sum(e.kind == "approval.decided" for e in repo.events()) == 1
        fact, = [item for item in unread_facts(repo, repo.get(Task, thread["task_id"]))[2]
                 if item["kind"] == "pi.approval_applied"]
        assert fact["outcome"] == ("applied" if winner == "approved" else "denied")
