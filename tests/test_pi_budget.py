"""W5v integration: real adapter pipes, fake Pi/CLI/transport and clocks."""

import asyncio
import json
import os
import sys
from types import SimpleNamespace

import pytest

from lavender.constants import OUTLINE_SECONDS
from lavender.model.budget import UsdLimits
from lavender.model.rate_limit import ProviderLimits
from lavender.model.usage_guard import UsageGuardLimits
from lavender.models import Brief, Budget, Run, Task
from lavender.tasks import Scheduler, runner as script_runner, worker_runner
from lavender.worker.pi_rpc import usage_route
from conftest import until
from test_core_budget import client, managed, offline, reply, request, rows, wait_for_queue, wire  # noqa: F401
from test_pi_rpc_runner import make_run
from test_worker_budget import hold

PI = r'''
import json, pathlib, sys, time
mode, *flags = sys.argv[1:]
provider = flags[flags.index("--provider") + 1] if "--provider" in flags else "chatflowsai"
count = 0
usage = {"input_tokens": 8, "cached_tokens": 3, "output_tokens": 2, "cost_usd": "0.02"}

def emit(kind, **data):
    print(json.dumps({"type": kind, **data}), flush=True)

def attempt():
    emit("lavender_transport_attempt", attempt_id=str(count + 1), provider="chatflowsai", model="pi-model")

def finish():
    emit("message_end", message={"role": "assistant", "stopReason": "stop", "content": []})
    emit("agent_settled")

for line in sys.stdin:
    call = json.loads(line)
    kind = call["type"]
    if kind == "lavender_transport_init":
        emit("response", id=call["id"], command=kind, success=mode != "unsupported",
             data={"version": 1, "boundary": "each_transport_attempt"})
    elif kind == "set_auto_retry":
        emit("response", id=call["id"], command=kind, success=True)
    elif kind == "prompt":
        pathlib.Path("prompt.txt").write_text("prompt", encoding="utf-8")
        if mode.startswith("observe"):
            if mode == "observe-hold":
                deadline = time.monotonic() + 15
                while not pathlib.Path("release.txt").exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
            msg = {"role": "assistant", "provider": provider, "model": "pi-model",
                   "responseId": "stable", "stopReason": "stop",
                   "usage": {"input": 4, "cacheRead": 3, "cacheWrite": 1, "output": 2}}
            emit("message_end", message=msg)
            emit("message_end", message=msg)
            emit("message_end", message={**msg, "responseId": "missing", "usage": None})
            emit("agent_settled")
        else:
            attempt()
            if mode == "exit-queued":
                sys.exit(8)
    elif kind == "lavender_transport_grant":
        count += 1
        assert call["attempt_id"] == str(count)
        pathlib.Path("count.txt").write_text(str(count), encoding="utf-8")
        emit("lavender_transport_started", attempt_id=str(count))
        if mode == "exit-sent":
            sys.exit(9)
        if mode == "outline-write" and count == 1:
            pathlib.Path("unapproved.txt").write_text("not approved", encoding="utf-8")
        emit("lavender_transport_settled", attempt_id=str(count), usage=usage if count == 1 else None)
        if count == 1:
            emit("lavender_transport_settled", attempt_id=str(count), usage=usage)
            attempt()
        else:
            finish()
    elif kind == "clear_queue":
        emit("response", id=call["id"], command=kind, success=True)
    elif kind == "abort":
        emit("response", id=call["id"], command=kind, success=True)
        emit("agent_settled", aborted=True)
'''


def configure(tmp_path, monkeypatch, mode="gated", billing="metered"):
    fake = tmp_path / "fake_pi_budget.py"
    fake.write_text(PI, encoding="utf-8")
    monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([sys.executable, "-B", str(fake), mode]))
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
    monkeypatch.setenv("LAVENDER_PI_PROVIDER", "chatflowsai")
    monkeypatch.setenv("LAVENDER_PI_MODEL", "pi-model")
    monkeypatch.delenv("LAVENDER_PI_SUBSCRIPTION_PROFILE", raising=False)
    monkeypatch.delenv("LAVENDER_PI_SUBSCRIPTION_RESET_AT", raising=False)
    monkeypatch.delenv("LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S", raising=False)
    monkeypatch.delenv("LAVENDER_PI_BILLING", raising=False)
    if billing == "subscription":
        monkeypatch.setenv("LAVENDER_PI_SUBSCRIPTION_PROFILE", "fixture")
    else:
        monkeypatch.setenv("LAVENDER_PI_BILLING", billing)
    monkeypatch.setenv("LAVENDER_PI_RPC_TRANSPORT", "" if mode.startswith("observe") else "v1")


