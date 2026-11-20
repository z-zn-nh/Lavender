"""Offline tests of subscription admission and the Pi RPC ledger."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from lavender.models import Brief, Run, Schedule, Task, Usage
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
    runner = WorkerRunner(repo, tmp_path, monotonic=lambda: next(clock))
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


def test_identity_uses_effective_flags_and_rejects_implicit_provider():
    env = {"LAVENDER_PI_SUBSCRIPTION_PROFILE": "a", "LAVENDER_PI_PROVIDER": "ignored",
           "LAVENDER_PI_RPC_ARGV": '["pi", "--provider", "fixture", "--model=fixture/model"]'}
    assert subscription_from_env(env).identity == ["pi_rpc", "fixture", "a"]
    with pytest.raises(ValueError, match="explicit provider"):
        subscription_from_env({"LAVENDER_PI_SUBSCRIPTION_PROFILE": "a"})
    assert provider_failure("retry in 429 seconds") is None
