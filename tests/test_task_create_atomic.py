"""Task creation commits its dossier and publishes rejection audits separately."""

from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from lavender.models import Task
from lavender.tasks.tools import create_multi_step_task, create_script_task, create_worker_task, run_background


WORKER_TOOLS = [create_worker_task, create_multi_step_task]
DOSSIER_TABLES = ("tasks", "briefs", "mandates", "runs", "schedules")


def _context(repo, tmp_path, *message_ids):
    return SimpleNamespace(
        conversation_id="chat", message_ids=list(message_ids),
        router=SimpleNamespace(repo=repo, scheduler=object(), workspace=tmp_path,
                               router_workspace=tmp_path / "router"),
    )


def _arguments(create, **extra):
    args = {"goal": "Draft report", **extra}
    if create is create_multi_step_task:
        args["steps"] = [{"id": "draft", "goal": "Draft", "write_globs": ["report.md"]}]
    return args


def _counts(connection):
    return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                 for table in DOSSIER_TABLES)


@pytest.mark.parametrize("create", [*WORKER_TOOLS, run_background])
async def test_late_creation_event_failure_rolls_back_dossier(repo, tmp_path, create):
    source, _ = repo.receive_message("chat", "Draft report")
    events = repo.events()
    changed = repo.subscribe()
    repo.connection.execute("""
        CREATE TEMP TRIGGER reject_run_event BEFORE INSERT ON events
        WHEN NEW.kind = 'runs.created'
        BEGIN SELECT RAISE(ABORT, 'cannot record Run'); END
    """)

    with pytest.raises(sqlite3.IntegrityError, match="cannot record Run"):
        await create(_context(repo, tmp_path, source.id), _arguments(create))

    assert not repo.connection.in_transaction
    assert _counts(repo.connection) == (0, 0, 0, 0, 0)
    assert repo.events() == events
    assert not changed.is_set()


async def test_scheduled_script_rolls_back_if_schedule_insert_fails(repo, tmp_path):
    (tmp_path / "job.py").touch()
    repo.connection.execute("""
        CREATE TEMP TRIGGER reject_schedule BEFORE INSERT ON schedules
        BEGIN SELECT RAISE(ABORT, 'cannot record Schedule'); END
    """)
    args = {"goal": "Scheduled report", "script": {"argv": ["job.py"]},
            "schedule": {"kind": "once", "at": "2099-01-01T00:00:00Z"}}

    with pytest.raises(sqlite3.IntegrityError, match="cannot record Schedule"):
        await create_script_task(_context(repo, tmp_path), args)

    assert _counts(repo.connection) == (0, 0, 0, 0, 0)
    assert repo.events() == []


@pytest.mark.parametrize("create", WORKER_TOOLS)
async def test_mandate_rejection_is_committed_after_dossier_rollback(repo, tmp_path, monkeypatch, create):
    source, _ = repo.receive_message("other-chat", "Save report.md")
    events = repo.events()
    notifications = []
    with closing(sqlite3.connect(tmp_path / "core.db")) as observer:
        def notify():
            assert not repo.connection.in_transaction
            assert _counts(observer) == (0, 0, 0, 0, 0)
            notifications.append(observer.execute("SELECT kind FROM events ORDER BY id DESC LIMIT 1").fetchone())

        monkeypatch.setattr(repo, "_notify", notify)
        with pytest.raises(ValueError, match="belongs to another conversation"):
            await create(_context(repo, tmp_path, source.id), _arguments(create))

    assert notifications == [("mandate.rejected",)]
    rejection, = repo.events(after=events[-1].id)
    assert rejection.conversation_id == "chat"
    assert rejection.trust == "untrusted"
    assert rejection.payload["source_message_ids"] == [source.id]


@pytest.mark.parametrize("create", WORKER_TOOLS)
@pytest.mark.parametrize("anchored", [True, False])
async def test_success_notifies_once_with_committed_dossier(repo, tmp_path, monkeypatch, create, anchored):
    source, _ = repo.receive_message("chat", "Draft report")
    message_ids = [source.id] if anchored else []
    notifications = []
    with closing(sqlite3.connect(tmp_path / "core.db")) as observer:
        def notify():
            assert not repo.connection.in_transaction
            assert _counts(observer) == (1, 1, int(anchored), 1, 0)
            notifications.append(observer.execute("SELECT kind FROM events ORDER BY id DESC LIMIT 1").fetchone())

        monkeypatch.setattr(repo, "_notify", notify)
        await create(_context(repo, tmp_path, *message_ids), _arguments(create))

    assert notifications == [("runs.created" if anchored else "mandate.rejected",)]


def test_committing_methods_cannot_commit_a_caller_transaction(repo):
    task = Task(conversation_id="chat", goal="Draft report")
    with pytest.raises(RuntimeError, match="append_event cannot commit inside an existing transaction"):
        with repo.task_creation_transaction():
            repo._add_in_transaction(task)
            repo.append_event("chat", "unexpected", {})

    assert _counts(repo.connection) == (0, 0, 0, 0, 0)
    assert repo.events() == []
