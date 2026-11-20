"""Core integration tests with the local fake Pi and no provider calls."""

import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from conftest import until
from test_pi_rpc_worker import FAKE_PI, pid_is_running, records
from lavender.constants import MAX_RETRIES
from lavender.models import Brief, Budget, Result, Run, Task, Usage
from lavender.tasks import Scheduler, worker_capabilities
from lavender.tasks import scheduler as scheduler_module, worker_runner
from lavender.tasks.tools import WORKER_PARAMETERS, create_worker_task, give_feedback
from lavender.worker import pi_rpc


def configure(tmp_path, monkeypatch, mode):
    fake = tmp_path / "fake_pi.py"
    fake.write_text(FAKE_PI, encoding="utf-8")
    monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([sys.executable, "-B", str(fake), mode]))
    monkeypatch.setenv("LAVENDER_PI_PRICES", '{"input": 2, "output": 8, "cacheRead": 0.5}')
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.setenv("LAVENDER_PI_SEED_HOME", str(tmp_path / "empty-pi-test-seed"))
    monkeypatch.delenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", raising=False)
    monkeypatch.delenv("LAVENDER_PI_PROVIDER", raising=False)
    monkeypatch.delenv("LAVENDER_PI_MODEL", raising=False)


def make_run(repo, tmp_path, *, goal="fake goal", worker=None):
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step"))
    # Both nested and top-level attempts to override local configuration are inert.
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal, budget=Budget(), context={
        "worker": worker if worker is not None else {"kind": "pi_rpc"},
        "worker_argv": ["untrusted"], "argv": ["untrusted"],
        "env": {"LAVENDER_PI_RPC_ARGV": '["untrusted"]', "LAVENDER_PI_PRICES": '{}'},
        "LAVENDER_PI_RPC_ARGV": '["untrusted"]', "LAVENDER_PI_PRICES": '{}',
    }))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    return task, run, tmp_path / "tasks" / task.id


async def test_select_and_deliver_with_compaction_and_trusted_config(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "compaction")
    monkeypatch.setenv("LAVENDER_PI_PROVIDER", "fixture-provider")
    monkeypatch.setenv("LAVENDER_PI_MODEL", "fixture-model")
    task, run, workdir = make_run(repo, tmp_path, worker={
        "kind": "pi_rpc", "cli": "not-installed", "argv": ["untrusted"],
        "env": {"LAVENDER_PI_RPC_ARGV": '["untrusted"]', "LAVENDER_PI_PRICES": '{}',
                "LAVENDER_PI_PROVIDER": "untrusted", "LAVENDER_PI_MODEL": "untrusted",
                "LAVENDER_EXTERNAL_SANDBOX": "0", "LAVENDER_PI_RPC_ALLOW_UNSANDBOXED": "1"},
    })
    # A competing module in the task workspace or process PYTHONPATH must not load.
    bogus = workdir / "lavender"
    bogus.mkdir(parents=True)
    (bogus / "__init__.py").write_text("raise RuntimeError('untrusted code executed')\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(workdir))
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "unused-router-key")
    scheduler = Scheduler(repo, tmp_path)
    brief = repo.get(Brief, run.brief_id)
    assert scheduler.worker_runner._worker_argv(brief) == [sys.executable, "-I", "-m", "lavender.worker.pi_rpc"]
    values = scheduler.worker_runner._worker_env(brief)
    assert not {"PYTHONPATH", "LAVENDER_MODEL_API_KEY", "LAVENDER_PI_RPC_ALLOW_UNSANDBOXED"} & values.keys()
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    finished = repo.get(Run, run.id)
    assert finished.status == "delivered"
    launch, = records(workdir, "session-launches.jsonl")
    assert launch["argv"][:4] == ["--provider", "fixture-provider", "--model", "fixture-model"]
    assert "untrusted" not in launch["argv"]
    assert not any(e.kind == "worker.progress" and e.payload.get("message") == pi_rpc.DEFAULT_MODEL_WARNING
                   for e in repo.events())
    assert repo.list(Result, task_id=task.id)[0].summary == "done"
    # Assistant turns: (7475, 6, 2944) and (4511, 6, 0). Compaction: (367, 25, 60).
    assert finished.usage.input_tokens == 12353
    assert finished.usage.output_tokens == 37
    assert finished.usage.cached_tokens == 3004
    assert finished.usage.cost_usd == pytest.approx((9322 * 2 + 37 * 8 + 3004 * 0.5) / 1_000_000)
    deltas = [event.payload["usage"] for event in repo.events() if event.kind == "worker.usage"]
    assert sorted(delta["input_tokens"] for delta in deltas) == [367, 4511, 7475]
    compaction = next(delta for delta in deltas if delta["input_tokens"] == 367)
    assert compaction["output_tokens"] == 25 and compaction["cached_tokens"] == 60


