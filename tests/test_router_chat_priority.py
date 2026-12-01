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


async def test_worker_and_thread_notices_share_a_read_only_batch(repo, tmp_path, clock):
    first = repo.append_event("chat", "background.completed", {"summary": "One"}, "untrusted")
    router = make_router(repo, tmp_path, clock, [ChatResponse(text="The two jobs are done.")])
    router.start()
    try:
        await drain()
        assert not router.model.requests
        clock.advance(0.2)
        second = repo.append_event("chat", "result.created", {"task_id": "job", "summary": "Two"}, "untrusted")
        summary = repo.append_event("chat", "thread.turn_summary", {"summary": "Thread done"}, "untrusted")
        approval = repo.append_event("chat", "approvals.created", {"thread_id": "thread", "id": "ask"}, "untrusted")
        await drain()
        assert not router.model.requests
        clock.advance(0.2 + constants.ROUTER_RESULT_QUIET_S)
        await drain()
        request, = router.model.requests
        ids = [first.id, second.id, summary.id, approval.id]
        assert request.background and request.context["event_batch"] and not request.tools
        assert [event.id for event in request.events] == ids
        assert replies(repo)[0]["source_event_ids"] == ids
        assert not repo.pending_completions("chat") and not repo.pending_thread_summaries("chat")
    finally:
        await router.close()


async def test_background_handoff_does_not_call_model_again(repo, tmp_path, clock):
    from lavender.model import ToolCall
    from lavender.models import Run
    from lavender.tasks import Scheduler
    from lavender.tasks.tools import background_task_tools

    message, _ = repo.receive_message("chat", "Write a report")
    router = make_router(repo, tmp_path, clock, [ChatResponse(text="I'll work on the report.", tool_calls=[
        ToolCall(name="run_background", arguments={"goal": "Write a report"}),
    ])])
    router.tools = {tool.name: tool for tool in background_task_tools()}
    router.scheduler = Scheduler(repo, tmp_path)
    try:
        assert await router.run_turn("chat")
        assert len(router.model.requests) == 1
        assert repo.list(Run)[0].status == "pending"
        assert repo.get(Message, message.id).state == "answered"
        assert [reply["text"] for reply in replies(repo)] == ["I'll work on the report."]
    finally:
        await router.close()
        await router.scheduler.close()


async def test_provider_admits_chat_before_queued_worker_without_exceeding_cap():
    from lavender.model.rate_limit import ProviderLimits, ProviderRateLimiter

    limiter = ProviderRateLimiter({"test": ProviderLimits(concurrency=1)})
    active = await limiter.acquire("test", source="worker")
    active.mark_sent()
    worker = asyncio.create_task(limiter.acquire("test", source="worker"))
    await drain()
    chat = asyncio.create_task(limiter.acquire("test", source="router", foreground=True))
    await drain()
    assert not worker.done() and not chat.done()
    active.settle()
    foreground = await asyncio.wait_for(chat, 2)
    try:
        assert not worker.done()
    finally:
        foreground.release_unsent()
    (await asyncio.wait_for(worker, 2)).release_unsent()
    limiter.close()
