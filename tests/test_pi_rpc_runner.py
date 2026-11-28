"""Core integration tests with the local fake Pi and no provider calls."""

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from conftest import external_cli_config

from conftest import until
from test_pi_rpc_worker import FAKE_PI, pid_is_running, records
from lavender.constants import MAX_RETRIES, PI_SETTLEMENT_STALL_S
from lavender.models import Approval, Brief, Budget, Feedback, Result, Run, Schedule, SideEffect, Task, Usage
from lavender.models.common import utcnow
from lavender.router import Router, Tool
from lavender.model import FakeModelClient
from lavender.tasks import Scheduler, worker_capabilities
from lavender.tasks import scheduler as scheduler_module, worker_runner
from lavender.tasks.tools import WORKER_PARAMETERS, _answer_task, _retry_task, create_worker_task, give_feedback
from lavender.tasks.snapshots import rollback_directory, snapshot_directory
from lavender.worker import pi_rpc


def configure(tmp_path, monkeypatch, mode, *, source=FAKE_PI):
    fake = tmp_path / "fake_pi.py"
    fake.write_text(source, encoding="utf-8")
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


async def _applied_fixture(context, arguments):
    return {"applied": True}


def _ticket(tmp_path, run):
    return json.loads((tmp_path / ".lavender" / "runs" / run.id / "ticket.json").read_bytes())


@pytest.mark.parametrize("wake", ["answer", "approval", "steer", "subscription", "feedback"])
async def test_resume_checkpoint_only_sends_unread_task_facts(repo, tmp_path, monkeypatch, wake):
    configure(tmp_path, monkeypatch, "pause")
    task, first, workdir = make_run(repo, tmp_path, goal="ORIGINAL-GOAL")
    if wake == "subscription":
        original = repo.get(Brief, first.brief_id)
        repo.add(Brief(task_id=task.id, version=2, goal=original.goal, context={**original.context,
                       "subscription": {"schedule": {"kind": "interval", "seconds": 600}}}))
    repo.append_event("chat", "task.answer", {"task_id": task.id, "answer": "ALREADY-READ"})
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 12)
    assert repo.get(Run, first.id).status == "stuck"
    first_cp, = [e.payload for e in repo.events() if e.kind == "pi.session_checkpoint"]
    assert first_cp["session_ref"] and first_cp["last_active_at"]
    repo.append_event("chat", "task.answer", {"task_id": "other-task", "answer": "NOT-YOURS"})
    context = SimpleNamespace(router=SimpleNamespace(repo=repo, workspace=tmp_path, scheduler=scheduler),
                              conversation_id="chat", message_ids=[])
    due = None
    if wake == "answer":
        await _answer_task(context, {"task_id": task.id, "answer": "NEW-FACT"})
        expected = "task.answer"
    elif wake == "approval":
        approval = repo.add(Approval(task_id=task.id, conversation_id="chat", tool_name="fixture",
                                     action_tiers=[], arguments={"security": {}}))
        approval = repo.decide_approval(approval.id, "approved")
        router = Router(repo, FakeModelClient([]), [Tool("fixture", _applied_fixture)], tmp_path, scheduler)
        try:
            assert await router.apply_approval(approval)
            assert not scheduler.wake_pi_approval(approval)
        finally:
            await router.close()
        expected = "pi.approval_applied"
    elif wake == "steer":
        assert scheduler.steer_run(task.id, "NEW-FACT")
        expected = "pi.steer"
    elif wake == "feedback":
        message, _ = repo.receive_message("chat", "NEW-FACT")
        context.message_ids = [message.id]
        result = await give_feedback(context, {"task_id": task.id, "text": "NEW-FACT"})
        assert result["run_id"] is None
        expected = "feedback"
        event = next(e for e in reversed(repo.events(conversation_id="chat")) if e.kind == "feedback.created")
        due = event.created_at + timedelta(seconds=3)
    else:
        repo.add_schedule(Schedule(task_id=task.id, enabled=True, next_fire_at=utcnow() - timedelta(seconds=1)))
        expected = "pi.subscription_update"
    scheduler.tick(due)
    await asyncio.wait_for(scheduler.drain(), 12)
    same, resumed = records(workdir, "session-launches.jsonl")
    assert not same["resumed"] and resumed["resumed"] and same["path"] == resumed["path"]
    prompt = records(workdir)[-1]["message"]
    assert expected in prompt
    assert all(old not in prompt for old in ("ALREADY-READ", "NOT-YOURS", "ORIGINAL-GOAL", "Last result"))
    second = repo.list(Run, task_id=task.id)[-1]
    assert repo.get(Run, second.id).status == "stuck"
    if wake == "approval":
        assert not scheduler.wake_pi_approval(approval)
    if wake == "feedback":
        feedback, = repo.list(Feedback, task_id=task.id)
        assert feedback.consumed_by_run_id == second.id


