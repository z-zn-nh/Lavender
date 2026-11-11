"""TASK-21: the editable SOUL persona and approval-gated persona edits."""

from __future__ import annotations

from fastapi.testclient import TestClient
import pytest
import time

from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer, DreamError, writable
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.model.openai_compat import SYSTEM, build_messages
from lavender.models import Approval, Message
from lavender.persona import (
    EDIT_TOOL, SOUL_LIMIT, SoulStore, default_soul, persona_tools,
)
from lavender.router import Router
from lavender.server import create_app

from conftest import classify


def call(name, arguments=None):
    return ChatResponse(tool_calls=[ToolCall(name=name, arguments=arguments or {})])


def build(repo, tmp_path, script=()):
    memory = MemoryStore(tmp_path / "memory")
    memory.ensure()
    router = Router(repo, FakeModelClient(list(script)), persona_tools(), tmp_path, memory=memory)
    return router, memory


# --- SOUL.md lifecycle -------------------------------------------------------

def test_default_is_copied_only_when_missing(tmp_path):
    store = SoulStore(tmp_path / "memory")
    assert store.read()[1] == "default"
    store.ensure()
    assert store.path.read_text(encoding="utf-8") == default_soul()
    assert store.read()[1] == "file"

    store.path.write_text("自定义性格\n", encoding="utf-8")
    store.ensure()
    assert store.path.read_text(encoding="utf-8") == "自定义性格\n"


def test_empty_or_unreadable_soul_falls_back_to_default(tmp_path):
    store = SoulStore(tmp_path / "memory")
    store.ensure()
    store.path.write_text("   \n", encoding="utf-8")
    content, source = store.read()
    assert source == "default"
    assert content.strip() == default_soul().strip()

    # A directory where the file belongs is unreadable and must not crash.
    store.path.unlink()
    store.path.mkdir()
    assert store.read()[1] == "default"
    assert store.text().strip() == default_soul().strip()


def test_over_length_soul_is_clipped_with_a_warning(tmp_path, caplog):
    store = SoulStore(tmp_path / "memory")
    store.ensure()
    store.path.write_text("x" * (SOUL_LIMIT + 50), encoding="utf-8")
    with caplog.at_level("WARNING"):
        content = store.text()
    assert len(content) == SOUL_LIMIT
    assert "clipping" in caplog.text


# --- the system prompt -------------------------------------------------------

async def test_system_prompt_puts_the_persona_before_the_mechanical_rules(repo, tmp_path):
    router, _ = build(repo, tmp_path, [classify("question"), ChatResponse(text="好。")])
    repo.receive_message("chat", "你是谁？")
    await router.run_turn("chat")
    request = router.model.requests[0]
    system = build_messages(request)[0]["content"]
    persona = default_soul().strip()
    assert persona in system
    assert SYSTEM in system
    assert system.index(persona) < system.index(SYSTEM)

    # Also when the persona comes straight from the request context.
    request.context["memory"]["soul"] = "PERSONA-X"
    direct = build_messages(request)[0]["content"]
    assert direct.startswith("PERSONA-X")
    assert direct.index("PERSONA-X") < direct.index(SYSTEM)


async def test_over_length_persona_is_capped_in_the_prompt(repo, tmp_path):
    router, _ = build(repo, tmp_path, [classify("question"), ChatResponse(text="好。")])
    router.soul.path.write_text("x" * (SOUL_LIMIT + 100), encoding="utf-8")
    repo.receive_message("chat", "在吗")
    await router.run_turn("chat")
    system = build_messages(router.model.requests[0])[0]["content"]
    assert len(system.split("\n\n")[0]) == SOUL_LIMIT


# --- propose_soul_edit -------------------------------------------------------

async def test_propose_records_an_approval_without_writing(repo, tmp_path):
    router, _ = build(repo, tmp_path, [
        classify(),
        call(EDIT_TOOL, {"new_content": "新的性格\n第二行", "reason": "更简洁"}),
    ])
    before = router.soul.raw()
    message, _ = repo.receive_message("chat", "把你的性格改简洁点")
    await router.run_turn("chat")

    approval, = repo.list(Approval)
    assert approval.tool_name == EDIT_TOOL
    assert approval.status == "pending"
    assert approval.action_tiers == []
    assert approval.message_ids == [message.id]
    assert approval.arguments["reason"] == "更简洁"
    assert "新的性格" in approval.arguments["diff"]
    assert router.soul.raw() == before
    assert not router.soul.backups()
    assert repo.get(Message, message.id).state == "waiting_user"


