"""Tests for W4j: machine-wide worker slot cap, FIFO spawn order, and slot exclusions."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import external_cli_config

from lavender import constants
from lavender.constants import (
    MAX_ACTIVE_WORKERS, MAX_ACTIVE_WORKERS_LIMIT, MIN_ACTIVE_WORKERS,
    max_active_workers, validate_max_active_workers,
)
from lavender.models import Brief, Run, Task
from lavender.models.common import utcnow
from lavender.models.multistep import MultiStepBrief
from lavender.tasks import Scheduler
from lavender.tasks.worker_runner import WorkerRunner

from conftest import until
from test_pi_rpc_runner import configure as configure_pi, make_run as make_pi_run
from test_pi_subscription import use_subscription

@pytest.fixture(autouse=True)
def pass_fixture_signals(monkeypatch):
    worker_env = WorkerRunner._worker_env

    def fixture_env(self, brief, **kwargs):
        env = worker_env(self, brief, **kwargs)
        for key in ("LAVENDER_SLOT_MARKERS", "LAVENDER_EXT_TAG"):
            if key in os.environ:
                env[key] = os.environ[key]
        return env

    monkeypatch.setattr(WorkerRunner, "_worker_env", fixture_env)


GATE_WORKER = textwrap.dedent("""\
    import json, os, pathlib, sys, time

    ticket = json.load(open(sys.argv[1], encoding="utf-8"))
    tag = ticket["goal"]
    markers = pathlib.Path(os.environ["LAVENDER_SLOT_MARKERS"])
    markers.mkdir(parents=True, exist_ok=True)
    started = markers / f"{tag}.started"
    started.write_text(tag, encoding="utf-8")
    order_log = markers / "order.log"
    with order_log.open("a", encoding="utf-8") as handle:
        handle.write(tag + "\\n")
    release = markers / f"{tag}.release"
    deadline = time.monotonic() + 15.0
    while not release.exists():
        if time.monotonic() > deadline:
            print(json.dumps({"type": "report", "status": "failed", "reason": "timed out waiting for release"}), flush=True)
            sys.exit(0)
        time.sleep(0.02)
    print(json.dumps({"type": "report", "status": "delivered", "summary": f"done:{tag}", "artifacts": []}), flush=True)
""")

GATE_EXTERNAL_CLI = textwrap.dedent("""\
    import os, pathlib, sys, time

    _ = sys.stdin.read()
    markers = pathlib.Path(os.environ["LAVENDER_SLOT_MARKERS"])
    markers.mkdir(parents=True, exist_ok=True)
    tag = os.environ.get("LAVENDER_EXT_TAG", "ext")
    (markers / f"{tag}.started").write_text(tag, encoding="utf-8")
    release = markers / f"{tag}.release"
    deadline = time.monotonic() + 15.0
    while not release.exists():
        if time.monotonic() > deadline:
            print('LAVENDER_REPORT {"status": "failed", "reason": "timed out"}', flush=True)
            sys.exit(0)
        time.sleep(0.02)
    print(f'LAVENDER_REPORT {{"status": "delivered", "summary": "ext:{tag}", "artifacts": []}}', flush=True)
