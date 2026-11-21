"""TASK-12: real Worker subprocesses use only a local fake HTTP provider."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import os
import sys

import pytest

from conftest import external_cli_config

from lavender import constants
from lavender.model import ChatResponse, FakeModelClient, ToolCall, ToolResult
from lavender.model.openai_compat import MODEL_ENV_VARS, OpenAICompatClient, build_messages
from lavender.models import Brief, FailedReport, Result, Run, Task, worker_event_adapter
from lavender.router import Router, Tool
from lavender.router import core as router_core
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks import worker_runner as runner_module
from lavender.tasks.tools import create_worker_task, worker_task_tools
from lavender.worker.cli import load_model, worker_main

from conftest import classify
from test_llm_worker import make_ticket
from test_responses import KEY, http_model, stream
from test_worker import make_task


def configure(monkeypatch, client, api, selection=None):
    values = {
        "LAVENDER_MODEL_BASE_URL": client.url.removesuffix(
            "/responses" if api == "responses" else "/chat/completions"),
        "LAVENDER_MODEL_API_KEY": KEY,
        "LAVENDER_MODEL": "cline-pass/deepseek-v4.1-flash",
        "LAVENDER_MODEL_API": api,
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    if selection is not None:
        monkeypatch.setenv("LAVENDER_WORKER_MODEL", selection)
    return values


def assert_private(repo, workspace, values):
    # Check every run artifact, all events and the complete stored database.
    blobs = [json.dumps([e.model_dump(mode="json") for e in repo.events()]).encode(),
             "\n".join(repo.connection.iterdump()).encode()]
    blobs += [path.read_bytes() for path in workspace.rglob("*") if path.is_file()]
    for blob in blobs:
        assert all(value.encode() not in blob for value in values if value)


@pytest.mark.parametrize("api", ["chat", "responses"])
@pytest.mark.parametrize("selection", [None, "inherit", "worker-model-override"])
async def test_real_worker_subprocess_inherits_and_overrides(
        repo, tmp_path, monkeypatch, http_model, api, selection):
    make, requests = http_model
    client = make(api,
                  stream(api, call=("write_file", {"path": "hello.txt", "content": "hello"})),
                  stream(api, call=("finish", {"status": "delivered", "summary": "done",
                                              "artifacts": ["hello.txt"]})))
    values = configure(monkeypatch, client, api, selection)
    monkeypatch.setenv("LAVENDER_MODEL_UNUSED_SECRET", "unused-fixture-value")
    workspace = tmp_path / "workspace"
    task, _, run = make_task(repo)
    finished = await asyncio.wait_for(WorkerRunner(repo, workspace).run(run), 20)
    assert finished.status == "delivered"
    assert repo.get(Task, task.id).status == "completed"
    assert (workspace / "tasks" / task.id / "drafts" / run.id / "hello.txt").read_text() == "hello"
    assert repo.list(Result, task_id=task.id)[0].artifacts == ["hello.txt"]
    assert len(requests) == 2
    for request in requests:
        assert request["path"] == ("/v1/responses" if api == "responses" else "/v1/chat/completions")
        assert request["authorization"] == f"Bearer {KEY}"
        assert request["body"]["model"] == (selection if selection not in {None, "inherit"}
                                              else values["LAVENDER_MODEL"])
    assert finished.usage.input_tokens == 34
    assert finished.usage.output_tokens == 18
    assert finished.usage.cached_tokens == 12
    assert_private(repo, workspace, [KEY, values["LAVENDER_MODEL_BASE_URL"], values["LAVENDER_MODEL"],
                                     "worker-model-override", "unused-fixture-value"])


@pytest.mark.parametrize("selection", [None, "inherit", "override", "fake:script.json"])
def test_builtin_environment_is_an_exact_allowlist(repo, tmp_path, monkeypatch, selection):
    task, brief, _ = make_task(repo)
    for name in MODEL_ENV_VARS:
        monkeypatch.setenv(name, "fixture-" + name)
    monkeypatch.setenv("LAVENDER_MODEL_USER_AGENT", "FixtureWorker/2.0")
    monkeypatch.setenv("LAVENDER_MODEL_EXTRA", "private-unused")
    if selection is not None:
        monkeypatch.setenv("LAVENDER_WORKER_MODEL", selection)
    values = WorkerRunner(repo, tmp_path)._worker_env(brief)
    names = {name for name in values if name == "LAVENDER_MODEL" or name.startswith("LAVENDER_MODEL_")}
    fake = selection is not None and selection.startswith("fake:")
    assert names == (set() if fake else MODEL_ENV_VARS)
    assert values.get("LAVENDER_MODEL_USER_AGENT") == (None if fake else "FixtureWorker/2.0")
    assert all(values[name] == os.environ[name] for name in names)


def test_default_model_config_is_shared_and_mapping_is_isolated(monkeypatch):
    monkeypatch.setenv("LAVENDER_MODEL", "ambient-must-not-override")
    env = {"LAVENDER_MODEL_API_KEY": KEY}
    router = OpenAICompatClient.from_env(env)
    worker = load_model(None, env=env)
    assert (worker.url, worker.api_key, worker.model, worker.api) == (
        router.url, router.api_key, router.model, router.api)
    assert worker.model == "deepseek-v4.1-flash" and worker.api == "chat"
    assert worker.url == "https://api.deepseek.com/v1/chat/completions"


@pytest.mark.parametrize("field,value,reason", [
    ("LAVENDER_MODEL_API_KEY", None, "LAVENDER_MODEL_API_KEY is required"),
    ("LAVENDER_MODEL_API_KEY", "", "LAVENDER_MODEL_API_KEY is required"),
    ("LAVENDER_MODEL_API_KEY", "   ", "LAVENDER_MODEL_API_KEY is required"),
    ("LAVENDER_MODEL_API_KEY", KEY + "\n", "without whitespace or controls"),
    ("LAVENDER_MODEL_API", "invalid-private-value", "LAVENDER_MODEL_API must"),
    ("LAVENDER_MODEL_BASE_URL", "invalid-private-value", "LAVENDER_MODEL_BASE_URL must"),
    ("LAVENDER_MODEL_BASE_URL", "http://127.0.0.1:invalid/v1", "LAVENDER_MODEL_BASE_URL must"),
    ("LAVENDER_MODEL_BASE_URL", "https://user:private@example.test/v1", "LAVENDER_MODEL_BASE_URL must"),
    ("LAVENDER_MODEL", "", "LAVENDER_MODEL must"),
    ("LAVENDER_WORKER_MODEL", "   ", "LAVENDER_WORKER_MODEL must"),
    ("LAVENDER_WORKER_MODEL", "fake:missing-fixture.json", "fake model script could not be loaded"),
])
async def test_configuration_failure_has_one_run_and_no_http(
        repo, tmp_path, monkeypatch, http_model, field, value, reason):
    make, requests = http_model
    client = make("chat")
    configure(monkeypatch, client, "chat")
    if value is None:
        monkeypatch.delenv(field)
    else:
        monkeypatch.setenv(field, value)
    workspace = tmp_path / "workspace"
    task, _, run = make_task(repo)
    finished = await asyncio.wait_for(WorkerRunner(repo, workspace).run(run), 15)
    assert finished.status == "failed"
    assert requests == []
    assert len(repo.list(Run, task_id=task.id)) == 1
    failure, = [e.payload for e in repo.events() if e.kind == "run.failed"]
    assert reason in failure["reason"]
    assert failure["retryable"] is False and failure["will_retry"] is False
    assert repo.get(Task, task.id).status == "waiting_user"
    card, = [e.payload for e in repo.events() if e.kind == "card.inserted"]
    assert card["kind"] == "task_failed" and card["retryable"] is False
    assert_private(repo, workspace, [KEY, "invalid-private-value", "user:private"])


async def test_explicit_empty_environment_does_not_use_ambient_key(tmp_path, monkeypatch):
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", KEY)
    ticket = tmp_path / "ticket.json"
    ticket.write_text(make_ticket().model_dump_json(), encoding="utf-8")
    events = []
    report = await worker_main([str(ticket)], env={}, output=events.append)
    assert isinstance(report, FailedReport) and report.retryable is False
    assert "LAVENDER_MODEL_API_KEY is required" in report.reason
    assert events == [report]


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_worker_auth_failure_does_not_retry_or_leak(repo, tmp_path, monkeypatch, http_model, api):
    make, requests = http_model
    error = json.dumps({"error": {"message": "Rejected credential " + KEY}}).encode()
    configure(monkeypatch, make(api, (401, [error])), api)
    workspace = tmp_path / "workspace"
    task, _, run = make_task(repo)
    finished = await asyncio.wait_for(WorkerRunner(repo, workspace).run(run), 15)
    assert finished.status == "failed" and len(requests) == 1
    assert len(repo.list(Run, task_id=task.id)) == 1
    failure, = [e.payload for e in repo.events() if e.kind == "run.failed"]
    assert "HTTP 401" in failure["reason"] and failure["retryable"] is False
    assert_private(repo, workspace, [KEY])


@pytest.mark.parametrize("kind", ["external", "custom"])
async def test_external_adapter_and_custom_worker_never_receive_model_config(
        repo, tmp_path, monkeypatch, kind):
    for name in (*MODEL_ENV_VARS, "LAVENDER_MODEL_EXTRA"):
        monkeypatch.setenv(name, "private-fixture-value")
    script = tmp_path / "fake_cli.py"
    script.write_text(
        "import json, os\n"
        "assert not any(k.upper() == 'LAVENDER_MODEL' or k.upper().startswith('LAVENDER_MODEL_') for k in os.environ)\n"
        "report = {'type': 'report', 'status': 'delivered', 'summary': 'clean environment'}\n"
        f"print({'LAVENDER_REPORT ' if kind == 'external' else ''!r} + json.dumps(report), flush=True)\n",
        encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fixture", sys.executable, str(script)))
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    context = {"worker": {"kind": "external", "cli": "fixture"}} if kind == "external" else {}
    task, _, run = make_task(repo, context_extra=context)
    spawn = runner_module.spawn_process

    async def inspect_spawn(*argv, **options):
        # Assert at the adapter boundary as well as inside its CLI child.
        assert not any(k == "LAVENDER_MODEL" or k.startswith("LAVENDER_MODEL_") for k in options["env"])
        return await spawn(*argv, **options)

    monkeypatch.setattr(runner_module, "spawn_process", inspect_spawn)
    workspace = tmp_path / "workspace"
    argv = [sys.executable, str(script)] if kind == "custom" else None
    finished = await asyncio.wait_for(WorkerRunner(repo, workspace, worker_argv=argv).run(run), 20)
    assert finished.status == "delivered"
    assert_private(repo, workspace, ["private-fixture-value"])


def test_legacy_failure_reports_remain_retryable():
    report = worker_event_adapter.validate_json('{"type":"report","status":"failed","reason":"failed"}')
    assert report.retryable is True


@pytest.mark.parametrize("zone,expected", [
    ("Asia/Shanghai", "2026-11-10T07:30:00+08:00"),
    ("America/Los_Angeles", "2026-11-09T15:30:00-08:00"),
])
async def test_router_clock_is_local_fresh_and_last(repo, tmp_path, monkeypatch, zone, expected):
    now = datetime(2026, 11, 9, 23, 30, tzinfo=UTC)
    monkeypatch.setattr(constants, "DREAM_TIMEZONE", zone)
    monkeypatch.setattr(router_core, "utcnow", lambda: now)
    router = Router(repo, FakeModelClient([]), workspace=tmp_path)
    message, _ = repo.receive_message("chat", "现在几点？")
    results = [ToolResult(name="read_topic", value="topic data")]
    try:
        request = router._request("chat", "act", [message], results)
        assert request.context["clock"] == {"local_time": expected, "timezone": zone}
        first = build_messages(request)
        assert first[-1]["content"].endswith(f"{expected} ({zone})")
        assert first[-1]["content"].index("topic data") < first[-1]["content"].index(expected)
        assert expected not in first[0]["content"]
        now += timedelta(minutes=1)
        second = build_messages(router._request("chat", "act", [message], results))
        assert second[0] == first[0]
        assert second[-1]["content"].rsplit("Current local date/time", 1)[0] == first[-1]["content"].rsplit("Current local date/time", 1)[0]
        assert expected not in second[-1]["content"]
        assert router._request("chat", "classify", [message]).context["clock"]["timezone"] == zone
    finally:
        await router.close()


@pytest.mark.parametrize("timing", ["before_request", "during_reply"])
async def test_failed_task_creation_reply_preserves_answer_and_updates_status(repo, tmp_path, timing):
    scheduler = Scheduler(repo, tmp_path)

    async def create(context, arguments):
        value = await create_worker_task(context, arguments)
        if timing == "before_request":
            await scheduler.worker_runner.run(repo.get(Run, value["run_id"]))
        return value

    async def compose(request):
        state, = request.context["created_tasks"]
        system, _ = build_messages(request)
        assert "say naturally what you will do" in system["content"]
        if timing == "during_reply":
            assert state["run_status"] == "pending"
            await scheduler.worker_runner.run(repo.get(Run, state["run_id"]))
            return ChatResponse(text="现在是 13:41，已创建任务。")
        assert state["status"] == "waiting_user" and state["run_status"] == "failed"
        assert any(e.kind == "run.failed" for e in request.events)
        return ChatResponse(text="现在是 13:41，已创建任务。")

    model = FakeModelClient([ChatResponse(tool_calls=[
        ToolCall(name="create_worker_task", arguments={"goal": "job"})]), compose])
    tool = next(t for t in worker_task_tools() if t.name == "create_worker_task")
    router = Router(repo, model, [Tool(tool.name, create)], tmp_path, scheduler=scheduler)
    try:
        repo.receive_message("chat", "创建任务")
        await router.run_turn("chat")
        failure, = [e for e in repo.events() if e.kind == "run.failed"]
        reply, = [e for e in repo.events() if e.kind == "reply.created"]
        assert failure.id < reply.id
        assert "已创建" in reply.payload["text"]
        assert reply.payload["text"].startswith("现在是 13:41，已创建任务。")
        assert ("需要你来确认下一步" in reply.payload["text"]) == (timing == "during_reply")
        assert len(repo.list(Run)) == 1 and len(model.requests) == 2
    finally:
        await router.close()
        await scheduler.close()