async def test_approving_writes_the_persona_and_keeps_a_backup(repo, tmp_path):
    router, _ = build(repo, tmp_path, [
        classify(),
        call(EDIT_TOOL, {"new_content": "新的性格", "reason": "测试"}),
    ])
    before = router.soul.raw()
    repo.receive_message("chat", "换个性格")
    await router.run_turn("chat")
    approval, = repo.list(Approval)

    decided = repo.decide_approval(approval.id, "approved")
    assert await router.apply_approval(decided) is True
    assert router.soul.raw().strip() == "新的性格"
    backups = router.soul.backups()
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == before
    assert any(event.kind == "persona.updated" for event in repo.events())
    texts = [event.payload["text"] for event in repo.events() if event.kind == "reply.created"]
    assert "改好了" in texts[-1]


async def test_rejecting_never_writes(repo, tmp_path):
    router, _ = build(repo, tmp_path, [
        classify(),
        call(EDIT_TOOL, {"new_content": "新的性格", "reason": "测试"}),
    ])
    before = router.soul.raw()
    repo.receive_message("chat", "换个性格")
    await router.run_turn("chat")
    approval, = repo.list(Approval)

    decided = repo.decide_approval(approval.id, "denied")
    assert await router.apply_approval(decided) is False
    assert router.soul.raw() == before
    assert not router.soul.backups()


async def test_at_most_five_backups_are_kept(repo, tmp_path):
    router, _ = build(repo, tmp_path)
    for index in range(7):
        router.soul.write(f"人格 {index}")
    assert router.soul.raw().strip() == "人格 6"
    assert len(router.soul.backups()) == 5


# --- Dreaming must not touch SOUL.md ----------------------------------------

async def test_dreaming_cannot_write_soul(repo, tmp_path):
    memory = MemoryStore(tmp_path / "memory")
    memory.ensure()
    dreamer = Dreamer(repo, FakeModelClient([]), memory)
    soul = memory.root / "SOUL.md"
    soul.write_text("原始性格\n", encoding="utf-8")

    with pytest.raises(DreamError):
        dreamer._apply({"SOUL.md": "被篡改"}, "dream x")
    assert soul.read_text(encoding="utf-8") == "原始性格\n"
    assert not writable("SOUL.md")
    assert not writable("SOUL.md.bak-20261111")
    assert writable("PROFILE.md") and writable("topics/课程.md")


# --- the read-only endpoint and the server approval flow ---------------------

def test_persona_endpoint_and_approved_edit(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)

        body = client.get("/persona").json()
        assert body["source"] == "file"
        assert body["content"].strip() == default_soul().strip()
        assert body["cap"] == SOUL_LIMIT

        def propose(content):
            return app.state.repo.add(Approval(
                conversation_id="default", tool_name=EDIT_TOOL,
                arguments={"reason": "测试", "diff": "…", "new_content": content},
                action_tiers=[], message_ids=[]))

        approval = client.portal.call(propose, "服务端改的性格")
        response = client.post(f"/conversations/default/approvals/{approval.id}/actions",
                               json={"action": "approve"})
        assert response.status_code == 200
        assert response.json()["status"] == "approved"
        soul_path = tmp_path / "memory" / "SOUL.md"
        assert "服务端改的性格" in soul_path.read_text(encoding="utf-8")
        assert list((tmp_path / "memory").glob("SOUL.md.bak-*"))

        denied = client.portal.call(propose, "不该写进去")
        assert client.post(f"/conversations/default/approvals/{denied.id}/actions",
                           json={"action": "reject"}).status_code == 200
        assert "不该写进去" not in soul_path.read_text(encoding="utf-8")


def test_server_runs_the_whole_propose_then_approve_flow(tmp_path):
    script = [classify(),
              call(EDIT_TOOL, {"new_content": "端到端性格", "reason": "测试"})]
    app = create_app(tmp_path / "core.db", FakeModelClient(script), workspace=tmp_path)
    with TestClient(app) as client:
        client.post("/messages", json={"conversation_id": "default", "content": "改一下性格"})
        approvals = []
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            approvals = client.portal.call(lambda: app.state.repo.list(Approval))
            if approvals:
                break
            time.sleep(0.05)
        assert approvals, "propose_soul_edit did not create an approval"
        approval = approvals[0]
        assert approval.tool_name == EDIT_TOOL and approval.status == "pending"
        soul_path = tmp_path / "memory" / "SOUL.md"
        assert "端到端性格" not in soul_path.read_text(encoding="utf-8")

        response = client.post(f"/conversations/default/approvals/{approval.id}/actions",
                               json={"action": "approve"})
        assert response.status_code == 200
        assert "端到端性格" in soul_path.read_text(encoding="utf-8")
        assert list((tmp_path / "memory").glob("SOUL.md.bak-*"))
