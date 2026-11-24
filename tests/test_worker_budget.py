"""W5u: real Worker pipes, fake provider transports and clocks."""

import asyncio
from contextlib import closing
import io
import json
from threading import Event
from types import SimpleNamespace
from urllib.error import HTTPError

import httpx
import pytest

from lavender.constants import OUTLINE_SECONDS
from lavender.db import Repository
from lavender.model import openai_compat as compat
from lavender.model.budget import UsdLimits
from lavender.model.rate_limit import ProviderLimits
from lavender.model.usage_guard import UsageGuardLimits
from lavender.models import Approval, Budget, Result, Run, SideEffect, Task
from lavender.router import Router
from lavender.server import create_app
from lavender.tasks import Scheduler
from lavender.tasks import worker_runner as runner_module
from lavender.tasks.delegate import OUTLINE_TOOL
from lavender.tasks.dossier import dossier_state
from lavender.tasks.tools import _answer_task

from conftest import until
from test_core_budget import BOUND, HOST, USAGE, client, managed, offline, reply, request, rows, sse, wait_for_queue, wire
from test_task_usage_guard import events_of, receipt
from test_worker import make_task, worker_runner, write_worker


@pytest.fixture(autouse=True)
def worker_config(monkeypatch):
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", HOST)
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "test-key")
    monkeypatch.setenv("LAVENDER_WORKER_MODEL", "worker-model")


def setup(repo, tmp_path, **kwargs):
    guard, rate, wall = managed(repo, **kwargs)
    scheduler = Scheduler(repo, tmp_path, max_active_workers=3, now=wall)
    scheduler.usage_guard = guard
    return scheduler, guard, rate, wall


def finish(*, usage=USAGE):
    return reply(call=("finish", {"status": "delivered", "summary": "done"}), usage=usage)


def tool_turn(calls):
    return sse({"choices": [{"finish_reason": "tool_calls", "delta": {"tool_calls": [
        {"index": i, "function": {"name": name, "arguments": json.dumps(args)}}
        for i, (name, args) in enumerate(calls)
    ]}}], "usage": USAGE})


def write_then_read():
    return tool_turn([("write_file", {"path": "draft.txt", "content": "retained"}),
                      ("read_file", {"path": "draft.txt"})])


def hold(output):
    loop, started, release = asyncio.get_running_loop(), asyncio.Event(), Event()

    def send(_):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(15), "fake transport was not released"
        return output

    return send, started, release


async def test_two_workers_and_router_share_provider_fifo(repo, tmp_path, monkeypatch):
    scheduler, guard, _, _ = setup(repo, tmp_path)
    a, _, first = make_task(repo, goal="first worker")
    b, _, second = make_task(repo, goal="second worker")
    message, _ = repo.receive_message("router-chat", "Question")
    router = Router(repo, client(guard, "router-model"), workspace=tmp_path)
    slow, started, release = hold(finish())
    sent = wire(monkeypatch, slow, finish(usage=None), reply(call=(compat.CLASSIFY_TOOL, {
        "classifications": [{"message_id": message.id, "kind": "question"}],
    })))
    router_call = None
    try:
        scheduler._spawn(first)
        await asyncio.wait_for(started.wait(), 10)
        scheduler._spawn(second)
        wait, = await wait_for_queue(guard.limiter, lambda waits: len(waits) == 1)
        assert (wait.provider, wait.source, wait.reasons) == ("chatflowsai", "worker", ("concurrency",))
        router_call = asyncio.create_task(router.classify_unread("router-chat"))
        waits = await wait_for_queue(guard.limiter, lambda waits: len(waits) == 2)
        assert [w.source for w in waits] == ["worker", "router"]
        assert len(sent) == 1 and not rows(repo)
        release.set()
        await asyncio.wait_for(asyncio.gather(router_call, scheduler.drain()), 10)
        assert [r["task_id"] for r in rows(repo)] == [a.id, b.id, None]
        assert [r["run_id"] for r in rows(repo)] == [first.id, second.id, None]
        assert [r["model"] for r in rows(repo)] == ["worker-model", "worker-model", "router-model"]
        assert rows(repo)[1]["input_tokens"] is None
        assert all(r["cost_nanos"] is None for r in rows(repo))
        assert all(repo.get(Run, r.id).status == "delivered" for r in (first, second))
    finally:
        release.set()
        if router_call is not None:
            router_call.cancel()
            await asyncio.gather(router_call, return_exceptions=True)
        await scheduler.close()
        await router.close()


