"""W5ae follow-up regressions for workspace delivery approvals."""

from contextlib import closing
from datetime import timedelta
import sqlite3
from types import SimpleNamespace

import pytest

from lavender.constants import WORKSPACE_DELIVERY_TOOL
from lavender.db import Repository
from lavender.models import Approval, Brief, Run, Task
from lavender.models.common import utcnow
from lavender.tasks import Scheduler
from lavender.tasks.archive import archive_due
from lavender.tasks.tools import create_multi_step_task, create_worker_task


def _approval(repo, task, **fields):
    return repo.add(Approval(
        task_id=task.id, conversation_id=task.conversation_id,
        tool_name=fields.pop("tool_name", WORKSPACE_DELIVERY_TOOL), action_tiers=[], **fields,
    ))


@pytest.mark.parametrize(("task_status", "run_status"), [
    ("waiting_user", "delivered"), ("completed", "failed"), ("open", None),
])
def test_resume_early_return_leaves_pending_workspace_approval(repo, task_status, run_status):
    task = repo.add(Task(conversation_id="chat", goal="Report", status=task_status))
    brief = repo.add(Brief(task_id=task.id, goal=task.goal, version=1))
    if run_status is not None:
        repo.add(Run(task_id=task.id, brief_id=brief.id, status=run_status))
    approval = _approval(repo, task)
    events = repo.events()
    runs = repo.list(Run, task_id=task.id)
    changed = repo.subscribe()

    assert repo.queue_dossier_resume(task, brief) is None
    assert repo.get(Approval, approval.id).status == "pending"
    assert repo.events() == events
    assert repo.list(Run, task_id=task.id) == runs
    assert not changed.is_set()


def test_close_workspace_approvals_commits_before_notifying(repo, tmp_path, monkeypatch):
    task = repo.add(Task(conversation_id="chat", goal="Report"))
    pending = _approval(repo, task)
    other_task = repo.add(Task(conversation_id="other-chat", goal="Other report"))
    foreign = _approval(repo, other_task)
    approved = _approval(repo, task, status="approved")
    other_tool = _approval(repo, task, tool_name="other_tool")
    changed = repo.subscribe()
    notify = repo._notify
    notifications = []

    with closing(Repository(tmp_path / "core.db")) as observer:
        def check_committed_then_notify():
            assert not repo.connection.in_transaction
            assert observer.get(Approval, pending.id).status == "denied"
            decision, = [event for event in observer.events() if event.kind == "approval.decided"]
            assert decision.conversation_id == task.conversation_id
            assert decision.trust == "core"
            assert decision.payload["id"] == pending.id
            notifications.append(decision)
            notify()

        monkeypatch.setattr(repo, "_notify", check_committed_then_notify)
        repo.close_workspace_delivery_approvals(task)
        assert observer.get(Approval, foreign.id).status == "pending"
        assert observer.get(Approval, approved.id).status == "approved"
        assert observer.get(Approval, other_tool.id).status == "pending"

    assert changed.is_set()
    assert len(notifications) == 1


def test_resume_rolls_back_workspace_approval_when_enqueue_fails(repo):
    task = repo.add(Task(conversation_id="chat", goal="Report", status="completed"))
    brief = repo.add(Brief(task_id=task.id, goal=task.goal, version=1))
    previous = repo.add(Run(task_id=task.id, brief_id=brief.id, status="delivered"))
    approval = _approval(repo, task, arguments={"run_id": previous.id})
    events = repo.events()
    changed = repo.subscribe()
    repo.connection.execute("""
        CREATE TEMP TRIGGER reject_resume BEFORE INSERT ON runs
        BEGIN SELECT RAISE(ABORT, 'cannot enqueue resume'); END
    """)

    with pytest.raises(sqlite3.IntegrityError, match="cannot enqueue resume"):
        repo.queue_dossier_resume(task, brief)

    assert repo.get(Approval, approval.id).status == "pending"
    assert repo.get(Task, task.id).status == "completed"
    assert repo.list(Run, task_id=task.id) == [previous]
    assert repo.events() == events
    assert not changed.is_set()


@pytest.mark.parametrize("via_scheduler", [False, True])
def test_archive_only_honors_same_conversation_approvals(repo, tmp_path, monkeypatch, via_scheduler):
    now = utcnow()
    viewed = now - timedelta(days=2)
    active = repo.add(Task(conversation_id="chat", goal="Own approval", status="completed", viewed_at=viewed))
    foreign = repo.add(Task(conversation_id="chat", goal="Foreign approval", status="completed", viewed_at=viewed))
    _approval(repo, active)
    _approval(repo, foreign, status="denied")
    # Current schema rejects this legacy mismatch on insert.
    mismatched = Approval(task_id=foreign.id, conversation_id="other-chat",
                          tool_name=WORKSPACE_DELIVERY_TOOL, action_tiers=[])
    list_rows = repo.list
    pending_queries = []

    def count_pending_query(model, **filters):
        rows = list_rows(model, **filters)
        if model is Approval and filters == {"status": "pending"}:
            pending_queries.append(filters)
            return [*rows, mismatched]
        return rows

    monkeypatch.setattr(repo, "list", count_pending_query)
    if via_scheduler:
        Scheduler(repo, tmp_path).tick(now)
    else:
        assert archive_due(repo, now) == [foreign.id]
    assert repo.get(Task, active.id).archived_at is None
    assert repo.get(Task, foreign.id).archived_at == now
    assert len(pending_queries) == 1


@pytest.mark.parametrize("multi_step", [False, True])
async def test_creation_rejects_foreign_delivery_authorization_before_writing(repo, tmp_path, multi_step):
    foreign, _ = repo.receive_message("other-chat", "Save report.md")
    context = SimpleNamespace(
        router=SimpleNamespace(repo=repo, workspace=tmp_path, scheduler=object()),
        conversation_id="chat", message_ids=[foreign.id],
    )
    arguments = {"goal": "Report", "proposed_write_paths": ["report.md"]}
    create = create_multi_step_task if multi_step else create_worker_task
    if multi_step:
        arguments["steps"] = [{"id": "write", "goal": "Write report.md", "write_globs": ["report.md"]}]
    before = repo.events()

    with pytest.raises(ValueError, match="belongs to another conversation"):
        await create(context, arguments)

    assert repo.list(Task) == repo.list(Brief) == repo.list(Run) == []
    assert repo.events() == before