@pytest.mark.parametrize("mode,limits,idle,expected", [
    ("rotate-low", {}, 0, None),
    ("rotate-low", {"SESSION_SOFT_TOKENS": "100"}, 0, None),
    ("rotate-success", {"SESSION_LONG_HISTORY_TOKENS": "100"}, 100, None),
    ("rotate-success", {"SESSION_IDLE_S": "60"}, 100, None),
    ("rotate-success", {"SESSION_SOFT_TOKENS": "100"}, 0, "keep"),
    ("rotate-success", {"SESSION_LONG_HISTORY_TOKENS": "100", "SESSION_IDLE_S": "60"}, 100, "keep"),
    ("rotate-missing", {"SESSION_SOFT_TOKENS": "100"}, 0, None),
    ("rotate-reject", {"SESSION_SOFT_TOKENS": "100"}, 0, "compact_rejected"),
    ("rotate-timeout", {"SESSION_SOFT_TOKENS": "100"}, 0, "compact_timeout"),
    ("rotate-ineffective", {"SESSION_SOFT_TOKENS": "100"}, 0, "compact_ineffective"),
    ("rotate-quota", {"SESSION_SOFT_TOKENS": "100"}, 0, "402"),
    ("rotate-401", {"SESSION_SOFT_TOKENS": "100"}, 0, "401"),
    ("rotate-403", {"SESSION_SOFT_TOKENS": "100"}, 0, "403"),
    ("rotate-429", {"SESSION_SOFT_TOKENS": "100"}, 0, "429"),
    ("rotate-late-stats", {"SESSION_SOFT_TOKENS": "100"}, 0, "keep"),
])
async def test_experimental_pi_rotation(repo, tmp_path, monkeypatch, mode, limits, idle, expected):
    configure(tmp_path, monkeypatch, mode)
    for key in ("SESSION_SOFT_TOKENS", "SESSION_LONG_HISTORY_TOKENS", "SESSION_IDLE_S"):
        monkeypatch.delenv(f"LAVENDER_PI_{key}", raising=False)
    for key, value in limits.items():
        monkeypatch.setenv(f"LAVENDER_PI_{key}", value)
    monkeypatch.setenv("LAVENDER_PI_COMPACT_TIMEOUT_S", "0.75" if mode in {"rotate-timeout", "rotate-late-stats"} else "4")
    now = utcnow()
    runner = worker_runner.WorkerRunner(repo, tmp_path, now=lambda: now)
    scheduler = Scheduler(repo, tmp_path, worker_runner=runner)
    task, first, workdir = make_run(repo, tmp_path)
    await asyncio.wait_for(runner.run(first), 15)
    assert repo.get(Run, first.id).status == "stuck"
    old = records(workdir, "session-launches.jsonl")[0]
    before = len(records(workdir))
    result = repo.add(Result(task_id=task.id, run_id=first.id, summary="Recorded progress", artifacts=["saved.txt"]))
    repo.add(SideEffect(run_id=first.id, conversation_id="chat", action="write", resource_key="saved.txt"))
    now += timedelta(seconds=idle)
    assert scheduler.steer_run(task.id, "ROTATION-UNREAD")
    second = repo.list(Run, task_id=task.id)[-1]
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    finished = repo.get(Run, second.id)
    events = [e.payload for e in repo.events() if e.kind == "pi.session_rotated"]
    provider_failure = expected in {"401", "402", "403", "429"}
    records_dir = workdir / ".failed_runs" / second.id if provider_failure else workdir
    commands = records(records_dir)[before:]
    names = [c["type"] for c in commands]
    launches = records(records_dir, "session-launches.jsonl")
    if expected in (None, "keep") or provider_failure:
        assert not events and len(launches) == 2 and launches[-1]["resumed"]
    else:
        rotation, = events
        assert rotation["reason"] == expected and rotation["session_ref"] is None
        assert (tmp_path / rotation["archive"] / Path(old["path"]).name).is_file()
        assert len(launches) == 3 and launches[1]["resumed"] and not launches[-1]["resumed"]
        handoff = json.loads((tmp_path / rotation["handoff"]).read_bytes())
        assert handoff["goal"] == task.goal and handoff["unread_fact_ids"]
        assert (handoff["progress"], handoff["result_id"], handoff["artifacts"]) == (
            result.summary, result.id, result.artifacts,
        )
        assert handoff["blocker"] == "Continue?"
        assert handoff["side_effects"] == [{"action": "write", "resource_key": "saved.txt"}]
        assert "Recorded progress" in next(c["message"] for c in commands if c["type"] == "prompt")
    assert names.count("compact") == (expected is not None)
    if provider_failure:
        assert finished.status == "failed" and "prompt" not in names
        assert len(repo.list(Run, task_id=task.id)) == 2
        failure, = [e.payload for e in repo.events() if e.kind == "run.failed"]
        assert expected in failure["reason"] and not failure["retryable"] and not failure["will_retry"]
    else:
        assert finished.status == "stuck" and (workdir / "saved.txt").is_file()
        assert names.count("prompt") == 1
        if expected is not None:
            assert names.index("compact") < names.index("prompt")
        assert "ROTATION-UNREAD" in next(c["message"] for c in commands if c["type"] == "prompt")
        assert finished.usage.input_tokens == 7475 + (30 if expected in {"keep", "compact_ineffective"} else 0)
        assert finished.usage.output_tokens == 6 + (4 if expected in {"keep", "compact_ineffective"} else 0)


