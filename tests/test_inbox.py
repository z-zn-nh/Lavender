import asyncio
import json
import sqlite3
import sys
import textwrap
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lavender.db import Repository
from lavender.model import ChatResponse, FakeModelClient
from lavender.models import (
    Approval, Brief, Feedback, Result, Run, SideEffect, Task,
)
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.server import create_app
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks.tools import script_task_tools, worker_task_tools

from conftest import classify, until


FEEDBACK_WORKER = """
import json, sys
from pathlib import Path
ticket = json.load(open(sys.argv[1], encoding="utf-8"))
feedback = ticket["context"].get("feedback") or []
Path("feedback.txt").write_text(",".join(feedback), encoding="utf-8")
print(json.dumps({"type": "report", "status": "delivered", "summary": "ok"}), flush=True)
"""

LONG_WORKER = """
import json, sys, time
from pathlib import Path
ticket = json.load(open(sys.argv[1], encoding="utf-8"))
feedback = ticket["context"].get("feedback") or []
if feedback:
    Path("feedback.txt").write_text(feedback[0], encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "done"}), flush=True)
else:
    Path("started.txt").write_text("x", encoding="utf-8")
    print(json.dumps({"type": "progress", "message": "started"}), flush=True)
    while True:
        time.sleep(0.05)
"""


def write_script(tmp_path, name, source):
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def test_brief_versions_are_append_only_and_bind_runs(repo):
    task = repo.add(Task(conversation_id="chat", goal="one"))
    first = repo.add(Brief(task_id=task.id, version=1, goal="one"))
    old_run = repo.add(Run(task_id=task.id, brief_id=first.id))
    second = repo.version_brief(
        first, goal="two", created_by="user_typed", reason="feedback", source_trust="user_typed")
    assert second.version == 2
    assert second.parent_version == 1
    assert second.created_by == "user_typed"
    assert repo.current_brief(task.id).id == second.id
    assert repo.get(Run, old_run.id).brief_id == first.id
    event = [item for item in repo.events() if item.kind == "brief.versioned"][-1]
    assert event.trust == "user_typed"
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with repo.connection:
            repo.connection.execute("UPDATE briefs SET goal='changed'")
    third = repo.version_brief(
        second, goal="three", created_by="untrusted", reason="feedback", source_trust="core")
    event = [item for item in repo.events() if item.kind == "brief.versioned"][-1]
    assert third.version == 3
    assert event.trust == "untrusted"


async def test_next_run_feedback_enters_ticket_once_and_is_consumed(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_script(tmp_path, "feedback_worker.py", FEEDBACK_WORKER)
    task = repo.add(Task(conversation_id="chat", goal="job", kind="single_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="job"))
    feedback = repo.add(Feedback(task_id=task.id, text="Use blue", trust="user_typed"))
    runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(script)])
    first = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    await asyncio.wait_for(runner.run(first), 15)
    assert repo.get(Feedback, feedback.id).consumed_by_run_id == first.id
    assert (workspace / "tasks" / task.id / "feedback.txt").read_text(encoding="utf-8") == "Use blue"
    ticket = json.loads((workspace / ".lavender" / "runs" / first.id / "ticket.json")
                        .read_text(encoding="utf-8"))
    assert ticket["context"]["feedback"] == ["Use blue"]

    second = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    await asyncio.wait_for(runner.run(second), 15)
    assert (workspace / "tasks" / task.id / "feedback.txt").read_text(encoding="utf-8") == ""
    ticket = json.loads((workspace / ".lavender" / "runs" / second.id / "ticket.json")
                        .read_text(encoding="utf-8"))
    assert ticket["context"]["feedback"] == []


async def test_immediate_feedback_cancels_run_without_cancelling_task(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_script(tmp_path, "long_worker.py", LONG_WORKER)
    scheduler = Scheduler(repo, workspace, interval=0.01,
                          worker_runner=WorkerRunner(
                              repo, workspace, worker_argv=[sys.executable, str(script)]))
    router = Router(repo, FakeModelClient([]),
                    [*script_task_tools(), *worker_task_tools()], workspace,
                    scheduler=scheduler)
    message, _ = repo.receive_message("chat", "Do work")
    create = router.tools["create_worker_task"]
    created = await create.execute(
        ToolContext(router, "chat", create, {"goal": "work"}, [message.id], TurnState()),
        {"goal": "work"})
    task_id = created["task_id"]
    scheduler.start()
    try:
        first = repo.list(Run, task_id=task_id)[0]
        started = workspace / "tasks" / task_id / "started.txt"
        await until(repo, lambda: repo.get(Run, first.id).status == "running" and started.exists())
        feedback = router.tools["give_feedback"]
        await feedback.execute(
            ToolContext(router, "chat", feedback,
                        {"task_id": task_id, "text": "Use blue", "mode": "immediate"},
                        [message.id], TurnState()),
            {"task_id": task_id, "text": "Use blue", "mode": "immediate"})
        assert repo.get(Task, task_id).status != "cancelled"
        await until(repo, lambda: (
            repo.get(Task, task_id).status == "completed"
            and any(run.status == "delivered" for run in repo.list(Run, task_id=task_id))))
    finally:
        await scheduler.close()
        await router.close()
    delivered = [run for run in repo.list(Run, task_id=task_id) if run.status == "delivered"][-1]
    assert repo.get(Run, first.id).status == "cancelled"
    assert repo.list(Feedback, task_id=task_id)[0].consumed_by_run_id == delivered.id
    ticket = json.loads((workspace / ".lavender" / "runs" / delivered.id / "ticket.json")
                        .read_text(encoding="utf-8"))
    assert ticket["context"]["feedback"] == ["Use blue"]


async def test_script_immediate_feedback_degrades_to_next_run(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "job.py").write_text("print('x')\n", encoding="utf-8")
    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]),
                    [*script_task_tools(), *worker_task_tools()], workspace,
                    scheduler=scheduler)
    message, _ = repo.receive_message("chat", "Job")
    create = router.tools["create_script_task"]
    created = await create.execute(
        ToolContext(router, "chat", create, {}, [message.id], TurnState()),
        {"goal": "job", "script": {"argv": ["job.py"]},
         "schedule": {"kind": "interval", "seconds": 60}})
    feedback = router.tools["give_feedback"]
    await feedback.execute(
        ToolContext(router, "chat", feedback, {}, [message.id], TurnState()),
        {"task_id": created["task_id"], "text": "Use blue", "mode": "immediate"})
    assert repo.list(Feedback, task_id=created["task_id"])[0].mode == "next_run"
    assert not repo.list(Run, task_id=created["task_id"])
    await router.close()