@pytest.mark.parametrize("decision", ["continue", "stop"])
async def test_running_worker_pauses_next_call_only_and_does_not_replay(repo, tmp_path, monkeypatch, decision):
    scheduler, guard, _, wall = setup(repo, tmp_path, limits=UsageGuardLimits(
        task_tokens=7, task_requests=None, daily_tokens=None,
    ))
    task, _, run = make_task(repo)
    other, _, other_run = make_task(repo)
    next_call = asyncio.Event()
    acquire = guard.acquire

    async def watch_acquire(provider, *, source="core", task_id=None):
        if task_id == task.id and guard.is_paused(task.id):
            next_call.set()
        return await acquire(provider, source=source, task_id=task_id)

    monkeypatch.setattr(guard, "acquire", watch_acquire)
    sends = wire(monkeypatch, write_then_read(), finish(usage=None), finish())
    try:
        scheduler._spawn(run)
        await asyncio.wait_for(next_call.wait(), 10)
        episode = guard.active_episode(task.id)
        assert episode and not guard.limiter.waits()
        assert len(sends) == len(rows(repo)) == 1
        assert repo.get(Run, run.id).status == "running"
        assert (scheduler.worker_runner.draft_dir(task, run) / "draft.txt").read_text() == "retained"
        scheduler._spawn(other_run)
        await until(repo, lambda: repo.get(Task, other.id).status == "completed")
        assert len(sends) == 2
        wall.advance()
        assert await scheduler.decide_usage_pause(task, episode, decision, trust="user_typed")
        await asyncio.wait_for(scheduler.drain(), 10)
        assert [effect.run_id for effect in repo.list(SideEffect)] == [run.id]
        assert len(repo.list(Run, task_id=task.id)) == 1 and not events_of(repo, "run.failed")
        if decision == "stop":
            assert len(sends) == 2 and repo.get(Run, run.id).status == "cancelled"
            assert repo.get(Task, task.id).status == "cancelled" and not guard.is_paused(task.id)
        else:
            assert len(sends) == 3 and repo.get(Run, run.id).status == "delivered"
            history = sends[-1]["messages"][2:]
            assert [m["role"] for m in history] == ["assistant", "tool", "assistant", "tool"]
            assert "retained" in history[-1]["content"]  # read_file ran while paused, before the next model call
            assert guard.active_episode(task.id) != episode
    finally:
        await scheduler.close()


async def test_retry_requeues_for_rpm_then_cancel_preserves_draft(repo, tmp_path, monkeypatch):
    scheduler, guard, rate, _ = setup(repo, tmp_path, caps={"chatflowsai": ProviderLimits(rpm=1)})
    task, _, run = make_task(repo)

    def limited(req):
        raise HTTPError(req.full_url, 429, "real retry", {}, io.BytesIO(b'{"error":{"message":"quota"}}'))

    sends = wire(monkeypatch, write_then_read(), limited)
    try:
        scheduler._spawn(run)
        wait, = await wait_for_queue(guard.limiter, lambda waits: bool(waits))
        assert wait.reasons == ("rpm",) and len(sends) == 1
        rate.advance_to(59)
        assert len(sends) == 1
        rate.advance_to(60)
        retry, = await wait_for_queue(guard.limiter, lambda waits: bool(waits) and waits[0].id != wait.id)
        assert len(sends) == 2 and len({r["request_id"] for r in rows(repo)}) == 2
        assert rows(repo)[1]["input_tokens"] is None
        assert guard.limiter.cancel_wait(retry.id)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert len(sends) == 2 and repo.get(Run, run.id).status == "stuck"
        assert (scheduler.worker_runner.draft_dir(task, run) / "draft.txt").read_text() == "retained"
        block, = events_of(repo, "worker.model_blocked")
        assert block.payload["code"] == "provider_wait_cancelled"
        assert len(repo.list(Run, task_id=task.id)) == 1 and not events_of(repo, "run.failed")
    finally:
        await scheduler.close()