async def test_live_steer_survives_compaction_rotation(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "rotate-steer")
    monkeypatch.setenv("LAVENDER_PI_SESSION_SOFT_TOKENS", "100")
    monkeypatch.setenv("LAVENDER_PI_COMPACT_TIMEOUT_S", "10")
    task, first, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, first.id).status == "stuck"
    assert scheduler.steer_run(task.id, "Wake the paused Run")
    second = repo.list(Run, task_id=task.id)[-1]
    scheduler.tick()
    gate = workdir / "release-compact"
    try:
        async with asyncio.timeout(12):
            while not any(c["type"] == "compact" for c in records(workdir)):
                await asyncio.sleep(0.02)
        assert scheduler.steer_run(task.id, "Live steer during compact")
        steer, = [e.payload for e in repo.events() if e.kind == "pi.steer" and "steer_id" in e.payload]
        gate.touch()
        await asyncio.wait_for(scheduler.drain(), 20)
        assert repo.get(Run, second.id).status == "stuck"
        compact_index = next(i for i, c in enumerate(records(workdir)) if c["type"] == "compact")
        commands = records(workdir)[compact_index:]
        assert [c["type"] for c in commands][:3] == ["compact", "prompt", "steer"]
        assert commands[2]["message"].endswith("\nLive steer during compact")
        assert sum(e.kind == "pi.session_rotated" for e in repo.events()) == 1
        checkpoint = [e.payload for e in repo.events() if e.kind == "pi.session_checkpoint"][-1]
        assert checkpoint["steer_acks"] == [steer["steer_id"]]
    finally:
        gate.touch(exist_ok=True)
        await scheduler.close()