def setup(repo, tmp_path, **kwargs):
    guard, clock, wall = managed(repo, **kwargs)
    scheduler = Scheduler(repo, tmp_path, now=wall)
    scheduler.usage_guard = guard
    return scheduler, guard, clock, wall


@pytest.mark.parametrize("billing", ["free", "subscription", "metered"])
async def test_pi_and_core_share_rpm_and_concurrency_for_each_attempt(repo, tmp_path, monkeypatch, billing):
    configure(tmp_path, monkeypatch, billing=billing)
    scheduler, guard, clock, _ = setup(repo, tmp_path, caps={"chatflowsai": ProviderLimits(concurrency=1, rpm=1)})
    task, run, workdir = make_run(repo, tmp_path)
    slow, started, release = hold(reply())
    wire(monkeypatch, slow)
    core = asyncio.create_task(client(guard).chat(request()))
    try:
        await asyncio.wait_for(started.wait(), 5)
        scheduler.tick()
        queued, = await wait_for_queue(guard.limiter, lambda w: bool(w))
        assert queued.source == "pi" and "concurrency" in queued.reasons
        assert not (workdir / "count.txt").exists()
    finally:
        release.set()
        await core
    clock.advance_to(60)
    await wait_for_queue(guard.limiter, lambda w: bool(w) and w[0].id != queued.id)
    assert (workdir / "count.txt").read_text() == "1"
    assert len(rows(repo)) == 2  # One core and one Pi, not the replay or queued continuation.
    clock.advance_to(120)
    await asyncio.wait_for(scheduler.drain(), 20)
    assert repo.get(Run, run.id).status == "delivered"
    pi = [r for r in rows(repo) if r["task_id"] == task.id]
    assert [r["billing"] for r in pi] == [billing, billing]
    assert [(r["input_tokens"], r["cached_tokens"], r["output_tokens"]) for r in pi] == [(8, 3, 2), (None, None, None)]
    assert pi[0]["cost_nanos"] == (20_000_000 if billing == "metered" else None)
    assert bool(repo.subscription_events()) == (billing == "subscription")


@pytest.mark.parametrize("decision", ["continue", "stop"])
async def test_pi_pause_parks_live_continuation_and_honors_decision(repo, tmp_path, monkeypatch, decision):
    configure(tmp_path, monkeypatch)
    scheduler, guard, _, wall = setup(repo, tmp_path, limits=UsageGuardLimits(task_tokens=5, daily_tokens=None))
    task, run, workdir = make_run(repo, tmp_path)
    scheduler.tick()
    try:
        await until(repo, lambda: guard.active_episode(task.id) is not None)
        assert (workdir / "count.txt").read_text() == "1"
        assert not guard.limiter.waits()  # This is a task pause, not a capacity wait.
        wall.advance()
        assert await scheduler.decide_usage_pause(task, guard.active_episode(task.id), decision, trust="user_typed")
        await asyncio.wait_for(scheduler.drain(), 20)
    finally:
        if task.id in scheduler._running:
            await scheduler.cancel_task(task.id)
    assert len(repo.list(Run, task_id=task.id)) == 1
    if decision == "stop":
        assert repo.get(Task, task.id).status == "cancelled"
        assert len(rows(repo)) == 1
    else:
        assert repo.get(Run, run.id).status == "delivered"
        assert len(rows(repo)) == 2