""")


def _gate_runner(repo, tmp_path: Path, monkeypatch) -> tuple[WorkerRunner, Path]:
    script = tmp_path / "gate_worker.py"
    script.write_text(GATE_WORKER, encoding="utf-8")
    markers = tmp_path / "markers"
    monkeypatch.setenv("LAVENDER_SLOT_MARKERS", str(markers))
    runner = WorkerRunner(repo, tmp_path / "workspace", worker_argv=[sys.executable, "-B", str(script)])
    return runner, markers


def _make_worker_run(
    repo,
    goal: str,
    *,
    kind: str = "single_step",
    parent_task_id: str | None = None,
    created_at: datetime | None = None,
    context: dict | None = None,
    run_status: str = "pending",
    lease_until: datetime | None = None,
) -> tuple[Task, Brief, Run]:
    task = repo.add(Task(
        conversation_id="chat",
        goal=goal,
        kind=kind,
        one_shot=True,
        parent_task_id=parent_task_id,
    ))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=goal, context=context or {}))
    run_kwargs: dict = {"task_id": task.id, "brief_id": brief.id, "status": run_status}
    if created_at is not None:
        run_kwargs["created_at"] = created_at
    if lease_until is not None:
        run_kwargs["lease_until"] = lease_until
    run = repo.add(Run(**run_kwargs))
    return task, brief, run


async def _wait_for_marker(path: Path, timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while not path.exists():
            await asyncio.sleep(0.01)


def test_cap_validated_3_to_5(repo, tmp_path, monkeypatch):
    assert MIN_ACTIVE_WORKERS == 3
    assert MAX_ACTIVE_WORKERS_LIMIT == 5
    assert MAX_ACTIVE_WORKERS == 4

    for valid in (3, 4, 5):
        assert validate_max_active_workers(valid) == valid
        sched = Scheduler(repo, tmp_path / f"ws-{valid}", max_active_workers=valid)
        assert sched.max_active_workers == valid

    for invalid in (0, -1, 2, 6, 10, True, False, "4", 4.0):
        with pytest.raises(ValueError, match="3.*5"):
            validate_max_active_workers(invalid)  # type: ignore[arg-type]

    for invalid_cap in (2, 6):
        with pytest.raises(ValueError, match="3.*5"):
            Scheduler(repo, tmp_path / "ws-bad", max_active_workers=invalid_cap)

    monkeypatch.setenv("LAVENDER_MAX_ACTIVE_WORKERS", "5")
    assert max_active_workers() == 5
    assert Scheduler(repo, tmp_path / "ws-env").max_active_workers == 5

    for bad_env in ("2", "6", "abc"):
        monkeypatch.setenv("LAVENDER_MAX_ACTIVE_WORKERS", bad_env)
        with pytest.raises(ValueError):
            Scheduler(repo, tmp_path / "ws-bad-env")

    monkeypatch.delenv("LAVENDER_MAX_ACTIVE_WORKERS", raising=False)
    monkeypatch.setattr(constants, "MAX_ACTIVE_WORKERS", 2)
    with pytest.raises(ValueError):
        Scheduler(repo, tmp_path / "ws-const-low")

    monkeypatch.setattr(constants, "MAX_ACTIVE_WORKERS", 6)
    with pytest.raises(ValueError):
        Scheduler(repo, tmp_path / "ws-const-high")


async def test_fifth_run_waits(repo, tmp_path, monkeypatch):
    runner, markers = _gate_runner(repo, tmp_path, monkeypatch)
    scheduler = Scheduler(repo, tmp_path / "workspace", worker_runner=runner, interval=0.02)
    assert scheduler.max_active_workers == 4

    t0 = utcnow()
    items = [
        _make_worker_run(repo, f"job-{i}", created_at=t0 + timedelta(seconds=i))
        for i in range(5)
    ]

    try:
        scheduler.tick()
        for i in range(4):
            await _wait_for_marker(markers / f"job-{i}.started")
        await until(repo, lambda: sum(
            1 for _, _, r in items[:4] if repo.get(Run, r.id).status == "running"
        ) == 4)

        # Give the event loop extra turns; the 5th Run must still stay pending.
        await asyncio.sleep(0.05)
        scheduler.tick()
        assert len(scheduler._running) == 4
        assert repo.get(Run, items[4][2].id).status == "pending"
        assert not (markers / "job-4.started").exists()
    finally:
        for i in range(5):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"job-{i}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)
        await scheduler.close()


async def test_slot_released_on_finish(repo, tmp_path, monkeypatch):
    runner, markers = _gate_runner(repo, tmp_path, monkeypatch)
    scheduler = Scheduler(repo, tmp_path / "workspace", worker_runner=runner, interval=0.02)

    t0 = utcnow()
    items = [
        _make_worker_run(repo, f"rel-{i}", created_at=t0 + timedelta(seconds=i))
        for i in range(5)
    ]

    try:
        scheduler.tick()
        for i in range(4):
            await _wait_for_marker(markers / f"rel-{i}.started")
        await until(repo, lambda: sum(
            1 for _, _, r in items[:4] if repo.get(Run, r.id).status == "running"
        ) == 4)
        assert repo.get(Run, items[4][2].id).status == "pending"

        # Finish the 1st run; its released slot must pull up the 5th run.
        (markers / "rel-0.release").write_text("go", encoding="utf-8")
        await until(repo, lambda: repo.get(Run, items[0][2].id).status == "delivered")
        await _wait_for_marker(markers / "rel-4.started")
        await until(repo, lambda: repo.get(Run, items[4][2].id).status == "running")
        assert len(scheduler._running) <= 4
    finally:
        for i in range(5):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"rel-{i}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)
        await scheduler.close()

    assert all(repo.get(Run, r.id).status == "delivered" for _, _, r in items)


async def test_fifo_order(repo, tmp_path, monkeypatch):
    runner, markers = _gate_runner(repo, tmp_path, monkeypatch)
    scheduler = Scheduler(repo, tmp_path / "workspace", worker_runner=runner, max_active_workers=3)

    t0 = utcnow()
    # Occupy all 3 slots first.
    active = [
        _make_worker_run(repo, f"head-{i}", created_at=t0 + timedelta(seconds=i))
        for i in range(3)
    ]
    # Insert waiting Runs intentionally out of created_at order to prove created_at FIFO.
    late = _make_worker_run(repo, "wait-late", created_at=t0 + timedelta(seconds=30))
    early = _make_worker_run(repo, "wait-early", created_at=t0 + timedelta(seconds=10))
    mid = _make_worker_run(repo, "wait-mid", created_at=t0 + timedelta(seconds=20))

    try:
        scheduler.tick()
        for i in range(3):
            await _wait_for_marker(markers / f"head-{i}.started")
        await until(repo, lambda: all(repo.get(Run, r.id).status == "running" for _, _, r in active))
        assert repo.get(Run, early[2].id).status == "pending"
        assert repo.get(Run, mid[2].id).status == "pending"
        assert repo.get(Run, late[2].id).status == "pending"

        # Release one slot at a time and verify strict created_at FIFO wakeup.
        (markers / "head-0.release").write_text("go", encoding="utf-8")
        await _wait_for_marker(markers / "wait-early.started")
        await until(repo, lambda: repo.get(Run, early[2].id).status == "running")
        assert repo.get(Run, mid[2].id).status == "pending"
        assert repo.get(Run, late[2].id).status == "pending"

        (markers / "head-1.release").write_text("go", encoding="utf-8")
        await _wait_for_marker(markers / "wait-mid.started")
        await until(repo, lambda: repo.get(Run, mid[2].id).status == "running")
        assert repo.get(Run, late[2].id).status == "pending"

        (markers / "head-2.release").write_text("go", encoding="utf-8")
        await _wait_for_marker(markers / "wait-late.started")
        await until(repo, lambda: repo.get(Run, late[2].id).status == "running")
    finally:
        for tag in ("head-0", "head-1", "head-2", "wait-early", "wait-mid", "wait-late"):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"{tag}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)
        await scheduler.close()

    logged = (markers / "order.log").read_text(encoding="utf-8").splitlines()
    wait_logged = [line for line in logged if line.startswith("wait-")]
    assert wait_logged == ["wait-early", "wait-mid", "wait-late"]


async def test_subworkers_and_external_adapters_share_global_cap(repo, tmp_path, monkeypatch):
    ext_script = tmp_path / "gate_ext.py"
    ext_script.write_text(GATE_EXTERNAL_CLI, encoding="utf-8")
    markers = tmp_path / "markers"
    monkeypatch.setenv("LAVENDER_SLOT_MARKERS", str(markers))
    monkeypatch.setenv("LAVENDER_EXT_TAG", "ext-0")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv(
        "LAVENDER_EXTERNAL_CLIS",
        external_cli_config("fake", sys.executable, "-B", str(ext_script)),
    )

    gate_script = tmp_path / "gate_worker.py"
    gate_script.write_text(GATE_WORKER, encoding="utf-8")

    # Use default WorkerRunner so brief.context["worker"]={"kind":"external"} runs real external adapter,
    # and seed 3 active running Runs in DB (including a sub-worker child Task and a background Task).
    scheduler = Scheduler(repo, tmp_path / "workspace")
    future_lease = utcnow() + timedelta(minutes=5)
    t0 = utcnow()

    parent = repo.add(Task(conversation_id="chat", goal="parent", kind="single_step", one_shot=True))
    repo.add(Brief(task_id=parent.id, version=1, goal="parent"))

    _, _, db_top = _make_worker_run(
        repo, "db-top", created_at=t0, run_status="running", lease_until=future_lease,
    )
    _, _, db_child = _make_worker_run(
        repo, "db-child", parent_task_id=parent.id, created_at=t0 + timedelta(seconds=1),
        run_status="running", lease_until=future_lease,
    )
    _, _, db_bg = _make_worker_run(
        repo, "db-bg", kind="background", created_at=t0 + timedelta(seconds=2),
        run_status="running", lease_until=future_lease,
    )

    # 4th slot: live external adapter Run; 5th: sub-worker child Run that must wait.
    _, _, ext_run = _make_worker_run(
        repo, "ext-0",
        created_at=t0 + timedelta(seconds=3),
        context={"worker": {"kind": "external", "cli": "fake"}},
    )
    _, _, waiting_child = _make_worker_run(
        repo, "child-wait", parent_task_id=parent.id,
        created_at=t0 + timedelta(seconds=4),
    )

    try:
        scheduler.tick()
        await _wait_for_marker(markers / "ext-0.started")
        await until(repo, lambda: repo.get(Run, ext_run.id).status == "running")
        assert repo.get(Run, waiting_child.id).status == "pending"

        # Finish one DB running Run (the sub-worker), then tick: waiting child can now start.
        repo.finish_run(db_child.id, "delivered")
        scheduler.worker_runner._worker_argv_override = [sys.executable, "-B", str(gate_script)]
        scheduler.tick()
        await _wait_for_marker(markers / "child-wait.started")
        await until(repo, lambda: repo.get(Run, waiting_child.id).status == "running")

        for tag in ("ext-0", "child-wait"):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"{tag}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)

        assert repo.get(Run, ext_run.id).status == "delivered"
        assert repo.get(Run, waiting_child.id).status == "delivered"
        assert repo.get(Run, db_top.id).status == "running"
        assert repo.get(Run, db_bg.id).status == "running"
    finally:
        for tag in ("ext-0", "child-wait"):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"{tag}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)
        await scheduler.close()


async def test_cancelled_runs_never_hold_slots(repo, tmp_path, monkeypatch):
    runner, markers = _gate_runner(repo, tmp_path, monkeypatch)
    scheduler = Scheduler(repo, tmp_path / "workspace", worker_runner=runner, max_active_workers=3)

    t0 = utcnow()
    future_lease = t0 + timedelta(minutes=5)

    # 1) Cancelled Run row.
    _make_worker_run(repo, "c-run", created_at=t0, run_status="cancelled")
    # 2) Cancelled Task even if a stale Run row says running.
    cancelled_task, _, _ = _make_worker_run(
        repo, "c-task", created_at=t0 + timedelta(seconds=1),
        run_status="running", lease_until=future_lease,
    )
    repo.update_task(cancelled_task.id, status="cancelled")
    # 3) Cancelled parent Task with stale child Run.
    cancelled_parent = repo.add(Task(conversation_id="chat", goal="c-parent", status="cancelled"))
    _make_worker_run(
        repo, "c-child", parent_task_id=cancelled_parent.id,
        created_at=t0 + timedelta(seconds=2), run_status="running", lease_until=future_lease,
    )

    # Queue 4 real pending Runs; 3 should immediately occupy all 3 slots, 4th waits.
    live = [
        _make_worker_run(repo, f"live-{i}", created_at=t0 + timedelta(seconds=10 + i))
        for i in range(4)
    ]

    try:
        scheduler.tick()
        for i in range(3):
            await _wait_for_marker(markers / f"live-{i}.started")
        await until(repo, lambda: all(repo.get(Run, r.id).status == "running" for _, _, r in live[:3]))
        assert repo.get(Run, live[3][2].id).status == "pending"

        # Cancelling a live running Task must immediately free its slot for live-3.
        await scheduler.cancel_task(live[0][0].id)
        await _wait_for_marker(markers / "live-3.started")
        await until(repo, lambda: repo.get(Run, live[3][2].id).status == "running")
        assert repo.get(Run, live[0][2].id).status == "cancelled"
    finally:
        for i in range(1, 4):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"live-{i}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)
        await scheduler.close()

    assert all(repo.get(Run, r.id).status == "delivered" for _, _, r in live[1:])


async def test_cooldown_runs_never_hold_slots(repo, tmp_path, monkeypatch):
    configure_pi(tmp_path, monkeypatch, "rate-limit")
    use_subscription(monkeypatch)
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
    monkeypatch.setenv("LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S", "60")

    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    scheduler = Scheduler(repo, tmp_path, now=lambda: now, max_active_workers=3)

    # First trigger a real subscription cooldown episode, then queue a wait Run for it.
    _, failed_run, _ = make_pi_run(repo, tmp_path)
    scheduler.tick()
    await asyncio.wait_for(scheduler.drain(), 15)
    assert repo.get(Run, failed_run.id).status == "failed"

    cd_task, cd_run, _ = make_pi_run(repo, tmp_path)
    cd_brief = repo.get(Brief, cd_run.brief_id)
    identity = scheduler.worker_runner.subscription(cd_brief).identity
    assert scheduler.worker_runner.subscriptions.request_wait(identity)

    # Swap to gate worker for the 3 normal Tasks, while keeping pi_rpc unaffected.
    gate_script = tmp_path / "gate_worker.py"
    gate_script.write_text(GATE_WORKER, encoding="utf-8")
    markers = tmp_path / "markers"
    monkeypatch.setenv("LAVENDER_SLOT_MARKERS", str(markers))

    orig_argv = scheduler.worker_runner._worker_argv

    def mixed_argv(brief):
        if brief is not None and brief.context.get("worker", {}).get("kind") == "pi_rpc":
            return orig_argv(brief)
        return [sys.executable, "-B", str(gate_script)]

    monkeypatch.setattr(scheduler.worker_runner, "_worker_argv", mixed_argv)

    t0 = utcnow()
    normal = [
        _make_worker_run(repo, f"norm-{i}", created_at=t0 + timedelta(seconds=10 + i))
        for i in range(3)
    ]

    try:
        # Cooldown Run has earlier created_at, yet must NOT run or consume any of the 3 slots.
        scheduler.tick()
        for i in range(3):
            await _wait_for_marker(markers / f"norm-{i}.started")
        await until(repo, lambda: all(repo.get(Run, r.id).status == "running" for _, _, r in normal))
        assert repo.get(Run, cd_run.id).status == "pending"
        assert len(scheduler._running) == 3

        # Advance clock past cooldown reset while all 3 normal slots are still busy:
        # cd_run is now eligible, but must wait because all 3 slots are occupied.
        now = now + timedelta(seconds=65)
        configure_pi(tmp_path, monkeypatch, "delivered")
        use_subscription(monkeypatch)
        monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
        monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
        scheduler.tick()
        assert repo.get(Run, cd_run.id).status == "pending"
        assert len(scheduler._running) == 3

        # Release 1 normal slot: cd_run now spawns and completes.
        (markers / "norm-0.release").write_text("go", encoding="utf-8")
        await until(repo, lambda: repo.get(Run, cd_run.id).status == "delivered")
        assert repo.get(Task, cd_task.id).status == "completed"
    finally:
        for i in range(3):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"norm-{i}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)
        await scheduler.close()


MULTISTEP_STEP_WORKER = textwrap.dedent("""\
    import json, os, pathlib, sys, time

    ticket = json.load(open(sys.argv[1], encoding="utf-8"))
    step = ticket["context"]["step"]
    sid = step["id"]
    parent_id = step["parent_task_id"]
    markers = pathlib.Path(os.environ["LAVENDER_SLOT_MARKERS"])
    active_dir = markers / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    lock_dir = markers / "peak.lock"
    peak_file = markers / "peak.txt"
    active_file = active_dir / f"{parent_id}_{sid}"

    def with_peak_update(delta_create: bool) -> None:
        while True:
            try:
                os.mkdir(lock_dir)
                break
            except FileExistsError:
                time.sleep(0.005)
        try:
            if delta_create:
                active_file.write_text("1", encoding="utf-8")
                count = len(list(active_dir.iterdir()))
                prev = int(peak_file.read_text(encoding="utf-8")) if peak_file.exists() else 0
                if count > prev:
                    peak_file.write_text(str(count), encoding="utf-8")
            else:
                active_file.unlink(missing_ok=True)
        finally:
            os.rmdir(lock_dir)

    with_peak_update(True)
    try:
        time.sleep(0.08)
        out_dir = pathlib.Path(sid)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "out.txt").write_text(f"{parent_id}:{sid}", encoding="utf-8")
        print(json.dumps({"type": "report", "status": "delivered", "summary": f"done:{sid}",
                          "artifacts": [f"{sid}/out.txt"]}), flush=True)
    finally:
        with_peak_update(False)
