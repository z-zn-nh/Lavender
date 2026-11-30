from threading import Event

from fastapi.testclient import TestClient
from starlette.websockets import WebSocket

from lavender.model import ChatResponse, FakeModelClient
from lavender.models import EventsResponse, PostMessageResponse, WebSocketEvent
from lavender.server import _is_loopback, create_app

from conftest import classify


def test_ipv4_mapped_ipv6_loopback():
    assert _is_loopback("::ffff:127.0.0.1")
    assert _is_loopback("::ffff:127.1.2.3")
    assert not _is_loopback("::ffff:192.0.2.1")


def test_http_and_websocket_live_events_and_reconnect(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([
        ChatResponse(text="Hello!"),
        ChatResponse(text="Again!"),
    ]), workspace=tmp_path)
    with TestClient(app) as client:
        with client.websocket_connect("/ws?after=0") as websocket:
            assert websocket.receive_json() == {"type": "replay_complete", "cursor": None, "count": 0}
            response = client.post("/messages", json={"conversation_id": "chat", "content": "Hi"})
            assert response.status_code == 202
            accepted = PostMessageResponse.model_validate(response.json())
            assert accepted.message.state == "open"
            seen = []
            while True:
                pushed = WebSocketEvent.model_validate(websocket.receive_json())
                seen.append(pushed.event)
                if pushed.event.kind == "turn.finished":
                    break
            assert seen[0].id == accepted.event_id
            assert any(e.kind == "reply.created" and e.payload["text"] == "Hello!" for e in seen)
            assert [e.id for e in seen] == sorted({e.id for e in seen})
        cursor = seen[-1].id
        replay = EventsResponse.model_validate(client.get("/events?after=0").json())
        assert replay.events == seen
        assert replay.last_event_id == cursor
        assert client.get(f"/events?after={cursor}").json() == {"events": [], "last_event_id": cursor}
        second = client.post("/messages", json={"conversation_id": "chat", "content": "Again"}).json()
        with client.websocket_connect(f"/ws?after={cursor}") as websocket:
            resumed = []
            while True:
                frame = websocket.receive_json()
                if frame["type"] == "replay_complete":
                    continue
                event = frame["event"]
                resumed.append(event)
                if event["kind"] == "turn.finished":
                    break
            assert resumed[0]["id"] == second["event_id"]
            assert all(event["id"] > cursor for event in resumed)


def test_http_validation_pagination_and_offline_default(tmp_path):
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    with TestClient(app) as client:
        assert client.post("/messages", json={"content": ""}).status_code == 422
        assert client.post("/messages", json={"content": "hello", "trust": "core"}).status_code == 422
        assert client.get("/events?after=-1").status_code == 422
        assert client.get("/events?limit=1001").status_code == 422
        with client.websocket_connect("/ws") as websocket:
            assert websocket.receive_json() == {"type": "replay_complete", "cursor": None, "count": 0}
            assert client.post("/messages", json={"content": "Hello"}).status_code == 202
            while websocket.receive_json()["event"]["kind"] != "turn.finished":
                pass
        whole = client.get("/events").json()
        cursor = 0
        pages = []
        while True:
            page = client.get(f"/events?after={cursor}&limit=2").json()
            if not page["events"]:
                break
            pages.extend(page["events"])
            cursor = page["last_event_id"]
        assert pages == whole["events"]
        assert any(e["kind"] == "reply.created" and "未连接模型" in e["payload"]["text"] for e in pages)
    # Reopening the app keeps the event cursor and ledger.
    with TestClient(create_app(tmp_path / "core.db", workspace=tmp_path)) as client:
        assert client.get("/events").json() == whole


def test_websocket_replay_boundary_across_pages(tmp_path, monkeypatch):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        repo = app.state.repo
        activity = app.state.router.activity.bus

        def seed():
            before = repo.append_event("chat", "test.before", {}).id
            history = [repo.append_event("chat", "test.history", {}).id for _ in range(1001)]
            activity_cursor = activity.publish("test.before", {})["seq"]
            historic_activity = activity.publish("test.history", {})
            return before, history, activity_cursor, historic_activity

        before, history, activity_cursor, historic_activity = client.portal.call(seed)
        live_ids = []
        live_activity = []
        send_json = WebSocket.send_json

        async def send_with_concurrent_write(ws, frame):
            if frame.get("event", {}).get("id") == history[0]:
                live_ids.extend(repo.append_event("chat", "test.live", {}).id for _ in range(2))
                live_activity.append(activity.publish("test.live", {}))
            await send_json(ws, frame)

        monkeypatch.setattr(WebSocket, "send_json", send_with_concurrent_write)
        with client.websocket_connect(f"/ws?after={before}&activity_after={activity_cursor}") as ws:
            assert ws.receive_json() == {"type": "activity", "activity": historic_activity}
            for event_id in history:
                frame = ws.receive_json()
                assert frame["type"] == "event" and frame["event"]["id"] == event_id
            assert ws.receive_json() == {"type": "replay_complete", "cursor": history[-1], "count": len(history)}
            assert len(live_ids) == 2
            for event_id in live_ids:
                frame = ws.receive_json()
                assert frame["type"] == "event" and frame["event"]["id"] == event_id
            assert ws.receive_json() == {"type": "activity", "activity": live_activity[0]}


def test_websocket_activity_published_after_snapshot_is_live_once(tmp_path, monkeypatch):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        repo = app.state.repo
        bus = app.state.router.activity.bus

        def seed():
            history_id = repo.append_event("chat", "test.history", {}).id
            activity_cursor = bus.publish("test.before", {})["seq"]
            history_activity = bus.publish("test.history", {})
            return history_id, activity_cursor, history_activity

        history_id, activity_cursor, history_activity = client.portal.call(seed)
        snapshot = bus.snapshot
        take_snapshot = bus.snapshot_with_cursor
        send_json = WebSocket.send_json
        live = {}
        sent = []
        drained = Event()

        def snapshot_with_racing_publish(after):
            result = take_snapshot(after)
            if not live:
                # Interleave a publish after capturing history but before returning to /ws.
                live["activity"] = bus.publish("test.live", {})
                live["event_id"] = repo.append_event("chat", "test.live", {}).id
            return result

        def observe_live_snapshot(after):
            records = snapshot(after)
            if not records:
                drained.set()
            return records

        async def record_send(ws, frame):
            await send_json(ws, frame)
            sent.append(frame)

        monkeypatch.setattr(bus, "snapshot_with_cursor", snapshot_with_racing_publish)
        monkeypatch.setattr(bus, "snapshot", observe_live_snapshot)
        monkeypatch.setattr(WebSocket, "send_json", record_send)
        with client.websocket_connect(f"/ws?activity_after={activity_cursor}"):
            assert drained.wait(timeout=5), "WebSocket did not drain its live activity"

        assert [frame["type"] for frame in sent] == [
            "activity", "event", "replay_complete", "event", "activity",
        ]
        assert sent[0]["activity"] == history_activity
        assert sent[1]["event"]["id"] == history_id
        assert sent[2] == {"type": "replay_complete", "cursor": history_id, "count": 1}
        assert sent[3]["event"]["id"] == live["event_id"]
        assert sent[4]["activity"] == live["activity"]