@pytest.mark.parametrize("mode,retryable", [
    ("unauthorized", False),
    ("payment-required", False),
    ("forbidden", False),
    ("quota", False),
    ("rate-limit", True),
])
async def test_provider_failure_retries_only_for_rate_limit(repo, tmp_path, monkeypatch, mode, retryable):
    configure(tmp_path, monkeypatch, mode)
    task, run, _ = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 30)
    runs = repo.list(Run, task_id=task.id)
    assert repo.get(Run, run.id).status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    assert len(runs) == (MAX_RETRIES + 1 if retryable else 1)
    failures = [event.payload for event in repo.events() if event.kind == "run.failed"]
    assert len(failures) == len(runs)
    assert all(failure["retryable"] is retryable for failure in failures)
    assert [failure["will_retry"] for failure in failures] == [True] * (len(runs) - 1) + [False]
    warnings = [e.payload["run_id"] for e in repo.events()
                if e.kind == "worker.progress" and e.payload.get("message") == pi_rpc.DEFAULT_MODEL_WARNING]
    assert warnings == [attempt.id for attempt in runs]


async def _started(repo):
    await until(repo, lambda: any(event.kind == "worker.progress" and event.payload["message"] == "working"
                                  for event in repo.events()))


def _live_kills(scheduler, monkeypatch):
    original = scheduler.worker_runner._kill_tree
    live_kills = []

    async def observe(process):
        if process.returncode is None:
            live_kills.append(process.pid)
        await original(process)

    monkeypatch.setattr(scheduler.worker_runner, "_kill_tree", observe)
    return live_kills


@pytest.mark.parametrize("hard", [False, True], ids=["settles", "hard-kill"])
async def test_user_stop(repo, tmp_path, monkeypatch, hard):
    configure(tmp_path, monkeypatch, "blocked-input" if hard else "stop")
    # Fill stdin in the hard case so the fake's adapter cannot reach the control poll.
    task, run, workdir = make_run(repo, tmp_path, goal="x" * 300_000 if hard else "stop me")
    scheduler = Scheduler(repo, tmp_path)
    kills = _live_kills(scheduler, monkeypatch)
    assert worker_runner.PI_STOP_GRACE_S == pi_rpc.ABORT_TIMEOUT_S + 5
    if hard:
        monkeypatch.setattr(worker_runner, "PI_STOP_GRACE_S", 0.8)
    scheduler.tick()
    try:
        if hard:
            async with asyncio.timeout(15):
                while not (workdir / "tree-pids.json").is_file():
                    await asyncio.sleep(0.025)
            pids = records(workdir, "tree-pids.json")[0]
            assert all(pid_is_running(pid) for pid in pids)
        else:
            await _started(repo)
        stop = asyncio.create_task(scheduler.cancel_task(task.id, trust="user_typed"))
        control = workdir / pi_rpc.CONTROL_PATH
        async with asyncio.timeout(5):
            while control.stat().st_size == 0:
                await asyncio.sleep(0.01)
        assert control.read_bytes() == b'{"cmd":"stop"}\n'
        assert not kills
        assert (await asyncio.wait_for(stop, 12)).status == "cancelled"
        assert repo.get(Run, run.id).status == "failed"
        assert repo.get(Run, run.id).usage == Usage()
        assert len(repo.list(Run, task_id=task.id)) == 1
        failure, = [event.payload for event in repo.events() if event.kind == "run.failed"]
        assert not failure["retryable"] and not failure["will_retry"]
        assert failure["reason"] == ("aborted by core: Pi RPC stop grace expired" if hard else "aborted by core")
        failed_dir = workdir / ".failed_runs" / run.id
        assert (failed_dir / pi_rpc.CONTROL_PATH).read_bytes() == b'{"cmd":"stop"}\n'
        assert bool(kills) is hard
        if hard:
            assert not any(pid_is_running(pid) for pid in pids)
        else:
            assert [req["type"] for req in records(failed_dir)] == ["prompt", "clear_queue", "abort"]
            usage, = [event.payload["usage"] for event in repo.events() if event.kind == "worker.usage"]
            assert usage == Usage().model_dump()
    finally:
        await scheduler.close()


