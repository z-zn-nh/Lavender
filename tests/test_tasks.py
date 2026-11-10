import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lavender.db import Repository
from lavender.db.schema import MIGRATIONS, schema_markdown
from lavender.model import FakeModelClient
from lavender.models import Brief, Result, Run, Schedule, Task
from lavender.models.script import (
    DailySchedule, IntervalSchedule, OnceSchedule, ScriptBrief, ScriptSpec, WeeklySchedule,
)
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.server import create_app
from lavender.tasks import Scheduler, ScriptRunner, next_fire
from lavender.tasks.tools import script_task_tools

from conftest import classify, until


CHILD = (
    "import time\n"
    "while True:\n"
    "    with open('heartbeat.txt', 'a', encoding='utf-8') as handle:\n"
    "        handle.write('x')\n"
    "    time.sleep(0.05)\n"
)
PARENT = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, 'child.py'])\n"
    "time.sleep(30)\n"
)


async def wait_for_file(path: Path, timeout: float = 15.0) -> None:
    async with asyncio.timeout(timeout):
        while not path.exists():
            await asyncio.sleep(0.02)


async def assert_process_stopped(path: Path, timeout: float = 5.0) -> None:
    """Poll until the file size stops changing for three consecutive samples."""
    async with asyncio.timeout(timeout):
        previous = -1
        stable = 0
        while stable < 3:
            await asyncio.sleep(0.1)
            size = path.stat().st_size if path.exists() else 0
            stable = stable + 1 if size == previous else 0
            previous = size


def make_script(repo, workspace, code, *, schedule=None, notify="on_change",
                misfire_policy="run_once", timeout_s=5, one_shot=None):
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "job.py").write_text(code, encoding="utf-8")
    config = ScriptBrief(
        script=ScriptSpec(argv=["job.py"], timeout_s=timeout_s),
        schedule=schedule, misfire_policy=misfire_policy, notify=notify,
    )
    if one_shot is None:
        one_shot = schedule is None or schedule.kind == "once"
    task = repo.add(Task(conversation_id="chat", goal="job", kind="script", one_shot=one_shot))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="job",
                           context=config.model_dump(mode="json")))
    return task, brief, config


def pending_run(repo, task, brief):
    return repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))


def test_migration_2_upgrades_v1_and_schema_document(tmp_path):
    path = tmp_path / "core.db"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    connection.executescript(
        "BEGIN IMMEDIATE;\n" + MIGRATIONS[0]
        + "\nINSERT INTO schema_version VALUES (1, '2024-01-01T00:00:00Z');\nCOMMIT;")
    connection.execute("INSERT INTO events(conversation_id, kind, trust, payload, created_at) "
                       "VALUES ('chat', 'old', 'core', '{}', '2024-01-01T00:00:00Z')")
    connection.commit()
    connection.close()
    repo = Repository(path)
    try:
        versions = [row[0] for row in repo.connection.execute(
            "SELECT version FROM schema_version ORDER BY version")]
        assert versions == list(range(1, len(MIGRATIONS) + 1))
        assert repo.events()[0].kind == "old"
        assert repo.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schedules'").fetchone()
        assert repo.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='feedback'").fetchone()
    finally:
        repo.close()
    document = schema_markdown()
    assert "## Migration 1" in document
    assert "## Migration 2" in document
    assert "## Migration 3" in document
    assert "CREATE TABLE schedules" in document
    assert "CREATE TABLE feedback" in document


def test_next_fire_for_each_schedule_kind_across_days_and_timezones():
    now = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)  # Monday
    assert next_fire(OnceSchedule(at=datetime(2024, 1, 2, tzinfo=UTC)), now) == datetime(
        2024, 1, 2, tzinfo=UTC)
    assert next_fire(OnceSchedule(at=now), now) is None
    assert next_fire(IntervalSchedule(seconds=90), now) == now + timedelta(seconds=90)
    assert next_fire(DailySchedule(time="09:00", timezone="Asia/Tokyo"), now) == datetime(
        2024, 1, 2, 0, 0, tzinfo=UTC)  # 09:00 JST on the next local day
    assert next_fire(DailySchedule(time="23:00", timezone="UTC"), now) == datetime(
        2024, 1, 1, 23, 0, tzinfo=UTC)
    assert next_fire(WeeklySchedule(days=[0], time="18:00", timezone="UTC"), now) == datetime(
        2024, 1, 1, 18, 0, tzinfo=UTC)
    assert next_fire(WeeklySchedule(days=[1], time="08:30", timezone="America/New_York"), now) == datetime(
        2024, 1, 2, 13, 30, tzinfo=UTC)