async def test_cancel_pi_provider_wait_without_recording_a_send(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    scheduler, guard, _, _ = setup(repo, tmp_path)
    task, run, _ = make_run(repo, tmp_path)
    held = await guard.acquire("chatflowsai")
    held.mark_sent()
    try:
        scheduler.tick()
        queued, = await wait_for_queue(guard.limiter, bool)
        assert guard.limiter.cancel_wait(queued.id)
        await asyncio.wait_for(scheduler.drain(), 20)
        assert repo.get(Run, run.id).status == "stuck"
        assert not rows(repo)
    finally:
        held.settle()


@pytest.mark.parametrize("mode", ["exit-queued", "exit-sent"])
async def test_pi_exit_cleans_pending_or_accounts_confirmed_attempt(repo, tmp_path, monkeypatch, mode):
    configure(tmp_path, monkeypatch, mode)
    scheduler, guard, _, _ = setup(repo, tmp_path)
    _, run, _ = make_run(repo, tmp_path)
    held = None
    if mode == "exit-queued":
        held = await guard.acquire("chatflowsai")
        held.mark_sent()
    try:
        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 20)
        assert not guard.limiter.waits()
        assert repo.get(Run, run.id).status == "failed"
        if held is not None:
            assert not rows(repo)
        else:
            assert rows(repo) and all(r["sent"] == 1 and r["input_tokens"] is None for r in rows(repo))
            permit = await asyncio.wait_for(guard.acquire("chatflowsai"), 1)
            permit.release_unsent()
    finally:
        if held is not None:
            held.settle()


@pytest.mark.parametrize("mode,usd,reason", [
    ("unsupported", None, "does not support Lavender admission v1"),
    ("gated", UsdLimits(daily_usd="0.01"), "budget_blocked"),
    ("observe", None, "adapter_transport_uncontrolled"),
])
async def test_unsupported_transport_or_metered_upper_bound_fails_closed(repo, tmp_path, monkeypatch, mode, usd, reason):
    configure(tmp_path, monkeypatch, mode)
    caps = {"chatflowsai": ProviderLimits(rpm=2)} if mode == "observe" else None
    scheduler, _, _, _ = setup(repo, tmp_path, usd=usd, caps=caps)
    task, run, workdir = make_run(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert repo.get(Run, run.id).status in {"failed", "stuck"}
    assert len(repo.list(Run, task_id=task.id)) == 1
    assert reason in str([e.payload for e in repo.events() if e.kind in {"worker.model_blocked", "run.failed"}])
    assert not (workdir / "count.txt").exists()
    assert not rows(repo)
    if mode != "gated":
        assert not (workdir / "prompt.txt").exists()


async def test_stock_pi_observes_replay_and_missing_usage_under_default_cap(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "observe")
    scheduler, _, _, _ = setup(repo, tmp_path)
    _, run, _ = make_run(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert repo.get(Run, run.id).status == "delivered"
    first, missing = rows(repo)
    assert first["input_tokens"] == 8 and first["cached_tokens"] == 3 and first["cost_nanos"] is None
    assert missing["input_tokens"] is None and missing["output_tokens"] is None
    event, = [e for e in repo.events() if e.kind == "worker.usage_unobserved"]
    assert event.payload["unobserved_requests"] is None and event.payload["observed_reports"] == 2
    assert event.payload["admission"] == "run_concurrency"
    assert event.payload["run_concurrency_providers"] == ["chatflowsai"]


@pytest.mark.parametrize("reports,paused", [(False, False), (True, False), (True, True)])
async def test_external_cli_never_uses_prompt_text_as_usage(repo, tmp_path, monkeypatch, reports, paused):
    fake = tmp_path / "external_fake.py"
    receipt = json.dumps({"type": "adapter_observed", "attempt_id": "fixture", "provider": "external",
                          "model": "m", "usage": {"input_tokens": 10}})
    fake.write_text(f"import pathlib, sys, time\nsys.stdin.read()\nprint({receipt!r})\n"
                    f"pathlib.Path('draft.txt').write_text('retained', encoding='utf-8')\n"
                    f"print('LAVENDER_USAGE_V1 ' + {receipt!r}, file=sys.stderr, flush=True)\n"
                    + ("time.sleep(30)\n" if paused else ""), encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", json.dumps({"fixture": {
        "argv": [sys.executable, "-B", str(fake)], "supports_usage": reports,
        "supports_resume": False, "supports_steer": False, "supports_pre_tool_hook": False,
    }}))
    scheduler, guard, _, _ = setup(repo, tmp_path, limits=UsageGuardLimits(task_tokens=5 if paused else None))
    task, run, _ = make_run(repo, tmp_path, worker={"kind": "external", "cli": "fixture"})
    workdir = scheduler.worker_runner.draft_dir(task, run)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert repo.get(Run, run.id).status == ("stuck" if paused else "delivered")
    assert (workdir / "draft.txt").read_text() == "retained"
    if paused:
        episode = guard.active_episode(task.id)
        assert episode is not None
        assert await scheduler.decide_usage_pause(task, episode, "continue", trust="user_typed")
        scheduler.tick()
        assert len(repo.list(Run, task_id=task.id)) == 1
    assert len(rows(repo)) == int(reports)
    if reports:
        assert rows(repo)[0]["input_tokens"] == 10
    assert any(e.kind == "worker.usage_unobserved" for e in repo.events())


