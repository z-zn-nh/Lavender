from fastapi.testclient import TestClient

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