async def test_crash_after_resume_retries_without_old_session(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "crash-on-resume")
    task, first, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 12)
    assert repo.get(Run, first.id).status == "stuck"
    repo.add(SideEffect(run_id=first.id, conversation_id="chat", action="write", resource_key="test-effect"))
    assert scheduler.steer_run(task.id, "UNREAD-ON-CRASH")
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    original, crashed, retried = repo.list(Run, task_id=task.id)
    assert crashed.status == "failed" and retried.status == "stuck" and retried.retry_count == 1
    archived = workdir / ".failed_runs" / crashed.id
    assert (archived / "dirty.txt").exists() and not (workdir / "dirty.txt").exists()
    private = tmp_path / ".lavender" / "runs" / crashed.id / "failed-pi-session" / "active"
    assert list(private.glob("*.jsonl"))
    assert not (archived / ".lavender" / "pi-session").exists()
    assert not (tmp_path / crashed.snapshot_ref / ".lavender" / "pi-session").exists()
    assert records(archived, "session-launches.jsonl")[-1]["resumed"]
    assert not records(workdir, "session-launches.jsonl")[-1]["resumed"]
    context = _ticket(tmp_path, retried)["context"]
    assert context["pi_replay_possible"] and context["pi_session_ref"] == ""
    assert "UNREAD-ON-CRASH" in json.dumps(context["pi_facts"])
    assert "test-effect" in json.dumps(context["epitaph"]["side_effects"])
    assert context["epitaph"]["dead_ends"]


async def test_missing_session_falls_back_to_handoff_without_dirty_rollback(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "pause")
    task, first, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 12)
    assert repo.get(Run, first.id).status == "stuck"
    session, = (workdir / ".lavender" / "pi-session").glob("*.jsonl")
    session.unlink()
    (workdir / "shared").mkdir()
    assert scheduler.steer_run(task.id, "STILL-UNREAD")
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 12)
    assert not records(workdir, "session-launches.jsonl")[-1]["resumed"]
    prompt = records(workdir)[-1]["message"]
    assert "Continue?" in prompt and "Read-only reference files: shared/" in prompt and "STILL-UNREAD" in prompt
    assert (workdir / "saved.txt").read_text(encoding="utf-8") == "keep"


async def test_non_resuming_adapter_checkpoints_pi_handoff(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "pause")
    task, first, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, first.id).status == "stuck"
    (workdir / "shared").mkdir()
    assert scheduler.steer_run(task.id, "SWITCH-FACT")
    switched = repo.list(Run, task_id=task.id)[-1]
    repo.add(Brief(task_id=task.id, version=2, goal=task.goal,
                   context={"worker": {"kind": "external", "cli": "fixture"}}))
    cli = tmp_path / "fallback.py"
    cli.write_text('import sys\nprompt = sys.stdin.read()\n'
                   'assert "SWITCH-FACT" in prompt and "shared/" in prompt\n'
                   'print(\'LAVENDER_REPORT {"status":"delivered","summary":"handoff accepted"}\')\n',
                   encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fixture", sys.executable, "-B", str(cli)))
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, switched.id).status == "delivered"
    assert (workdir / "saved.txt").read_text(encoding="utf-8") == "keep"
    cp = [e.payload for e in repo.events() if e.kind == "pi.session_checkpoint"][-1]
    assert cp["run_id"] == switched.id and cp["session_ref"] is None
    next_brief = repo.add(Brief(task_id=task.id, version=3, goal=task.goal,
                                context={"worker": {"kind": "pi_rpc"}}))
    repo.add(Run(task_id=task.id, brief_id=next_brief.id))
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert not records(workdir, "session-launches.jsonl")[-1]["resumed"]
    assert "SWITCH-FACT" not in records(workdir)[-1]["message"]


async def test_failed_pi_rollback_does_not_retry(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "early-exit")
    task, run, _ = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    monkeypatch.setattr(scheduler.worker_runner, "rollback", lambda run: False)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert len(repo.list(Run, task_id=task.id)) == 1
    assert repo.get(Run, run.id).status == "failed"
    failure, = [e.payload for e in repo.events() if e.kind == "run.failed"]
    assert not failure["retryable"] and not failure["will_retry"]
    assert "rollback incomplete" in failure["reason"]


