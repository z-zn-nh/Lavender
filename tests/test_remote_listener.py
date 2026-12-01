import os

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest
import uvicorn

from lavender import server
from lavender.remote_listener import HOST_ENV, OPT_IN_ENV, TOKEN_ENV, RequireBearer, listener_config


TOKEN = "a" * 48


@pytest.mark.parametrize("host", [None, "127.0.0.1", "127.0.0.3", "localhost", "::1"])
def test_loopback_needs_no_remote_auth(host):
    assert listener_config({} if host is None else {HOST_ENV: host})[1] is None


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.5", "localhost.example"])
@pytest.mark.parametrize("opt_in, token", [("0", TOKEN), ("1", ""), ("1", "insecure")])
def test_main_refuses_unprotected_remote_listener(monkeypatch, host, opt_in, token):
    monkeypatch.setenv(HOST_ENV, host)
    monkeypatch.setenv(OPT_IN_ENV, opt_in)
    monkeypatch.setenv(TOKEN_ENV, token)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: pytest.fail("must not bind"))
    with pytest.raises(SystemExit, match=TOKEN_ENV):
        server.main()


def test_main_requires_bearer_for_http_and_websocket(monkeypatch):
    app = FastAPI()

    @app.get("/")
    async def get():
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.send_text("ok")
        await socket.close()

    monkeypatch.setattr(server, "app", app)
    monkeypatch.setenv(HOST_ENV, "0.0.0.0")
    monkeypatch.setenv(OPT_IN_ENV, "1")
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    seen = []

    def run(application, **options):
        seen.append(application)
        assert isinstance(application, RequireBearer)
        assert options["host"] == "0.0.0.0" and options["proxy_headers"] is False
        assert TOKEN_ENV not in os.environ
        with TestClient(application) as client:
            auth = {"Authorization": f"Bearer {TOKEN}"}
            assert client.get("/").status_code == 401
            assert client.get("/", headers={"Authorization": "Bearer wrong"}).status_code == 401
            assert client.get("/", headers=[*auth.items(), *auth.items()]).status_code == 401
            assert client.get("/", headers=auth).json() == {"ok": True}
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/ws?token=" + TOKEN):
                    pytest.fail("query credentials must be rejected")
            with client.websocket_connect("/ws", headers=auth) as connection:
                assert connection.receive_text() == "ok"

    monkeypatch.setattr(uvicorn, "run", run)
    server.main()
    assert len(seen) == 1