async def test_pi_usage_pause_does_not_excuse_outline_side_effect(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "outline-write")
    scheduler, guard, _, _ = setup(repo, tmp_path, limits=UsageGuardLimits(task_tokens=5))
    task = repo.add(Task(conversation_id="chat", goal="outline first", kind="single_step"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal,
                           budget=Budget(max_seconds=OUTLINE_SECONDS + 10), context={"worker": {"kind": "pi_rpc"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert guard.active_episode(task.id) is not None
    assert repo.get(Run, run.id).status == "failed"
    workdir = tmp_path / "tasks" / task.id
    assert not (workdir / "unapproved.txt").exists()
    assert (workdir / ".failed_runs" / run.id / "unapproved.txt").is_file()
    assert len(rows(repo)) == 1


def external_hold(tmp_path, monkeypatch, *, provider=None):
    fake = tmp_path / "opaque_cli.py"
    fake.write_text('''
import pathlib, sys, time
sys.stdin.read()
pathlib.Path("prompt.txt").write_text("started", encoding="utf-8")
deadline = time.monotonic() + 15
while not pathlib.Path("release.txt").exists() and time.monotonic() < deadline:
    time.sleep(0.02)
print("done")
''', encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", json.dumps({"fixture": {
        "argv": [sys.executable, "-B", str(fake)], "provider": provider,
        "supports_usage": False, "supports_resume": False, "supports_steer": False,
        "supports_pre_tool_hook": False,
    }}))
    return {"kind": "external", "cli": "fixture"}


async def wait_for_file(path):
    async with asyncio.timeout(10):
        while not path.exists():
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("kind", ["pi", "external"])
async def test_opaque_run_shares_default_concurrency_with_core_in_both_directions(repo, tmp_path, monkeypatch, kind):
    if kind == "pi":
        configure(tmp_path, monkeypatch, "observe-hold")
        worker = None
    else:
        worker = external_hold(tmp_path, monkeypatch)  # No provider claimed: cannot exclude chatflowsai.
    scheduler, guard, _, _ = setup(repo, tmp_path)
    task, run, _ = make_run(repo, tmp_path, worker=worker)
    workdir = scheduler.worker_runner._workdir(task, repo.get(Brief, run.brief_id), run)
    drain_entered, resume_drain = asyncio.Event(), asyncio.Event()
    original_drain = scheduler.worker_runner._drain_owner

    async def hold_drain(*args, **kwargs):
        drain_entered.set()
        await resume_drain.wait()
        await original_drain(*args, **kwargs)

    monkeypatch.setattr(scheduler.worker_runner, "_drain_owner", hold_drain)
    slow, started, release = hold(reply())
    wire(monkeypatch, slow, reply())
    first_core = asyncio.create_task(client(guard).chat(request()))
    second_core = None
    try:
        await asyncio.wait_for(started.wait(), 5)
        scheduler.tick()
        queued, = await wait_for_queue(guard.limiter, bool)
        assert queued.source == ("pi" if kind == "pi" else "worker") and queued.provider == "chatflowsai"
        assert repo.get(Run, run.id).status == "pending"
        assert not (workdir / "prompt.txt").exists()
        release.set()
        await first_core
        await wait_for_file(workdir / "prompt.txt")
        second_core = asyncio.create_task(client(guard).chat(request()))
        queued, = await wait_for_queue(guard.limiter, lambda waits: any(w.source == "router" for w in waits))
        assert queued.provider == "chatflowsai" and queued.reasons == ("concurrency",)
        assert len(rows(repo)) == 1  # Neither the Run permit nor the waiting core call counts as a request.
        (workdir / "release.txt").touch()
        await asyncio.wait_for(drain_entered.wait(), 10)
        assert [wait.id for wait in guard.limiter.waits()] == [queued.id]
        resume_drain.set()
        await asyncio.wait_for(scheduler.drain(), 20)
        await asyncio.wait_for(second_core, 5)
    finally:
        release.set()
        resume_drain.set()
        if task.id in scheduler._running:
            await scheduler.cancel_task(task.id)
        await asyncio.gather(first_core, *(t for t in (second_core,) if t is not None), return_exceptions=True)
    assert repo.get(Run, run.id).status == "delivered"
    event, = [e for e in repo.events() if e.kind == "worker.usage_unobserved"]
    assert event.payload["admission"] == "run_concurrency"
    assert event.payload["run_concurrency_providers"] == ["chatflowsai"]
    assert len(rows(repo)) == (4 if kind == "pi" else 2)


@pytest.mark.parametrize("kind", ["pi", "external"])
@pytest.mark.parametrize("caps", [None, {"chatflowsai": ProviderLimits(concurrency=1, rpm=1)}],
                         ids=["default", "unrelated-rpm"])
async def test_explicit_unrelated_provider_runs_directly_while_core_holds_bucket(repo, tmp_path, monkeypatch, kind, caps):
    if kind == "pi":
        configure(tmp_path, monkeypatch, "observe", "free")
        # Explicit argv provider takes precedence over the chatflowsai env default.
        argv = json.loads(os.environ["LAVENDER_PI_RPC_ARGV"])
        monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([*argv, "--provider=anthropic"]))
        worker = None
    else:
        worker = external_hold(tmp_path, monkeypatch, provider="Anthropic")
    scheduler, guard, _, _ = setup(repo, tmp_path, caps=caps)
    task, run, _ = make_run(repo, tmp_path, worker=worker)
    workdir = scheduler.worker_runner._workdir(task, repo.get(Brief, run.brief_id), run)
    held = await guard.acquire("chatflowsai")
    held.mark_sent()
    try:
        scheduler.tick()
        await wait_for_file(workdir / "prompt.txt")
        assert not guard.limiter.waits()
        (workdir / "release.txt").touch()
        await asyncio.wait_for(scheduler.drain(), 20)
    finally:
        held.settle()
        if task.id in scheduler._running:
            await scheduler.cancel_task(task.id)
    assert repo.get(Run, run.id).status == "delivered"
    event, = [e for e in repo.events() if e.kind == "worker.usage_unobserved"]
    assert event.payload["admission"] == "observe_only"
    assert event.payload["run_concurrency_providers"] == []