@pytest.mark.parametrize("point", ["dispatch", "snapshot_directory", "PiDispatch"])
async def test_local_pi_setup_error_leaves_task_retryable_by_user(repo, tmp_path, monkeypatch, point):
    configure(tmp_path, monkeypatch, "delivered")
    task, run, _ = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)

    def fail(*args, **kwargs):
        raise OSError("fixture setup failure")

    async def fail_dispatch(*args):
        fail()

    with monkeypatch.context() as inject:
        if point == "dispatch":
            inject.setattr(scheduler.worker_runner, "run", fail_dispatch)
        else:
            inject.setattr(worker_runner, point, fail)
        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 10)
    assert repo.get(Run, run.id).status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    assert not any(e.kind == "pi.owner_unconfirmed" for e in repo.events())
    context = SimpleNamespace(router=SimpleNamespace(repo=repo))
    result = await _retry_task(context, {"task_id": task.id})
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, result["run_id"]).status == "delivered"


async def test_local_pi_cleanup_error_preserves_block(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "delivered")
    task, run, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    kill = scheduler.worker_runner._kill_tree

    async def fail_after_drain(process):
        await kill(process)  # Leave no actual process behind in the test.
        raise OSError("fixture: cannot confirm tree drain")

    monkeypatch.setattr(scheduler.worker_runner, "_kill_tree", fail_after_drain)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, run.id).status == "failed"
    assert scheduler.worker_runner.pi_owner_unconfirmed(task)
    assert not (workdir / ".failed_runs" / run.id).exists()


def test_failed_terminal_transition_does_not_write_owner_block(repo, tmp_path, monkeypatch):
    task, run, _ = make_run(repo, tmp_path)
    runner = Scheduler(repo, tmp_path).worker_runner
    finish = repo.finish_run

    def cancel_first(run_id, status):
        finish(run_id, "cancelled")
        return finish(run_id, status)

    monkeypatch.setattr(repo, "finish_run", cancel_first)
    assert runner.expire(run, task, "lease expired").status == "cancelled"
    assert not any(e.kind == "pi.owner_unconfirmed" for e in repo.events())


@pytest.mark.parametrize("catch_up", [False, True])
async def test_unconfirmed_owner_blocks_retry_and_schedule(repo, tmp_path, catch_up):
    task, run, _ = make_run(repo, tmp_path)
    repo.add(Brief(task_id=task.id, version=2, goal=task.goal, context={
        "worker": {"kind": "pi_rpc"}, "subscription": {"schedule": {"kind": "interval", "seconds": 600}},
    }))
    now = utcnow()
    repo.start_run(run.id, now - timedelta(seconds=1))
    scheduler = Scheduler(repo, tmp_path, now=lambda: now)
    scheduler.tick()
    card, = [e.payload for e in repo.events() if e.kind == "card.inserted"]
    assert card["button_actions"] == ["cancel"] and card["buttons"][0]["action"] == "cancel_task"
    context = SimpleNamespace(router=SimpleNamespace(repo=repo))
    with pytest.raises(ValueError, match="owner is unconfirmed"):
        await _retry_task(context, {"task_id": task.id})
    repo.add_schedule(Schedule(task_id=task.id, enabled=True, next_fire_at=now - timedelta(seconds=1)))
    if catch_up:
        scheduler._catch_up()
    else:
        scheduler.tick()
    assert repo.get(Task, task.id).status == "waiting_user"
    assert len(repo.list(Run, task_id=task.id)) == 1
    skipped, = [e.payload for e in repo.events() if e.kind == "schedule.skipped"]
    assert skipped["reason"] == "pi_owner_unconfirmed"
    assert repo.schedules()[0].next_fire_at > now


async def test_unexpired_unowned_pi_run_blocks_switch_and_shutdown(repo, tmp_path):
    task, run, _ = make_run(repo, tmp_path)
    repo.start_run(run.id, utcnow() + timedelta(minutes=1))
    repo.update_task(task.id, status="running")
    switched_brief = repo.add(Brief(task_id=task.id, version=2, goal=task.goal))
    replacement = repo.add(Run(task_id=task.id, brief_id=switched_brief.id))
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    assert task.id not in scheduler._running
    with pytest.raises(ValueError, match="owner is unconfirmed"):
        await scheduler.cancel_run(task.id)
    await scheduler.close()
    assert repo.get(Run, run.id).status == "running"
    assert repo.get(Run, replacement.id).status == "pending"


