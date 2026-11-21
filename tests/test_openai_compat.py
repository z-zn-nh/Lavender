import io
import json
import urllib.error

import pytest

from lavender.model import ChatRequest, ToolDescription, ToolResult
from lavender.model import openai_compat
from lavender.model.openai_compat import (
    ModelError, OpenAICompatClient, build_messages, build_tools, parse_sse, to_response,
)
from lavender.models import Event, Message


def sse(*chunks):
    lines = [b"data: " + json.dumps(chunk).encode() + b"\n" for chunk in chunks]
    has_tools = any(choice.get("delta", {}).get("tool_calls")
                    for chunk in chunks for choice in chunk.get("choices", []))
    finish = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if has_tools else "stop"}]}
    return lines + [b"data: " + json.dumps(finish).encode() + b"\n", b"data: [DONE]\n"]


def delta(**kwargs):
    return {"choices": [{"index": 0, "delta": kwargs}]}


def message(content="hi", mid="m1"):
    return Message(id=mid, conversation_id="chat", content=content)


def test_parse_sse_folds_text_tool_calls_and_usage():
    folded = parse_sse(sse(
        delta(role="assistant", content="", reasoning_content="think"),
        delta(content="你"), delta(content="好"),
        delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "get_", "arguments": '{"ci'}}]),
        delta(tool_calls=[{"index": 0, "function": {"name": "weather", "arguments": 'ty": "巴黎"}'}}]),
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4,
                                  "prompt_tokens_details": {"cached_tokens": 8}}},
    ))
    assert folded["text"] == "你好"
    assert folded["calls"] == [{"name": "get_weather", "arguments": '{"city": "巴黎"}'}]
    assert folded["usage"]["prompt_tokens"] == 10


def test_parse_sse_raises_on_stream_error():
    with pytest.raises(ModelError):
        parse_sse([b'data: {"error": {"message": "boom"}}\n'])


def test_classify_response_maps_to_classifications():
    request = ChatRequest(phase="classify", conversation_id="chat", messages=[message()])
    tools, choice = build_tools(request)
    assert choice["function"]["name"] == "submit_classifications"
    folded = {"text": "", "usage": {}, "calls": [{"name": "submit_classifications", "arguments": json.dumps(
        {"classifications": [{"message_id": "m1", "kind": "new_work", "target_handle_id": "", "extra": 1}]})}]}
    response = to_response(request, folded)
    assert [(c.message_id, c.kind, c.target_handle_id) for c in response.classifications] == [("m1", "new_work", None)]


def test_classify_without_tool_call_is_an_error():
    request = ChatRequest(phase="classify", conversation_id="chat", messages=[message()])
    with pytest.raises(ModelError):
        to_response(request, {"text": "new_work", "calls": [], "usage": {}})


def test_act_text_tool_calls_and_ask_user():
    request = ChatRequest(phase="act", conversation_id="chat", messages=[message()],
                          tools=[ToolDescription(name="search_archive", description="search")])
    tools, choice = build_tools(request)
    assert choice == "auto"
    assert [t["function"]["name"] for t in tools] == ["search_archive", "ask_user"]

    plain = to_response(request, {"text": " 好的 ", "calls": [], "usage": {"prompt_tokens": 3}})
    assert (plain.text, plain.waiting_user, plain.usage.input_tokens) == ("好的", False, 3)

    called = to_response(request, {"text": "", "usage": {}, "calls": [
        {"name": "search_archive", "arguments": '{"query": "图书馆"}'}]})
    assert [(c.name, c.arguments) for c in called.tool_calls] == [("search_archive", {"query": "图书馆"})]

    asked = to_response(request, {"text": "", "usage": {}, "calls": [
        {"name": "ask_user", "arguments": '{"question": "几点？"}'}]})
    assert (asked.text, asked.waiting_user, asked.tool_calls) == ("几点？", True, [])


def test_invalid_tool_arguments_raise():
    request = ChatRequest(phase="act", conversation_id="chat", messages=[message()])
    with pytest.raises(ModelError):
        to_response(request, {"text": "", "usage": {}, "calls": [{"name": "x", "arguments": "{bad"}]})


