import asyncio
import json
from pathlib import Path
import sys
import textwrap

import pytest

from lavender.constants import MAX_RETRIES
from lavender.model import FakeModelClient
from lavender.models import Budget, Brief, Result, Run, SideEffect, Task
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks.tools import script_task_tools, worker_task_tools

from conftest import until


DELIVERED = """
import json, sys
ticket = json.load(open(sys.argv[1], encoding="utf-8"))
with open("made.txt", "w", encoding="utf-8") as handle:
    handle.write(ticket["goal"])
print(json.dumps({"type": "progress", "message": "working"}), flush=True)
print(json.dumps({"type": "side_effect", "action": "write",
                  "resource_key": "file:made.txt", "details": {"path": "made.txt"}}), flush=True)
print(json.dumps({"type": "usage", "usage": {"input_tokens": 5, "output_tokens": 7}}), flush=True)
print(json.dumps({"type": "report", "status": "delivered", "summary": "done",
                  "artifacts": ["made.txt"]}), flush=True)
"""

SIDE_EFFECT_DELIVERED = """
import json
print(json.dumps({"type": "side_effect", "action": "write",
                  "resource_key": "file:out.txt", "details": {"path": "out.txt"}}), flush=True)
print(json.dumps({"type": "report", "status": "delivered", "summary": "done",
                  "artifacts": []}), flush=True)
"""

STUCK_WRITE = """
import json
with open("keep.txt", "w", encoding="utf-8") as handle:
    handle.write("keep")
print(json.dumps({"type": "report", "status": "stuck", "question": "Which title?"}), flush=True)
"""

FAILED_WRITE = """
import json
with open("dirty.txt", "w", encoding="utf-8") as handle:
    handle.write("dirty")
print(json.dumps({"type": "report", "status": "failed", "reason": "nope"}), flush=True)
"""

INVALID_JSON = """
print("not json", flush=True)
"""

AFTER_REPORT = """
import json
print(json.dumps({"type": "report", "status": "delivered", "summary": "done"}), flush=True)
print("extra", flush=True)
"""

NO_REPORT = """
import json
print(json.dumps({"type": "progress", "message": "working"}), flush=True)
"""

TOKEN_OVER_BUDGET = """
import json, time
print(json.dumps({"type": "usage", "usage": {"input_tokens": 100}}), flush=True)
time.sleep(30)
"""

ANSWER_WORKER = """
import json, sys
ticket = json.load(open(sys.argv[1], encoding="utf-8"))
answer = ticket["context"].get("answer")
if answer:
    with open("answered.txt", "w", encoding="utf-8") as handle:
        handle.write(answer)
    print(json.dumps({"type": "report", "status": "delivered", "summary": "answered",
                      "artifacts": ["answered.txt"]}), flush=True)
else:
    with open("question.txt", "w", encoding="utf-8") as handle:
        handle.write("?")
    print(json.dumps({"type": "report", "status": "stuck", "question": "Which title?"}), flush=True)
"""


def write_worker(tmp_path, name, source):
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def make_task(repo, script, *, verify=(), budget=None, context_extra=None, goal="job"):
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step", one_shot=True))
    context = {"worker_argv": [sys.executable, str(script)]}
    if context_extra:
        context.update(context_extra)
    brief = repo.add(Brief(
        task_id=task.id, version=1, goal=goal, verify=list(verify),
        budget=budget or Budget(), context=context,
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return task, brief, run


def tree_worker_source(heartbeat):
    child = (
        "import time\n"
        f"path = {str(heartbeat)!r}\n"
        "while True:\n"
        "    with open(path, 'a', encoding='utf-8') as handle:\n"
        "        handle.write('x')\n"
        "    time.sleep(0.02)\n"
    )
    return (
        "import json, subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
        "print(json.dumps({'type': 'progress', 'message': 'started'}), flush=True)\n"
        "time.sleep(30)\n"
    )


def cancel_worker_source(heartbeat):
    return (
        "import json, time\n"
        f"path = {str(heartbeat)!r}\n"
        "with open(path, 'a', encoding='utf-8') as handle:\n"
        "    handle.write('x')\n"
        "print(json.dumps({'type': 'progress', 'message': 'started'}), flush=True)\n"
        "while True:\n"
        "    with open(path, 'a', encoding='utf-8') as handle:\n"
        "        handle.write('x')\n"
        "    time.sleep(0.05)\n"
    )


async def wait_for_file(path: Path):
    async with asyncio.timeout(2):
        while not path.exists():
            await asyncio.sleep(0.02)


async def test_delivered_ticket_context_and_result(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_worker(tmp_path, "delivered.py", DELIVERED)
    task, _, run = make_task(repo, script, context_extra={"handoff_note": "note"})

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace).run(run), 4)

    assert finished.status == "delivered"
    assert repo.get(Task, task.id).status == "completed"
    result, = repo.list(Result, task_id=task.id)
    assert result.summary == "done"
    assert (workspace / "tasks" / task.id / "made.txt").read_text(encoding="utf-8") == "job"
    updated = repo.get(Run, run.id)
    assert updated.usage.input_tokens == 5
    assert updated.usage.output_tokens == 7
    assert repo.list(SideEffect)[0].run_id == run.id

    ticket = json.loads((workspace / ".lavender" / "runs" / run.id / "ticket.json")
                        .read_text(encoding="utf-8"))
    assert ticket["context"]["runs_so_far"] == 0
    assert ticket["context"]["run_count"] == 0
    assert ticket["context"]["last_result"] is None
    assert ticket["context"]["handoff_note"] == "note"
    assert ticket["context"]["answer"] is None
    kinds = {event.kind for event in repo.events()}
    assert {"worker.progress", "worker.usage", "worker.side_effect", "result.created"} <= kinds


@pytest.mark.parametrize("source", [INVALID_JSON, AFTER_REPORT, NO_REPORT],
                         ids=["invalid-json", "after-report", "no-report"])
async def test_worker_protocol_violations_fail(repo, tmp_path, source):
    workspace = tmp_path / "workspace"
    script = write_worker(tmp_path, "bad.py", source)
    task, _, run = make_task(repo, script)

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace).run(run), 4)

    assert finished.status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    assert len(repo.list(Run, task_id=task.id)) == MAX_RETRIES + 1
    assert any(event.kind == "card.inserted" and event.payload["kind"] == "task_paused"
               for event in repo.events())


