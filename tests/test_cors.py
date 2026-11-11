from fastapi.testclient import TestClient

from lavender.server import create_app


def preflight(client: TestClient, origin: str):
    return client.options("/messages", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })


def test_cors_preflight_allows_tauri_origins(tmp_path, monkeypatch):
    monkeypatch.delenv("LAVENDER_CORS_ORIGINS", raising=False)
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    with TestClient(app) as client:
        for origin in (
            "http://localhost:1420",
            "http://tauri.localhost",
            "https://tauri.localhost",
            "tauri://localhost",
        ):
            response = preflight(client, origin)
            assert response.status_code == 200
            assert response.headers["access-control-allow-origin"] == origin
        denied = preflight(client, "http://example.test")
        assert denied.status_code == 400
        assert "access-control-allow-origin" not in denied.headers


def test_cors_origins_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("LAVENDER_CORS_ORIGINS", "http://example.test:1234, http://other.test")
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    with TestClient(app) as client:
        allowed = preflight(client, "http://other.test")
        assert allowed.headers["access-control-allow-origin"] == "http://other.test"
        default = preflight(client, "http://localhost:1420")
        assert "access-control-allow-origin" not in default.headers


def test_websocket_rejects_foreign_origin(tmp_path, monkeypatch):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.delenv("LAVENDER_CORS_ORIGINS", raising=False)
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as info:
            with client.websocket_connect("/ws", headers={"Origin": "http://evil.test"}) as ws:
                ws.receive_json()
        assert info.value.code == 1008
        client.post("/messages", json={"content": "hi"})
        with client.websocket_connect("/ws", headers={"Origin": "tauri://localhost"}) as ws:
            assert ws.receive_json()["type"] == "event"