async def test_stopped_worker_keeps_sent_permit_and_settles_late(repo, tmp_path, monkeypatch):
    scheduler, guard, _, _ = setup(repo, tmp_path, usd=UsdLimits(daily_usd=1))
    task, _, run = make_task(repo)
    load = runner_module.load_model

    def with_bound(value):
        model = load(value)
        model.usd_bound = BOUND
        return model

    monkeypatch.setattr(runner_module, "load_model", with_bound)
    slow, started, release = hold(finish())
    sends = wire(monkeypatch, slow, reply())
    router_model = client(guard, billing="subscription")
    waiting = None
    try:
        scheduler._spawn(run)
        await asyncio.wait_for(started.wait(), 10)
        await asyncio.wait_for(scheduler.cancel_task(task.id, trust="user_typed"), 10)
        assert repo.get(Run, run.id).status == "cancelled"
        pending, = rows(repo)
        assert pending["sent"] == 0 and pending["reserved_nanos"] == 10**9 and not pending["released"]
        waiting = asyncio.create_task(router_model.chat(request()))
        await wait_for_queue(guard.limiter, lambda waits: bool(waits))
        assert len(sends) == 1
        release.set()
        await asyncio.wait_for(waiting, 10)
        settled, next_row = rows(repo)
        assert settled["request_id"] == pending["request_id"] and settled["input_tokens"] == 6
        assert settled["sent"] and settled["run_id"] == run.id and next_row["run_id"] is None
    finally:
        release.set()
        if waiting is not None:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
        await scheduler.close()
        await router_model.drain()


async def test_usage_replay_does_not_double_count_ledger_or_run(repo, tmp_path, monkeypatch):
    scheduler, guard, _, _ = setup(repo, tmp_path)
    _, _, run = make_task(repo)
    wire(monkeypatch, finish())
    spawn = runner_module.spawn_process

    class DuplicateUsage:
        def __init__(self, stdout):
            self.stdout = stdout
            self.replay = None

        async def readline(self):
            if self.replay is not None:
                line, self.replay = self.replay, None
                return line
            line = await self.stdout.readline()
            if line and json.loads(line)["type"] == "usage":
                self.replay = line
            return line

    async def launch(*a, **kw):
        assert "LAVENDER_MODEL_API_KEY" not in kw["env"]
        process = await spawn(*a, **kw)
        process.stdout = DuplicateUsage(process.stdout)
        return process

    monkeypatch.setattr(runner_module, "spawn_process", launch)
    try:
        scheduler._spawn(run)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert repo.get(Run, run.id).status == "delivered"
        assert repo.get(Run, run.id).usage.input_tokens == 6
        event, = events_of(repo, "worker.usage")
        stored, = rows(repo)
        assert event.payload["request_id"] == stored["request_id"]
        total, = guard.ledger.totals("day", group_by="global")
        assert (total.requests, total.observed_tokens, total.cached_tokens) == (1, 8, 5)
    finally:
        await scheduler.close()


async def test_explicit_usd_limit_blocks_unbounded_worker_without_retry(repo, tmp_path):
    scheduler, _, _, _ = setup(repo, tmp_path, usd=UsdLimits(daily_usd=1))
    task, _, run = make_task(repo)
    try:
        scheduler._spawn(run)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert repo.get(Run, run.id).status == "stuck" and not rows(repo)
        assert not events_of(repo, "run.failed") and len(repo.list(Run, task_id=task.id)) == 1
        event, = events_of(repo, "worker.model_blocked")
        assert event.payload["code"] == "budget_blocked" and event.payload["retryable"] is False
        assert "无法核实" in events_of(repo, "card.inserted")[-1].payload["question"]
    finally:
        await scheduler.close()