async def test_heartbeat_timeout_kills_process_tree(repo, tmp_path):
    workspace = tmp_path / "workspace"
    heartbeat = tmp_path / "heartbeat.txt"
    script = write_worker(tmp_path, "tree.py", tree_worker_source(heartbeat))
    task, _, run = make_task(repo, script)

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace, heartbeat_s=0.5).run(run), 4)

    assert finished.status == "failed"
    await wait_for_file(heartbeat)
    size = heartbeat.stat().st_size
    await asyncio.sleep(0.3)
    assert heartbeat.stat().st_size == size
    failure = [event for event in repo.events() if event.kind == "run.failed"][-1]
    assert failure.payload["timeout"] is True
    assert "heartbeat" in failure.payload["reason"]


async def test_wall_clock_budget_kills_process_tree(repo, tmp_path):
    workspace = tmp_path / "workspace"
    heartbeat = tmp_path / "wall-heartbeat.txt"
    script = write_worker(tmp_path, "wall.py", tree_worker_source(heartbeat))
    task, _, run = make_task(repo, script, budget=Budget(max_seconds=0.5))

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace).run(run), 4)

    assert finished.status == "failed"
    await wait_for_file(heartbeat)
    size = heartbeat.stat().st_size
    await asyncio.sleep(0.3)
    assert heartbeat.stat().st_size == size
    failure = [event for event in repo.events() if event.kind == "run.failed"][-1]
    assert failure.payload["timeout"] is True
    assert "wall-clock" in failure.payload["reason"]


async def test_token_budget_kills_worker(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_worker(tmp_path, "tokens.py", TOKEN_OVER_BUDGET)
    task, _, run = make_task(repo, script, budget=Budget(max_tokens=50))

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace).run(run), 4)

    assert finished.status == "failed"
    assert repo.get(Run, run.id).usage.input_tokens == 100
    failure = [event for event in repo.events() if event.kind == "run.failed"][-1]
    assert "token budget exceeded" in failure.payload["reason"]