""")


async def test_multistep_coordinators_do_not_deadlock_or_consume_slots(repo, tmp_path, monkeypatch):
    script = tmp_path / "ms_worker.py"
    script.write_text(MULTISTEP_STEP_WORKER, encoding="utf-8")
    markers = tmp_path / "markers"
    monkeypatch.setenv("LAVENDER_SLOT_MARKERS", str(markers))
    runner = WorkerRunner(repo, tmp_path / "workspace", worker_argv=[sys.executable, "-B", str(script)])
    scheduler = Scheduler(repo, tmp_path / "workspace", worker_runner=runner, interval=0.02)
    scheduler.multistep.poll_s = 0.02
    cap = scheduler.max_active_workers
    assert cap == 4

    steps = [
        {"id": "s1", "goal": "step 1", "write_globs": ["s1/**"]},
        {"id": "s2", "goal": "step 2", "write_globs": ["s2/**"]},
    ]
    parents: list[tuple[Task, Run]] = []
    for i in range(cap):
        task = repo.add(Task(conversation_id="chat", goal=f"ms-{i}", kind="multi_step", one_shot=True))
        brief = repo.add(Brief(
            task_id=task.id,
            version=1,
            goal=f"ms-{i}",
            context=MultiStepBrief.model_validate({"steps": steps}).model_dump(mode="json"),
        ))
        run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
        parents.append((task, run))

    observed_slot_counts: list[int] = []
    scheduler.start()
    try:
        async with asyncio.timeout(30):
            while not all(repo.get(Task, t.id).status == "completed" for t, _ in parents):
                observed_slot_counts.append(len(scheduler._active_slot_task_ids()))
                assert observed_slot_counts[-1] <= cap
                await asyncio.sleep(0.02)
    finally:
        await scheduler.close()

    assert all(repo.get(Task, t.id).status == "completed" for t, _ in parents)
    assert all(repo.get(Run, r.id).status == "delivered" for _, r in parents)
    peak = int((markers / "peak.txt").read_text(encoding="utf-8"))
    assert 1 <= peak <= cap
    assert max(observed_slot_counts) <= cap


async def test_cancel_run_non_pi_immediately_frees_slot(repo, tmp_path, monkeypatch):
    runner, markers = _gate_runner(repo, tmp_path, monkeypatch)
    scheduler = Scheduler(repo, tmp_path / "workspace", worker_runner=runner, max_active_workers=3)

    t0 = utcnow()
    live = [
        _make_worker_run(repo, f"cr-{i}", created_at=t0 + timedelta(seconds=i))
        for i in range(4)
    ]

    try:
        scheduler.tick()
        for i in range(3):
            await _wait_for_marker(markers / f"cr-{i}.started")
        await until(repo, lambda: all(repo.get(Run, r.id).status == "running" for _, _, r in live[:3]))
        assert repo.get(Run, live[3][2].id).status == "pending"

        # Cancelling a non-Pi running Run via cancel_run must immediately backfill without needing tick().
        assert await scheduler.cancel_run(live[0][0].id) is True
        await _wait_for_marker(markers / "cr-3.started")
        await until(repo, lambda: repo.get(Run, live[3][2].id).status == "running")
        assert repo.get(Run, live[0][2].id).status == "cancelled"
    finally:
        for i in range(1, 4):
            markers.mkdir(parents=True, exist_ok=True)
            (markers / f"cr-{i}.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 15)
        await scheduler.close()

    assert all(repo.get(Run, r.id).status == "delivered" for _, _, r in live[1:])