async def test_steer_live_turn(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "steer")
    task, run, workdir = make_run(repo, tmp_path)
    control = workdir / pi_rpc.CONTROL_PATH
    control.parent.mkdir(parents=True)
    control.write_bytes(b'{"cmd":"stop"}\n')  # Previous invocation's stop is stale.
    scheduler = Scheduler(repo, tmp_path)
    assert not scheduler.steer_run(task.id, "too early")
    scheduler.tick()
    try:
        await _started(repo)
        text = "Use port 8080.\nSecond line."
        assert scheduler.steer_run(task.id, text)
        await asyncio.wait_for(scheduler.drain(), 15)
        assert repo.get(Run, run.id).status == "delivered"
        prompt, steer = records(workdir)
        assert prompt["type"] == "prompt"
        assert steer["type"] == "steer" and steer["message"] == text
        stale, forwarded = [json.loads(line) for line in control.read_bytes().splitlines()]
        assert stale == {"cmd": "stop"} and forwarded == {"cmd": "steer", "text": text}
        assert len([e for e in repo.events() if e.kind == "worker.progress"
                    and e.payload["message"] == "Pi steer queued for a later turn"]) == 1
    finally:
        await scheduler.close()


async def test_router_selector_keeps_existing_kinds_and_capabilities(repo, tmp_path):
    scheduler = Scheduler(repo, tmp_path)
    context = SimpleNamespace(router=SimpleNamespace(repo=repo, workspace=tmp_path, scheduler=scheduler),
                              conversation_id="chat", message_ids=[])
    assert "pi_rpc" in WORKER_PARAMETERS["properties"]["worker_kind"]["enum"]
    for args, expected in [({}, None), ({"worker_cli": "pi"}, {"kind": "external", "cli": "pi"}),
                           ({"worker_kind": "pi_rpc"}, {"kind": "pi_rpc"})]:
        result = await create_worker_task(context, {"goal": "fake", **args})
        assert repo.get(Brief, result["brief_id"]).context.get("worker") == expected
    for args in [{"worker_kind": "unknown"}, {"worker_kind": "pi_rpc", "worker_cli": "pi"}]:
        with pytest.raises(ValueError, match="worker_kind"):
            await create_worker_task(context, {"goal": "fake", **args})
    capabilities = worker_capabilities("pi_rpc")
    assert capabilities is pi_rpc.CAPABILITIES
    assert capabilities["supports_steer"] == "queue_only" and capabilities["supports_pre_tool_hook"] is False
    with pytest.raises(TypeError):
        capabilities["supports_steer"] = "unsupported"
    assert worker_capabilities("external") is None


def test_control_refuses_replacement(tmp_path):
    control = worker_runner._PiControl(tmp_path)
    control.mark_ready()
    control.path.rename(control.path.with_suffix(".old"))
    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_bytes(b"do not overwrite")
    os.link(unrelated, control.path)
    with pytest.raises(OSError, match="was replaced"):
        control.append({"cmd": "steer", "text": "not written"})
    assert unrelated.read_bytes() == b"do not overwrite"


@pytest.mark.skipif(os.name != "nt", reason="requires the native Windows sandbox")
async def test_sandbox_setup_failure_never_runs_pi(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "delivered")
    _, run, workdir = make_run(repo, tmp_path)
    workdir.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.touch()
    os.link(outside, workdir / "forbidden-hard-link")
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, run.id).status == "failed"
    failure, = [event.payload for event in repo.events() if event.kind == "run.failed"]
    assert "hard-linked file" in failure["reason"] and not failure["retryable"]
    assert not list(workdir.rglob("rpc-commands.jsonl"))


def test_bare_pi_does_not_search_task_files(tmp_path, monkeypatch):
    workspace = tmp_path / "task"
    workspace.mkdir()
    command = workspace / ("pi.cmd" if os.name == "nt" else "pi")
    command.write_bytes(b"must not execute")
    command.chmod(0o755)
    monkeypatch.chdir(workspace)
    settings = {"PATH": os.pathsep.join([".", str(workspace)])}
    with pytest.raises(FileNotFoundError, match="trusted PATH"):
        pi_rpc._resolve_pi(["pi"], workspace, settings)
    executable = Path(sys.executable)
    for path in (str(executable.parent), f'"{executable.parent}"'):
        assert pi_rpc._resolve_pi([executable.name], workspace, {"PATH": path}) == [str(executable)]


