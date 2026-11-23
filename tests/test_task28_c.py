"""TASK-28 C: automations — time/event triggers, remind/router_work, legacy list."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from lavender.automations import (
    automation_trigger_key, build_automation, derive_action_kind, derive_trigger_kind, fire_due,
    validate_action, validate_event_trigger,
)
from lavender.model import FakeModelClient
from lavender.models import Automation, Brief, Run, Task
from lavender.models.common import utcnow
from lavender.server import create_app
from lavender.tasks import Scheduler


def _automation(**changes) -> Automation:
    base = {
        "name": "写日报提醒",
        "trigger_kind": "time",
        "trigger": {"kind": "interval", "seconds": 3600},
        "action_kind": "remind",
        "action": {"text": "别忘了写日报"},
    }
    return Automation(**{**base, **changes})


def _close_background(app, client):
    """Stop the lifespan workers so a test can inspect the DB deterministically."""
    client.portal.call(app.state.router.close)
    client.portal.call(app.state.scheduler.close)
    client.portal.call(app.state.dreamer.close)


# -- migration & repository -------------------------------------------------- #

def test_automations_table_and_repository_roundtrip(repo):
    columns = {row[1] for row in repo.connection.execute("PRAGMA table_info(automations)")}
    assert columns == {"id", "name", "created_at", "enabled", "trigger_kind", "trigger",
                       "action_kind", "action", "output_kind", "next_fire_at",
                       "last_fired_at", "archived_at"}
    automation = repo.add_automation(_automation(next_fire_at=utcnow()))
    assert repo.get_automation(automation.id) == automation
    assert [item.id for item in repo.automations()] == [automation.id]
    saved = repo.save_automation(Automation.model_validate(
        {**automation.model_dump(), "name": "改名", "enabled": False}))
    loaded = repo.get_automation(automation.id)
    assert loaded.name == "改名" and loaded.enabled is False
    assert loaded.trigger == {"kind": "interval", "seconds": 3600}
    assert loaded.action == {"text": "别忘了写日报"}
    assert saved.output_kind == "line" and loaded.archived_at is None
    with pytest.raises(KeyError):
        repo.get_automation("nope")


# -- pure helpers ------------------------------------------------------------- #

def test_derive_and_validate_helpers():
    assert derive_trigger_kind({"kind": "daily", "time": "09:00", "timezone": "UTC"}) == "time"
    assert derive_trigger_kind({"source": "rss", "include": ["发布"]}) == "event"
    with pytest.raises(ValueError):
        derive_trigger_kind({"what": "?"})
    assert derive_action_kind({"prompt": "盯一下这个"}) == "router_work"
    assert derive_action_kind({"text": "喝口水"}) == "remind"
    with pytest.raises(ValueError):
        derive_action_kind({})
    validate_event_trigger({"source": "rss", "include": ["a"], "exclude": [], "from": ["bob"]})
    for bad in ({}, {"source": "  "}, {"source": "rss", "include": "a"},
                {"source": "rss", "from": [1]}):
        with pytest.raises(ValueError):
            validate_event_trigger(bad)
    with pytest.raises(ValueError):
        validate_action("remind", {"text": "  "})
    with pytest.raises(ValueError):
        validate_action("router_work", {"prompt": ""})
    with pytest.raises(ValidationError):
        build_automation("坏", {"kind": "daily", "time": "25:00", "timezone": "UTC"},
                         {"text": "x"})
    with pytest.raises(ValueError):
        build_automation("  ", {"kind": "interval", "seconds": 60}, {"text": "x"})


# -- fire_due ----------------------------------------------------------------- #

def test_fire_due_remind_writes_router_line(repo):
    now = utcnow()
    automation = repo.add_automation(_automation(next_fire_at=now - timedelta(seconds=5)))
    assert fire_due(repo, now) == [automation.id]
    replies = [event for event in repo.events(conversation_id="default")
               if event.kind == "reply.created"]
    assert len(replies) == 1
    assert replies[0].trust == "core"
    assert "写日报提醒" in replies[0].payload["text"]
    assert "别忘了写日报" in replies[0].payload["text"]
    updated = repo.get_automation(automation.id)
    assert updated.last_fired_at == now
    assert updated.next_fire_at == now + timedelta(seconds=3600)
    assert updated.enabled is True
    # Not due again right away.
    assert fire_due(repo, now) == []


def test_fire_due_once_spent_disables(repo):
    now = utcnow()
    automation = repo.add_automation(_automation(
        trigger={"kind": "once", "at": (now - timedelta(minutes=1)).isoformat()},
        next_fire_at=now - timedelta(minutes=1)))
    assert fire_due(repo, now) == [automation.id]
    updated = repo.get_automation(automation.id)
    assert updated.last_fired_at == now
    assert updated.next_fire_at is None and updated.enabled is False
    # A spent one-off never fires again, even long after.
    assert fire_due(repo, now + timedelta(days=30)) == []
    assert len([event for event in repo.events() if event.kind == "reply.created"]) == 1


def test_fire_due_skips_disabled_archived_event_and_future(repo):
    now = utcnow()
    due = now - timedelta(seconds=1)
    repo.add_automation(_automation(enabled=False, next_fire_at=due))
    repo.add_automation(_automation(next_fire_at=due, archived_at=now))
    repo.add_automation(_automation(trigger_kind="event",
                                    trigger={"source": "rss", "include": ["发布"]},
                                    next_fire_at=due))
    repo.add_automation(_automation(next_fire_at=now + timedelta(hours=1)))
    assert fire_due(repo, now) == []
    assert repo.events() == []


def test_fire_due_router_work_queues_once_without_creating_task(repo):
    now = utcnow()
    message, _ = repo.receive_message("chat", "汇总今天的 GitHub 动态，只读总结")
    automation = repo.add_automation(_automation(
        action_kind="router_work",
        action={"prompt": "汇总今天的 GitHub 动态", "conversation_id": "chat",
                "source_message_ids": [message.id]},
        next_fire_at=now - timedelta(seconds=1)), user_configured=True)
    assert fire_due(repo, now) == [automation.id]
    tasks = repo.list(Task)
    assert tasks == []
    queued = [event for event in repo.events(conversation_id="chat")
              if event.kind == "automation.queued"]
    assert len(queued) == 1
    assert queued[0].payload["trigger_key"] == automation_trigger_key(
        automation, due_at=automation.next_fire_at)
    assert queued[0].trust == "core"
    next_fire = repo.get_automation(automation.id).next_fire_at
    assert next_fire is not None
    assert not repo.list(Run)
    assert fire_due(repo, now) == []

    # Replaying the same due occurrence is idempotent even if a caller retries it.
    assert not repo.fire_time_automation(automation, now, next_fire)
    assert len([event for event in repo.events(conversation_id="chat")
                if event.kind == "automation.queued"]) == 1


def test_scheduler_tick_fires_due_automation(repo, tmp_path):
    now = utcnow()
    automation = repo.add_automation(_automation(next_fire_at=now - timedelta(seconds=5)))
    scheduler = Scheduler(repo, tmp_path)
    fired_at = now + timedelta(seconds=10)
    scheduler.tick(now=fired_at)
    updated = repo.get_automation(automation.id)
    assert updated.last_fired_at == fired_at
    replies = [event for event in repo.events() if event.kind == "reply.created"]
    assert len(replies) == 1


# -- API ---------------------------------------------------------------------- #

def _app(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    return app


def test_automations_api_create_list_patch_archive(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001)) as client:
        _close_background(app, client)

        created = client.post("/automations", json={
            "name": "晨报",
            "trigger": {"kind": "interval", "seconds": 600},
            "action": {"text": "看一眼晨报"},
        })
        assert created.status_code == 201
        body = created.json()
        automation_id = body["id"]
        assert body["trigger_kind"] == "time" and body["action_kind"] == "remind"
        assert body["output_kind"] == "line" and body["enabled"] is True
        assert body["next_fire_at"] is not None

        source = client.post("/messages", json={
            "conversation_id": "chat", "content": "关注 RSS 发布，只读摘要",
        }).json()["message"]
        missing_source = client.post("/automations", json={
            "name": "RSS 缺来源", "trigger": {"source": "rss", "include": ["发布"]},
            "action": {"prompt": "总结一下这条 RSS", "conversation_id": "chat"},
        })
        assert missing_source.status_code == 422
        event_rule = client.post("/automations", json={
            "name": "RSS 关键词",
            "trigger": {"source": "rss", "include": ["发布"], "exclude": ["广告"],
                        "from": ["bob"]},
            "action": {"prompt": "总结一下这条 RSS", "conversation_id": "chat",
                       "source_message_ids": [source["id"]]},
            "output": "result",
        })
        assert event_rule.status_code == 201
        body = event_rule.json()
        assert body["trigger_kind"] == "event" and body["action_kind"] == "router_work"
        assert body["output_kind"] == "result" and body["next_fire_at"] is None
        event_rule_id = body["id"]
        event_rule_item = next(item for item in client.get("/automations").json()["automations"]
                               if item["id"] == event_rule_id)
        assert event_rule_item["source_status"] == "verified" and event_rule_item["blocked_reason"] is None
        paused_rule = client.patch(f"/automations/{event_rule_id}", json={"enabled": False})
        assert paused_rule.status_code == 200
        paused_item = next(item for item in client.get("/automations").json()["automations"]
                           if item["id"] == event_rule_id)
        assert paused_item["source_status"] == "verified" and paused_item["blocked_reason"] is None
        missing_patch = client.patch(f"/automations/{event_rule_id}", json={
            "action": {"prompt": "no verified anchor", "conversation_id": "chat"},
        })
        assert missing_patch.status_code == 422
        listed = client.get("/automations").json()["automations"]
        ids = [item["id"] for item in listed]
        assert automation_id in ids and event_rule.json()["id"] in ids
        assert all(item["legacy"] is False for item in listed)

        # PATCH: rename, disable, and swap the trigger (re-arms next_fire_at).
        patched = client.patch(f"/automations/{automation_id}", json={
            "name": "晚报", "enabled": False,
            "trigger": {"kind": "daily", "time": "18:00", "timezone": "Asia/Shanghai"},
        })
        assert patched.status_code == 200
        body = patched.json()
        assert body["name"] == "晚报" and body["enabled"] is False
        assert body["trigger"]["kind"] == "daily" and body["next_fire_at"] is None
        re_enabled = client.patch(f"/automations/{automation_id}", json={"enabled": True})
        assert re_enabled.json()["enabled"] is True
        assert re_enabled.json()["next_fire_at"] is not None
        patched_action = client.patch(f"/automations/{automation_id}",
                                      json={"action": {"prompt": "帮我写晚报",
                                                        "source_message_ids": [client.post("/messages", json={
                                                            "conversation_id": "default", "content": "请总结晚报"
                                                        }).json()["message"]["id"]]}, "output": "result"})
        assert patched_action.json()["action_kind"] == "router_work"
        assert patched_action.json()["output_kind"] == "result"

        # Validation and lookup failures.
        assert client.patch(f"/automations/{automation_id}",
                            json={"trigger": {"nope": True}}).status_code == 422
        assert client.patch(f"/automations/{automation_id}",
                            json={"action": {"text": " "}}).status_code == 422
        assert client.patch("/automations/nope", json={"name": "x"}).status_code == 404
        assert client.post("/automations", json={
            "name": "坏", "trigger": {"kind": "???"},
            "action": {"text": "x"}}).status_code == 422
        assert client.post("/automations", json={
            "name": "空", "trigger": {"kind": "interval", "seconds": 60},
            "action": {"text": " "}}).status_code == 422

        # Archive: hidden from the default list, kept (never deleted).
        archived = client.post(f"/automations/{automation_id}/archive")
        assert archived.status_code == 200
        assert archived.json()["archived_at"] is not None
        remaining = client.get("/automations").json()["automations"]
        assert automation_id not in [item["id"] for item in remaining]
        gone = client.get("/automations?archived=1").json()["automations"]
        assert [item["id"] for item in gone] == [automation_id]
        assert gone[0]["archived_at"] is not None
        assert client.post("/automations/nope/archive").status_code == 404



def test_blocked_legacy_rule_exposes_reason_and_local_reanchor_path(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1",
                     client=("127.0.0.1", 50321)) as client:
        _close_background(app, client)
        repo = app.state.repo
        now = utcnow()
        rule = client.portal.call(lambda: repo.add_automation(_automation(
            action_kind="router_work", action={"prompt": "summarize", "conversation_id": "chat"},
            next_fire_at=now - timedelta(seconds=1))))
        from lavender.automations import fire_due
        assert client.portal.call(lambda: fire_due(repo, now)) == []
        blocked = client.get("/automations").json()["automations"]
        item = next(item for item in blocked if item["id"] == rule.id)
        assert item["source_status"] == "blocked"
        assert "缺少可验证的用户设定" in item["blocked_reason"]
        assert item["reanchor_message_id"] is None
        assert client.post(f"/automations/{rule.id}/reanchor").status_code == 422

        response = client.post("/messages", json={
            "conversation_id": "chat", "content": "请留意这个自动化事项，严格只读",
        })
        message_id = response.json()["message"]["id"]
        assert client.post(f"/automations/{rule.id}/reanchor", json={
            "source_message_id": message_id,
        }).status_code == 200
        refreshed = client.get("/automations").json()["automations"]
        item = next(item for item in refreshed if item["id"] == rule.id)
        assert item["source_status"] == "verified" and item["blocked_reason"] is None
        assert item["action"]["source_message_ids"] == [message_id]
        assert item["reanchor_message_id"] is None

        converted = client.patch(f"/automations/{rule.id}", json={
            "action": {"text": "提醒我检查自动化事项", "conversation_id": "chat"},
        })
        assert converted.status_code == 200 and converted.json()["action_kind"] == "remind"
        rows = client.get("/automations").json()["automations"]
        item = next(item for item in rows if item["id"] == rule.id)
        assert item["source_status"] == "not_required"




def test_automation_write_endpoints_require_local_user_and_host_origin(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50321)) as client:
        _close_background(app, client)
        repo = app.state.repo
        anchor_id = client.portal.call(lambda: repo.receive_message("chat", "real anchor"))[0].id
        rule = client.portal.call(lambda: repo.add_automation(_automation(
            action_kind="router_work", action={"prompt": "summarize", "conversation_id": "chat",
                                                   "source_message_ids": [anchor_id]},
        )))
        payload = {"name": "local reminder", "trigger": {"kind": "interval", "seconds": 60},
                   "action": {"text": "notice"}}
        unsafe = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.9", 50322))
        bad_host = TestClient(app, base_url="http://evil.example", client=("127.0.0.1", 50323))
        bad_origin = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50324),
                                headers={"Origin": "https://evil.example"})
        remote = (unsafe, bad_host, bad_origin)
        try:
            for remote_client in remote:
                assert remote_client.post("/automations", json=payload).status_code == 403
                assert remote_client.patch(f"/automations/{rule.id}", json={"name": "tampered"}).status_code == 403
                assert remote_client.post(f"/automations/{rule.id}/archive").status_code == 403
                assert remote_client.post(f"/automations/{rule.id}/reanchor", json={
                    "source_message_id": anchor_id,
                }).status_code == 403
        finally:
            for remote_client in remote:
                remote_client.close()


def test_reanchor_is_bound_to_confirmed_message_and_does_not_replay_old_due_time(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50331)) as client:
        _close_background(app, client)
        repo = app.state.repo
        now = utcnow()
        rule = client.portal.call(lambda: repo.add_automation(_automation(
            action_kind="router_work", action={"prompt": "summarize", "conversation_id": "chat"},
            next_fire_at=now - timedelta(seconds=1))))
        from lavender.automations import fire_due
        assert client.portal.call(lambda: fire_due(repo, now)) == []
        first = client.post("/messages", json={"conversation_id": "chat", "content": "confirmed setting A"})
        first_id = first.json()["message"]["id"]
        assert client.post("/messages", json={"conversation_id": "chat", "content": "later unrelated note"}).status_code == 202
        assert client.post(f"/automations/{rule.id}/reanchor", json={"source_message_id": first_id}).status_code == 200
        repaired = client.portal.call(lambda: repo.get_automation(rule.id))
        due = repaired.next_fire_at
        assert due == rule.next_fire_at
        assert due is not None and client.portal.call(lambda: fire_due(repo, due)) == [rule.id]
        assert client.portal.call(lambda: repo.automation_work("chat")) is not None
        assert client.post(f"/automations/{rule.id}/reanchor", json={"source_message_id": first_id}).status_code == 200
        again = client.portal.call(lambda: repo.get_automation(rule.id))
        assert again.next_fire_at is not None and again.next_fire_at > due
        assert client.portal.call(lambda: fire_due(repo, again.next_fire_at)) == [rule.id]
        work = client.portal.call(lambda: repo.automation_work("chat"))
        assert work is not None
        queued_keys = client.portal.call(lambda: [
            event.payload["trigger_key"] for event in repo.events(conversation_id="chat")
            if event.kind == "automation.queued"
        ])
        assert len(queued_keys) == 2 and len(set(queued_keys)) == 2

        archived = again.model_copy(update={"archived_at": now})
        client.portal.call(lambda: repo.save_automation(archived, user_configured=True))
        response = client.post(f"/automations/{rule.id}/reanchor", json={"source_message_id": first_id})
        assert response.status_code == 409
        assert client.portal.call(lambda: repo.get_automation(rule.id)).archived_at is not None



def test_automations_api_lists_legacy_schedules_read_only(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001)) as client:
        _close_background(app, client)
        assert client.get("/automations").json()["automations"] == []

        task = client.post("/tasks", json={
            "goal": "订阅小时报",
            "schedule": {"kind": "interval", "seconds": 900},
        }).json()["task"]
        listed = client.get("/automations").json()["automations"]
        assert len(listed) == 1
        legacy = listed[0]
        assert legacy["legacy"] is True and legacy["id"] == task["id"]
        assert legacy["name"] == "订阅小时报"
        assert legacy["trigger_kind"] == "time"
        assert legacy["trigger"] == {"kind": "interval", "seconds": 900}
        assert legacy["enabled"] is True and legacy["next_fire_at"] is not None
        # Read-only: the mutation endpoints only know real automations.
        assert client.patch(f"/automations/{task['id']}", json={"name": "x"}).status_code == 404
        assert client.post(f"/automations/{task['id']}/archive").status_code == 404
        # Legacy entries stay out of the archived view.
        assert client.get("/automations?archived=1").json()["automations"] == []
        # Cancelled legacy Tasks drop out of GET /automations.
        client.portal.call(lambda: app.state.repo.update_task(task["id"], status="cancelled"))
        assert client.get("/automations").json()["automations"] == []


def test_automation_api_roundtrip_fires_via_scheduler_tick(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001)) as client:
        _close_background(app, client)
        repo = app.state.repo
        created = client.post("/automations", json={
            "name": "到点提醒", "trigger": {"kind": "interval", "seconds": 3600},
            "action": {"text": "站起来活动一下"},
        }).json()
        automation = client.portal.call(lambda: repo.get_automation(created["id"]))
        past = utcnow() - timedelta(seconds=1)
        client.portal.call(lambda: repo.save_automation(Automation.model_validate(
            {**automation.model_dump(), "next_fire_at": past})))
        assert client.portal.call(lambda: fire_due(repo, utcnow())) == [created["id"]]
        replies = [event for event in client.portal.call(lambda: repo.events())
                   if event.kind == "reply.created"]
        assert len(replies) == 1 and "站起来活动一下" in replies[0].payload["text"]
