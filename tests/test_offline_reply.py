from fastapi.testclient import TestClient

from lavender.models import EventsResponse, PostMessageResponse
from lavender.server import create_app

from conftest import until


def test_message_without_api_key_gets_chinese_reply(tmp_path, monkeypatch):
    # Leave model selection to the server, without using any live configuration.
    monkeypatch.delenv("LAVENDER_MODEL_API_KEY", raising=False)
    monkeypatch.setenv("LAVENDER_ROUTER_WORKSPACE", str(tmp_path / "router"))
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    with TestClient(app) as client:
        user_text = "Hello, Lavender!"
        response = client.post("/messages", json={"content": user_text})
        assert response.status_code == 202
        accepted = PostMessageResponse.model_validate(response.json())
        repo = app.state.repo
        client.portal.call(until, repo, lambda: any(
            event.kind == "turn.finished" for event in repo.events(after=accepted.event_id)
        ))
        events = EventsResponse.model_validate(client.get("/events").json()).events
        received, = (event for event in events if event.kind == "message.received")
        reply, = (event for event in events if event.kind == "reply.created")
        assert received.payload["message"]["content"] == user_text
        assert reply.payload["message_ids"] == [accepted.message.id]
        assert reply.payload["text"] == "收到你的消息了。当前未连接模型，请先配置模型连接。"
