"""Offline tests of subscription admission and the Pi RPC ledger."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone

import pytest

from conftest import external_cli_config

from lavender.models import Approval, Brief, FailedReport, Run, Schedule, Task, Usage
from lavender.models.worker import PiProviderFailure
from lavender.tasks.cooldown_actions import approve_spend, choose
from lavender.tasks.worker_runner import _Outcome
from lavender.tasks import Scheduler
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker.pi_subscription import provider_failure, subscription_from_env
from test_pi_rpc_runner import configure, make_run, records


def use_subscription(monkeypatch, profile="fixture"):
    monkeypatch.setenv("LAVENDER_PI_PROVIDER", "fixture-provider")
    monkeypatch.setenv("LAVENDER_PI_MODEL", "fixture-model")
    monkeypatch.setenv("LAVENDER_PI_SUBSCRIPTION_PROFILE", profile)
    monkeypatch.delenv("LAVENDER_PI_SUBSCRIPTION_RESET_AT", raising=False)
    monkeypatch.delenv("LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S", raising=False)


def usage(repo, run):
    event, = [e for e in repo.subscription_events(run_id=run.id) if e.kind == "subscription.usage"]
    return event.payload


@pytest.mark.parametrize("mode,count", [("delivered", 1), ("compaction", 3),
                                         ("subscription-reject", 0), ("subscription-no-ack", 0)])
async def test_rpc_ack_and_separate_usage(repo, tmp_path, monkeypatch, mode, count):
    configure(tmp_path, monkeypatch, mode)
    use_subscription(monkeypatch)
    task, run, workdir = make_run(repo, tmp_path)
    clock = iter([11.0, 14.5])
    # The watchdog can sample the same clock during settlement.
    runner = WorkerRunner(repo, tmp_path, monotonic=lambda: next(clock, 14.5))
    scheduler = Scheduler(repo, tmp_path, worker_runner=runner)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    failed = mode.startswith("subscription-")
    assert repo.get(Run, run.id).status == ("failed" if failed else "delivered")
    path = workdir / ".failed_runs" / run.id if failed else workdir
    commands = records(path)
    assert commands[0] == {"id": "1", "type": "set_auto_retry", "enabled": False}
    assert [c["type"] for c in commands[1:]] == ([] if failed else ["prompt"])
    row = usage(repo, run)
    assert row["identity"] == ["pi_rpc", "fixture-provider", "fixture"]
    assert row["launch_count"] == 1 and row["model_attempt_count"] == count
    assert row["duration_s"] == 3.5 and not row["duration_estimated"]
    assert row["attempt_count_quality"] == "observed"
    assert repo.get(Run, run.id).usage == Usage()
    assert not any(e.kind == "worker.usage" for e in repo.events())
    runner.subscriptions.recover()
    assert usage(repo, run) == row


@pytest.mark.parametrize("mode,reason,config_fix", [("unauthorized", "401", True), ("forbidden", "403", True),
    ("payment-required", "402", False), ("quota", "insufficient_quota", False), ("rate-limit", "429", False)])
async def test_subscription_provider_failures_do_not_retry(repo, tmp_path, monkeypatch, mode, reason, config_fix):
    configure(tmp_path, monkeypatch, mode)
    use_subscription(monkeypatch)
    monkeypatch.setenv("LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S", "60")
    _, run, _ = make_run(repo, tmp_path)
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    scheduler = Scheduler(repo, tmp_path, now=lambda: now)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert len(repo.list(Run)) == 1 and repo.get(Run, run.id).status == "failed"
    assert usage(repo, run)["model_attempt_count"] == 1
    state = scheduler.worker_runner.subscriptions.state(["pi_rpc", "fixture-provider", "fixture"])
    assert state["reason"] == reason and state["requires_config_fix"] is config_fix
    assert state["reset_at"] == (None if config_fix else (now + timedelta(seconds=60)).isoformat())
    assert not any(e.kind == "card.inserted" for e in repo.events())
    scheduler.tick()
    card, = [e for e in repo.events() if e.kind == "adapter.cooldown"]
    assert card.trust == "core" and card.payload["episode"] == run.id
    assert card.payload["choices"]["wait"] is not config_fix


@pytest.mark.parametrize("success", [False, True], ids=["failed-probe", "successful-probe"])
async def test_cooldown_queues_only_one_scheduler_probe_after_wait(repo, tmp_path, monkeypatch, success):
    configure(tmp_path, monkeypatch, "subscription-hint")
    use_subscription(monkeypatch)
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    scheduler = Scheduler(repo, tmp_path, now=lambda: now)
    task, failed, _ = make_run(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    identity = ["pi_rpc", "fixture-provider", "fixture"]
    assert scheduler.worker_runner.subscriptions.state(identity)["reset_at"] == "2030-01-01T00:00:30+00:00"
    first, second = [make_run(repo, tmp_path)[1] for _ in range(2)]
    scheduled = repo.add(Task(conversation_id="chat", goal="scheduled"))
    repo.add(Brief(task_id=scheduled.id, version=1, goal=scheduled.goal, context={"worker": {"kind": "pi_rpc"},
        "subscription": {"schedule": {"kind": "interval", "seconds": 600}}}))
    repo.add_schedule(Schedule(task_id=scheduled.id, enabled=True, next_fire_at=now))
    scheduler.tick()
    assert not repo.list(Run, task_id=scheduled.id)
    assert not scheduler._running
    now += timedelta(seconds=35)
    scheduler = Scheduler(repo, tmp_path, now=lambda: now)  # Reconstruct projection from persisted events.
    ledger = scheduler.worker_runner.subscriptions
    assert not ledger.can_start(scheduler.worker_runner.subscription(repo.get(Brief, first.brief_id)), scheduler=True)
    assert ledger.request_wait(identity) and ledger.request_wait(identity)
    assert (await scheduler.worker_runner.run(first)).status == "pending"  # Only scheduler can claim the probe.
    configure(tmp_path, monkeypatch, "delivered" if success else "rate-limit")
    use_subscription(monkeypatch)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert repo.get(Run, first.id).status == ("delivered" if success else "failed")
    assert len([e for e in repo.subscription_events(identity=identity) if e.kind == "subscription.wait"]) == 1
    probes = [e for e in repo.subscription_events(identity=identity)
              if e.kind == "subscription.started" and e.payload["probe"]]
    assert [e.payload["run_id"] for e in probes] == [first.id]
    if success:
        assert ledger.state(identity) is None
    else:
        assert repo.get(Run, second.id).status == "pending"
        assert ledger.state(identity)["episode"] == first.id and not ledger.state(identity)["wait"]
        configure(tmp_path, monkeypatch, "delivered")
        use_subscription(monkeypatch, profile="independent")
        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 20)
        assert repo.get(Run, second.id).status == "delivered"
        assert usage(repo, second)["identity"][-1] == "independent"
    assert len(repo.list(Run, task_id=task.id)) == 1 and failed.id != first.id


@pytest.mark.parametrize("mode,reason", [("rotate-quota", "insufficient_quota"), ("rotate-401", "401"),
                                          ("rotate-403", "403"), ("rotate-429", "429")])
async def test_compaction_provider_failure_opens_cooldown_without_prompt(repo, tmp_path, monkeypatch, mode, reason):
    configure(tmp_path, monkeypatch, mode)
    use_subscription(monkeypatch)
    monkeypatch.setenv("LAVENDER_PI_SESSION_SOFT_TOKENS", "100")
    task, first, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, first.id).status == "stuck"
    before = len(records(workdir))
    assert scheduler.steer_run(task.id, "resume")
    resumed = repo.list(Run, task_id=task.id)[-1]
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    commands = records(workdir / ".failed_runs" / resumed.id)[before:]
    assert [c["type"] for c in commands] == ["set_auto_retry", "get_session_stats", "compact"]
    assert not any(e.kind == "pi.session_rotated" for e in repo.events())
    row = usage(repo, resumed)
    assert row["model_attempt_count"] == 1 and row["attempt_count_quality"] == "estimated"
    assert scheduler.worker_runner.subscriptions.state(["pi_rpc", "fixture-provider", "fixture"])["reason"] == reason


def test_restart_recovery_reports_unknown_not_zero_and_is_idempotent(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "delivered")
    use_subscription(monkeypatch)
    task, run, _ = make_run(repo, tmp_path)
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    scheduler = Scheduler(repo, tmp_path, now=lambda: now)
    runner = scheduler.worker_runner
    meter = runner.subscriptions.begin(runner.subscription(repo.get(Brief, run.brief_id)), task, run)
    meter.launched()
    repo.start_run(run.id, now + timedelta(seconds=1))
    now += timedelta(seconds=50)
    scheduler.tick()
    scheduler.tick()
    row = usage(repo, run)
    assert row["started_at"] == "2030-01-01T00:00:00+00:00"
    assert row["duration_s"] == 50 and row["duration_estimated"]
    assert row["launch_count"] == 1 and row["launch_count_estimated"]
    assert row["model_attempt_count"] is None and row["attempt_count_quality"] == "unknown"


@pytest.mark.parametrize("dirty", [False, True])
def test_provider_pause_preserves_only_clean_draft(repo, tmp_path, dirty):
    task, run, workdir = make_run(repo, tmp_path)
    runner = WorkerRunner(repo, tmp_path)
    workdir.mkdir(parents=True)
    draft = workdir / "draft.txt"
    draft.write_text("original", encoding="utf-8")
    snapshot = tmp_path / "snapshot"
    from lavender.tasks.snapshots import snapshot_directory
    snapshot_directory(workdir, snapshot, pi_session=True)
    repo.update_run(run.id, snapshot_ref="snapshot")
    if dirty:
        draft.write_text("modified", encoding="utf-8")
    identity = draft.stat().st_ino
    report = FailedReport(reason="429", retryable=False, provider_failure=PiProviderFailure(reason="429"))
    runner._fail(run, task, "429", _Outcome(report=report), False, False)
    assert draft.read_text(encoding="utf-8") == "original"
    ready, = [e.payload for e in repo.events() if e.kind == "adapter.draft_ready"]
    assert ready["rolled_back"] is dirty
    assert (workdir / ".failed_runs" / run.id).exists() is dirty
    if not dirty:
        assert draft.stat().st_ino == identity


@pytest.mark.parametrize("choice", ["switch", "api"])
async def test_cooldown_handoff_evacuates_pi_sessions_before_launch(repo, tmp_path, monkeypatch, choice):
    configure(tmp_path, monkeypatch, "rate-limit")
    use_subscription(monkeypatch)
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "fixture-unused")
    stub = tmp_path / "check_workspace.py"
    stub.write_text(
        "from pathlib import Path\n"
        "assert not list(Path.cwd().rglob('*-private.jsonl'))\n"
        "assert not any(p.name in {'pi-session', 'previous-pi-session'} for p in Path.cwd().rglob('*'))\n"
        "assert Path('draft.txt').read_text() == 'saved draft'\n"
        "print('{\"type\":\"report\",\"status\":\"delivered\",\"summary\":\"checked workspace\"}', flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fallback", sys.executable))
    task, first, workdir = make_run(repo, tmp_path)
    initial = repo.get(Brief, first.brief_id)
    repo.version_brief(initial, budget=initial.budget.model_copy(update={"max_cost_usd": 0.25}))
    workdir.mkdir(parents=True)
    (workdir / "draft.txt").write_text("saved draft", encoding="utf-8")
    scheduler = Scheduler(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, first.id).status == "failed"
    run_archive = tmp_path / ".lavender" / "runs"
    assert list((run_archive / first.id / "failed-pi-session").rglob("*.jsonl"))
    for relative in (".lavender/pi-session/active-private.jsonl",
                     ".failed_runs/old/.lavender/pi-session/failed-private.jsonl",
                     ".failed_runs/older/previous-pi-session/previous-private.jsonl"):
        file = workdir / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(relative, encoding="utf-8")
    task = repo.get(Task, task.id)
    from lavender.router import Router
    from lavender.tasks.delegate import OUTSOURCE_TOOL
    from lavender.model import FakeModelClient

    result = choose(scheduler, task, first.id, choice, "fallback", trust="user_typed")
    if choice == "api":
        result = approve_spend(scheduler, task, repo.get(Approval, result["approval_id"]), trust="user_typed")
    else:
        approval = repo.get(Approval, result["approval_id"])
        assert approval.tool_name == OUTSOURCE_TOOL
        assert len(repo.list(Run, task_id=task.id)) == 1
        router = Router(repo, FakeModelClient([]), workspace=tmp_path, scheduler=scheduler)
        decided = repo.decide_approval(approval.id, "approved", trust="user_typed")
        assert await router.apply_approval(decided)
        assert not await router.apply_approval(decided)
        run, = [r for r in repo.list(Run, task_id=task.id) if r.id != first.id]
        result = {"run_id": run.id}
    # Run the real workspace preparation and launch a local program instead of any provider.
    monkeypatch.setattr(scheduler.worker_runner, "_worker_argv", lambda brief: [sys.executable, "-B", str(stub)])
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, result["run_id"]).status == "delivered"
    assert not list(workdir.rglob("*-private.jsonl"))
    assert {p.name for p in (run_archive / result["run_id"] / "handoff-pi-sessions").rglob("*.jsonl")} == {
        "active-private.jsonl", "failed-private.jsonl", "previous-private.jsonl",
    }


@pytest.mark.parametrize("configured,hint,expected", [
    ("2030-01-01T00:00:30Z", "2030-01-01T00:00:40Z", 30),
    (None, "2030-01-01T00:00:40Z", 40),
    (None, "2031-01-01T00:00:40Z", 60),
])
def test_reset_precedence_and_reinforcement(repo, tmp_path, configured, hint, expected):
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    ledger = Scheduler(repo, tmp_path, now=lambda: now).worker_runner.subscriptions
    env = {"LAVENDER_PI_SUBSCRIPTION_PROFILE": "fixture", "LAVENDER_PI_PROVIDER": "fixture-provider",
           "LAVENDER_PI_MODEL": "fixture-model", "LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S": "60"}
    if configured:
        env["LAVENDER_PI_SUBSCRIPTION_RESET_AT"] = configured
    plan = subscription_from_env(env)
    task, first, _ = make_run(repo, tmp_path)
    other, second, _ = make_run(repo, tmp_path)
    initial = ledger.begin(plan, task, first)
    in_flight = ledger.begin(plan, other, second)
    initial.failed("429", hint)
    in_flight.failed("429", hint)
    in_flight.failed("429", hint)
    state = ledger.state(plan.identity)
    assert state["episode"] == first.id and state["reset_at"] == (now + timedelta(seconds=expected)).isoformat()
    assert [e.kind for e in repo.subscription_events(identity=plan.identity)].count("subscription.reinforced") == 1


@pytest.mark.parametrize("failure", ["recovered-crash", "non-provider", "reinforced-clean"])
async def test_inconclusive_probe_requires_a_new_wait(repo, tmp_path, monkeypatch, failure):
    configure(tmp_path, monkeypatch, "subscription-reject")
    use_subscription(monkeypatch)
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    scheduler = Scheduler(repo, tmp_path, now=lambda: now)
    runner = scheduler.worker_runner
    ledger = runner.subscriptions
    task, original, _ = make_run(repo, tmp_path)
    plan = runner.subscription(repo.get(Brief, original.brief_id))
    source = ledger.begin(plan, task, original)
    concurrent = None
    if failure == "reinforced-clean":
        other, inflight, _ = make_run(repo, tmp_path)
        concurrent = ledger.begin(plan, other, inflight)
        repo.start_run(inflight.id, now + timedelta(minutes=2))
    reset_at = (now + timedelta(seconds=30)).isoformat()
    source.failed("429", reset_at)
    repo.finish_run(original.id, "failed")
    source.finish()
    now += timedelta(seconds=35)
    assert ledger.request_wait(plan.identity)
    probe_task, probe_run, workdir = make_run(repo, tmp_path)
    if failure == "non-provider":
        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 15)
        assert repo.get(Run, probe_run.id).status == "failed"
        assert [c["type"] for c in records(workdir / ".failed_runs" / probe_run.id)] == ["set_auto_retry"]
    else:
        probe = ledger.begin(plan, probe_task, probe_run, scheduler=True)
        repo.start_run(probe_run.id, now + timedelta(seconds=1))
        if failure == "recovered-crash":
            probe.launched()
            now += timedelta(seconds=2)
            scheduler = Scheduler(repo, tmp_path, now=lambda: now)
            ledger = scheduler.worker_runner.subscriptions
            scheduler.tick()
            assert usage(repo, probe_run)["duration_estimated"]
        else:
            concurrent.failed("429", None)
            repo.finish_run(inflight.id, "failed")
            concurrent.finish()
            repo.finish_run(probe_run.id, "delivered")
            probe.finish(clean=True)
    state = ledger.state(plan.identity)
    assert state["episode"] == probe_run.id and state["reset_at"] == reset_at
    assert not state["wait"] and state["probe_run_id"] is None and not state["requires_config_fix"]
    assert not ledger.can_start(plan, scheduler=True)
    _, next_run, _ = make_run(repo, tmp_path)
    scheduler.tick()
    assert not scheduler._running and repo.get(Run, next_run.id).status == "pending"
    assert ledger.request_wait(plan.identity)
    assert ledger.can_start(plan, scheduler=True) and not ledger.can_start(plan)
    ledger.recover()
    assert ledger.state(plan.identity)["wait"]
    assert len([e for e in repo.subscription_events(run_id=probe_run.id) if e.kind == "subscription.cooldown"]) == 1


async def test_rotation_rechecks_cooldown_before_second_launch(repo, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, "rotate-reject")
    use_subscription(monkeypatch)
    monkeypatch.setenv("LAVENDER_PI_SESSION_SOFT_TOKENS", "100")
    task, first, workdir = make_run(repo, tmp_path)
    scheduler = Scheduler(repo, tmp_path)
    runner = scheduler.worker_runner
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, first.id).status == "stuck"
    before = len(records(workdir))
    assert scheduler.steer_run(task.id, "resume")
    resumed = repo.list(Run, task_id=task.id)[-1]
    other, inflight, _ = make_run(repo, tmp_path)
    plan = runner.subscription(repo.get(Brief, inflight.brief_id))
    concurrent = runner.subscriptions.begin(plan, other, inflight)
    repo.start_run(inflight.id, scheduler._now() + timedelta(minutes=2))
    rotate = runner._rotate_session

    def open_cooldown(*args):
        rotate(*args)
        concurrent.failed("429", None)
        repo.finish_run(inflight.id, "failed")
        concurrent.finish()

    monkeypatch.setattr(runner, "_rotate_session", open_cooldown)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 20)
    assert repo.get(Run, resumed.id).status == "failed"
    assert usage(repo, resumed)["launch_count"] == 1
    assert [c["type"] for c in records(workdir / ".failed_runs" / resumed.id)[before:]] == ["set_auto_retry", "get_session_stats", "compact"]
    assert runner.subscriptions.state(plan.identity)["episode"] == inflight.id


@pytest.mark.parametrize("message,reason", [
    ("Provider error: 429", "429"),
    ("Error 401: Unauthorized", "401"),
    ("API error 403 Forbidden", "403"),
    ("API error 402: Payment required", "402"),
    ("HTTP status 429 Too Many Requests", "429"),
    ("retry in 429 seconds", None),
    ("429 seconds until reset", None),
    ("retry in 429.5 seconds", None),
])
def test_provider_status_in_context(message, reason):
    assert provider_failure(message) == ((reason, None) if reason is not None else None)


def test_identity_uses_effective_flags_and_rejects_implicit_provider():
    env = {"LAVENDER_PI_SUBSCRIPTION_PROFILE": "a", "LAVENDER_PI_PROVIDER": "ignored",
           "LAVENDER_PI_RPC_ARGV": '["pi", "--provider", "fixture", "--model=fixture/model"]'}
    assert subscription_from_env(env).identity == ["pi_rpc", "fixture", "a"]
    with pytest.raises(ValueError, match="explicit provider"):
        subscription_from_env({"LAVENDER_PI_SUBSCRIPTION_PROFILE": "a"})
    assert provider_failure("retry in 429 seconds") is None
