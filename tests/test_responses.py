"""TASK-11 wire and caller contracts; only a loopback HTTP server is contacted."""

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
import traceback

import pytest

from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer
from lavender.model import ChatRequest, ToolDescription
from lavender.model import openai_compat as compat
from lavender.models import Budget, Permissions, Ticket
from lavender.router import Router, Tool
from lavender.worker import Worker


KEY = "fixture-model-credential-12345"
USAGE = {"input_tokens": 17, "output_tokens": 9, "input_tokens_details": {"cached_tokens": 6}}


def event(kind, **values):
    return {"type": kind, **values}


def frames(events):
    # Exercise SSE comments, CRLF, named events, and multiline JSON data.
    result = []
    for value in events:
        data = json.dumps(value, ensure_ascii=False, indent=1)
        result.append((": keepalive\r\nevent: " + value.get("type", "message") + "\r\n"
                       + "\r\n".join("data: " + line for line in data.splitlines())
                       + "\r\n\r\n").encode())
    return result


def completed(output=None):
    return event("response.completed", response={"status": "completed", "output": output or [], "usage": USAGE})


def function_item(name, arguments, index=0):
    return {"type": "function_call", "id": f"fc_{index}", "call_id": f"call_{index}",
            "name": name, "arguments": arguments, "status": "completed"}


def tool_events(name, arguments, index=0):
    arguments = json.dumps(arguments, ensure_ascii=False)
    item = function_item(name, arguments, index)
    events = [event("response.output_item.added", output_index=index,
                    item={**item, "arguments": "", "status": "in_progress"})]
    split = max(1, len(arguments) // 2)
    for part in (arguments[:split], arguments[split:]):
        events.append(event("response.function_call_arguments.delta", output_index=index,
                            item_id=item["id"], delta=part))
    events.extend([
        event("response.function_call_arguments.done", output_index=index, item_id=item["id"], arguments=arguments),
        event("response.output_item.done", output_index=index, item=item),
    ])
    return events, item


def stream(api, *, text=None, call=None):
    if api == "responses":
        if call:
            events, item = tool_events(*call)
        else:
            item = {"type": "message", "role": "assistant", "id": "msg_0",
                    "content": [{"type": "output_text", "text": text}]}
            events = [event("response.output_text.delta", output_index=0, content_index=0,
                            item_id="msg_0", delta=part) for part in (text[:1], text[1:])]
            events.append(event("response.output_item.done", output_index=0, item=item))
        return frames([*events, completed([item])])
    chunks = []
    if call:
        name, args = call
        args = json.dumps(args, ensure_ascii=False)
        for index, part in enumerate((args[:2], args[2:])):
            chunks.append({"choices": [{"index": 0, "delta": {"tool_calls": [{
                "index": 0, "id": "call_0", "type": "function",
                "function": {"name": name if index == 0 else "", "arguments": part},
            }]}}]})
    else:
        chunks = [{"choices": [{"index": 0, "delta": {"content": part}}]} for part in (text[:1], text[1:])]
    chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls" if call else "stop"}],
                   "usage": {"prompt_tokens": 17, "completion_tokens": 9,
                             "prompt_tokens_details": {"cached_tokens": 6}}})
    return [b"data: " + json.dumps(chunk, ensure_ascii=False).encode() + b"\n\n" for chunk in chunks] + [b"data: [DONE]\n\n"]


