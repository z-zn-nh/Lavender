from lavender.model import ChatResponse, Classification, ToolCall
from lavender.models import Approval, Handle, Message
from lavender.router import Tool

from conftest import classify, until


def call(name, arguments=None, message_ids=None):
    return ChatResponse(tool_calls=[ToolCall(name=name, arguments=arguments or {}, message_ids=message_ids or [])])


async def test_file_revoke_is_normalized_and_blocks_write(core, repo):
    executed = []

    async def first(context, arguments):
        repo.receive_message("chat", "Don't write x.txt")
        return "done"

    async def write(context, arguments):
        executed.append(arguments["path"])

    write_tool = Tool("write", write, write_path_arg="path")
    router = core([
        classify(),
        ChatResponse(tool_calls=[
            ToolCall(name="first"),
            ToolCall(name="write", arguments={"path": "x.txt"}),
        ]),
        classify("revoke", revoke_scope="file:./x.txt"),
    ], [Tool("first", first), write_tool])
    repo.receive_message("chat", "Read, then write x.txt")
    await router.run_turn("chat")
    assert repo.revoked_scopes("chat") == set(router.resource_keys(write_tool, {"path": "x.txt"}))
    assert not executed
    assert any(event.kind == "tool.blocked" and event.payload["reason"] == "permission_revoked"
               for event in repo.events())


async def test_ambiguous_correction_is_forwarded_when_next_message_names_a_handle(core, repo):
    received: dict[str, list[Message]] = {}
    target: dict[str, str] = {}
    correction: dict[str, str] = {}

    async def slow(context, arguments):
        received.setdefault(context.handle_id, [])
        received[context.handle_id].extend(await context.next_correction())

    def designate(request):
        assert request.phase == "classify"
        return ChatResponse(classifications=[
            Classification(message_id=message.id, kind="correction",
                           target_handle_id=target["id"],
                           forward_message_id=correction["id"])
            for message in request.messages
        ])

    tool = Tool("slow", slow, slow=True, resources=lambda arguments: [arguments["resource"]])
    router = core([
        classify(), call("slow", {"resource": "account:a"}),
        classify(), call("slow", {"resource": "account:b"}),
        classify("ambiguous"),
        designate,
    ], [tool])

    repo.receive_message("chat", "First")
    await router.run_turn("chat")
    repo.receive_message("chat", "Second")
    await router.run_turn("chat")
    handles = repo.list(Handle)
    assert [handle.status for handle in handles] == ["running", "running"]
    target["id"] = handles[1].id

    original, _ = repo.receive_message("chat", "Change the second one")
    correction["id"] = original.id
    await router.run_turn("chat")
    assert repo.get(Message, original.id).state == "waiting_user"

    designation, _ = repo.receive_message("chat", "The second one")
    await router.run_turn("chat")
    await until(repo, lambda: received.get(target["id"]))
    assert [message.id for message in received[target["id"]]] == [original.id]
    assert not received.get(handles[0].id)
    assert repo.get(Message, original.id).state == "answered"
    assert repo.get(Message, designation.id).state == "answered"


async def test_model_and_derived_events_are_untrusted(core, repo):
    router = core([classify("question"), ChatResponse(text="Hi")])
    repo.receive_message("chat", "Hello")
    await router.run_turn("chat")

    revoke, _ = repo.receive_message("chat", "Stop sending")
    repo.classify(revoke.id, "revoke", revoke_scope="send")

    work, _ = repo.receive_message("chat", "Work")
    repo.classify(work.id, "new_work")
    repo.start_handle(Handle(conversation_id="chat", tool_name="slow", message_ids=[work.id]))

    repo.add(Approval(conversation_id="chat", tool_name="send", action_tiers=["send"]))

    trusts: dict[str, set[str]] = {}
    for event in repo.events():
        trusts.setdefault(event.kind, set()).add(event.trust)
    for kind in ("model.usage", "permission.revoked", "handle.queued", "approvals.created"):
        assert trusts[kind] == {"untrusted"}


async def test_forward_rejects_message_that_is_not_a_pending_correction(core, repo):
    import pytest
    plain, _ = repo.receive_message("chat", "Hello")
    repo.classify(plain.id, "question")

    def bad(request):
        return ChatResponse(classifications=[
            Classification(message_id=message.id, kind="correction", forward_message_id=plain.id)
            for message in request.messages
        ])

    router = core([bad])
    repo.receive_message("chat", "The second one")
    with pytest.raises(ValueError):
        await router.classify_unread("chat")
