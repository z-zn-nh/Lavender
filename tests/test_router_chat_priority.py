"""Router service scheduling with a controlled Ledger clock."""

import asyncio

from lavender import constants
from lavender.model import ChatResponse
from lavender.models import Message
from test_router_event_batch import clock, drain, make_router


def replies(repo):
    return [event.payload for event in repo.events() if event.kind == "reply.created"]


async def test_three_quick_messages_share_one_reply(repo, tmp_path, clock):
    router = make_router(repo, tmp_path, clock, [ChatResponse(text="One answer")])
    router.start()
    try:
        messages = []
        for stamp, text in [(0, "First"), (0.1, "Second"), (0.2, "Third")]:
            clock.advance(stamp)
            messages.append(repo.receive_message("chat", text)[0])
            await drain()
            assert not router.model.requests
        clock.advance(0.2 + constants.ROUTER_CHAT_QUIET_S)
        await drain()
        assert [[m.id for m in r.messages] for r in router.model.requests] == [[m.id for m in messages]]
        assert len(replies(repo)) == 1
        assert set(replies(repo)[0]["message_ids"]) == {m.id for m in messages}
    finally:
        await router.close()


async def test_user_preempts_read_only_review_without_consuming_it(repo, tmp_path, clock):
    began, cancelled = asyncio.Event(), asyncio.Event()
    completion = repo.append_event("background", "background.completed", {"summary": "Done"})

    async def wait_for_result(_):
        began.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    def answer(request):
        assert cancelled.is_set()
        assert request.conversation_id == "chat"
        assert not replies(repo)
        assert repo.pending_completions("background") == [completion]
        return ChatResponse(text="I'm here")

    router = make_router(repo, tmp_path, clock, [wait_for_result, answer, ChatResponse()])
    router.start()
    try:
        clock.advance(constants.ROUTER_RESULT_MAX_WAIT_S)
        await asyncio.wait_for(began.wait(), 2)
        user, _ = repo.receive_message("chat", "Are you there?")
        await asyncio.wait_for(cancelled.wait(), 2)
        assert repo.get(Message, user.id).state == "open"
        clock.advance(constants.ROUTER_RESULT_MAX_WAIT_S + constants.ROUTER_CHAT_QUIET_S)
        await drain()
        assert repo.get(Message, user.id).state == "answered"
        assert [reply["text"] for reply in replies(repo)] == ["I'm here"]
    finally:
        await router.close()


async def test_router_turns_are_serial_across_conversations(repo, tmp_path, clock):
    started, release = asyncio.Event(), asyncio.Event()

    async def first(_):
        started.set()
        await release.wait()
        return ChatResponse(text="First")

    router = make_router(repo, tmp_path, clock, [first, ChatResponse(text="Second")])
    repo.receive_message("a", "First")
    repo.receive_message("b", "Second")
    a = asyncio.create_task(router.run_turn("a"))
    b = asyncio.create_task(router.run_turn("b"))
    try:
        await asyncio.wait_for(started.wait(), 2)
        await drain()
        assert len(router.model.requests) == 1 and not replies(repo)
    finally:
        release.set()
        await asyncio.gather(a, b)
    assert [reply["text"] for reply in replies(repo)] == ["First", "Second"]
