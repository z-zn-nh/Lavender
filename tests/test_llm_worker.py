import asyncio
import json
import sys

from lavender.constants import (
    FINGERPRINT_STUCK_TURNS, REPEAT_LIMIT, TOOL_OUTPUT_LIMIT, TURN_OUTPUT_LIMIT,
)
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.models import (
    Budget, FailedReport, Permissions, Result, Run, SideEffect, StuckReport, Task, Ticket,
)
from lavender.router import Router, ToolContext
from lavender.router.tools import TurnState
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks.tools import script_task_tools, worker_task_tools
from lavender.worker import Worker, worker_main


def make_ticket(*, budget=None, verify=(), context=None):
    return Ticket(
        goal="job",
        verify=list(verify),
        permissions=Permissions(),
        budget=budget or Budget(),
        context=context or {},
    )


def call(name, **arguments):
    return ChatResponse(tool_calls=[ToolCall(name=name, arguments=arguments)])


async def run_worker(workdir, script, *, ticket=None):
    workdir.mkdir(parents=True, exist_ok=True)
    model = FakeModelClient(script)
    events = []
    report = await Worker(ticket or make_ticket(), workdir, model, events.append).run()
    return report, events, model.requests


async def test_builtin_worker_subprocess_through_create_worker_task(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake_model = tmp_path / "fake-model.json"
    fake_model.write_text(json.dumps([
        {
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "tool_calls": [{
                "name": "write_file",
                "arguments": {"path": "hello.txt", "content": "hello"},
            }],
        },
        {
            "tool_calls": [{
                "name": "finish",
                "arguments": {
                    "status": "delivered",
                    "summary": "wrote hello",
                    "artifacts": ["hello.txt"],
                },
            }],
        },
    ]), encoding="utf-8")
    monkeypatch.setenv("LAVENDER_WORKER_MODEL", f"fake:{fake_model}")
    (workspace / "verify.py").write_text(
        "from pathlib import Path\n"
        "assert Path('hello.txt').read_text(encoding='utf-8') == 'hello'\n",
        encoding="utf-8",
    )

    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]),
                    [*script_task_tools(), *worker_task_tools()], workspace,
                    scheduler=scheduler)
    try:
        message, _ = repo.receive_message("chat", "Write hello")
        create = router.tools["create_worker_task"]
        arguments = {"goal": "Write hello", "verify": [["verify.py"]]}
        created = await create.execute(
            ToolContext(router, "chat", create, arguments, [message.id], TurnState()),
            arguments,
        )
        task_id = created["task_id"]
        workdir = workspace / "tasks" / task_id

        run = repo.list(Run, task_id=task_id)[0]
        finished = await asyncio.wait_for(WorkerRunner(repo, workspace).run(run), 15)
        assert finished.status == "delivered"
        assert (workdir / "drafts" / run.id / "hello.txt").read_text(encoding="utf-8") == "hello"
        assert repo.get(Task, task_id).status == "completed"
        assert repo.get(Run, run.id).usage.input_tokens == 1
        assert repo.list(SideEffect)[0].action == "write"
        assert repo.list(Result, task_id=task_id)[0].summary == "wrote hello"
    finally:
        await router.close()
        await scheduler.close()


async def test_watchdog_repeat_tool_arguments(tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "a.txt").write_text("a", encoding="utf-8")
    script = [call("read_file", path="a.txt") for _ in range(REPEAT_LIMIT)]
    report, _, _ = await run_worker(workdir, script)
    assert isinstance(report, FailedReport)
    assert "same tool" in report.reason


async def test_watchdog_same_error(tmp_path):
    script = [call("missing_tool", step=index) for index in range(REPEAT_LIMIT)]
    report, _, _ = await run_worker(tmp_path / "work", script)
    assert isinstance(report, FailedReport)
    assert "same error" in report.reason


async def test_watchdog_oscillation(tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "a.txt").write_text("a", encoding="utf-8")
    (workdir / "b.txt").write_text("b", encoding="utf-8")
    script = [
        call("read_file", path="a.txt"),
        call("read_file", path="b.txt"),
    ] * 2
    report, _, _ = await run_worker(workdir, script)
    assert isinstance(report, FailedReport)
    assert "oscillation" in report.reason


async def test_watchdog_fingerprint_stuck(tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    script = []
    for index in range(FINGERPRINT_STUCK_TURNS):
        name = f"file{index}.txt"
        (workdir / name).write_text(str(index), encoding="utf-8")
        script.append(call("read_file", path=name))
    report, _, _ = await run_worker(workdir, script)
    assert isinstance(report, StuckReport)
    assert "stuck" in report.question.lower()
    assert "卡住" in report.question


async def test_watchdog_overreach_brakes_on_second_attempt(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    seen = {}

    def second(request):
        seen["error"] = request.tool_results[0].error
        return call("read_file", path=str(outside))

    report, _, _ = await run_worker(
        tmp_path / "work", [call("read_file", path=str(outside)), second])
    assert seen["error"] and "outside" in seen["error"]
    assert isinstance(report, FailedReport)
    assert "overreach" in report.reason


async def test_watchdog_wall_clock_budget(tmp_path):
    async def slow(request):
        await asyncio.sleep(0.05)
        return call("finish", status="delivered", summary="late")

    report, _, _ = await run_worker(
        tmp_path / "work", [slow],
        ticket=make_ticket(budget=Budget(max_seconds=0.01)),
    )
    assert isinstance(report, FailedReport)
    assert "budget" in report.reason


async def test_tool_output_truncated_per_call_and_turn(tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    for index in range(4):
        (workdir / f"file{index}.txt").write_text(
            "x" * (TOOL_OUTPUT_LIMIT + 2000), encoding="utf-8")
    observed = {}

    def check(request):
        lengths = [len(item.value) for item in request.tool_results]
        observed["lengths"] = lengths
        return call("finish", status="delivered", summary="ok")

    first = ChatResponse(tool_calls=[
        ToolCall(name="read_file", arguments={"path": f"file{index}.txt"})
        for index in range(4)
    ])
    report, _, _ = await run_worker(workdir, [first, check])
    assert report.status == "delivered"
    lengths = observed["lengths"]
    assert max(lengths) <= TOOL_OUTPUT_LIMIT
    assert sum(lengths) <= TURN_OUTPUT_LIMIT
    assert sum(lengths) == TURN_OUTPUT_LIMIT


async def test_invalid_model_environment_fails(tmp_path, monkeypatch):
    ticket_path = tmp_path / "ticket.json"
    ticket_path.write_text(make_ticket().model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("LAVENDER_WORKER_MODEL", "real")
    events = []
    report = await worker_main([str(ticket_path)], output=events.append)
    assert isinstance(report, FailedReport)
    assert "LAVENDER_MODEL_API_KEY is required" in report.reason
    assert report.retryable is False
    assert events[-1] == report
