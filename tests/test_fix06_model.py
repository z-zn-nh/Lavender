"""Regressions for review 06b; all HTTP responses are simulated."""

import http.client
import io
import json
import traceback
import urllib.error

import pytest

from lavender.model import ChatRequest
from lavender.model import openai_compat as compat
from lavender.models import Event


def wire(*chunks, done=True):
    result = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
    return result + (b"data: [DONE]\n\n" if done else b"")


def chunk(content=None, calls=None, finish=None):
    delta = {}
    if content is not None:
        delta["content"] = content
    if calls is not None:
        delta["tool_calls"] = calls
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


GOOD = wire(chunk(content="complete", finish="stop"))


@pytest.mark.parametrize("phase", ["act", "summarize"])
@pytest.mark.parametrize("ending", ["eof", "done_only", "finish_only", "length", "content_filter"])
async def test_06b_1_incomplete_stream_is_discarded_and_retried(monkeypatch, phase, ending):
    partial = chunk(content="partial", calls=[{"index": 0, "function": {
        "name": "dangerous", "arguments": "{}"}}] if phase == "act" else None,
        finish=("tool_calls" if phase == "act" else "stop") if ending == "finish_only"
        else ending if ending in {"length", "content_filter"} else None)
    responses = [wire(partial, done=ending not in {"eof", "finish_only"}), GOOD]
    attempts = []

    def urlopen(*args, **kwargs):
        attempts.append(True)
        return io.BytesIO(responses.pop(0))

    monkeypatch.setattr(compat.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(compat.time, "sleep", lambda _: None)
    response = await compat.OpenAICompatClient("https://example.test", "key", "model", retries=1).chat(
        ChatRequest(phase=phase, conversation_id="chat", messages=[]))
    assert response.text == "complete"
    assert response.tool_calls == []
    assert len(attempts) == 2


@pytest.mark.parametrize("source", ["http", "sse", "connection", "arguments", "classification"])
async def test_06b_2_errors_never_expose_api_key(monkeypatch, caplog, repo, source):
    secret = "sk-test-do-not-log-123456"
    body = "raw-gateway-body " + secret

    def urlopen(request, **kwargs):
        if source == "http":
            raise urllib.error.HTTPError(request.full_url, 503, body, {}, io.BytesIO(body.encode()))
        if source == "connection":
            raise urllib.error.URLError(body)
        if source == "sse":
            return io.BytesIO(wire({"error": {"message": body}}))
        if source == "classification":
            name, args = compat.CLASSIFY_TOOL, json.dumps({"classifications": [
                {"message_id": "m", "kind": secret}]})
        else:
            name, args = secret, "{invalid"
        return io.BytesIO(wire(chunk(calls=[{"index": 0, "function": {
            "name": name, "arguments": args}}], finish="tool_calls")))

    monkeypatch.setattr(compat.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(compat.time, "sleep", lambda _: None)
    client = compat.OpenAICompatClient("https://example.test", secret, "model", retries=1)
    with pytest.raises(compat.ModelError) as caught:
        await client.chat(ChatRequest(phase="classify" if source == "classification" else "act",
                                      conversation_id="chat", messages=[]))
    repo.append_event("chat", "epoch.failed", {"reason": str(caught.value)})
    exposed = str(caught.value) + caplog.text + "".join(traceback.format_exception(caught.value))
    exposed += json.dumps([e.payload for e in repo.events()])
    assert secret not in exposed
    # TASK-11 keeps a short redacted provider message for HTTP/SSE errors.
    if source in {"http", "sse"}:
        assert "[REDACTED]" in exposed
    else:
        assert "raw-gateway-body" not in exposed


@pytest.mark.parametrize("failure", [501, 507, "incomplete_read"])
async def test_06b_3_all_5xx_and_interrupted_reads_retry(monkeypatch, failure):
    attempts = []

    class Interrupted(io.BytesIO):
        def __iter__(self):
            yield b'data: {"choices": [{"delta": {"content": "partial"}}]}\n'
            raise http.client.IncompleteRead(b"partial", 10)

    def urlopen(request, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            if failure == "incomplete_read":
                return Interrupted()
            raise urllib.error.HTTPError(request.full_url, failure, "failure", {}, io.BytesIO())
        return io.BytesIO(GOOD)

    monkeypatch.setattr(compat.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(compat.time, "sleep", lambda _: None)
    response = await compat.OpenAICompatClient("https://example.test", "key", "model", retries=1).chat(
        ChatRequest(phase="summarize", conversation_id="chat", messages=[]))
    assert response.text == "complete"
    assert len(attempts) == 2


def test_06b_4_classification_exposes_original_correction():
    request = ChatRequest(phase="classify", conversation_id="chat", messages=[])
    tools, _ = compat.build_tools(request)
    fields = tools[0]["function"]["parameters"]["properties"]["classifications"]["items"]["properties"]
    assert fields["forward_message_id"]["type"] == "string"
    assert "original" in fields["forward_message_id"]["description"].lower()
    assert "forward_message_id" in compat.build_messages(request)[0]["content"]
    result = compat.to_response(request, {"text": "", "usage": {}, "calls": [{
        "name": compat.CLASSIFY_TOOL, "arguments": json.dumps({"classifications": [{
            "message_id": "answer", "kind": "correction", "target_handle_id": "second",
            "forward_message_id": "original"}]})}]})
    assert result.classifications[0].forward_message_id == "original"


@pytest.mark.parametrize("kind", ["message.received", "reply.created", "tool.completed"])
def test_06b_5_every_event_obeys_total_text_limit(kind):
    text = "长" * 100000
    event = Event(id=123, conversation_id="chat", kind=kind, trust="untrusted",
                  payload={"message": {"content": text}, "text": text, "result": text})
    rendered = compat.render_event(event)
    assert len(rendered) <= compat.EVENT_TEXT_LIMIT
    assert rendered.startswith("#123 ")
    assert "[untrusted]" in rendered
    assert "more chars]" in rendered