async def test_verify_failure_retries_with_epitaph_then_pauses(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_worker(tmp_path, "verify.py", SIDE_EFFECT_DELIVERED)
    verify = [f'"{sys.executable}" verify_fail.py']
    task, _, run = make_task(repo, script, verify=verify)
    workdir = workspace / "tasks" / task.id
    workdir.mkdir(parents=True)
    (workdir / "verify_fail.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace).run(run), 4)

    assert finished.status == "failed"
    runs = repo.list(Run, task_id=task.id)
    assert [item.retry_count for item in runs] == [0, 1, 2]
    assert all(item.status == "failed" for item in runs)
    assert repo.get(Task, task.id).status == "waiting_user"
    cards = [event for event in repo.events()
             if event.kind == "card.inserted" and event.payload["kind"] == "task_paused"]
    assert len(cards) == 1
    assert {button["action"] for button in cards[0].payload["buttons"]} == {"retry_task", "cancel_task"}

    for retry_run in runs[1:]:
        ticket = json.loads((workspace / ".lavender" / "runs" / retry_run.id / "ticket.json")
                            .read_text(encoding="utf-8"))
        epitaph = ticket["context"]["epitaph"]
        assert epitaph["dead_ends"]
        assert epitaph["side_effects"]
        assert epitaph["side_effects"][0]["action"] == "write"


async def test_failed_run_rolls_back_and_keeps_failed_files(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_worker(tmp_path, "failed.py", FAILED_WRITE)
    task, _, run = make_task(repo, script)

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace).run(run), 4)

    workdir = workspace / "tasks" / task.id
    assert finished.status == "failed"
    assert not (workdir / "dirty.txt").exists()
    assert (workdir / ".failed_runs" / finished.id / "dirty.txt").read_text(encoding="utf-8") == "dirty"
    assert len(list((workdir / ".failed_runs").iterdir())) == MAX_RETRIES + 1


async def test_stuck_run_does_not_roll_back(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_worker(tmp_path, "stuck.py", STUCK_WRITE)
    task, _, run = make_task(repo, script)

    finished = await asyncio.wait_for(
        WorkerRunner(repo, workspace).run(run), 4)

    workdir = workspace / "tasks" / task.id
    assert finished.status == "stuck"
    assert (workdir / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not (workdir / ".failed_runs").exists()
    assert repo.get(Task, task.id).status == "waiting_user"
    card = [event for event in repo.events()
            if event.kind == "card.inserted" and event.payload["kind"] == "task_stuck"][0]
    assert card.payload["question"] == "Which title?"


async def test_answer_task_full_flow(repo, tmp_path):
    workspace = tmp_path / "workspace"
    script = write_worker(tmp_path, "answer.py", ANSWER_WORKER)
    scheduler = Scheduler(repo, workspace, interval=0.01)
    router = Router(repo, FakeModelClient([]),
                    [*script_task_tools(), *worker_task_tools()],
                    workspace, scheduler=scheduler)
    message, _ = repo.receive_message("chat", "Write a title")
    create = router.tools["create_worker_task"]
    arguments = {"goal": "Write a title", "worker_argv": [sys.executable, str(script)]}
    created = await create.execute(
        ToolContext(router, "chat", create, arguments, [message.id], TurnState()), arguments)
    task_id = created["task_id"]
    scheduler.start()
    try:
        await until(repo, lambda: (
            repo.get(Task, task_id).status == "waiting_user"
            and repo.list(Run, task_id=task_id)[-1].status == "stuck"))
        answer_tool = router.tools["answer_task"]
        await answer_tool.execute(
            ToolContext(router, "chat", answer_tool,
                        {"task_id": task_id, "answer": "Blue"}, [message.id], TurnState()),
            {"task_id": task_id, "answer": "Blue"})
        await until(repo, lambda: (
            repo.get(Task, task_id).status == "completed"
            and any(run.status == "delivered" for run in repo.list(Run, task_id=task_id))))
    finally:
        await scheduler.close()
        await router.close()

    assert (workspace / "tasks" / task_id / "answered.txt").read_text(encoding="utf-8") == "Blue"
    delivered = [run for run in repo.list(Run, task_id=task_id) if run.status == "delivered"][-1]
    ticket = json.loads((workspace / ".lavender" / "runs" / delivered.id / "ticket.json")
                        .read_text(encoding="utf-8"))
    assert ticket["context"]["answer"] == "Blue"
    assert ticket["context"]["handoff_note"] == "Which title?"
    result_event = [event for event in repo.events() if event.kind == "result.created"][-1]
    assert result_event.payload["waiting_user"] is True


async def test_cancel_task_kills_running_worker(repo, tmp_path):
    workspace = tmp_path / "workspace"
    heartbeat = tmp_path / "cancel-heartbeat.txt"
    script = write_worker(tmp_path, "cancel.py", cancel_worker_source(heartbeat))
    scheduler = Scheduler(repo, workspace, interval=0.01)
    router = Router(repo, FakeModelClient([]),
                    [*script_task_tools(), *worker_task_tools()],
                    workspace, scheduler=scheduler)
    message, _ = repo.receive_message("chat", "Run forever")
    create = router.tools["create_worker_task"]
    arguments = {"goal": "Run forever", "worker_argv": [sys.executable, str(script)]}
    created = await create.execute(
        ToolContext(router, "chat", create, arguments, [message.id], TurnState()), arguments)
    task_id = created["task_id"]
    scheduler.start()
    try:
        run_id = repo.list(Run, task_id=task_id)[0].id
        await until(repo, lambda: (
            repo.get(Run, run_id).status == "running" and heartbeat.exists()))
        cancel = router.tools["cancel_task"]
        await cancel.execute(
            ToolContext(router, "chat", cancel, {"task_id": task_id}, [message.id], TurnState()),
            {"task_id": task_id})
        assert repo.get(Task, task_id).status == "cancelled"
        assert repo.get(Run, run_id).status == "cancelled"
        size = heartbeat.stat().st_size
        await asyncio.sleep(0.3)
        assert heartbeat.stat().st_size == size
    finally:
        await scheduler.close()
        await router.close()