async def test_script_success_and_failure(repo, tmp_path):
    workspace = tmp_path / "workspace"
    task, brief, _ = make_script(repo, workspace, "print('hello')\n")
    runner = ScriptRunner(repo, workspace)
    finished = await runner.run(pending_run(repo, task, brief))
    assert finished.status == "delivered"
    assert repo.get(Task, task.id).status == "completed"
    stdout = workspace / ".lavender" / "runs" / finished.id / "stdout.txt"
    assert stdout.read_bytes().replace(b"\r\n", b"\n") == b"hello\n"
    result, = repo.list(Result, task_id=task.id)
    assert result.summary == "hello\n"
    assert len(result.artifacts) == 3
    assert result.artifacts[0].endswith("stdout.txt")
    assert result.artifacts[1].endswith("stderr.txt")
    assert result.artifacts[2] == "0"
    created = [event for event in repo.events() if event.kind == "result.created"][-1]
    assert created.payload["output_digest"].startswith("sha256:")
    assert [event.kind for event in repo.events() if event.kind.startswith("result.")] == ["result.created"]

    bad_task, bad_brief, _ = make_script(
        repo, workspace, "import sys\nprint('boom', file=sys.stderr)\nsys.exit(2)\n")
    failed = await runner.run(pending_run(repo, bad_task, bad_brief))
    assert failed.status == "failed"
    assert repo.get(Task, bad_task.id).status == "failed"
    failure = [event for event in repo.events() if event.kind == "run.failed"][-1]
    assert failure.payload["exit_code"] == 2
    assert failure.payload["timeout"] is False
    assert "boom" in failure.payload["stderr"]
    assert failure.trust == "untrusted"


async def test_script_failure_is_not_retried(repo, tmp_path):
    workspace = tmp_path / "workspace"
    task, brief, _ = make_script(repo, workspace, "import sys\nsys.exit(3)\n")
    finished = await ScriptRunner(repo, workspace).run(pending_run(repo, task, brief))
    assert finished.status == "failed"
    assert len(repo.list(Run, task_id=task.id)) == 1
    assert repo.get(Task, task.id).status == "failed"


async def test_timeout_kills_process_tree(repo, tmp_path):
    workspace = tmp_path / "workspace"
    task, brief, _ = make_script(repo, workspace, PARENT, timeout_s=1.0)
    (workspace / "child.py").write_text(CHILD, encoding="utf-8")
    finished = await ScriptRunner(repo, workspace).run(pending_run(repo, task, brief))
    assert finished.status == "failed"
    failure = [event for event in repo.events() if event.kind == "run.failed"][-1]
    assert failure.payload["timeout"] is True
    heartbeat = workspace / "heartbeat.txt"
    await wait_for_file(heartbeat)
    await assert_process_stopped(heartbeat)


async def test_on_change_silent_then_changed(repo, tmp_path):
    workspace = tmp_path / "workspace"
    task, brief, _ = make_script(repo, workspace, "print('same')\n",
                                 schedule=IntervalSchedule(seconds=60))
    runner = ScriptRunner(repo, workspace)

    async def run_once():
        await runner.run(pending_run(repo, task, brief))

    await run_once()
    await run_once()
    (workspace / "job.py").write_text("print('different')\n", encoding="utf-8")
    await run_once()
    events = [event for event in repo.events()
              if event.kind in {"result.created", "result.silent"}]
    assert [event.kind for event in events] == ["result.created", "result.silent", "result.created"]
    assert events[0].payload["output_digest"] == events[1].payload["output_digest"]
    assert events[-1].payload["output_digest"] != events[1].payload["output_digest"]
    assert events[-1].payload["folded"] is True
    assert len(repo.list(Result, task_id=task.id)) == 3


