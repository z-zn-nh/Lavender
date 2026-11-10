from fastapi.testclient import TestClient
import pytest

from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.models import Approval, Brief, Task
from lavender.server import create_app


def test_approvals_belong_to_one_task(tmp_path):
    db_path = tmp_path / "core.db"
    repo = Repository(db_path)
    try:
        tasks = []
        for name in ("a", "b"):
            task = repo.add(Task(conversation_id="chat", goal=name, kind="single_step", one_shot=True))
            repo.add(Brief(task_id=task.id, version=1, goal=name))
            tasks.append(task)
        owned = repo.add(Approval(conversation_id="chat", tool_name="send", action_tiers=["send"], task_id=tasks[0].id))
        loose = repo.add(Approval(conversation_id="chat", tool_name="send", action_tiers=["send"]))
    finally:
        repo.close()
    app = create_app(db_path, FakeModelClient([]), [], tmp_path / "workspace")
    with TestClient(app) as client:
        detail_a = client.get(f"/inbox/{tasks[0].id}").json()
        detail_b = client.get(f"/inbox/{tasks[1].id}").json()
        assert [a["id"] for a in detail_a["approvals"]] == [owned.id]
        assert detail_b["approvals"] == []
        assert client.post(f"/inbox/{tasks[1].id}/actions",
                           json={"action": "approve", "approval_id": owned.id}).status_code == 409
        assert client.post(f"/inbox/{tasks[1].id}/actions",
                           json={"action": "approve", "approval_id": loose.id}).status_code == 409
        assert client.post(f"/inbox/{tasks[0].id}/actions",
                           json={"action": "approve", "approval_id": owned.id}).status_code == 200


@pytest.mark.parametrize("action,status", [("approve", "approved"), ("reject", "denied")])
def test_inbox_filters_and_rejects_cross_conversation_approval(tmp_path, action, status):
    db_path = tmp_path / "core.db"
    repo = Repository(db_path)
    try:
        task = repo.add(Task(conversation_id="owner", goal="task"))
        repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
        owned = repo.add(Approval(conversation_id="owner", task_id=task.id,
                                  tool_name="send", action_tiers=["send"]))
        # Seed an inconsistent row to exercise the API's own checks independently
        # of the INSERT trigger. Restore the trigger before starting the server.
        trigger = repo.connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'approvals_owner_insert'").fetchone()[0]
        repo.connection.execute("DROP TRIGGER approvals_owner_insert")
        try:
            foreign = repo.add(Approval(conversation_id="foreign", task_id=task.id,
                                        tool_name="send", action_tiers=["send"]))
        finally:
            repo.connection.execute(trigger)
            repo.connection.commit()
    finally:
        repo.close()
    app = create_app(db_path, FakeModelClient([]), [], tmp_path / "workspace")
    with TestClient(app) as client:
        detail = client.get(f"/inbox/{task.id}")
        assert detail.status_code == 200
        assert [a["id"] for a in detail.json()["approvals"]] == [owned.id]
        refused = client.post(f"/inbox/{task.id}/actions",
                              json={"action": action, "approval_id": foreign.id})
        assert refused.status_code == 409
        assert refused.json()["detail"] == "Approval belongs to another Task"
        assert client.post(f"/inbox/{task.id}/actions",
                           json={"action": action, "approval_id": owned.id}).status_code == 200
        assert client.get(f"/inbox/{task.id}").json()["approvals"] == []
        assert client.get("/inbox").json()["tasks"] == []
        entry, = client.get("/inbox?all=1").json()["tasks"]
        assert entry["needs_user"] is False  # Foreign approval cannot flag this task.
        check = Repository(db_path)
        try:
            assert check.get(Approval, foreign.id).status == "pending"
            assert check.get(Approval, owned.id).status == status
            assert not [e for e in check.events(conversation_id="foreign")
                        if e.kind == "approval.decided"]
        finally:
            check.close()
