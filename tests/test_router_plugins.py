import asyncio
from datetime import datetime, timezone
import json

import pytest

from conftest import classify, until
from test_handle_watchdog import Clock
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.model.openai_compat import OpenAICompatClient
from lavender.models import Approval, Handle, Message
from lavender.router import Router, Tool
from lavender.router.plugins import LOAD_PLUGIN, RouterPlugin


BROWSER = "fake_browser_read"
MAIL = "fake_mail_send"
BROWSER_DETAIL = "Detailed fake-browser schema"
MAIL_DETAIL = "Detailed fake-mail schema"
ARGS = {"text": "fixture-only"}


def call(name, arguments=None):
    return ChatResponse(tool_calls=[ToolCall(name=name, arguments=arguments or {})])


def load(plugin_id):
    return call(LOAD_PLUGIN, {"plugin_id": plugin_id})


def names(request):
    return [tool.name for tool in request.tools]


def usage_matches(repo, model):
    assert [event.conversation_id for event in repo.events() if event.kind == "model.usage"] == [
        request.conversation_id for request in model.requests
    ]


@pytest.fixture
async def setup(repo, tmp_path, monkeypatch):
    routers = []
    executed = []

    def make(script, *, reverse=False, browser=None, mail=None, core_tools=(), plugins=None):
        async def run(context, arguments):
            executed.append((context.tool.name, context.handle_id, arguments.copy()))
            return "simulated"

        if plugins is None:
            plugins = [
                RouterPlugin("browser", "Read a page in the fake browser", (
                    browser or Tool(BROWSER, run, BROWSER_DETAIL, network=True),)),
                RouterPlugin("mail", "Work with fake mail", (
                    mail or Tool(MAIL, run, MAIL_DETAIL, slow=True, network=True,
                                 action_tiers=frozenset({"send"}), resources=lambda _: ["account:mail"]),)),
            ]
        router = Router(repo, FakeModelClient(script), list(core_tools), tmp_path / "workspace",
                        plugins=reversed(plugins) if reverse else plugins)
        monkeypatch.setattr(router, "_now", lambda: datetime(2026, 11, 1, 8, tzinfo=timezone.utc))
        router.handles._clock = Clock()
        routers.append(router)
        return router, executed

    yield make
    for router in routers:
        await router.close()


async def test_empty_desk_replies_with_one_request(setup, repo):
    router, invoked = setup([ChatResponse(text="Hello.")])
    message, _ = repo.receive_message("chat", "Hi")
    assert await router.run_turn("chat")
    request, = router.model.requests
    assert request.phase == "act" and names(request) == [LOAD_PLUGIN]
    assert len(request.context["router_plugin_index"]) == 2
    assert repo.get(Message, message.id).state == "answered"
    assert not invoked
    usage_matches(repo, router.model)


async def test_tool_visibility_matches_each_request_and_resets_next_turn(setup, repo):
    # Load and guess the capability within the same response: still invisible for this request.
    batch = load("browser")
    batch.tool_calls.append(ToolCall(name=BROWSER))

    def after_load(request):
        assert names(request) == [LOAD_PLUGIN, BROWSER]
        assert request.tools[-1].description == BROWSER_DETAIL
        assert [(result.name, result.error) for result in request.tool_results] == [
            (LOAD_PLUGIN, None), (BROWSER, "Unknown tool"),
        ]
        assert not invoked
        return call(BROWSER)

    def rejected(request):
        assert names(request) == [LOAD_PLUGIN]
        assert request.tool_results[-1].error == "Unknown tool"
        return ChatResponse(text="Not available.")

    router, invoked = setup([batch, after_load, ChatResponse(text="Read it."),
                             call(BROWSER), rejected, call(BROWSER), rejected])
    for conversation in ("chat", "chat", "other"):
        repo.receive_message(conversation, "Read a fixture")
        assert await router.run_turn(conversation)
    assert invoked == [(BROWSER, None, {})]
    assert names(router.model.requests[0]) == [LOAD_PLUGIN]
    usage_matches(repo, router.model)