@pytest.mark.parametrize("planning", [False, True])
@pytest.mark.parametrize(("need", "question"), [
    ("approval", "请授予在工作区根目录创建 w5-guard 并写入文件的权限后，我才能继续。"),
    ("approval", "当前权限只允许读取 shared/。请授权读取工作区根目录，或将任务范围限定到 shared/。"),
    ("permission", "Can I use this directory?"),
])
async def test_worker_access_question_uses_inbox(repo, tmp_path, monkeypatch, planning, need, question):
    scheduler, _, _, _ = setup(repo, tmp_path)
    task, brief, first = make_task(repo, budget=Budget(max_seconds=OUTLINE_SECONDS + 1) if planning else Budget())
    outline = "Inspect inputs\nCompare findings\nReview the report"
    wire(monkeypatch, reply(call=("finish", {"status": "stuck", "need": need, "question": question})),
         reply(call=("finish", {"status": "stuck", "need": "approval", "question": outline})) if planning else finish())
    try:
        scheduler._spawn(first)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert repo.get(Run, first.id).status == "stuck"
        assert not events_of(repo, "run.failed") and not repo.list(Approval, task_id=task.id)
        card, = events_of(repo, "card.inserted")
        assert card.trust == "untrusted" and card.payload["kind"] == "task_stuck"
        assert card.payload["question"] == question
        assert dossier_state(repo, repo.get(Task, task.id)).state == "need_answer"
        context = SimpleNamespace(router=SimpleNamespace(repo=repo))
        answer = await _answer_task(context, {"task_id": task.id, "answer": "Use only the private draft"}, "user_typed")
        second = repo.get(Run, answer["run_id"])
        scheduler._spawn(second)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert repo.current_brief(task.id).permissions == brief.permissions
        assert repo.get(Run, second.id).status == ("stuck" if planning else "delivered")
        approvals = repo.list(Approval, task_id=task.id)
        assert [approval.tool_name for approval in approvals] == ([OUTLINE_TOOL] if planning else [])
    finally:
        await scheduler.close()


@pytest.mark.parametrize("corrects", [False, True])
async def test_builtin_outline_gets_one_correction_with_reason(repo, tmp_path, monkeypatch, corrects):
    scheduler, _, _, _ = setup(repo, tmp_path)
    task, _, first = make_task(repo, budget=Budget(max_seconds=OUTLINE_SECONDS + 1))
    malformed = {"status": "stuck", "need": "approval", "question": "请批准以上计划"}
    valid = {**malformed, "question": "Inspect inputs\nCompare findings\nReview the report"}
    sends = wire(monkeypatch, reply(call=("finish", malformed)), reply(call=("finish", valid if corrects else malformed)))
    try:
        scheduler._spawn(first)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert len(sends) == 2
        first_failure, *final_failure = events_of(repo, "run.failed")
        reason = "Outline must contain 3–5 non-empty lines"
        assert first_failure.payload["reason"] == reason and first_failure.payload["will_retry"]
        assert f"Correct the previous outline submission: {reason}" in sends[1]["messages"][-1]["content"]
        previous, correction = repo.list(Run, task_id=task.id)
        assert previous.status == "failed"
        if corrects:
            assert correction.status == "stuck" and not final_failure
            approval, = repo.list(Approval, task_id=task.id)
            assert approval.tool_name == OUTLINE_TOOL and approval.arguments["draft"] == valid["question"]
        else:
            assert correction.status == "failed" and not repo.list(Approval, task_id=task.id)
            failure, = final_failure
            assert failure.payload["reason"] == reason and not failure.payload["retryable"]
            assert not failure.payload["will_retry"]
    finally:
        await scheduler.close()