@pytest.mark.skipif(os.name != "nt", reason="requires the native Windows sandbox")
async def test_stop_immediately_after_tick_waits_for_sandbox_ready(repo, tmp_path, monkeypatch, caplog):
    configure(tmp_path, monkeypatch, "stop")
    task, run, workdir = make_run(repo, tmp_path)
    # The old record must be ignored even when core has a stop waiting to flush.
    path = workdir / pi_rpc.CONTROL_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"cmd":"steer","text":"stale"}\n')
    scheduler = Scheduler(repo, tmp_path)
    kills = _live_kills(scheduler, monkeypatch)
    request_stop = scheduler.worker_runner.request_stop

    def stop_before_ready(task_id):
        control = scheduler.worker_runner._pi_controls[task_id]
        assert not control.ready
        assert scheduler.steer_run(task_id, "drop this pending steer")
        assert request_stop(task_id)
        assert control.pending == [{"cmd": "stop"}]
        return True

    monkeypatch.setattr(scheduler.worker_runner, "request_stop", stop_before_ready)
    scheduler.tick()
    stop = asyncio.create_task(scheduler.cancel_task(task.id, trust="user_typed"))
    try:
        assert (await asyncio.wait_for(stop, 15)).status == "cancelled"
        assert repo.get(Run, run.id).status == "failed" and not kills
        failed_dir = workdir / ".failed_runs" / run.id
        assert [req["type"] for req in records(failed_dir)] == ["prompt", "clear_queue", "abort"]
        assert (failed_dir / pi_rpc.CONTROL_PATH).read_bytes() == (
            b'{"cmd":"steer","text":"stale"}\n{"cmd":"stop"}\n')
        assert "Could not append Pi" not in caplog.text
        assert "sharing violation" not in caplog.text.lower()
    finally:
        await scheduler.close()


@pytest.mark.parametrize("with_feedback", [False, True], ids=["cancel-run", "immediate-feedback"])
async def test_pi_stop_keeps_task_open_and_restarts_cleanly(repo, tmp_path, monkeypatch, with_feedback):
    configure(tmp_path, monkeypatch, "restart")
    task, run, workdir = make_run(repo, tmp_path, goal="old goal")
    scheduler = Scheduler(repo, tmp_path)
    kills = _live_kills(scheduler, monkeypatch)
    scheduler.tick()
    try:
        await _started(repo)
        if with_feedback:
            context = SimpleNamespace(router=SimpleNamespace(repo=repo, workspace=tmp_path, scheduler=scheduler),
                                      conversation_id="chat", message_ids=[])
            result = await give_feedback(context, {"task_id": task.id, "text": "new guidance",
                                                   "mode": "immediate", "goal": "new goal"})
            next_run = repo.get(Run, result["run_id"])
        else:
            assert await scheduler.cancel_run(task.id)
            brief = repo.version_brief(repo.get(Brief, run.brief_id), goal="new goal", reason="fixture")
            next_run = repo.add(Run(task_id=task.id, brief_id=brief.id))
        assert repo.get(Task, task.id).status == "open"
        assert repo.get(Run, run.id).status == "failed"
        assert next_run.status == "pending" and next_run.retry_count == 0
        failure, = [e.payload for e in repo.events() if e.kind == "run.failed"]
        assert failure["reason"] == "aborted by core" and not failure["retryable"] and not kills
        assert not (workdir / "dirty.txt").exists()
        failed_dir = workdir / ".failed_runs" / run.id
        assert (failed_dir / "dirty.txt").is_file()
        assert [req["type"] for req in records(failed_dir)] == ["prompt", "clear_queue", "abort"]
        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 15)
        assert repo.get(Run, next_run.id).status == "delivered" and not kills
        prompt, = records(workdir)
        assert "new goal" in prompt["message"] and ("new guidance" in prompt["message"]) is with_feedback
        launch, = records(workdir, "session-launches.jsonl")
        assert not launch["resumed"]
    finally:
        await scheduler.close()


async def test_stop_running_timeout_cancels_and_awaits_runner(repo, tmp_path, monkeypatch, caplog):
    scheduler = Scheduler(repo, tmp_path)
    monkeypatch.setattr(scheduler.worker_runner, "request_stop", lambda _: True)
    monkeypatch.setattr(scheduler_module, "PI_STOP_GRACE_S", 0)
    monkeypatch.setattr(scheduler_module, "KILL_TIMEOUT_S", 0)
    called = asyncio.Event()

    async def never_ends():
        try:
            await asyncio.Future()
        finally:
            assert "hung" not in scheduler._running
            called.set()

    runner = scheduler._running["hung"] = asyncio.create_task(never_ends())
    async with asyncio.timeout(8):
        assert await scheduler._stop_running("hung")
    assert called.is_set() and runner.cancelled()
    assert "hung timed out; cancelling the runner" in caplog.text