@pytest.mark.parametrize("billing", ["free", "subscription"])
async def test_stock_pi_non_metered_route_is_allowed_with_usd_cap(repo, tmp_path, monkeypatch, billing):
    configure(tmp_path, monkeypatch, "observe", billing)
    scheduler, _, _, _ = setup(repo, tmp_path, usd=UsdLimits(daily_usd="0"))
    _, run, _ = make_run(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert repo.get(Run, run.id).status == "delivered"
    assert {r["billing"] for r in rows(repo)} == {billing}
    assert all(r["cost_nanos"] is None for r in rows(repo))


@pytest.mark.parametrize("blocked", ["rpm", "cancelled-wait"])
async def test_unlaunched_subscription_probe_does_not_restart_cooldown(repo, tmp_path, monkeypatch, blocked):
    configure(tmp_path, monkeypatch, "observe", "subscription")
    monkeypatch.setenv("LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S", "30")
    caps = {"chatflowsai": ProviderLimits(rpm=1)} if blocked == "rpm" else None
    scheduler, guard, _, wall = setup(repo, tmp_path, caps=caps)
    runner = scheduler.worker_runner
    task, failed, _ = make_run(repo, tmp_path)
    brief = repo.get(Brief, failed.brief_id)
    plan = runner.subscription(brief)
    ledger = runner.subscriptions
    meter = ledger.begin(plan, task, failed)
    meter.launched()
    meter.failed("429", None)
    meter.finish(clean=False)
    repo.finish_run(failed.id, "failed")
    wall.advance(31)
    probe = Run(task_id=task.id, brief_id=brief.id)
    assert ledger.request_wait(plan.identity, queue=probe)
    original = ledger.state(plan.identity)
    held = None
    if blocked == "cancelled-wait":
        held = await guard.acquire("chatflowsai")
        held.mark_sent()
    try:
        assert ledger.can_start(plan, scheduler=True, run_id=probe.id)
        scheduler.tick()
        if held is not None:
            queued, = await wait_for_queue(guard.limiter, bool)
            assert guard.limiter.cancel_wait(queued.id)
        await asyncio.wait_for(scheduler.drain(), 20)
    finally:
        if held is not None:
            held.settle()
        if task.id in scheduler._running:
            await scheduler.cancel_task(task.id)
    assert repo.get(Run, probe.id).status == "stuck"
    assert ledger.state(plan.identity) == original
    assert not rows(repo)


async def test_opaque_external_matching_rpm_fails_closed_before_launch(repo, tmp_path, monkeypatch):
    worker = external_hold(tmp_path, monkeypatch, provider="ChatFlowsAI")
    scheduler, guard, _, _ = setup(repo, tmp_path, caps={"chatflowsai": ProviderLimits(concurrency=1, rpm=2)})
    task, run, _ = make_run(repo, tmp_path, worker=worker)
    workdir = scheduler.worker_runner.draft_dir(task, run)

    async def unexpected_launch(*args, **kwargs):
        pytest.fail("An opaque route with an RPM limit must not launch")

    monkeypatch.setattr(worker_runner, "spawn_process", unexpected_launch)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 5)
    assert repo.get(Run, run.id).status == "stuck"
    blocked, = [e for e in repo.events() if e.kind == "worker.model_blocked"]
    assert blocked.payload["code"] == "adapter_transport_uncontrolled"
    assert not blocked.payload["retryable"]
    assert not workdir.exists()
    assert not repo.subscription_events(run_id=run.id)
    assert not guard.limiter.waits() and not rows(repo)