@pytest.mark.parametrize("restart", [False, True])
async def test_outline_correction_survives_usage_continue(repo, tmp_path, monkeypatch, restart):
    limits = UsageGuardLimits(task_tokens=7, task_requests=None, daily_tokens=None)
    scheduler, guard, _, _ = setup(repo, tmp_path, limits=limits)
    task, _, first = make_task(repo, budget=Budget(max_seconds=OUTLINE_SECONDS + 1))
    malformed = ("finish", {"status": "stuck", "need": "approval", "question": "Only one line"})
    sends = wire(monkeypatch, reply(call=malformed), reply(call=malformed, usage=None))
    reason = "Outline must contain 3–5 non-empty lines"

    async def resume(active_repo, active_scheduler):
        assert active_scheduler.usage_guard.active_episode(task.id) == episode
        app = create_app(workspace=tmp_path)
        app.state.repo, app.state.scheduler, app.state.router = active_repo, active_scheduler, None
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.post(f"/inbox/{task.id}/actions", json={
                "action": "usage_continue", "episode": episode,
            })
        assert response.status_code == 200 and response.json()["result"]["applied"] is True
        await asyncio.wait_for(active_scheduler.drain(), 10)
        assert len(sends) == 2
        assert f"Correct the previous outline submission: {reason}" in sends[1]["messages"][-1]["content"]
        assert [(run.id, run.status) for run in active_repo.list(Run, task_id=task.id)] == [
            (first.id, "failed"), (correction.id, "failed"),
        ]
        assert events_of(active_repo, "worker.outline_correction_queued") == [queued]
        assert [event.payload["will_retry"] for event in events_of(active_repo, "run.failed")] == [True, False]
        assert not active_repo.list(Approval, task_id=task.id)

    try:
        scheduler._spawn(first)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert len(sends) == 1
        episode = guard.active_episode(task.id)
        assert episode is not None
        failed, correction = repo.list(Run, task_id=task.id)
        assert failed.status == "failed" and correction.status == "pending"
        queued, = events_of(repo, "worker.outline_correction_queued")
        assert queued.trust == "core" and queued.payload == {
            "task_id": task.id, "run_id": first.id, "correction_run_id": correction.id, "outline_error": reason,
        }
        if restart:
            await scheduler.close()
            with closing(Repository(tmp_path / "core.db")) as reopened:
                replacement, _, _, _ = setup(reopened, tmp_path, limits=limits)
                try:
                    await resume(reopened, replacement)
                finally:
                    await replacement.close()
        else:
            await resume(repo, scheduler)
    finally:
        await scheduler.close()


