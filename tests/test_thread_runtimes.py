from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from lavender.model import FakeModelClient
from lavender.server import create_app
from lavender.tasks import Scheduler
from lavender.tasks import runtime_probe


@pytest.fixture
def local_api(tmp_path):
    core = tmp_path / "core"
    folder = tmp_path / "folder"
    core.mkdir()
    folder.mkdir()
    app = create_app(core / "test.db", FakeModelClient([]), workspace=core)
    with patch.object(Scheduler, "start"):
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
            yield app, client, folder


def register_folder(client, folder):
    response = client.post("/folders", json={"root_path": str(folder)})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_runtime_probe_endpoint_exposes_only_the_three_supported_choices(local_api, monkeypatch):
    _, client, _ = local_api
    monkeypatch.setattr(runtime_probe, "probe_runtimes", lambda: [
        {"adapter": "pi_rpc", "label": "Pi", "available": True, "version": "1.0", "reason": None},
        {"adapter": "codex_app_server", "label": "Codex", "available": False,
         "version": None, "reason": "CLI not found"},
        {"adapter": "claude_agent_sdk", "label": "Claude", "available": True, "version": "2.0", "reason": None},
    ])
    response = client.get("/thread-runtimes")
    assert response.status_code == 200
    assert [item["adapter"] for item in response.json()["runtimes"]] == [
        "pi_rpc", "codex_app_server", "claude_agent_sdk",
    ]
    assert response.json()["runtimes"][1]["reason"] == "CLI not found"


def test_explicit_unavailable_runtime_is_rejected(local_api, monkeypatch):
    _, client, folder = local_api
    folder_id = register_folder(client, folder)
    monkeypatch.setattr(runtime_probe, "runtime_available", lambda adapter: False)
    response = client.post("/threads", json={
        "folder_id": folder_id, "goal": "inspect", "adapter": "codex_app_server",
    })
    assert response.status_code == 409
    assert "unavailable" in response.json()["detail"]


def test_explicit_runtime_is_persisted_and_omission_defaults_to_pi(local_api, monkeypatch):
    app, client, folder = local_api
    folder_id = register_folder(client, folder)
    monkeypatch.setattr(runtime_probe, "runtime_available", lambda adapter: True)
    codex = client.post("/threads", json={
        "folder_id": folder_id, "goal": "codex thread", "adapter": "codex_app_server",
    })
    assert codex.status_code == 201, codex.text
    assert codex.json()["adapter"] == "codex_app_server"

    monkeypatch.setattr(runtime_probe, "runtime_available", lambda _adapter: pytest.fail("legacy default should not probe"))
    pi = client.post("/threads", json={"folder_id": folder_id, "goal": "legacy Pi thread"})
    assert pi.status_code == 201, pi.text
    assert pi.json()["adapter"] == "pi_rpc"


def test_gemini_thread_creation_is_rejected_unless_explicitly_enabled(local_api, monkeypatch):
    _, client, folder = local_api
    folder_id = register_folder(client, folder)
    monkeypatch.delenv("LAVENDER_ENABLE_GEMINI_THREADS", raising=False)
    rejected = client.post("/threads", json={
        "folder_id": folder_id, "goal": "not visible", "adapter": "gemini_acp",
    })
    assert rejected.status_code == 422

    monkeypatch.setenv("LAVENDER_ENABLE_GEMINI_THREADS", "1")
    enabled = client.post("/threads", json={
        "folder_id": folder_id, "goal": "explicit test switch", "adapter": "gemini_acp",
    })
    assert enabled.status_code == 201, enabled.text
    assert enabled.json()["adapter"] == "gemini_acp"


def test_runtime_probe_reads_local_version_without_launching_cli(monkeypatch, tmp_path):
    executable = tmp_path / "bin" / "codex.exe"
    executable.parent.mkdir()
    executable.write_text("", encoding="utf-8")
    package = tmp_path / "node_modules" / "@openai" / "codex"
    package.mkdir(parents=True)
    (package / "package.json").write_text(
        '{"name":"@openai/codex","version":"0.167.0"}', encoding="utf-8",
    )
    monkeypatch.setattr(runtime_probe.codex_app_server, "executable", lambda: str(executable))
    monkeypatch.setenv("LAVENDER_CODEX_APP_SERVER_ARGV", '["arbitrary.exe"]')
    runtime_probe.clear_probe_cache()
    result = runtime_probe.probe_runtime("codex_app_server")
    assert result["available"] is True
    assert result["version"] == "0.167.0"
    assert result["reason"] is None


def test_runtime_probe_caches_result(monkeypatch):
    runtime_probe.clear_probe_cache()
    calls = []
    monkeypatch.setattr(runtime_probe, "_probe", lambda adapter: calls.append(adapter) or {
        "adapter": adapter, "label": "Pi", "available": True, "version": "1.0", "reason": None,
    })
    assert runtime_probe.probe_runtime("pi_rpc")["available"]
    assert runtime_probe.probe_runtime("pi_rpc")["available"]
    assert calls == ["pi_rpc"]