def test_inbox_sorting_filter_detail_pagination_and_handled_card(tmp_path):
    db_path = tmp_path / "core.db"
    repo = Repository(db_path)
    try:
        waiting = repo.add(Task(conversation_id="chat", goal="Waiting " + "x" * 80,
                                status="waiting_user", kind="single_step", one_shot=True))
        normal = repo.add(Task(conversation_id="chat", goal="Normal"))
        ended = repo.add(Task(conversation_id="chat", goal="Ended", status="completed",
                              kind="single_step", one_shot=True))
        brief = repo.add(Brief(task_id=waiting.id, version=1, goal=waiting.goal))
        repo.add(Brief(task_id=waiting.id, version=2, goal=waiting.goal))
        stuck = repo.add(Run(task_id=waiting.id, brief_id=brief.id, status="stuck"))
        repo.add(Result(task_id=waiting.id, run_id=stuck.id, summary="stuck"))
        repo.add(SideEffect(conversation_id="chat", run_id=stuck.id,
                            action="write", resource_key="file:x"))
        repo.add(Feedback(task_id=waiting.id, text="note", trust="user_typed"))
        repo.append_event("chat", "card.inserted",
                          {"kind": "task_stuck", "task_id": waiting.id, "question": "?"},
                          "untrusted")
        for index in range(60):
            repo.append_event("chat", "worker.progress",
                              {"task_id": waiting.id, "message": str(index)}, "untrusted")
    finally:
        repo.close()

    app = create_app(db_path, FakeModelClient([]), [], tmp_path / "workspace")
    with TestClient(app) as client:
        listing = client.get("/inbox").json()["tasks"]
        assert [item["task_id"] for item in listing][0] == waiting.id
        assert ended.id not in {item["task_id"] for item in listing}
        assert ended.id in {item["task_id"] for item in client.get("/inbox?all=1").json()["tasks"]}
        assert listing[0]["needs_user"] is True
        assert len(listing[0]["name"]) == 60

        detail = client.get(f"/inbox/{waiting.id}").json()
        assert len(detail["briefs"]) == 2
        assert detail["runs"][0]["id"] == stuck.id
        assert detail["results"][0]["summary"] == "stuck"
        assert detail["feedback"][0]["text"] == "note"
        assert detail["side_effects"][0]["resource_key"] == "file:x"
        assert len(detail["events"]) == 50
        assert [event["id"] for event in detail["events"]] == sorted(
            [event["id"] for event in detail["events"]], reverse=True)
        assert detail["cards"]

        oldest = detail["events"][-1]["id"]
        older = client.get(f"/inbox/{waiting.id}?before={oldest}").json()["events"]
        assert older and all(event["id"] < oldest for event in older)
        assert not ({event["id"] for event in older}
                    & {event["id"] for event in detail["events"]})

        response = client.post(f"/inbox/{waiting.id}/actions", json={"action": "answer", "answer": "ok"})
        assert response.status_code == 200
        detail = client.get(f"/inbox/{waiting.id}").json()
        assert not detail["cards"]
        conflict = client.post(f"/inbox/{normal.id}/actions", json={"action": "retry"})
        assert conflict.status_code == 409
        assert conflict.json()["detail"]


