"""Unified Router send gate: idempotent sends, auditable silence and voice examples."""

import pytest

from lavender.model import ChatRequest
from lavender.model.openai_compat import build_messages
from lavender.models import Message


def test_send_gate_merges_worker_sources_once_and_deduplicates(repo):
    first = repo.append_event("chat", "background.completed", {"task_id": "one"}, "untrusted")
    second = repo.append_event("chat", "background.failed", {"task_id": "two"}, "untrusted")

    sent = repo.send_gate("chat", "报告完成；另一个任务遇到阻塞。", source_event_ids=[first.id, second.id])
    repeated = repo.send_gate("chat", "报告完成；另一个任务遇到阻塞。", source_event_ids=[second.id, first.id])

    assert repeated.id == sent.id
    assert sent.kind == "reply.created"
    assert sent.payload["source_event_ids"] == [first.id, second.id]
    assert [e.id for e in repo.events(conversation_id="chat") if e.kind == "reply.created"] == [sent.id]


def test_send_gate_keys_distinct_notifications_sharing_one_source(repo):
    source = repo.append_event("chat", "external.source_item", {"id": "source"}, "untrusted")

    first = repo.send_gate("chat", "First subscribed rule matched.", trust="core",
                           source_event_ids=[source.id], send_key="rule:first")
    second = repo.send_gate("chat", "Second subscribed rule matched.", trust="core",
                            source_event_ids=[source.id], send_key="rule:second")
    replay = repo.send_gate("chat", "First subscribed rule matched.", trust="core",
                            source_event_ids=[source.id], send_key="rule:first")

    assert first.id != second.id and replay.id == first.id
    assert [e.id for e in repo.events(conversation_id="chat") if e.kind == "reply.created"] == [first.id, second.id]


def test_send_gate_silence_is_ledgered_but_not_externalized(repo):
    irrelevant = repo.append_event("chat", "background.completed", {"summary": "routine tick"}, "untrusted")

    suppressed = repo.send_gate("chat", decision="silent", reason="irrelevant", source_event_ids=[irrelevant.id])
    repeated = repo.send_gate("chat", decision="silent", reason="irrelevant", source_event_ids=[irrelevant.id])

    assert suppressed.kind == "reply.suppressed"
    assert repeated.id == suppressed.id
    assert suppressed.payload["source_event_ids"] == [irrelevant.id]
    assert not [e for e in repo.events(conversation_id="chat") if e.kind == "reply.created"]


def test_send_gate_never_silences_user_messages(repo):
    message, _ = repo.receive_message("chat", "Please answer this")

    with pytest.raises(ValueError, match="cannot pass.*silently"):
        repo.send_gate("chat", decision="silent", reason="irrelevant", message_ids=[message.id],
                       send_key="bad-user-silence")

    reply = repo.send_gate("chat", "Here is the answer.", [message.id])
    assert reply.kind == "reply.created"
    assert repo.get(Message, message.id).state == "answered"
    assert repo.get(Message, message.id).covered_by == reply.id


def test_router_system_prompt_contains_single_source_voice_examples():
    request = ChatRequest(phase="act", conversation_id="chat", messages=[])
    system = "\n".join(message["content"] for message in build_messages(request) if message["role"] == "system")
    assert "a personal agent texting a friend" in system
    assert "Be brief, lead with the useful conclusion" in system
    assert "Bad:" in system and "Good:" in system