def test_expired_pi_run_with_unknown_owner_blocks_new_attempt(repo, tmp_path):
    task, run, workdir = make_run(repo, tmp_path)
    repo.start_run(run.id, utcnow() - timedelta(seconds=1))
    repo.update_task(task.id, status="running")
    workdir.mkdir(parents=True)
    draft = workdir / "untouched.txt"
    draft.write_text("unconfirmed owner", encoding="utf-8")
    replacement = repo.add(Run(task_id=task.id, brief_id=run.brief_id))
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    assert repo.get(Run, run.id).status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    assert repo.get(Run, replacement.id).status == "pending" and task.id not in scheduler._running
    assert draft.read_text(encoding="utf-8") == "unconfirmed owner"


def test_legacy_snapshot_session_is_never_restored(tmp_path):
    workdir = tmp_path / "work"
    session = workdir / ".lavender" / "pi-session"
    session.mkdir(parents=True)
    (session / "old.jsonl").write_text("old", encoding="utf-8")
    (session.parent / "other-state").touch()
    legacy = tmp_path / "legacy"
    snapshot_directory(workdir, legacy)
    (session / "old.jsonl").write_text("dirty", encoding="utf-8")
    archive = workdir / ".failed_runs" / "failed"
    private = tmp_path / "private-pi-session"
    assert rollback_directory(workdir, legacy, archive, pi_session=True, pi_archive=private)
    assert not session.exists()
    assert not list(archive.rglob("*.jsonl"))
    assert (private / "active" / "old.jsonl").read_text(encoding="utf-8") == "dirty"
    assert (session.parent / "other-state").exists()


@pytest.mark.parametrize("out_of_bounds", [True, False])
async def test_trusted_policy_kill_has_correct_retry_disposition(repo, tmp_path, monkeypatch, out_of_bounds):
    configure(tmp_path, monkeypatch, "stop")
    task, run, _ = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    try:
        await _started(repo)
        assert await scheduler.worker_runner.kill_pi_for_policy(run.id, out_of_bounds=out_of_bounds)
        await until(repo, lambda: any(e.kind == "run.failed" for e in repo.events()))
        failure = next(e.payload for e in repo.events() if e.kind == "run.failed")
        assert failure["reason"] == ("out_of_bounds" if out_of_bounds else "watchdog")
        assert failure["will_retry"] is not out_of_bounds
        assert len(repo.list(Run, task_id=task.id)) == (1 if out_of_bounds else 2)
    finally:
        await scheduler.close()


_WATCHDOG_PI = FAKE_PI.replace('        if mode == "tool":', '''\
        if mode.startswith("policy-"):
            if "Earlier failed runs" in req["message"]:
                turn("recovered")
                end()
                continue
            if mode == "policy-stall":
                child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(120)"],
                                         stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)
                Path("tree-pids.json").write_text(json.dumps([os.getpid(), child.pid]), encoding="utf-8")
                Path("dirty.txt").write_text("failed attempt", encoding="utf-8")
                turn("done but did not settle")
                end(settled=False)
                continue
            if mode in {"policy-repeat", "policy-error", "policy-oscillate", "policy-progress", "policy-incomplete"}:
                for index in range(4):
                    if index:
                        emit("turn_start")
                    tool_id = f"tool-{index}"
                    path = "second.txt" if mode == "policy-oscillate" and index % 2 else "first.txt"
                    if mode == "policy-error":
                        path = f"failed-{index}.txt"
                    content = f"fresh-{index}" if mode == "policy-progress" else "sentinel-private-result"
                    emit("tool_execution_start", toolCallId=tool_id, toolName="read", args={"path": path})
                    emit("tool_execution_end", toolCallId=tool_id if mode != "policy-incomplete" or index != 1 else "unmatched",
                         toolName="read", isError=mode == "policy-error", result={"content": [{"type": "text", "text": content}]})
                    emit("turn_end", message={"role": "assistant", "stopReason": "toolUse"})
                if mode in {"policy-repeat", "policy-error", "policy-oscillate"}:
                    continue
            elif mode == "policy-slow":
                # A completed tool turn does not start a deadline for the next model call.
                emit("tool_execution_start", toolCallId="first", toolName="read", args={"path": "file.txt"})
                emit("tool_execution_end", toolCallId="first", toolName="read", isError=False,
                     result={"content": [{"type": "text", "text": "observed"}]})
                emit("turn_end", message={"role": "assistant", "stopReason": "toolUse"})
                emit("turn_start")
                print('{"type":"pi_watchdog","kind":"settling"}', flush=True)
                Path("waiting-for-model").touch()
                while not Path("release-model").exists():
                    time.sleep(0.01)
            turn("healthy")
            end()
            continue
        if mode == "tool":''')