def test_inbox_actions_success_and_user_typed_trust(tmp_path):
    db_path = tmp_path / "core.db"
    repo = Repository(db_path)

    def make_task(name, status):
        task = repo.add(Task(conversation_id="chat", goal=name, status=status,
                             kind="single_step", one_shot=True))
        brief = repo.add(Brief(task_id=task.id, version=1, goal=name))
        return task, brief

    try:
        retry_task, retry_brief = make_task("retry", "waiting_user")
        repo.add(Run(task_id=retry_task.id, brief_id=retry_brief.id, status="failed"))
        answer_task, answer_brief = make_task("answer", "waiting_user")
        repo.add(Run(task_id=answer_task.id, brief_id=answer_brief.id, status="stuck"))
        repo.append_event("chat", "card.inserted",
                          {"kind": "task_stuck", "task_id": answer_task.id,
                           "question": "Which one?"}, "untrusted")
        cancel_task, _ = make_task("cancel", "open")
        feedback_task, _ = make_task("feedback", "open")
        approve_task, _ = make_task("approve", "open")
        reject_task, _ = make_task("reject", "open")
        approve = repo.add(Approval(conversation_id="chat", tool_name="send",
                                    action_tiers=["send"], arguments={"task_id": approve_task.id},
                                    task_id=approve_task.id))
        reject = repo.add(Approval(conversation_id="chat", tool_name="send",
                                   action_tiers=["send"], arguments={"task_id": reject_task.id},
                                   task_id=reject_task.id))
    finally:
        repo.close()

    app = create_app(db_path, FakeModelClient([]), [], tmp_path / "workspace")
    with TestClient(app) as client:
        repo = Repository(db_path)  # own connection: app repo is bound to the server thread
        assert client.post(f"/inbox/{retry_task.id}/actions",
                           json={"action": "retry"}).status_code == 200
        assert repo.list(Run, task_id=retry_task.id)[-1].status in {"pending", "running", "failed"}

        response = client.post(f"/inbox/{answer_task.id}/actions",
                               json={"action": "answer", "answer": "Blue"})
        assert response.status_code == 200
        answer_event = [event for event in repo.events()
                        if event.kind == "task.answer" and event.payload["task_id"] == answer_task.id][-1]
        assert answer_event.trust == "user_typed"

        response = client.post(f"/inbox/{cancel_task.id}/actions", json={"action": "cancel"})
        assert response.status_code == 200
        assert repo.get(Task, cancel_task.id).status == "cancelled"

        response = client.post(f"/inbox/{feedback_task.id}/actions",
                               json={"action": "feedback", "text": "Use green", "goal": "green"})
        assert response.status_code == 200
        stored = repo.list(Feedback, task_id=feedback_task.id)[0]
        assert stored.trust == "user_typed"
        assert repo.current_brief(feedback_task.id).version == 2
        version_event = [event for event in repo.events() if event.kind == "brief.versioned"][-1]
        assert version_event.trust == "user_typed"

        assert client.post(f"/inbox/{approve_task.id}/actions",
                           json={"action": "approve", "approval_id": approve.id}).status_code == 200
        assert repo.get(Approval, approve.id).status == "approved"
        assert client.post(f"/inbox/{reject_task.id}/actions",
                           json={"action": "reject", "approval_id": reject.id}).status_code == 200
        assert repo.get(Approval, reject.id).status == "denied"


async def test_give_feedback_tool_is_untrusted_and_revises_brief(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    task = repo.add(Task(conversation_id="chat", goal="job", kind="single_step", one_shot=True))
    repo.add(Brief(task_id=task.id, version=1, goal="job"))
    message, _ = repo.receive_message("chat", "Note")
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace)
    tool = router.tools["give_feedback"]
    try:
        result = await tool.execute(
            ToolContext(router, "chat", tool, {}, [message.id], TurnState()),
            {"task_id": task.id, "text": "Use blue", "goal": "blue"})
        assert result["version"] == 2
        assert repo.list(Feedback, task_id=task.id)[0].trust == "untrusted"
        event = [item for item in repo.events() if item.kind == "brief.versioned"][-1]
        assert event.trust == "untrusted"
    finally:
        await router.close()


async def test_progress_events_do_not_enter_router_context(repo):
    router = Router(repo, FakeModelClient([
        classify("question"),
        ChatResponse(text="Noted."),
    ]), [])
    repo.append_event("chat", "worker.progress",
                      {"task_id": "task", "message": "only in inbox"}, "untrusted")
    repo.receive_message("chat", "Hello")
    try:
        await router.run_turn("chat")
        assert router.model.requests
        assert all(not any(event.kind == "worker.progress" for event in request.events)
                   for request in router.model.requests)
    finally:
        await router.close()