@pytest.mark.parametrize("code", ["budget_blocked", "provider_wait_cancelled"])
@pytest.mark.parametrize("offer_outline", [False, True], ids=["reject-delivery", "accept-outline"])
async def test_blocked_planning_run_still_requires_outline_on_answer(repo, tmp_path, monkeypatch, code, offer_outline):
    usd_block = code == "budget_blocked"
    scheduler, guard, rate, _ = setup(
        repo, tmp_path, usd=UsdLimits(daily_usd=1) if usd_block else None,
        caps=None if usd_block else {"chatflowsai": ProviderLimits(rpm=1)},
    )
    task, _, first = make_task(repo, budget=Budget(max_seconds=OUTLINE_SECONDS + 1))
    outline = "Inspect inputs\nCompare findings\nReview the report"
    response = (reply(call=("finish", {"status": "stuck", "need": "approval", "question": outline}))
                if offer_outline else finish())
    sends = wire(monkeypatch, response, *([] if offer_outline else [finish()]))
    try:
        if not usd_block:
            # Occupy the RPM slot without making a model request.
            permit = await guard.acquire("chatflowsai")
            permit.mark_sent()
            permit.settle()
        scheduler._spawn(first)
        if not usd_block:
            wait, = await wait_for_queue(guard.limiter, bool)
            assert guard.limiter.cancel_wait(wait.id)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert repo.get(Run, first.id).status == "stuck"
        block, = events_of(repo, "worker.model_blocked")
        assert block.trust == "core" and block.payload["run_id"] == first.id
        assert block.payload["code"] == code and block.payload["planning"] is True
        assert not sends and not rows(repo) and not repo.list(Approval, task_id=task.id)

        if usd_block:
            monkeypatch.setattr(guard.ledger, "limits", UsdLimits())
        else:
            rate.advance_to(60)
        context = SimpleNamespace(router=SimpleNamespace(repo=repo))
        answer = await _answer_task(context, {"task_id": task.id, "answer": "Try again"}, "user_typed")
        second = repo.get(Run, answer["run_id"])
        scheduler._spawn(second)
        if not usd_block and not offer_outline:
            await wait_for_queue(guard.limiter, bool)
            rate.advance_to(120)
        await asyncio.wait_for(scheduler.drain(), 10)

        ticket = tmp_path / ".lavender" / "runs" / second.id / "ticket.json"
        assert json.loads(ticket.read_bytes())["context"]["outline_policy"] == "required"
        assert len(sends) == (1 if offer_outline else 2) and not repo.list(Result, task_id=task.id)
        assert events_of(repo, "worker.model_blocked") == [block]
        if offer_outline:
            assert repo.get(Run, second.id).status == "stuck"
            approval, = repo.list(Approval, task_id=task.id)
            assert (approval.tool_name, approval.arguments) == (OUTLINE_TOOL, {"run_id": second.id, "draft": outline})
        else:
            assert repo.get(Run, second.id).status == "failed"
            assert not repo.list(Approval, task_id=task.id)
            first_failure, last_failure = events_of(repo, "run.failed")
            assert "Outline required" in first_failure.payload["reason"] and first_failure.payload["will_retry"]
            assert "Outline required" in last_failure.payload["reason"] and not last_failure.payload["will_retry"]
        assert len(repo.list(Run, task_id=task.id)) == (2 if offer_outline else 3)
    finally:
        await scheduler.close()


def dirty_planning_job(repo, scheduler):
    task, _, run = make_task(repo, budget=Budget(max_seconds=OUTLINE_SECONDS + 1))
    draft = scheduler.worker_runner.draft_dir(task, run)
    draft.mkdir(parents=True)
    (draft / "seed.txt").write_text("baseline", encoding="utf-8")
    output = tool_turn([("write_file", {"path": "seed.txt", "content": "changed"}),
                        ("write_file", {"path": "draft.txt", "content": "new"})])
    return task, run, draft, output


def assert_planning_rollback(repo, task, run, draft):
    assert repo.get(Run, run.id).status == "failed"
    assert not events_of(repo, "worker.model_blocked")
    assert not repo.list(Approval, task_id=task.id)
    card, = events_of(repo, "card.inserted")
    assert card.payload["kind"] == "task_failed"
    assert len(repo.list(Run, task_id=task.id)) == 1
    assert {effect.resource_key for effect in repo.list(SideEffect, run_id=run.id)} == {
        "file:seed.txt", "file:draft.txt",
    }
    assert (draft / "seed.txt").read_text(encoding="utf-8") == "baseline"
    assert not (draft / "draft.txt").exists()
    failure, = events_of(repo, "run.failed")
    reason = failure.payload["reason"]
    assert "The outline Run must not change the draft or perform side effects" in reason
    assert failure.payload["retryable"] is False and failure.payload["will_retry"] is False
    return reason