async def test_opaque_external_unconfirmed_job_drain_keeps_run_permit(repo, tmp_path, monkeypatch):
    worker = external_hold(tmp_path, monkeypatch)
    scheduler, guard, _, _ = setup(repo, tmp_path)
    runner = scheduler.worker_runner
    task, run, _ = make_run(repo, tmp_path, worker=worker)
    usage = runner._adapter_usage(task, run, repo.get(Brief, run.brief_id))
    assert usage is not None
    monkeypatch.setattr(runner, "_adapter_usage", lambda *_: usage)
    # Use the real ScriptRunner Windows branch with a fake Job on any host.
    monkeypatch.setattr(script_runner, "os", SimpleNamespace(name="nt"))
    job = SimpleNamespace(handle=1)
    kill_calls = 0

    async def kill_job(_timeout):
        nonlocal kill_calls
        kill_calls += 1
        if job.handle:
            job.handle = None  # Windows closes the handle when its confirmation wait times out.
            raise TimeoutError("Job drain timed out")
        # A second kill would no-op, allowing the wrapper exit to masquerade as a drained tree.

    async def wait_for_wrapper():
        return 0

    job.kill = kill_job
    stdout = asyncio.StreamReader()
    stdout.feed_data(b"invalid worker event\n")  # Triggers the first kill inside _read_process.
    stdout.feed_eof()
    process = SimpleNamespace(stdout=stdout, stderr=None, returncode=0, wait=wait_for_wrapper,
                              _lavender_job=job, _lavender_reaped=False)

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(worker_runner, "spawn_process", spawn)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 5)
    assert str(scheduler.last_error) == "Worker Job drain is unconfirmed"
    assert kill_calls == 1 and job.handle is None and not process._lavender_reaped
    assert not usage.owner_gone
    assert not rows(repo)
    waiting = asyncio.create_task(guard.acquire("chatflowsai", source="router"))
    try:
        queued, = await wait_for_queue(guard.limiter, bool)
        assert queued.provider == "chatflowsai" and queued.reasons == ("concurrency",)
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


@pytest.mark.parametrize("billing", ["free", "subscription"])
def test_pi_provider_prefix_case_matches_canonical_provider(billing):
    env = {"LAVENDER_PI_PROVIDER": "Anthropic", "LAVENDER_PI_MODEL": "anthropic/claude-sonnet-4"}
    if billing == "subscription":
        env["LAVENDER_PI_SUBSCRIPTION_PROFILE"] = "fixture"
    else:
        env["LAVENDER_PI_BILLING"] = billing
    assert usage_route(env) == (billing, "anthropic")