@pytest.mark.parametrize("mode,reason", [
    ("policy-repeat", "repeated_call"), ("policy-error", "repeated_error"),
    ("policy-oscillate", "oscillation"), ("policy-progress", None), ("policy-incomplete", None),
])
async def test_pi_watchdog_uses_complete_tool_turns(repo, tmp_path, monkeypatch, mode, reason):
    configure(tmp_path, monkeypatch, mode, source=_WATCHDOG_PI)
    task, run, _ = make_run(repo, tmp_path)
    runner = worker_runner.WorkerRunner(repo, tmp_path, monotonic=lambda: 0)
    assert (await asyncio.wait_for(runner.run(run), 15)).status == "delivered"
    failures = [e.payload for e in repo.events() if e.kind == "run.failed"]
    if reason is None:
        assert not failures
        assert len(repo.list(Run, task_id=task.id)) == 1
    else:
        failure, = failures
        assert failure["run_id"] == run.id and failure["reason"] == "watchdog"
        assert failure["policy_reason"] == reason and failure["will_retry"]
        assert len(repo.list(Run, task_id=task.id)) == 2
    assert "sentinel-private-result" not in json.dumps([e.payload for e in repo.events()])
    stdout = (tmp_path / ".lavender" / "runs" / run.id / "stdout.txt").read_bytes()
    assert b'"pi_watchdog"' not in stdout and b"sentinel-private-result" not in stdout


async def test_pi_watchdog_kills_settlement_tree_and_rolls_back_only_that_run(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "policy-stall", source=_WATCHDOG_PI)
    task, run, workdir = make_run(repo, tmp_path)
    sibling = workdir / "drafts" / "sibling" / "keep.txt"
    sibling.parent.mkdir(parents=True)
    sibling.write_text("unrelated draft", encoding="utf-8")
    workdir.joinpath("original.txt").write_text("baseline", encoding="utf-8")
    ticks = iter((0, PI_SETTLEMENT_STALL_S))
    runner = worker_runner.WorkerRunner(repo, tmp_path, monotonic=lambda: next(ticks, PI_SETTLEMENT_STALL_S))
    retried = await asyncio.wait_for(runner.run(run), 20)
    assert retried.status == "delivered" and retried.retry_count == 1
    failed, = [e.payload for e in repo.events() if e.kind == "run.failed"]
    assert failed["policy_reason"] == "settlement_stalled" and failed["timeout"] and failed["will_retry"]
    archived = workdir / ".failed_runs" / run.id
    pids = json.loads((archived / "tree-pids.json").read_text(encoding="utf-8"))
    assert not any(pid_is_running(pid) for pid in pids)
    assert (archived / "dirty.txt").is_file() and not (workdir / "dirty.txt").exists()
    assert (workdir / "original.txt").read_text(encoding="utf-8") == "baseline"
    assert sibling.read_text(encoding="utf-8") == "unrelated draft"
    assert _ticket(tmp_path, retried)["context"]["epitaph"]["dead_ends"]