@pytest.mark.parametrize("stop_first", [False, True])
async def test_eof_grace_is_not_extended_by_stop(tmp_path, stop_first):
    control = worker_runner._PiControl(tmp_path)
    if stop_first:
        control.stop()
    loop = asyncio.get_running_loop()
    before = loop.time()
    async with control.timeout(worker_runner.EOF_GRACE_S, extend_for_stop=False):
        eof_at = control.clock.when()
        control.stop()
        assert eof_at == control.clock.when() < control.stop_deadline
        assert before + worker_runner.EOF_GRACE_S <= eof_at <= loop.time() + worker_runner.EOF_GRACE_S


def test_steer_returns_false_on_append_error(repo, tmp_path, caplog):
    runner = Scheduler(repo, tmp_path).worker_runner
    control = runner._pi_controls["running"] = worker_runner._PiControl(tmp_path)
    control.mark_ready()
    control.path.unlink()
    assert not runner.steer("running", "cannot append")
    assert "Could not append Pi steer" in caplog.text


@pytest.mark.skipif(os.name != "nt", reason="requires the native Windows sandbox")
@pytest.mark.parametrize("abort", [False, True], ids=["delivered", "rollback"])
async def test_pi_agent_seed_is_writable_and_not_retained(repo, tmp_path, monkeypatch, abort):
    configure(tmp_path, monkeypatch, "seed-abort" if abort else "seed-delivery")
    seed = tmp_path / "pi-source"
    seed.mkdir()
    names = ("settings.json", "models.json", "auth.json", "models-store.json")
    for name in (*names, "history.jsonl", "extra.json"):
        (seed / name).write_text(json.dumps({"test": "fixture-" + name}), encoding="utf-8")
    (seed / "sessions").mkdir()
    monkeypatch.setenv("LAVENDER_PI_SEED_HOME", str(seed))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "ignored-agent-dir"))
    worker = {"kind": "pi_rpc", "PI_CODING_AGENT_DIR": str(tmp_path / "ignored-task-source")}
    task, run, workdir = make_run(repo, tmp_path, worker=worker)
    # Even stale state present at snapshot time must not enter the snapshot.
    temp = workdir / ".lavender-cli-tmp"
    temp.mkdir(parents=True)
    (temp / "stale.tmp").touch()
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    try:
        if abort:
            await _started(repo)
            assert (await scheduler.cancel_task(task.id)).status == "cancelled"
        await asyncio.wait_for(scheduler.drain(), 15)
        finished = repo.get(Run, run.id)
        assert finished.status == ("failed" if abort else "delivered")
        reports = [e.payload for e in repo.events() if e.kind == "worker.report"]
        assert len(reports) == 1
        if abort:
            assert reports[0]["reason"] == "aborted by core"
        else:
            result, = repo.list(Result, task_id=task.id)
            assert result.artifacts == reports[0]["artifacts"] == ["result.txt"]
            assert result.summary == "[Pi agent state omitted]"
        assert not temp.exists()
        assert not list(workdir.rglob("auth.json"))
        assert not ((tmp_path / finished.snapshot_ref) / temp.name).exists()
        assert os.environ["PI_CODING_AGENT_DIR"] == str(tmp_path / "ignored-agent-dir")
        for name in names:
            assert json.loads((seed / name).read_bytes()) == {"test": "fixture-" + name}
            assert "fixture-" + name not in json.dumps(reports)
        assert "pi-agent" not in json.dumps(reports)
    finally:
        await scheduler.close()


@pytest.mark.skipif(os.name != "nt", reason="requires Windows opt-out")
async def test_sandbox_opt_out_reports_progress_to_core(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "delivered")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
    _, run, _ = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, run.id).status == "delivered"
    assert any(event.kind == "worker.progress" and event.payload["message"] == pi_rpc.UNSANDBOXED_WARNING
               for event in repo.events())


def test_windows_sandbox_opt_out_requires_explicit_flag(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(pi_rpc, "os", SimpleNamespace(name="nt"))
    settings = {"LAVENDER_EXTERNAL_SANDBOX": "0"}
    with pytest.raises(ValueError, match="requires the external sandbox"):
        pi_rpc._sandbox_options(tmp_path, settings)
    assert pi_rpc._sandbox_options(tmp_path, {**settings, "LAVENDER_PI_RPC_ALLOW_UNSANDBOXED": "1"}) == {}
    assert "without the Windows Low-integrity sandbox" in caplog.text
