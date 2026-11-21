import asyncio
import json
import sqlite3
import sys
import textwrap
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from conftest import external_cli_config
from fastapi.testclient import TestClient

from lavender.db import Repository
from lavender.model import ChatResponse, FakeModelClient
from lavender.models import (
    Approval, Brief, Budget, DeliveredReport, Feedback, Result, Run, SideEffect, Task,
)
from lavender.tasks.worker_runner import _Outcome
from lavender.tasks.cooldown_actions import choose
from lavender.tasks.delegate import OUTSOURCE_TOOL, delegate_tasks
from lavender.router.approvals import _approve_on_behalf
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
    assert (workspace / "tasks" / task.id / "drafts" / first.id / "feedback.txt").read_text(encoding="utf-8") == "Use blue"
    ticket = json.loads((workspace / ".lavender" / "runs" / first.id / "ticket.json")
                        .read_text(encoding="utf-8"))
    assert ticket["context"]["feedback"] == ["Use blue"]

    second = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    await asyncio.wait_for(runner.run(second), 15)
    assert (workspace / "tasks" / task.id / "drafts" / second.id / "feedback.txt").read_text(encoding="utf-8") == ""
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
        started = workspace / "tasks" / task_id / "drafts" / first.id / "started.txt"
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


@pytest.mark.parametrize("choice", ["wait", "switch", "switch_rejected", "switch_named", "switch_approved",
                                    "switch_old_pending", "switch_other_adapter", "switch_stale", "api", "disabled"])
