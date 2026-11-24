"""W6a rollback and notification regressions for task creation."""

from contextlib import closing
import asyncio
from datetime import timedelta
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from lavender.models import Brief, Run, Schedule, Task
from lavender.models.common import utcnow
from lavender.models.multistep import MultiStepBrief
from lavender.server import create_app
from lavender.tasks import Scheduler
from lavender.tasks.delegate import delegate_tasks
from lavender.tasks.multistep import MultiStepRunner
from lavender.tasks.tools import give_feedback


@pytest.fixture
def notified(repo, monkeypatch):
    listener = repo.subscribe()
    notify = Mock(wraps=listener.set)
    monkeypatch.setattr(listener, "set", notify)
    return notify


def _snapshot(repo):
    return tuple(
        [tuple(row) for row in repo.connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in ("tasks", "briefs", "mandates", "runs", "schedules", "events")
    )


def _assert_rolled_back(repo, before, notified):
    assert not repo.connection.in_transaction
    assert _snapshot(repo) == before
    notified.assert_not_called()


def _reject_event(repo, kind):
    repo.connection.execute(f"""
        CREATE TEMP TRIGGER fail_event BEFORE INSERT ON events
        WHEN NEW.kind = '{kind}'
        BEGIN SELECT RAISE(ABORT, 'injected event failure'); END
    """)


def _dossier(goal="Draft", **fields):
    task = Task(conversation_id="chat", goal=goal, **fields)
    brief = Brief(task_id=task.id, version=1, goal=goal)
    return task, brief, Run(task_id=task.id, brief_id=brief.id, status="pending")


@pytest.mark.parametrize("scheduled", [False, True], ids=["run", "schedule"])
async def test_http_create_task_rolls_back(repo, tmp_path, notified, scheduled):
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    # Exercise the route in process, without invoking core lifespan or starting the scheduler.
    app.state.repo = repo
    body = {"conversation_id": "chat", "goal": "Draft"}
    if scheduled:
        body["schedule"] = {"kind": "once", "at": "2099-01-01T00:00:00Z"}
        repo.connection.execute("""
            CREATE TEMP TRIGGER fail_schedule BEFORE INSERT ON schedules
            BEGIN SELECT RAISE(ABORT, 'injected schedule failure'); END
        """)
    else:
        _reject_event(repo, "runs.created")
    before = _snapshot(repo)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        with pytest.raises(sqlite3.IntegrityError, match="injected (schedule|event) failure"):
            await client.post("/tasks", json=body)

    _assert_rolled_back(repo, before, notified)


def test_start_step_rolls_back_child_rows_and_events(repo, tmp_path, notified):
    parent, brief, _ = _dossier(kind="multi_step")
    repo.add(parent)
    repo.add(brief)
    table = MultiStepBrief.model_validate({"steps": [{"id": "draft", "goal": "Draft", "write_globs": ["draft.md"]}]})
    runner = MultiStepRunner(repo, tmp_path, worker_runner=None)
    runner.task_dir(parent.id).mkdir(parents=True)
    before = _snapshot(repo)
    notified.reset_mock()
    _reject_event(repo, "step.started")

    with pytest.raises(sqlite3.IntegrityError, match="injected event failure"):
        runner._start_step(parent, brief, table, table.step("draft"))

    _assert_rolled_back(repo, before, notified)


def test_delegate_tasks_rolls_back_whole_batch(repo, notified):
    parent, brief, run = _dossier()
    for row in (parent, brief, run):
        repo.add(row)
    before = _snapshot(repo)
    notified.reset_mock()
    _reject_event(repo, "delegate.created")

    with pytest.raises(sqlite3.IntegrityError, match="injected event failure"):
        delegate_tasks(repo, parent.id, [{"goal": "Draft A"}, {"goal": "Draft B"}], max_fanout=2)

    _assert_rolled_back(repo, before, notified)


@pytest.fixture(params=[False, True], ids=["no-scheduler", "scheduler"])
def overturn_case(repo, tmp_path, notified, request, monkeypatch):
    old_task, old_brief, old_run = _dossier()
    for row in (old_task, old_brief, old_run):
        repo.add(row)
    source, _ = repo.receive_message("chat", "Replace the draft with an outline")
    repo.classify(source.id, "new_work")
    repo.append_event("chat", "task.cancel_requested", {"message_id": source.id, "task_ids": [old_task.id]})
    scheduler = Scheduler(repo, tmp_path) if request.param else None
    context = SimpleNamespace(conversation_id="chat", message_ids=[source.id],
                              router=SimpleNamespace(repo=repo, workspace=tmp_path, scheduler=scheduler))
    arguments = {"task_id": old_task.id, "text": source.content, "level": "overturn"}
    notified.reset_mock()
    return scheduler, context, arguments, old_task, old_run


async def test_overturn_stop_window_blocks_tick_and_concurrent_cancel(repo, tmp_path, overturn_case, monkeypatch):
    scheduler, context, arguments, old_task, old_run = overturn_case
    if scheduler is None:
        pytest.skip("the race requires a running Scheduler")
    release = asyncio.Event()
    old_started = asyncio.Event()
    scheduled_started = asyncio.Event()
    scheduled = _dossier("Scheduled")
    scheduled_task, scheduled_brief, _ = scheduled
    scheduled_brief = scheduled_brief.model_copy(update={
        "context": {"subscription": {"schedule": {"kind": "once", "at": "2099-01-01T00:00:00Z"}}}
    })
    repo.add(scheduled_task)
    repo.add(scheduled_brief)
    due_at = utcnow() + timedelta(hours=1)
    repo.add_schedule(Schedule(task_id=scheduled_task.id, enabled=True, next_fire_at=due_at))

    async def controlled_execute(run):
        if run.task_id == scheduled_task.id:
            scheduled_started.set()
        if run.task_id == old_task.id:
            old_started.set()
        try:
            await asyncio.Future()
        finally:
            while not release.is_set():
                try:
                    await asyncio.shield(release.wait())
                except asyncio.CancelledError:
                    continue

    monkeypatch.setattr(scheduler, "_execute", controlled_execute)
    def stop_request_fails(task_id):
        raise RuntimeError("injected stop-request failure")
    monkeypatch.setattr(scheduler.worker_runner, "request_stop", stop_request_fails)
    monkeypatch.setattr(scheduler, "_advance", lambda *args, **kwargs: None)
    monkeypatch.setattr(scheduler, "_catch_up", lambda: None)
    monkeypatch.setattr(scheduler, "_config", lambda task_id: SimpleNamespace(
        schedule=object(), misfire_policy="run_once") if task_id == scheduled_task.id else None)
    scheduler.start()
    overturn = None
    second_cancel = None
    try:
        async with asyncio.timeout(5):
            await old_started.wait()
        overturn = asyncio.create_task(give_feedback(context, arguments))
        async with asyncio.timeout(5):
            while repo.get(Task, old_task.id).status != "cancelled":
                await asyncio.sleep(0.01)
            while old_task.id not in scheduler._stopping_tasks:
                await asyncio.sleep(0.01)
        replacement_event = next(e for e in repo.events() if e.kind == "dossier.overturned")
        replacement_id = replacement_event.payload["new_task_id"]

        # A simultaneous cancellation must not drop the stop guard when either caller exits.
        second_cancel = asyncio.create_task(scheduler.cancel_task(old_task.id, trust="core"))
        await asyncio.sleep(0)
        scheduler.tick(now=due_at + timedelta(seconds=1))
        assert old_task.id in scheduler._active_slot_task_ids()
        assert not scheduled_started.is_set()
        assert repo.list(Run, task_id=scheduled_task.id, status="pending")
        assert replacement_id not in scheduler._running
        assert scheduler._stopping_tasks[old_task.id] >= 1

        release.set()
        await asyncio.wait_for(overturn, 10)
        await asyncio.wait_for(second_cancel, 10)
        assert not scheduler._stopping_tasks
        # After all cancellation references and child cleanup settle, ordinary scheduling resumes.
        await asyncio.wait_for(scheduled_started.wait(), 5)
        scheduler._spawn_pending()
        await asyncio.sleep(0)
    finally:
        release.set()
        if overturn is not None and not overturn.done():
            overturn.cancel()
            await asyncio.gather(overturn, return_exceptions=True)
        if second_cancel is not None and not second_cancel.done():
            second_cancel.cancel()
            await asyncio.gather(second_cancel, return_exceptions=True)
        await scheduler.close()


async def test_overturn_failure_leaves_old_task_and_run_unchanged(repo, notified, overturn_case, monkeypatch):
    scheduler, context, arguments, old_task, old_run = overturn_case
    cancel = AsyncMock(wraps=scheduler.cancel_task) if scheduler is not None else None
    if scheduler is not None:
        monkeypatch.setattr(scheduler, "cancel_task", cancel)
    before = _snapshot(repo)
    _reject_event(repo, "dossier.overturned")

    with pytest.raises(sqlite3.IntegrityError, match="injected event failure"):
        await give_feedback(context, arguments)

    _assert_rolled_back(repo, before, notified)
    assert repo.get(Task, old_task.id).status == old_task.status
    assert repo.get(Task, old_task.id).archived_at is None
    assert repo.get(Run, old_run.id).status == "pending"
    if cancel is not None:
        cancel.assert_not_called()


async def test_overturn_commits_before_stop_and_notifies_once(repo, tmp_path, notified, overturn_case, monkeypatch):
    scheduler, context, arguments, old_task, old_run = overturn_case
    with closing(sqlite3.connect(tmp_path / "core.db")) as observer:
        async def check_before_stop(task_id, *, trust):
            assert not repo.connection.in_transaction
            status, archived_at = observer.execute(
                "SELECT status, archived_at FROM tasks WHERE id = ?", (task_id,),
            ).fetchone()
            assert status == "cancelled" and archived_at is not None
            assert observer.execute("SELECT count(*) FROM mandates").fetchone() == (1,)
            assert observer.execute("SELECT count(*) FROM events WHERE kind = 'dossier.overturned'").fetchone() == (1,)
            assert observer.execute("SELECT count(*) FROM runs WHERE status = 'pending'").fetchone() == (2,)
            return await cancel_task(task_id, trust=trust)

        if scheduler is not None:
            cancel_task = scheduler.cancel_task
            cancel = AsyncMock(side_effect=check_before_stop)
            monkeypatch.setattr(scheduler, "cancel_task", cancel)
        else:
            from lavender.tasks.tools import _cancel_task_without_scheduler
            cancel_task = _cancel_task_without_scheduler
            def check_no_scheduler(repo_arg, task_id, *, trust):
                status, archived_at = observer.execute(
                    "SELECT status, archived_at FROM tasks WHERE id = ?", (task_id,),
                ).fetchone()
                assert status == "cancelled" and archived_at is not None
                assert observer.execute("SELECT count(*) FROM events WHERE kind = 'dossier.overturned'").fetchone() == (1,)
                cancel_task(repo, task_id, trust=trust)
            monkeypatch.setattr("lavender.tasks.tools._cancel_task_without_scheduler", check_no_scheduler)
        result = await give_feedback(context, arguments)
        if scheduler is not None:
            cancel.assert_awaited_once_with(old_task.id, trust="core")
        else:
            assert observer.execute("SELECT count(*) FROM events WHERE kind = 'task.cancelled'").fetchone() == (1,)

    assert repo.get(Task, old_task.id).archived_at is not None
    assert repo.get(Run, old_run.id).status == "cancelled"
    assert repo.get(Run, result["run_id"]).status == "pending"
    if scheduler is not None:
        assert scheduler._running == {}  # An unstarted scheduler must not launch the replacement.
    notified.assert_called_once_with()


@pytest.mark.parametrize("event_kind", ["runs.created", "mandate.rejected"])
def test_unanchored_dossier_and_audit_roll_back_together(repo, notified, event_kind):
    before = _snapshot(repo)
    _reject_event(repo, event_kind)
    with pytest.raises(sqlite3.IntegrityError, match="injected event failure"):
        repo.create_worker_dossier(*_dossier(), source_message_ids=[], proposed_write_paths=[], require_mandate=False)

    _assert_rolled_back(repo, before, notified)


def test_required_mandate_rejection_survives_dossier_rollback(repo, notified):
    before = _snapshot(repo)
    task, brief, run = _dossier()
    with pytest.raises(ValueError, match="requires at least one verified user_typed source message"):
        repo.create_worker_dossier(task, brief, run, source_message_ids=[], proposed_write_paths=[], require_mandate=True)

    assert not repo.connection.in_transaction
    assert _snapshot(repo)[:-1] == before[:-1]
    rejection, = repo.events()
    assert rejection.kind == "mandate.rejected"
    assert rejection.payload["task_id"] == task.id
    notified.assert_called_once_with()


@pytest.mark.parametrize("operation, guard", [
    ("add", "add"),
    ("pin_mandate", "task_creation_transaction"),
    ("add_schedule", "add_schedule"),
    ("task_creation_transaction", "task_creation_transaction"),
    ("update_task", "update_task"),
])
def test_committing_methods_reject_nested_transaction(repo, notified, operation, guard):
    task, brief, _ = _dossier()
    before = _snapshot(repo)
    with pytest.raises(RuntimeError, match=rf"^{guard} cannot commit inside an existing transaction$"):
        with repo.task_creation_transaction():
            repo._add_in_transaction(task)
            if operation == "add":
                repo.add(brief)
            elif operation == "pin_mandate":
                repo.pin_mandate(task.id)
            elif operation == "add_schedule":
                repo.add_schedule(Schedule(task_id=task.id))
            elif operation == "update_task":
                repo.update_task(task.id, status="cancelled")
            else:
                with repo.task_creation_transaction():
                    pytest.fail("entered a nested creation transaction")

    _assert_rolled_back(repo, before, notified)