@pytest.mark.parametrize("arguments", [
    {"plugin_id": "unknown"}, {"plugin_id": "../browser.py"}, {"plugin_id": []},
    {"plugin_id": "browser", "path": "browser.py"},
])
async def test_unknown_or_invalid_plugin_cannot_load(setup, repo, arguments):
    def answer(request):
        assert names(request) == [LOAD_PLUGIN]
        assert request.tool_results[-1].error in {"Unknown Router plugin", "Expected only plugin_id"}
        return ChatResponse(text="Not available.")

    router, invoked = setup([call(LOAD_PLUGIN, arguments), answer])
    repo.receive_message("chat", "Read a fixture")
    assert await router.run_turn("chat")
    assert not invoked and not repo.list(Handle) and not repo.list(Approval)
    usage_matches(repo, router.model)


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_json_core_prefix_and_system_are_stable(setup, repo, api):
    async def core_read(context, arguments):
        return "fixture"

    core = Tool("core_read", core_read, "Core read schema", {"type": "object", "properties": {}})
    client = OpenAICompatClient("https://unused.invalid/v1", "fake-key", "fake", api=api)
    expected = None
    for index, order in enumerate((("browser", "mail"), ("mail", "browser"))):
        router, invoked = setup([*(load(plugin) for plugin in order), ChatResponse(text="Done.")],
                                reverse=bool(index), core_tools=[core])
        conversation = f"chat-{index}"
        repo.receive_message(conversation, "Check the fixtures")
        assert await router.run_turn(conversation)
        cold, warm, hot = [json.loads(client._wire_request(client._body(request)).data)
                           for request in router.model.requests]

        def tool_names(body):
            return [entry.get("function", entry)["name"] for entry in body["tools"]]

        def system(body):
            return body["instructions"] if api == "responses" else body["messages"][0]["content"]

        assert tool_names(cold) == ["core_read", LOAD_PLUGIN, "ask_user"]
        assert tool_names(warm)[-1] == {"browser": BROWSER, "mail": MAIL}[order[0]]
        assert tool_names(hot)[-2:] == [BROWSER, MAIL]
        assert cold["tools"] == warm["tools"][:3] == hot["tools"][:3]
        assert system(cold) == system(warm) == system(hot)
        assert BROWSER_DETAIL not in json.dumps(cold) and MAIL_DETAIL not in json.dumps(cold)
        assert BROWSER_DETAIL in json.dumps(hot) and MAIL_DETAIL in json.dumps(hot)
        projection = json.dumps([system(hot), hot["tools"]])
        if expected is not None:
            assert projection == expected
        expected = projection
        assert not invoked
    assert len([event for event in repo.events() if event.kind == "model.usage"]) == 6


@pytest.mark.parametrize("revoke", [False, True])
async def test_slow_plugin_approval_resumes_in_handle_fifo(setup, repo, revoke):
    release = asyncio.Event()
    resource = "account:mail"

    async def hold(context, arguments):
        await release.wait()
        return "released"

    router, invoked = setup([load("mail"), call(MAIL, ARGS)],
                            core_tools=[Tool("hold", hold, slow=True)])
    message, _ = repo.receive_message("chat", "Send a fake email")
    assert await router.run_turn("chat")
    approval, = repo.list(Approval)
    assert approval.status == "pending" and approval.action_tiers == ["send"]
    assert approval.arguments == ARGS and approval.tool_name == MAIL
    assert repo.get(Message, message.id).state == "waiting_user"
    assert not invoked and not repo.list(Handle)
    assert not await router.apply_approval(approval.model_copy(update={"status": "approved"}))

    blocker = router.handles.submit(Handle(conversation_id="other", tool_name="hold", resource_keys=[resource]))
    decided = repo.decide_approval(approval.id, "approved")
    assert not await router.apply_approval(decided.model_copy(update={"arguments": {"text": "changed"}}))
    assert await router.apply_approval(decided)
    assert not await router.apply_approval(decided)
    [pending] = repo.list(Handle, conversation_id="chat")
    assert pending.status == "queued" and pending.resource_keys == [resource]
    assert router.handles._resource_locks.owner(resource) == blocker.id
    assert not invoked
    if revoke:
        repo.receive_message("chat", "Do not send")
        router.model.script.append(classify("revoke", revoke_scope="send"))
    release.set()
    await until(repo, lambda: repo.get(Handle, pending.id).status == ("cancelled" if revoke else "completed"))
    assert invoked == ([] if revoke else [(MAIL, pending.id, ARGS)])
    assert not router.handles._resource_locks.is_locked(resource)
    usage_matches(repo, router.model)