@pytest.mark.parametrize("notify, expected", [
    ("always", ["result.created", "result.created"]),
    ("never", ["result.silent", "result.silent"]),
])
async def test_notify_always_and_never(repo, tmp_path, notify, expected):
    workspace = tmp_path / "workspace"
    task, brief, _ = make_script(repo, workspace, "print('same')\n", notify=notify,
                                 schedule=IntervalSchedule(seconds=60))
    runner = ScriptRunner(repo, workspace)
    for _ in range(2):
        await runner.run(pending_run(repo, task, brief))
    kinds = [event.kind for event in repo.events()
             if event.kind in {"result.created", "result.silent"}]
    assert kinds == expected


async def test_startup_recovery_leases_and_misfires(repo, tmp_path):
    fixed = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
    workspace = tmp_path / "workspace"
    expired_task, expired_brief, _ = make_script(repo, workspace, "print('old')\n")
    expired = repo.add(Run(task_id=expired_task.id, brief_id=expired_brief.id, status="running",
                           lease_until=fixed - timedelta(minutes=5)))
    catch_up_task, _, _ = make_script(repo, workspace, "print('once')\n",
                                      schedule=IntervalSchedule(seconds=3600))
    repo.add_schedule(Schedule(task_id=catch_up_task.id, next_fire_at=fixed - timedelta(minutes=5)))
    skip_task, _, _ = make_script(repo, workspace, "print('skip')\n",
                                  schedule=IntervalSchedule(seconds=3600), misfire_policy="skip")
    repo.add_schedule(Schedule(task_id=skip_task.id, next_fire_at=fixed - timedelta(minutes=5)))

    scheduler = Scheduler(repo, workspace, now=lambda: fixed, sleep=asyncio.sleep, interval=0.01)
    scheduler.start()
    try:
        def recovered():
            runs = repo.list(Run, task_id=catch_up_task.id)
            return (repo.get(Run, expired.id).status == "failed"
                    and len(runs) == 1 and runs[0].status == "delivered")

        await until(repo, recovered)
        assert repo.get(Task, expired_task.id).status == "failed"
        assert not repo.list(Run, task_id=skip_task.id)
        assert any(event.kind == "schedule.skipped" and event.payload["reason"] == "misfire"
                   for event in repo.events())
        failure = [event for event in repo.events()
                   if event.kind == "run.failed" and event.payload["reason"] == "lease expired"][0]
        assert failure.trust == "untrusted"
        assert repo.get_schedule(catch_up_task.id).next_fire_at > fixed
        assert repo.get_schedule(skip_task.id).next_fire_at > fixed
    finally:
        await scheduler.close()


async def test_tick_expires_running_lease(repo, tmp_path):
    workspace = tmp_path / "workspace"
    task, brief, _ = make_script(repo, workspace, "print('x')\n",
                                 schedule=IntervalSchedule(seconds=3600))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running",
                       lease_until=datetime.now(UTC) - timedelta(seconds=5)))
    scheduler = Scheduler(repo, workspace, interval=0.01)
    try:
        scheduler.tick()
        assert repo.get(Run, run.id).status == "failed"
        assert repo.get(Task, task.id).status == "open"  # recurring script Task keeps its schedule
    finally:
        await scheduler.close()


async def test_shutdown_keeps_task_and_schedule_alive(repo, tmp_path):
    workspace = tmp_path / "workspace"
    task, _, _ = make_script(repo, workspace, "import time\ntime.sleep(30)\n",
                             schedule=IntervalSchedule(seconds=3600), timeout_s=30)
    repo.add_schedule(Schedule(task_id=task.id,
                               next_fire_at=datetime.now(UTC) - timedelta(seconds=1)))
    scheduler = Scheduler(repo, workspace, interval=0.01)
    scheduler.start()
    try:
        await until(repo, lambda: any(run.status == "running"
                                      for run in repo.list(Run, task_id=task.id)))
    finally:
        await scheduler.close()
    assert repo.get(Task, task.id).status != "cancelled"
    stored = repo.get_schedule(task.id)
    assert stored.enabled
    assert stored.next_fire_at is not None

    # A restart must still fire the Task.
    repo.save_schedule(Schedule(task_id=task.id, enabled=True,
                                next_fire_at=datetime.now(UTC) - timedelta(seconds=1)))
    restarted = Scheduler(repo, workspace, interval=0.01)
    restarted.start()
    try:
        await until(repo, lambda: len(repo.list(Run, task_id=task.id)) >= 2
                    and any(run.status == "running"
                            for run in repo.list(Run, task_id=task.id)[1:]))
        assert repo.get_schedule(task.id).enabled
        assert repo.get(Task, task.id).status != "cancelled"
    finally:
        await restarted.close()