async def test_pi_watchdog_does_not_arm_during_a_slow_model_call(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "policy-slow", source=_WATCHDOG_PI)
    task, run, workdir = make_run(repo, tmp_path)
    now = 0
    runner = worker_runner.WorkerRunner(repo, tmp_path, monotonic=lambda: now)
    running = asyncio.create_task(runner.run(run))
    try:
        async with asyncio.timeout(10):
            while not (workdir / "waiting-for-model").exists():
                await asyncio.sleep(.01)
        now = PI_SETTLEMENT_STALL_S * 10
        assert not running.done() and repo.get(Run, run.id).status == "running"
        (workdir / "release-model").touch()
        assert (await asyncio.wait_for(running, 10)).status == "delivered"
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
    assert len(repo.list(Run, task_id=task.id)) == 1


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
        assert steer["type"] == "steer"
        stale, forwarded = [json.loads(line) for line in control.read_bytes().splitlines()]
        assert stale == {"cmd": "stop"} and forwarded["cmd"] == "steer" and forwarded["text"] == text
        steer_id = forwarded["steer_id"]
        assert steer["message"] == f"[Lavender steer {steer_id}]\n{text}"
        checkpoint, = [e.payload for e in repo.events() if e.kind == "pi.session_checkpoint"]
        assert checkpoint["steer_acks"] == [steer_id]
        assert len([e for e in repo.events() if e.kind == "worker.progress"
                    and e.payload["message"] == "Pi steer queued for a later turn"]) == 1
    finally:
        await scheduler.close()


@pytest.mark.parametrize("persisted", [True, False], ids=["delivered", "queued-only"])
async def test_resume_replays_only_unseen_live_steer(repo, tmp_path, monkeypatch, persisted):
    configure(tmp_path, monkeypatch, "steer-pause-delivered" if persisted else "steer-pause-queued")
    task, first, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    text = "Distinct live steer fact"
    scheduler.tick()
    try:
        await _started(repo)
        assert scheduler.steer_run(task.id, text)
        await asyncio.wait_for(scheduler.drain(), 15)
        assert repo.get(Run, first.id).status == "stuck"
        steer, = [e for e in repo.events() if e.kind == "pi.steer"]
        steer_id = steer.payload["steer_id"]
        assert steer_id in (workdir / pi_rpc.CONTROL_PATH).read_text(encoding="utf-8")
        assert any(e.kind == "worker.progress" and e.payload.get("message") == "Pi steer queued for a later turn"
                   for e in repo.events())
        checkpoint, = [e.payload for e in repo.events() if e.kind == "pi.session_checkpoint"]
        assert checkpoint["steer_acks"] == ([steer_id] if persisted else [])
        session = workdir / checkpoint["session_ref"]
        assert (steer_id in session.read_text(encoding="utf-8")) is persisted
        assert scheduler.steer_run(task.id, "Wake the paused Run")
        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 15)
        resumed = repo.list(Run, task_id=task.id)[-1]
        assert resumed.status == "delivered"
        assert records(workdir, "session-launches.jsonl")[-1]["resumed"]
        prompt = records(workdir)[-1]["message"]
        assert "Wake the paused Run" in prompt
        assert (text in prompt) is not persisted
        assert (steer_id in prompt) is not persisted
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
    started = asyncio.Event()
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    cleanup_finished = asyncio.Event()

    async def never_ends():
        started.set()
        try:
            await asyncio.Future()
        finally:
            cleanup_started.set()
            await release_cleanup.wait()
            cleanup_finished.set()

    runner = scheduler._running["hung"] = asyncio.create_task(never_ends())
    stopper = None
    try:
        async with asyncio.timeout(15):
            await started.wait()
            stopper = asyncio.create_task(scheduler._stop_running("hung"))
            await cleanup_started.wait()
            # W6a keeps the runner registered until cleanup releases its slot.
            assert scheduler._running.get("hung") is runner
            assert not stopper.done()
            release_cleanup.set()
            assert await asyncio.shield(stopper)
        assert cleanup_finished.is_set() and runner.cancelled()
        assert "hung" not in scheduler._running
        assert "hung timed out; cancelling the runner" in caplog.text
    finally:
        release_cleanup.set()
        if stopper is not None:
            await asyncio.gather(stopper, return_exceptions=True)
        if not runner.done():
            runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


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