@pytest.mark.parametrize("block", ["budget", "cancel", "cancel-with-shared-tamper"])
async def test_dirty_planning_run_rolls_back_on_model_block(repo, tmp_path, monkeypatch, block):
    usd_block = block == "budget"
    scheduler, guard, _, _ = setup(
        repo, tmp_path, usd=UsdLimits(daily_usd=1) if usd_block else None,
        caps=None if usd_block else {"chatflowsai": ProviderLimits(rpm=1)},
    )
    task, run, draft, output = dirty_planning_job(repo, scheduler)
    if usd_block:
        # Permit the first request with a verified bound. Its unknown final cost keeps
        # the second request from being authorized under the explicit daily hard cap.
        load = runner_module.load_model

        def with_bound(value):
            model = load(value)
            model.usd_bound = BOUND
            return model

        monkeypatch.setattr(runner_module, "load_model", with_bound)
    sends = wire(monkeypatch, output)
    shared = scheduler.worker_runner.shared_dir(task)
    try:
        scheduler._spawn(run)
        if not usd_block:
            wait, = await wait_for_queue(guard.limiter, bool)
            assert wait.reasons == ("rpm",) and (draft / "draft.txt").exists()
            if block == "cancel-with-shared-tamper":
                shared.mkdir()
                (shared / "tampered.txt").write_text("tampered", encoding="utf-8")
            assert guard.limiter.cancel_wait(wait.id)
        await asyncio.wait_for(scheduler.drain(), 10)
        assert len(sends) == len(rows(repo)) == 1
        reason = assert_planning_rollback(repo, task, run, draft)
        assert not shared.exists()
        assert ("modify read-only shared/" in reason) == (block == "cancel-with-shared-tamper")
    finally:
        await scheduler.close()


async def test_usage_paused_dirty_planning_run_fails_before_next_admission(repo, tmp_path, monkeypatch):
    scheduler, guard, _, wall = setup(repo, tmp_path, limits=UsageGuardLimits(
        task_tokens=7, task_requests=None, daily_tokens=None,
    ))
    task, run, draft, output = dirty_planning_job(repo, scheduler)
    sends = wire(monkeypatch, output)
    acquire = guard.acquire
    attempts = []

    async def watch_acquire(provider, *, source="core", task_id=None):
        attempts.append(task_id)
        return await acquire(provider, source=source, task_id=task_id)

    monkeypatch.setattr(guard, "acquire", watch_acquire)
    try:
        scheduler._spawn(run)
        await asyncio.wait_for(scheduler.drain(), 10)
        episode = guard.active_episode(task.id)
        assert episode and attempts == [task.id]
        assert len(sends) == len(rows(repo)) == 1
        assert_planning_rollback(repo, task, run, draft)

        wall.advance()
        assert await scheduler.decide_usage_pause(task, episode, "continue", trust="user_typed")
        await asyncio.wait_for(scheduler.drain(), 10)
        assert repo.get(Run, run.id).status == "failed" and len(repo.list(Run, task_id=task.id)) == 1
        assert len(sends) == 1
    finally:
        await scheduler.close()


async def test_legacy_local_worker_keeps_protocol_while_guard_prevents_paused_and_cancelled_launches(repo, tmp_path):
    guard, _, wall = managed(repo, usd=UsdLimits(daily_usd=0), limits=UsageGuardLimits(
        task_tokens=None, task_requests=1, daily_tokens=None,
    ))
    script = write_worker(tmp_path, "legacy.py", """
        import os, sys
        assert len(sys.argv) == 2 and 'LAVENDER_MODEL_API_KEY' not in os.environ
        print('{"type":"usage","usage":{"input_tokens":5}}')
        print('{"type":"report","status":"delivered","summary":"local read"}')
    """)
    scheduler = Scheduler(repo, tmp_path, now=wall, worker_runner=worker_runner(repo, tmp_path, script))
    scheduler.usage_guard = guard
    task, _, run = make_task(repo)
    stopped, _, stopped_run = make_task(repo)
    repo.update_task(stopped.id, status="cancelled")
    receipt(guard, "old-1", task=task)
    receipt(guard, "old-2", task=task)
    try:
        scheduler._spawn_pending()
        assert scheduler._running == {} and repo.get(Run, run.id).status == "pending"
        assert repo.get(Run, stopped_run.id).status == "cancelled"
        assert await scheduler.decide_usage_pause(task, guard.active_episode(task.id), "continue", trust="user_typed")
        await asyncio.wait_for(scheduler.drain(), 10)
        assert repo.get(Run, run.id).status == "delivered" and repo.get(Run, run.id).usage.input_tokens == 5
        assert len(rows(repo)) == 2  # no synthetic receipt for a legacy aggregate
    finally:
        await scheduler.close()