@pytest.fixture
def http_model(monkeypatch):
    replies, requests = deque(), []
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setattr(compat.time, "sleep", lambda _: None)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requests.append({"path": self.path, "body": json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                             "authorization": self.headers.get("Authorization")})
            status, chunks = replies.popleft() if replies else (500, [b"unexpected request"])
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream" if status == 200 else "application/json")
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()

    def client(api, *outputs, **kwargs):
        replies.extend(output if isinstance(output, tuple) else (200, output) for output in outputs)
        return compat.OpenAICompatClient(f"http://127.0.0.1:{server.server_port}/v1/", KEY,
                                         "fixture-model", api=api, retries=kwargs.pop("retries", 0), **kwargs)

    yield client, requests
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def request(phase="act", **kwargs):
    return ChatRequest(phase=phase, conversation_id="chat", messages=[], **kwargs)


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_plain_text_and_usage(http_model, api):
    make, requests = http_model
    result = await make(api, stream(api, text="你好")).chat(request("summarize"))
    assert result.text == "你好"
    assert result.tool_calls == []
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.cached_tokens) == (17, 9, 6)
    sent = requests[0]
    assert sent["path"] == ("/v1/responses" if api == "responses" else "/v1/chat/completions")
    assert sent["authorization"] == f"Bearer {KEY}"
    assert sent["body"]["model"] == "fixture-model"
    assert sent["body"]["stream"] is True
    if api == "responses":
        assert "Summarize" in sent["body"]["instructions"]
        assert "messages" not in sent["body"] and "stream_options" not in sent["body"]
    else:
        assert sent["body"]["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_split_tool_arguments_and_native_tool_output_round_trip(http_model, api):
    make, requests = http_model
    messages = [{"role": "system", "content": "Be precise."}, {"role": "system", "content": "Use Chinese."},
                {"role": "user", "content": "北京天气？"}]
    client = make(api, stream(api, call=("weather", {"city": "北京"})), stream(api, text="晴"),
                  extra_body={"messages": messages})
    req = request(tools=[ToolDescription(name="weather", description="Weather", parameters={
        "type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]})])
    first = await client.chat(req)
    assert [(call.name, call.arguments) for call in first.tool_calls] == [("weather", {"city": "北京"})]
    messages.extend([
        {"role": "assistant", "content": "查一下", "tool_calls": [{"id": "call_0", "type": "function",
         "function": {"name": first.tool_calls[0].name, "arguments": json.dumps(first.tool_calls[0].arguments)}}]},
        {"role": "tool", "tool_call_id": "call_0", "content": '{"weather":"晴"}'},
        {"role": "user", "content": "用一个字回答"},
    ])
    assert (await client.chat(req)).text == "晴"
    body = requests[1]["body"]
    if api == "responses":
        assert body["instructions"] == "Be precise.\n\nUse Chinese."
        assert body["input"] == [messages[2], {"role": "assistant", "content": "查一下"},
                                 {"type": "function_call", "call_id": "call_0", "name": "weather",
                                  "arguments": messages[3]["tool_calls"][0]["function"]["arguments"]},
                                 {"type": "function_call_output", "call_id": "call_0", "output": '{"weather":"晴"}'},
                                 messages[5]]
        assert body["tools"][0] == {"type": "function", "strict": False, "name": "weather",
                                    "description": "Weather", "parameters": req.tools[0].parameters}
        assert body["tool_choice"] == "auto"
    else:
        assert body["messages"] == messages
        assert body["tools"][0]["function"]["parameters"] == req.tools[0].parameters


@pytest.mark.parametrize("api", ["chat", "responses"])
@pytest.mark.parametrize("phase,name,args", [
    ("classify", "submit_classifications", {"classifications": [{"message_id": "m1", "kind": "question"}]}),
    ("dream", "submit_memory", {"profile": None, "topics": []}),
    ("act", "ask_user", {"question": "几点？"}),
])
async def test_phase_tools_and_results(http_model, api, phase, name, args):
    make, requests = http_model
    result = await make(api, stream(api, call=(name, args))).chat(request(phase))
    body = requests[0]["body"]
    if phase == "act":
        assert result.waiting_user and result.text == "几点？" and not result.tool_calls
        assert body["tool_choice"] == "auto"
    else:
        assert body["tool_choice"] == ({"type": "function", "name": name} if api == "responses"
                                       else {"type": "function", "function": {"name": name}})
        if phase == "classify":
            assert result.classifications[0].message_id == "m1"
        else:
            assert result.tool_calls[0].arguments == args


@pytest.mark.parametrize("ending", ["deltas", "arguments_done", "item_done", "completed_only"])
async def test_responses_interleaved_calls_finalize_without_duplicates(http_model, ending):
    make, _ = http_model
    first, item1 = tool_events("one", {"x": "甲"}, 1)
    second, item2 = tool_events("two", {"y": "乙"}, 2)
    text_item = {"type": "message", "content": [{"type": "output_text", "text": "完成"}]}
    count = {"deltas": 3, "arguments_done": 4, "item_done": 5, "completed_only": 0}[ending]
    events = [event("response.output_text.delta", output_index=0, content_index=0, delta="完成")]
    for index in range(count):
        events.extend([second[index], first[index]])
    events.append(completed([text_item, item1, item2] if ending == "completed_only" else None))
    result = await make("responses", frames(events)).chat(request())
    assert result.text == "完成"
    assert [(call.name, call.arguments) for call in result.tool_calls] == [("one", {"x": "甲"}), ("two", {"y": "乙"})]


@pytest.mark.parametrize("ending", ["eof", "done", "incomplete", "bad_json", "failed"])
async def test_responses_discards_partial_output_before_retry(http_model, ending):
    make, requests = http_model
    events, _ = tool_events("dangerous", {"path": "partial"})
    tail = {"eof": [], "done": [b"data: [DONE]\n\n"],
            "incomplete": frames([event("response.incomplete", response={"status": "incomplete"})]),
            "bad_json": [b"data: {broken\n\n"],
            "failed": frames([event("response.failed", response={"status": "failed", "error": {"message": "failed"}})])}[ending]
    result = await make("responses", frames(events) + tail, stream("responses", text="complete"), retries=1).chat(request())
    assert result.text == "complete" and not result.tool_calls
    assert len(requests) == 2


@pytest.mark.parametrize("kind", ["response.failed", "error", "chat_error"])
async def test_stream_errors_have_redacted_status_and_retryable_load_limit(http_model, caplog, kind):
    make, requests = http_model
    api = "chat" if kind == "chat_error" else "responses"
    error = {"code": "rate_limit_exceeded", "message": f"load limit; credential {KEY}; apiKey='other-secret'; " + "x" * 600}
    if kind == "response.failed":
        output = frames([event(kind, response={"status": "failed", "error": error})])
    elif kind == "error":
        output = frames([event(kind, status_code=429, **error)])
    else:
        output = [b"data: " + json.dumps({"error": {**error, "status": 429}}).encode() + b"\n\n"]
    with pytest.raises(compat.RetryableModelError) as caught:
        await make(api, output, output, retries=1).chat(request())
    assert len(requests) == 2
    assert caught.value.status == ("failed" if kind == "response.failed" else 429)
    assert "load limit" in str(caught.value) and len(str(caught.value)) <= 300
    exposed = caplog.text + "".join(traceback.format_exception(caught.value))
    assert KEY not in exposed and "other-secret" not in exposed
    assert "[REDACTED]" in exposed


@pytest.mark.parametrize("api", ["chat", "responses"])
@pytest.mark.parametrize("status,message", [(429, "Too many requests"), (400, "model load limit reached"), (401, "Unauthorized")])
async def test_http_errors_status_redaction_and_retry_policy(http_model, api, status, message, caplog):
    make, requests = http_model
    body = json.dumps({"error": {"message": f"{message}; {KEY}; Authorization: Bearer other-secret"}}).encode()
    client = make(api, (status, [body]), (status, [body]), retries=1)
    with pytest.raises(compat.ModelError) as caught:
        await client.chat(request())
    assert caught.value.status == status
    assert f"HTTP {status}" in str(caught.value) and message in str(caught.value)
    assert caught.value.retryable is (status != 401)
    assert isinstance(caught.value, compat.RetryableModelError) is (status != 401)
    assert len(requests) == (1 if status == 401 else 2)
    exposed = caplog.text + "".join(traceback.format_exception(caught.value))
    assert KEY not in exposed and "other-secret" not in exposed


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_http_429_recovers(http_model, api):
    make, requests = http_model
    result = await make(api, (429, [b'{"error":{"message":"rate limit"}}']),
                        stream(api, text="retried"), retries=1).chat(request())
    assert result.text == "retried" and len(requests) == 2


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_router_worker_and_dreamer_use_unchanged_contract(http_model, repo, tmp_path, monkeypatch, api):
    make, requests = http_model
    message, _ = repo.receive_message("chat", "I like tea")
    client = make(api,
        stream(api, call=("submit_classifications", {"classifications": [{"message_id": message.id, "kind": "new_work"}]})),
        stream(api, call=("weather", {"city": "北京"})), stream(api, text="晴"),
        stream(api, call=("write_file", {"path": "hello.txt", "content": "hello"})),
        stream(api, call=("finish", {"status": "delivered", "summary": "wrote hello", "artifacts": ["hello.txt"]})),
        stream(api, call=("submit_memory", {"profile": '- 「I like tea」', "topics": []})))

    async def weather(context, args):
        assert args == {"city": "北京"}
        return "sunny"

    router = Router(repo, client, [Tool("weather", weather)], tmp_path)
    try:
        assert await router.run_turn("chat")
    finally:
        await router.close()
    assert any(e.kind == "reply.created" and e.payload["text"] == "晴" for e in repo.events())
    events = []
    ticket = Ticket(goal="Write hello", permissions=Permissions(), budget=Budget(), verify=[], context={})
    report = await Worker(ticket, tmp_path / "worker", client, events.append).run()
    assert report.status == "delivered"
    assert (tmp_path / "worker" / "hello.txt").read_text() == "hello"
    assert "sunny" in json.dumps(requests[2]["body"])
    assert "wrote 5 characters" in json.dumps(requests[4]["body"])
    # This integration needs no Git repository or commit.
    monkeypatch.setattr("lavender.memory.store.shutil.which", lambda _: None)
    memory = MemoryStore(tmp_path / "dream-memory")
    await Dreamer(repo, client, memory).run()
    assert memory.profile() == '- 「I like tea」\n'
    assert len(requests) == 6


@pytest.mark.parametrize("api", ["chat", "responses"])
def test_environment_selects_api_without_changing_model(monkeypatch, api):
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", KEY)
    monkeypatch.setenv("LAVENDER_MODEL_API", api)
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", "http://127.0.0.1:9999/v1/")
    monkeypatch.setenv("LAVENDER_MODEL", "gpt-6-astra")
    client = compat.OpenAICompatClient.from_env()
    assert client.model == "gpt-6-astra" and client.api == api
    assert client.url.endswith("/responses" if api == "responses" else "/chat/completions")


def test_invalid_api_is_rejected_and_no_key_stays_offline(monkeypatch):
    monkeypatch.setenv("LAVENDER_MODEL_API", "invalid")
    assert compat.OpenAICompatClient.from_env() is None
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", KEY)
    with pytest.raises(ValueError, match="LAVENDER_MODEL_API"):
        compat.OpenAICompatClient.from_env()
