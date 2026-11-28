from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
import sqlite3
from threading import Barrier

import pytest

from lavender.db import Repository, schema
from lavender.db import repository as repository_module
from lavender.models import Approval, Task
from lavender.models.common import utcnow


def make_approval(repo, *, tool="read_file", action_tiers=()):
    task = repo.add(Task(conversation_id="default", goal="Review a document"))
    with repo.connection:
        repo.connection.execute("INSERT OR IGNORE INTO folders VALUES ('folder', 'fixture-root')")
        repo.connection.execute(
            "INSERT INTO threads(id, folder_id, task_id, adapter, session_id, role, generation)"
            " VALUES (?, 'folder', ?, 'pi_rpc', 'session', 'reviewer', 3)", (task.id, task.id),
        )
    return repo.add(Approval(conversation_id="default", task_id=task.id, tool_name=tool,
                             action_tiers=list(action_tiers), arguments={"path": "README.md"},
                             created_at=utcnow() - timedelta(seconds=1)))


def bind(repo, approval, *, status="approved", message_id=None, expires_at=None):
    digest, generation = repo.approval_authorization_binding(approval.id)
    if message_id is None:
        message_id = repo.receive_message("default", "\u597d")[0].id
    repo.bind_approval_authorization(approval.id, status, authorizing_message_id=message_id,
                                    params_digest=digest, session_generation=generation,
                                    expires_at=expires_at or utcnow() + timedelta(minutes=1))
    return message_id


def test_upgrade_leaves_old_decision_and_event_unattributed(tmp_path, monkeypatch):
    db = tmp_path / "legacy.db"
    with monkeypatch.context() as old:
        old.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:30])
        with closing(Repository(db)) as repo:
            approval = repo.add(Approval(conversation_id="default", tool_name="read_file",
                                         action_tiers=[], status="approved"))
            events = repo.events()
    with closing(Repository(db)) as repo:
        assert repo.get(Approval, approval.id) == approval
        assert repo.events() == events
        assert not any(repo.approval_decision_metadata(approval.id).values())
        assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_direct_decision_closes_grant_without_releasing_confirmation(repo):
    approval = make_approval(repo)
    another = make_approval(repo)
    message_id = bind(repo, approval)
    decided = repo.decide_approval(approval.id, "denied")
    metadata = repo.approval_decision_metadata(approval.id)
    assert metadata["decided_by"] == "user" and metadata["consumed_at"] is None
    assert repo.events()[-1].payload == decided.model_dump(mode="json")
    with pytest.raises(ValueError, match="not pending"):
        repo.consume_approval_authorization(approval.id, "approved")
    with pytest.raises(ValueError, match="already bound"):
        bind(repo, another, message_id=message_id)


@pytest.mark.parametrize("status", ["approved", "denied"])
def test_grant_survives_restart_and_is_consumed_at_most_once(repo, status):
    approval = make_approval(repo)
    message_id = bind(repo, approval, status=status)
    assert repo.get(Approval, approval.id).status == "pending"
    barrier = Barrier(2, timeout=10)

    def consume():
        with closing(Repository(repo.db_path)) as observer:
            barrier.wait()
            try:
                return observer.consume_approval_authorization(approval.id, status).status
            except ValueError as exc:
                return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(consume) for _ in range(2)]
        assert sorted(future.result(timeout=15) for future in futures) == ["Approval is not pending", status]
    assert repo.get(Approval, approval.id).status == status
    metadata = repo.approval_decision_metadata(approval.id)
    assert metadata["decided_by"] == "router_on_behalf" and metadata["consumed_at"]
    assert metadata["authorizing_message_id"] == message_id and metadata["session_generation"] == 3
    for kind in ("approval.authorization_bound", "approval.decided", "approval.authorization_consumed"):
        assert sum(event.kind == kind for event in repo.events()) == 1


@pytest.mark.parametrize("cause", ["expiry", "decision", "generation", "parameters", "session", "revocation"])
def test_rejects_stale_or_mismatched_authorization(repo, monkeypatch, cause):
    approval = make_approval(repo)
    expires_at = utcnow() + timedelta(minutes=1)
    message_id = bind(repo, approval, expires_at=expires_at)
    if cause == "expiry":
        monkeypatch.setattr(repository_module, "utcnow", lambda: expires_at)
    elif cause == "revocation":
        repo.classify(message_id, "revoke", revoke_scope="*")
    else:
        with repo.connection:
            if cause == "generation":
                repo.connection.execute("UPDATE threads SET generation = 4 WHERE task_id = ?", (approval.task_id,))
            elif cause == "parameters":
                repo.connection.execute("UPDATE approvals SET arguments = '{}' WHERE id = ?", (approval.id,))
            elif cause == "session":
                repo.connection.execute("UPDATE threads SET session_id = 'replacement' WHERE task_id = ?",
                                        (approval.task_id,))
    with pytest.raises(ValueError):
        repo.consume_approval_authorization(approval.id, "denied" if cause == "decision" else "approved")
    assert repo.get(Approval, approval.id).status == "pending"
    assert repo.approval_decision_metadata(approval.id)["consumed_at"] is None
    assert not any(event.kind == "approval.authorization_consumed" for event in repo.events())


def test_binding_requires_user_message_in_same_conversation_and_safe_operation(repo):
    approval = make_approval(repo)
    other = repo.receive_message("other", "\u597d")[0]
    ambiguous = repo.receive_message("default", "Maybe")[0]
    with pytest.raises(ValueError, match="another conversation"):
        bind(repo, approval, message_id=other.id)
    with pytest.raises(ValueError, match="explicit user confirmation"):
        bind(repo, approval, message_id=ambiguous.id)
    for tool, tiers in [("run_command", ()), ("read_file", ("send",))]:
        with pytest.raises(ValueError, match="direct user decision"):
            bind(repo, make_approval(repo, tool=tool, action_tiers=tiers))


def test_authorization_audit_failure_rolls_back_consumption(repo):
    approval = make_approval(repo)
    bind(repo, approval)
    before = repo.events()
    with repo.connection:
        repo.connection.execute(
            "CREATE TEMP TRIGGER fail_audit BEFORE INSERT ON events"
            " WHEN NEW.kind = 'approval.authorization_consumed'"
            " BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected audit failure"):
        repo.consume_approval_authorization(approval.id, "approved")
    assert not repo.connection.in_transaction
    assert repo.events() == before
    assert repo.get(Approval, approval.id).status == "pending"
    metadata = repo.approval_decision_metadata(approval.id)
    assert metadata["decided_by"] is metadata["consumed_at"] is None
    with repo.connection:
        repo.connection.execute("DROP TRIGGER fail_audit")
    assert repo.consume_approval_authorization(approval.id, "approved").status == "approved"