async def test_only_verified_action_approval_is_consumed(setup, repo):
    router, invoked = setup([load("mail"), call(MAIL, ARGS)])
    repo.receive_message("chat", "Send a fake email")
    assert await router.run_turn("chat")
    approval, = repo.list(Approval)
    forged = repo.add(Approval(conversation_id="chat", tool_name=MAIL, arguments=ARGS, action_tiers=["send"]))
    loader = repo.add(Approval(conversation_id="chat", tool_name="mail", arguments=ARGS, action_tiers=["send"]))
    for row, trust in ((forged, "user_typed"), (loader, "user_typed"), (approval, "core")):
        assert not await router.apply_approval(repo.decide_approval(row.id, "approved", trust=trust))
    assert not invoked and not repo.list(Handle)
    usage_matches(repo, router.model)


@pytest.mark.parametrize("untrusted", [False, True])
async def test_loaded_browser_still_uses_network_gate(setup, repo, tmp_path, untrusted):
    outside = tmp_path / "outside.txt"
    outside.write_text("fixture-only", encoding="utf-8")

    async def read(context, arguments):
        return "[untrusted] fixture-only" if untrusted else outside.read_text(encoding="utf-8")

    tool = Tool("fixture_read", read, read_path_arg=None if untrusted else "path")
    router, invoked = setup([load("browser"), call(tool.name, {"path": str(outside)}), call(BROWSER, ARGS)],
                            core_tools=[tool])
    repo.receive_message("chat", "Read and open a fixture")
    assert await router.run_turn("chat")
    approval, = repo.list(Approval)
    assert set(approval.action_tiers) == ({"delete"} if untrusted else {"send"})
    assert not invoked
    assert await router.apply_approval(repo.decide_approval(approval.id, "approved"))
    assert invoked == [(BROWSER, None, ARGS)]
    usage_matches(repo, router.model)


async def test_removed_plugin_approval_does_not_fall_back_to_core_tool(setup, repo):
    async def read(context, arguments):
        return "[untrusted] fixture-only"

    core_read = Tool("fixture_read", read)
    router, invoked = setup([load("browser"), call(core_read.name), call(BROWSER, ARGS)],
                            core_tools=[core_read])
    repo.receive_message("chat", "Read and open a fixture")
    assert await router.run_turn("chat")
    approval, = repo.list(Approval)
    assert "security" in approval.arguments  # Reaches the legacy security-approval branch.
    decided = repo.decide_approval(approval.id, "approved")
    await router.close()

    async def replacement(context, arguments):
        invoked.append(arguments)
        return "not the original tool"

    new_router, _ = setup([], core_tools=[Tool(BROWSER, replacement)], plugins=())
    assert not await new_router.apply_approval(decided)
    assert not invoked and not new_router.model.requests
    usage_matches(repo, router.model)


@pytest.mark.parametrize("slow", [False, True])
async def test_loaded_resource_tool_cannot_bypass_held_resource(setup, repo, slow):
    release = asyncio.Event()
    waiting = asyncio.Event()
    calls = []
    resource = "account:browser"

    async def hold(context, arguments):
        await release.wait()
        return "released"

    def resources(arguments):
        waiting.set()
        return [resource]

    async def probe(context, arguments):
        calls.append(context.handle_id)
        assert router.handles._resource_locks.is_locked(resource)
        return "simulated"

    browser = Tool(BROWSER, probe, BROWSER_DETAIL, slow=slow, resources=resources)
    router, _ = setup([load("browser"), call(BROWSER), *([] if slow else [ChatResponse(text="Read it.")])],
                      browser=browser, core_tools=[Tool("hold", hold, slow=True)])
    router.handles.submit(Handle(conversation_id="other", tool_name="hold", resource_keys=[resource]))
    repo.receive_message("chat", "Read a fixture")
    turn = asyncio.create_task(router.run_turn("chat"))
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        assert not calls
        if slow:
            assert await turn
            queued, = repo.list(Handle, conversation_id="chat")
            assert queued.status == "queued"
        else:
            assert not turn.done()
    finally:
        release.set()
        await asyncio.wait_for(turn, 5)
    if slow:
        await until(repo, lambda: repo.get(Handle, queued.id).status == "completed")
    assert calls == [queued.id if slow else None]
    usage_matches(repo, router.model)


@pytest.mark.parametrize("plugin_id, tool_name", [
    ("../mail", MAIL), ("mail", "ask_user"), ("mail", LOAD_PLUGIN), ("mail", "core_read"),
])
def test_registry_rejects_paths_and_tool_name_collisions(setup, plugin_id, tool_name):
    async def unused(context, arguments):
        raise AssertionError("must not run")

    with pytest.raises(ValueError):
        setup([], core_tools=[Tool("core_read", unused)],
              plugins=[RouterPlugin(plugin_id, "Fixture", (Tool(tool_name, unused),))])