def test_messages_carry_memory_events_and_tool_results():
    events = [
        Event(id=1, conversation_id="chat", kind="message.received", trust="user_typed",
              payload={"message": {"content": "记得周三上课"}}),
        Event(id=2, conversation_id="chat", kind="model.usage", trust="untrusted", payload={}),
        Event(id=3, conversation_id="chat", kind="tool.completed", trust="untrusted",
              payload={"result": "x" * 5000}),
    ]
    request = ChatRequest(
        phase="act", conversation_id="chat", messages=[message("现在几点")], events=events,
        tool_results=[ToolResult(name="search_archive", value=[{"snippet": "周三"}])],
        context={"memory": {"profile": "我是学生", "index": "- 课程",
                            "summaries": [{"epoch": 1, "first_event_id": 1, "last_event_id": 9, "summary": "旧摘要"}]}},
    )
    system, user = build_messages(request)
    assert "我是学生" in system["content"]
    assert "旧摘要" in system["content"]
    assert "#1 user: 记得周三上课" in user["content"]
    assert "model.usage" not in user["content"]
    assert "[untrusted]" in user["content"]
    assert "more chars]" in user["content"]
    assert "id=m1" in user["content"]
    assert "周三" in user["content"]


def test_summarize_has_no_tools_and_no_message_list():
    request = ChatRequest(phase="summarize", conversation_id="chat", messages=[])
    assert build_tools(request) == ([], None)
    assert "Messages to handle now" not in build_messages(request)[1]["content"]


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


@pytest.mark.parametrize("api,endpoint", [("chat", "chat/completions"), ("responses", "responses")])
@pytest.mark.parametrize("override,expected", [
    (None, "Lavender/0.1"), ("   ", "Lavender/0.1"), ("FixtureClient/2.0", "FixtureClient/2.0"),
])
async def test_client_sends_user_agent(monkeypatch, api, endpoint, override, expected):
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "k")
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LAVENDER_MODEL_API", api)
    if override is not None:
        monkeypatch.setenv("LAVENDER_MODEL_USER_AGENT", override)

    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        if api == "chat":
            return FakeResponse(b"".join(sse(delta(content="OK"))))
        return FakeResponse(b'data: {"type": "response.completed", "response": {"status": "completed", "output": []}}\n\n')

    monkeypatch.setattr(openai_compat.urllib.request, "urlopen", urlopen)
    client = OpenAICompatClient.from_env(required=True)
    await client.chat(ChatRequest(phase="summarize", conversation_id="chat", messages=[]))
    request, = requests
    assert request.full_url == f"https://example.test/v1/{endpoint}"
    assert request.get_header("User-agent") == expected


async def test_client_retries_gateway_timeouts(monkeypatch):
    attempts = []

    def urlopen(request, timeout):
        attempts.append(json.loads(request.data))
        if len(attempts) < 3:
            raise urllib.error.HTTPError(request.full_url, 524, "Origin Time-out", {}, io.BytesIO(b"timeout"))
        return FakeResponse(b"".join(sse(delta(content="OK"))))

    monkeypatch.setattr(openai_compat.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(openai_compat.time, "sleep", lambda _: None)
    client = OpenAICompatClient("https://example.test/v1", "k", "m")
    response = await client.chat(ChatRequest(phase="summarize", conversation_id="chat", messages=[]))
    assert response.text == "OK"
    assert len(attempts) == 3
    assert attempts[0]["stream"] is True
    assert attempts[0]["model"] == "m"


async def test_client_does_not_retry_auth_errors(monkeypatch):
    attempts = []

    def urlopen(request, timeout):
        attempts.append(1)
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b"bad key"))

    monkeypatch.setattr(openai_compat.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(openai_compat.time, "sleep", lambda _: None)
    client = OpenAICompatClient("https://example.test/v1", "k", "m")
    with pytest.raises(ModelError, match="401"):
        await client.chat(ChatRequest(phase="summarize", conversation_id="chat", messages=[]))
    assert len(attempts) == 1


def test_from_env(monkeypatch):
    assert OpenAICompatClient.from_env() is None
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "k")
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", "https://happycoding.xyz/v1/")
    client = OpenAICompatClient.from_env()
    assert client.url == "https://happycoding.xyz/v1/chat/completions"
    assert client.model == "deepseek-v4.1-flash"