async def test_create_script_task_and_cancel(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "job.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("print('no')\n", encoding="utf-8")
    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]), script_task_tools(), workspace, scheduler=scheduler)
    message, _ = repo.receive_message("chat", "Schedule")
    create = router.tools["create_script_task"]
    cancel = router.tools["cancel_task"]

    def context(tool, arguments):
        return ToolContext(router, "chat", tool, arguments, [message.id], TurnState())

    bad = {"goal": "bad", "script": {"argv": [str(outside)]}}
    with pytest.raises(ValueError, match="workspace"):
        await create.execute(context(create, bad), bad)

    scheduled = await create.execute(context(create, {}), {
        "goal": "job", "script": {"argv": ["job.py"]},
        "schedule": {"kind": "interval", "seconds": 60},
    })
    task = repo.get(Task, scheduled["task_id"])
    assert task.kind == "script" and not task.one_shot
    assert repo.get_schedule(task.id).enabled
    assert repo.list(Brief, task_id=task.id)[0].version == 1

    immediate = await create.execute(context(create, {}), {
        "goal": "long", "script": {"argv": ["job.py"], "timeout_s": 30},
    })
    scheduler.start()
    try:
        await until(repo, lambda: repo.list(Run, task_id=immediate["task_id"])[0].status == "running")
        repo.classify(message.id, "new_work")
        repo.reply("chat", "Created", [message.id])
        message, _ = repo.receive_message("chat", f"Cancel tasks {immediate['task_id']} and {task.id}")
        router.model = FakeModelClient([classify(cancel_task_ids=[immediate["task_id"], task.id])])
        await router.classify_unread("chat")
        await cancel.execute(context(cancel, {"task_id": immediate["task_id"]}),
                             {"task_id": immediate["task_id"]})
        assert repo.get(Task, immediate["task_id"]).status == "cancelled"
        assert repo.list(Run, task_id=immediate["task_id"])[0].status == "cancelled"

        await cancel.execute(context(cancel, {"task_id": task.id}), {"task_id": task.id})
        assert repo.get(Task, task.id).status == "cancelled"
        assert not repo.get_schedule(task.id).enabled
        assert repo.get_schedule(task.id).next_fire_at is None
    finally:
        await scheduler.close()
        await router.close()


def test_tasks_endpoints(tmp_path):
    db_path = tmp_path / "core.db"
    workspace = tmp_path / "workspace"
    repo = Repository(db_path)
    try:
        task = repo.add(Task(conversation_id="chat", goal="job", kind="script"))
        brief = repo.add(Brief(
            task_id=task.id, version=1, goal="job",
            context=ScriptBrief(script=ScriptSpec(argv=["job.py"]),
                                schedule=IntervalSchedule(seconds=3600)).model_dump(mode="json")))
        repo.add_schedule(Schedule(task_id=task.id,
                                   next_fire_at=datetime.now(UTC) + timedelta(hours=1)))
        run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="delivered"))
        repo.add(Result(task_id=task.id, run_id=run.id, summary="done", artifacts=["x.txt"]))
    finally:
        repo.close()

    app = create_app(db_path, FakeModelClient([]), [], workspace)
    with TestClient(app) as client:
        listing = client.get("/tasks")
        assert listing.status_code == 200
        body = listing.json()
        assert len(body["tasks"]) == 1
        view = body["tasks"][0]
        assert view["task"]["id"] == task.id
        assert view["brief"]["version"] == 1
        assert view["schedule"]["task_id"] == task.id
        assert view["runs"][0]["id"] == run.id
        assert view["results"][0]["summary"] == "done"
        detail = client.get(f"/tasks/{task.id}")
        assert detail.status_code == 200
        assert detail.json()["task"]["goal"] == "job"
        assert client.get("/tasks/missing").status_code == 404