def test_subscription_cooldown_inbox_choices(tmp_path, monkeypatch, choice):
    from test_pi_subscription import use_subscription
    use_subscription(monkeypatch)
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "fixture-credential-never-used")
    cli = tmp_path / "fallback.py"
    cli.write_text("import sys\nsys.stdin.read()\nprint('handoff complete')\n", encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fallback", sys.executable, str(cli)))
    calls = []

    async def offline_attempt(self, run, task, brief):
        calls.append((run.id, brief.context["worker"], brief.budget.max_cost_usd))
        self.repo.start_run(run.id, self._now() + timedelta(seconds=60))
        return _Outcome(report=DeliveredReport(summary="offline"))

    monkeypatch.setattr(WorkerRunner, "_attempt", offline_attempt)
    db = tmp_path / "core.db"
    repo = Repository(db)
    task = repo.add(Task(conversation_id="default", goal="draft", status="waiting_user"))
    context = {"worker": {"kind": "pi_rpc"}}
    if choice == "switch_named":
        message, _ = repo.receive_message(task.conversation_id, "Use fallback for this task.")
        repo.classify(message.id, "new_work")
        repo.reply(task.conversation_id, "OK", [message.id])
        context["source_message_ids"] = [message.id]
    if choice == "switch_approved":
        approval = repo.add(Approval(task_id=task.id, conversation_id=task.conversation_id,
                                     tool_name=OUTSOURCE_TOOL, action_tiers=["spend"],
                                     arguments={"adapters": ["fallback"]}))
        repo.decide_approval(approval.id, "approved", trust="user_typed")
    if choice == "switch":
        context["coding"] = {"repo_path": str(tmp_path)}  # Cooldown is guarded even for pure coding.
    brief = repo.add(Brief(task_id=task.id, goal=task.goal, version=1, budget=Budget(max_cost_usd=0.25),
                           context=context))
    if choice in {"switch_old_pending", "switch_other_adapter"}:
        original_adapter = "fallback" if choice == "switch_old_pending" else "codex"
        original = delegate_tasks(repo, task.id, [{"goal": "original child", "worker_cli": original_adapter}],
                                  request_id="original")
        old_approval = repo.get(Approval, original["approval_id"])
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="failed"))
    identity = ["pi_rpc", "fixture-provider", "fixture"]
    repo.subscription_event_once(task.conversation_id, "subscription.cooldown", run.id, {
        "identity": identity, "task_id": task.id, "run_id": run.id, "episode": run.id,
        "reason": "403" if choice == "disabled" else "429", "requires_config_fix": choice == "disabled",
        "reset_at": None if choice == "disabled" else (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        "conversation_id": task.conversation_id,
    })
    repo.append_event(task.conversation_id, "adapter.draft_ready", {"task_id": task.id, "run_id": run.id})
    url = f"/inbox/{task.id}/actions"
    app = create_app(db, FakeModelClient([]), [], tmp_path)
    try:
        with TestClient(app) as client:
            detail = client.get(f"/inbox/{task.id}").json()
            card, = detail["cards"]
            assert card["kind"] == "adapter.cooldown" and card["trust"] == "core"
            assert card["payload"]["choices"] == {"wait": choice != "disabled", "switch": ["fallback"], "api": True}
            assert len([e for e in repo.events() if e.kind == "adapter.cooldown"]) == 1
            assert client.post(url, json={"action": "cooldown_switch", "episode": run.id, "adapter": "unlisted"}).status_code == 409
            if choice == "disabled":
                assert client.post(url, json={"action": "cooldown_wait", "episode": run.id}).status_code == 409
                assert len(repo.list(Run, task_id=task.id)) == 1
                return
            action = "switch" if choice.startswith("switch") else choice
            request = {"action": f"cooldown_{action}", "episode": run.id, "adapter": "fallback"}
            response = client.post(url, json=request)
            assert response.status_code == 200, response.text
            if choice in {"switch_old_pending", "switch_other_adapter"}:
                assert response.json()["result"] == {"approval_id": old_approval.id, "approval_kind": "original_outsource"}
                assert client.post(url, json=request).json()["result"] == response.json()["result"]
                assert repo.list(Approval, task_id=task.id) == [old_approval]
                assert repo.list(Run, task_id=task.id) == [run] and repo.current_brief(task.id) == brief
                assert not repo.list(Task, parent_task_id=task.id)
                assert client.post(url, json={"action": "approve", "approval_id": old_approval.id}).status_code == 200
                child, = repo.list(Task, parent_task_id=task.id)
                assert child.goal == "original child"
                assert repo.current_brief(child.id).context["worker"]["cli"] == original_adapter
                assert repo.list(Run, task_id=task.id) == [run] and repo.current_brief(task.id) == brief
                assert not [e for e in repo.events() if e.kind == "adapter.cooldown_chosen"]
                response = client.post(url, json=request)  # Switching requires a new explicit click.
            assert response.status_code == 200, response.text
            result = response.json()["result"]
            if choice in {"switch", "switch_rejected", "switch_other_adapter", "switch_stale"}:
                approval = repo.get(Approval, result["approval_id"])
                assert approval.tool_name == OUTSOURCE_TOOL and approval.status == "pending"
                assert result == {"approval_id": approval.id, "approval_kind": "switch"}
                assert approval.arguments == {"adapters": ["fallback"], "cooldown_episode": run.id}
                assert approval.action_tiers == ["spend"]
                assert client.get(f"/inbox/{task.id}").json()["approvals"][0]["id"] == approval.id
                assert client.post(url, json=request).json()["result"] == result
                assert len(repo.list(Run, task_id=task.id)) == 1
                assert not any(call[0] == run.id for call in calls)
                assert repo.current_brief(task.id) == brief
                refused = client.portal.call(_approve_on_behalf,
                    type("Context", (), {"router": app.state.router})(), {"approval_id": approval.id})
                assert refused["refused"]
                if choice == "switch_stale":
                    cooldown, = [e for e in repo.subscription_events() if e.kind == "subscription.cooldown"]
                    client.portal.call(app.state.repo.subscription_event_once, task.conversation_id,
                        "subscription.cooldown", "replacement", {**cooldown.payload,
                            "episode": "replacement", "previous_episode": run.id})
                    waiting = client.post(url, json={**request, "episode": "replacement"})
                    assert waiting.json()["result"] == {"approval_id": approval.id, "approval_kind": "other_switch"}
                    assert repo.list(Approval, task_id=task.id) == [approval]
                decision = "reject" if choice == "switch_rejected" else "approve"
                response = client.post(url, json={"action": decision, "approval_id": approval.id})
                assert response.status_code == 200, response.text
                assert client.post(url, json={"action": decision, "approval_id": approval.id}).status_code == 409
                if choice == "switch_stale":
                    assert client.post(url, json=request).status_code == 409
                    assert repo.list(Run, task_id=task.id) == [run] and repo.current_brief(task.id) == brief
                    assert not [e for e in repo.events() if e.kind == "adapter.cooldown_chosen"]
                    fresh = client.post(url, json={**request, "episode": "replacement"}).json()["result"]
                    assert fresh["approval_kind"] == "switch" and fresh["approval_id"] != approval.id
                    return
                if choice == "switch_rejected":
                    assert client.post(url, json=request).status_code == 409
                    assert len(repo.list(Run, task_id=task.id)) == 1 and not calls
                    assert repo.current_brief(task.id) == brief
                    return
                switched, = [r for r in repo.list(Run, task_id=task.id) if r.id != run.id]
                result = {"run_id": switched.id}
            assert client.post(url, json=request).status_code == 409
            if choice == "api":
                assert len(repo.list(Run, task_id=task.id)) == 1 and not calls
                approval = repo.get(Approval, result["approval_id"])
                assert approval.action_tiers == ["spend"] and approval.status == "pending"
                created, = [event for event in repo.events() if event.kind == "approvals.created"
                            and event.payload["id"] == approval.id]
                assert created.trust == "untrusted"
                assert created.payload == approval.model_dump(mode="json")
                router = Router(repo, FakeModelClient([]), [], tmp_path)
                denied = asyncio.run(_approve_on_behalf(type("Context", (), {"router": router})(), {"approval_id": approval.id}))
                assert denied["refused"] and not calls
                response = client.post(url, json={"action": "approve", "approval_id": approval.id})
                assert response.status_code == 200, response.text
                result = response.json()["result"]
                assert client.post(url, json={"action": "approve", "approval_id": approval.id}).status_code == 409
                approved = repo.get(Run, result["run_id"])
                approved_brief = repo.get(Brief, approved.brief_id)
                assert approved_brief.context["worker"] == {"kind": "builtin_api"}
                assert approved_brief.budget == brief.budget
            elif action == "switch":
                switched = repo.get(Run, result["run_id"])
                switched_brief = repo.get(Brief, switched.brief_id)
                assert switched_brief.context["worker"] == {"kind": "external", "cli": "fallback"}
                assert WorkerRunner(repo, tmp_path).external_admitted(task, switched, switched_brief)
                assert len([e for e in repo.events() if e.kind == "adapter.cooldown_chosen"]) == 1
            else:
                assert repo.get(Run, result["run_id"]).status == "pending" and not calls
                assert repo.get(Task, task.id).status == "open"
                assert all(item["task_id"] != task.id or not item["needs_user"]
                           for item in client.get("/inbox?all=1").json()["tasks"])
            assert len(repo.list(Run, task_id=task.id)) == 2
            assert not client.get(f"/inbox/{task.id}").json()["cards"]
    finally:
        repo.close()


def test_model_cannot_choose_cooldown_action(repo, tmp_path):
    scheduler = Scheduler(repo, tmp_path)
    task = repo.add(Task(conversation_id="default", goal="draft"))
    with pytest.raises(ValueError, match="direct user action"):
        choose(scheduler, task, "episode", "api", trust="untrusted")
    router = Router(repo, FakeModelClient([]), [*script_task_tools(), *worker_task_tools()], tmp_path)
    assert not {"cooldown_wait", "cooldown_switch", "cooldown_api", "subscription_api_spend"}.intersection(router.tools)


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
