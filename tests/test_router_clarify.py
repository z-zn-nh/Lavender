"""W4f tests: deterministic ambiguous-reference ask-back for hot dossiers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from lavender.model import ChatResponse, Classification, FakeModelClient, ToolCall
from lavender.models import Approval, Brief, Handle, Mandate, Message, Result, Run, Task
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.tasks import Scheduler
from lavender.tasks.tools import worker_task_tools

from conftest import classify


def _replies(repo, conversation_id: str = "chat"):
    return [
        event for event in repo.events(conversation_id=conversation_id)
        if event.kind == "reply.created"
    ]


def _make_router(repo, tmp_path, script, *, now=None):
    workspace = tmp_path / "workspace"
    scheduler = Scheduler(repo, workspace, now=now) if now is not None else Scheduler(repo, workspace)
    router = Router(
        repo,
        FakeModelClient(script),
        worker_task_tools(),
        workspace,
        scheduler=scheduler,
    )
    return router, scheduler


async def _seed_worker_dossier(router, repo, goal: str, prompt_text: str, *, status: str = "running") -> str:
    msg, _ = repo.receive_message("chat", prompt_text)
    repo.classify(msg.id, "new_work")
    tool = router.tools["create_worker_task"]
    created = await tool.execute(
        ToolContext(router, "chat", tool, {"goal": goal}, [msg.id], TurnState()),
        {"goal": goal},
    )
    repo.reply("chat", "已开始。", [msg.id])
    repo.update_task(created["task_id"], status=status)
    return created["task_id"]


async def test_two_hot_matches_ask_once(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            classify("correction"),
        ],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "整理周报\n附加说明 token=secret123456", "去整理周报")
        t2 = await _seed_worker_dossier(router, repo, "重构登录模块", "重构登录模块")
        events_before = len(repo.events(conversation_id="chat"))
        mandates_before = repo.connection.execute("SELECT COUNT(*) FROM mandates").fetchone()[0]

        m1, _ = repo.receive_message("chat", "把这个输出格式改掉")
        assert await router.run_turn("chat")

        # Only classify ran; deterministic gate replied once without invoking _act.
        assert [req.phase for req in router.model.requests] == ["classify"]
        replied = _replies(repo)
        assert len(replied) == 3  # 2 from seeding + 1 clarify reply
        clarify = replied[-1]
        assert clarify.trust == "core"
        assert clarify.payload["waiting_user"] is True
        assert clarify.payload["message_ids"] == [m1.id]

        text = clarify.payload["text"]
        assert "整理周报" in text
        assert "重构登录模块" in text
        assert "secret123456" not in text
        assert "[REDACTED]" in text
        for task in repo.list(Task):
            assert task.id not in text
        for brief in repo.list(Brief):
            assert brief.id not in text
        for run in repo.list(Run):
            assert run.id not in text
        assert m1.id not in text

        assert repo.get(Message, m1.id).state == "waiting_user"
        assert repo.connection.execute("SELECT COUNT(*) FROM mandates").fetchone()[0] == mandates_before
        new_events = repo.events(conversation_id="chat")[events_before:]
        assert not [
            e for e in new_events
            if e.kind in {"mandates.created", "mandate.versioned", "pi.wake", "run.started", "router.quote"}
        ]
        # Waiting alone never spins another model call.
        assert not await router.run_turn("chat")
        assert len(router.model.requests) == 1

        # A batch of two ambiguous messages in one turn also emits only one clarify reply.
        m2, _ = repo.receive_message("chat", "算了再调整一下")
        m3, _ = repo.receive_message("chat", "顺便加个校验")
        assert await router.run_turn("chat")
        assert len(_replies(repo)) == 4
        batch_clarify = _replies(repo)[-1]
        assert batch_clarify.trust == "core"
        assert batch_clarify.payload["waiting_user"] is True
        assert batch_clarify.payload["message_ids"] == [m2.id, m3.id]
    finally:
        await router.close()
        await scheduler.close()


async def test_single_hot_routes_silently(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    t1_holder: dict[str, str] = {}

    def route_to_single(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[ToolCall(
            name="give_feedback",
            arguments={
                "task_id": t1_holder["id"],
                "text": "把阈值调成 80",
                "level": "tune",
            },
        )])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            route_to_single,
            ChatResponse(text="好的，已经按你的要求微调了阈值。"),
        ],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "监控指标告警", "帮我做指标告警")
        t1_holder["id"] = t1

        # Non-candidates must not trigger ambiguity: warm, cold, background, cancelled, other-conversation.
        warm = repo.add(Task(
            conversation_id="chat",
            goal="旧调研",
            status="completed",
            created_at=now - timedelta(hours=30),
            viewed_at=now - timedelta(hours=2),
        ))
        repo.add(Result(task_id=warm.id, summary="旧结果", created_at=now - timedelta(hours=25)))
        cold = repo.add(Task(
            conversation_id="chat",
            goal="冷归档",
            status="completed",
            created_at=now - timedelta(days=10),
            viewed_at=now - timedelta(days=9),
        ))
        repo.add(Result(task_id=cold.id, summary="冷结果", created_at=now - timedelta(days=10)))
        repo.add(Task(conversation_id="chat", goal="后台任务", kind="background", status="running"))
        repo.add(Task(conversation_id="chat", goal="已取消任务", status="cancelled"))
        repo.add(Task(conversation_id="other", goal="别的会话热任务", status="running"))

        m_corr, _ = repo.receive_message("chat", "把阈值调成 80")
        assert await router.run_turn("chat")

        assert [req.phase for req in router.model.requests] == ["classify", "act", "act"]
        all_replies = _replies(repo)
        assert len(all_replies) == 2  # 1 seed + 1 final answer; zero clarify replies
        final_reply = all_replies[-1]
        assert final_reply.payload["waiting_user"] is False
        assert "哪件事" not in final_reply.payload["text"]
        assert repo.get(Message, m_corr.id).state == "answered"

        quotes = [e for e in repo.events(conversation_id="chat") if e.kind == "router.quote"]
        assert len(quotes) == 1
        assert quotes[0].trust == "user_typed"
        assert quotes[0].payload["task_id"] == t1
        assert quotes[0].payload["quote"] == "把阈值调成 80"
        assert repo.current_mandate(t1).version == 1
    finally:
        await router.close()
        await scheduler.close()


async def test_answer_forwards_original_correction(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    target: dict[str, str] = {}
    pending_correction: dict[str, str] = {}

    def forward_answer(request):
        assert request.phase == "classify"
        return ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="correction",
                forward_message_id=pending_correction["id"],
            )
            for msg in request.messages
        ])

    def apply_turn(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[ToolCall(
            name="give_feedback",
            arguments={
                "task_id": target["id"],
                "text": "把输出格式改为 JSON",
                "level": "turn",
                "goal": "重构登录模块并输出 JSON",
            },
        )])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            forward_answer,
            apply_turn,
            ChatResponse(text="好，已改用 JSON 输出。"),
        ],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "整理周报", "整理周报")
        t2 = await _seed_worker_dossier(router, repo, "重构登录模块", "重构登录模块")
        target["id"] = t2

        m1, _ = repo.receive_message("chat", "把输出改成 JSON")
        pending_correction["id"] = m1.id
        assert await router.run_turn("chat")
        assert repo.get(Message, m1.id).state == "waiting_user"

        m2, _ = repo.receive_message("chat", "第二个，重构登录模块")
        assert await router.run_turn("chat")

        assert [req.phase for req in router.model.requests] == ["classify", "classify", "act", "act"]
        forwarded = [e for e in repo.events(conversation_id="chat") if e.kind == "correction.forwarded"]
        assert len(forwarded) == 1
        assert forwarded[0].trust == "core"
        assert forwarded[0].payload == {"message_id": m1.id, "answer_message_id": m2.id}

        # Both original correction and clarifying answer were forwarded in chronological order.
        mandate_t2 = repo.current_mandate(t2)
        assert mandate_t2.version == 2
        assert mandate_t2.source_message_ids == [m1.id, m2.id]
        assert mandate_t2.original_quote == f"{m1.content}\n{m2.content}"
        assert mandate_t2.created_by == "user_typed"
        assert repo.current_mandate(t1).version == 1
        assert repo.get(Message, m1.id).state == "answered"
        assert repo.get(Message, m2.id).state == "answered"
    finally:
        await router.close()
        await scheduler.close()


async def test_warm_dossiers_not_candidates(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    hot1_holder: dict[str, str] = {}

    def tune_hot1(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[ToolCall(
            name="give_feedback",
            arguments={
                "task_id": hot1_holder["id"],
                "text": "改成表格展示",
                "level": "tune",
            },
        )])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            # Case 1: 1 hot + 1 warm + 1 cold -> silent route to hot1
            classify("correction"),
            tune_hot1,
            ChatResponse(text="已按表格展示。"),
            # Case 2: 2 hot + 1 warm + 1 cold -> clarify lists ONLY the 2 hot titles
            classify("ambiguous"),
        ],
        now=lambda: now,
    )
    try:
        hot1 = await _seed_worker_dossier(router, repo, "热点任务甲", "做热点任务甲")
        hot1_holder["id"] = hot1

        warm = repo.add(Task(
            conversation_id="chat",
            goal="温存调研标题",
            status="completed",
            created_at=now - timedelta(hours=30),
            viewed_at=now - timedelta(hours=2),
        ))
        repo.add(Result(task_id=warm.id, summary="温存结果", created_at=now - timedelta(hours=25)))

        cold = repo.add(Task(
            conversation_id="chat",
            goal="冷归档标题",
            status="completed",
            created_at=now - timedelta(days=10),
            viewed_at=now - timedelta(days=9),
        ))
        repo.add(Result(task_id=cold.id, summary="冷结果", created_at=now - timedelta(days=10)))

        # Case 1: 1 hot + 1 warm + 1 cold routes silently to hot1 without asking.
        m1, _ = repo.receive_message("chat", "改成表格展示")
        assert await router.run_turn("chat")
        assert repo.get(Message, m1.id).state == "answered"
        assert "温存调研标题" not in _replies(repo)[-1].payload["text"]
        assert "冷归档标题" not in _replies(repo)[-1].payload["text"]

        # Case 2: add 2nd hot dossier -> ask-back lists ONLY hot1 & hot2.
        await _seed_worker_dossier(router, repo, "热点任务乙", "做热点任务乙")
        m2, _ = repo.receive_message("chat", "把这个改一下")
        assert await router.run_turn("chat")

        clarify_text = _replies(repo)[-1].payload["text"]
        assert _replies(repo)[-1].payload["waiting_user"] is True
        assert repo.get(Message, m2.id).state == "waiting_user"
        assert "热点任务甲" in clarify_text
        assert "热点任务乙" in clarify_text
        assert "温存调研标题" not in clarify_text
        assert "冷归档标题" not in clarify_text
    finally:
        await router.close()
        await scheduler.close()


async def test_zero_hot_treats_correction_as_question_without_ask_back(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            ChatResponse(text="现在没有进行中的热任务，你是想新建一项工作吗？"),
        ],
        now=lambda: now,
    )
    try:
        # Pending approval forces classify on a desk with 0 hot dossiers and 1 warm dossier.
        warm = repo.add(Task(
            conversation_id="chat",
            goal="已看过的工作",
            status="completed",
            created_at=now - timedelta(hours=30),
            viewed_at=now - timedelta(hours=2),
        ))
        repo.add(Result(task_id=warm.id, summary="完成", created_at=now - timedelta(hours=25)))
        prior, _ = repo.receive_message("chat", "发邮件")
        repo.classify(prior.id, "new_work")
        repo.add(Approval(
            conversation_id="chat",
            tool_name="send",
            action_tiers=["send"],
            message_ids=[prior.id],
            status="pending",
        ))
        repo.reply("chat", "需要确认发送。", [prior.id], waiting_user=True)

        m, _ = repo.receive_message("chat", "改成明天发")
        assert await router.run_turn("chat")

        assert [req.phase for req in router.model.requests] == ["classify", "act"]
        assert repo.get(Message, m.id).classification == "question"
        assert repo.get(Message, m.id).state == "answered"
        assert not any(r.payload.get("waiting_user") for r in _replies(repo)[1:])
    finally:
        await router.close()
        await scheduler.close()


async def test_forwarded_answer_enforces_overturn_and_cold_guards(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    ids: dict[str, str] = {}

    def forward_without_cancel(request):
        assert request.phase == "classify"
        return ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="correction",
                forward_message_id=ids["m1"],
            )
            for msg in request.messages
        ])

    def attempt_overturn_without_auth(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[ToolCall(
            name="give_feedback",
            arguments={"task_id": ids["t1"], "text": "推翻重做", "level": "overturn", "goal": "新方向"},
        )])

    def forward_with_cancel(request):
        assert request.phase == "classify"
        return ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="new_work",
                forward_message_id=ids["m1"],
                cancel_task_ids=[ids["t1"]],
            )
            for msg in request.messages
        ])

    def try_cold_then_authorized_overturn(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[
            ToolCall(
                name="give_feedback",
                arguments={"task_id": ids["cold"], "text": "微调冷任务", "level": "tune"},
            ),
            ToolCall(
                name="give_feedback",
                arguments={"task_id": ids["t1"], "text": "推翻重做", "level": "overturn", "goal": "全新方案"},
            ),
        ])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            forward_without_cancel,
            attempt_overturn_without_auth,
            ChatResponse(text="缺少取消授权，保持原任务不变。"),
            forward_with_cancel,
            try_cold_then_authorized_overturn,
            ChatResponse(text="已取消旧任务并按全新方案重建。"),
        ],
        now=lambda: now,
    )
    try:
        # Use completed/unviewed hot tasks so overturn precondition has no running child/process blockers.
        t1 = await _seed_worker_dossier(router, repo, "方案甲", "做方案甲", status="completed")
        t2 = await _seed_worker_dossier(router, repo, "方案乙", "做方案乙", status="completed")
        cold = repo.add(Task(
            conversation_id="chat",
            goal="冷方案",
            status="completed",
            created_at=now - timedelta(days=10),
            viewed_at=now - timedelta(days=9),
        ))
        repo.add(Brief(task_id=cold.id, version=1, goal=cold.goal))
        ids["t1"] = t1
        ids["t2"] = t2
        ids["cold"] = cold.id

        # Step 1: ambiguous correction triggers ask-back.
        m1, _ = repo.receive_message("chat", "全部推翻重做")
        ids["m1"] = m1.id
        assert await router.run_turn("chat")
        assert repo.get(Message, m1.id).state == "waiting_user"

        # Step 2: forwarding without cancel_task_ids cannot bypass _authorize_cancel.
        m2, _ = repo.receive_message("chat", "我说的是方案甲")
        assert await router.run_turn("chat")
        assert repo.get(Task, t1).status == "completed"
        finished = [e for e in repo.events(conversation_id="chat") if e.kind == "turn.finished"]
        assert finished[-1].payload["tool_results"] == 1
        assert repo.get(Message, m1.id).state == "answered"
        assert repo.get(Message, m2.id).state == "answered"

        # Re-open another waiting_user correction to test authorized overturn + cold rejection.
        # Reset classify expectations cleanly by sending m3->m4.
    finally:
        await router.close()
        await scheduler.close()

    # Second router run verifies authorized overturn and cold rejection cleanly on a fresh correction.
    ids2: dict[str, str] = {}

    def forward_with_cancel2(request):
        return ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="new_work",
                forward_message_id=ids2["m1"],
                cancel_task_ids=[ids2["t1"]],
            )
            for msg in request.messages
        ])

    def try_cold_then_overturn2(request):
        return ChatResponse(tool_calls=[
            ToolCall(
                name="give_feedback",
                arguments={"task_id": ids2["cold"], "text": "微调冷任务", "level": "tune"},
            ),
            ToolCall(
                name="give_feedback",
                arguments={"task_id": ids2["t1"], "text": "推翻重做", "level": "overturn", "goal": "全新方案"},
            ),
        ])

    router2, scheduler2 = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            forward_with_cancel2,
            try_cold_then_overturn2,
            ChatResponse(text="已取消方案甲并按全新方案重建。"),
        ],
        now=lambda: now,
    )
    try:
        # Existing completed unviewed t1, t2 are still hot; cold is still cold.
        ids2["t1"] = t1
        ids2["cold"] = cold.id

        m3, _ = repo.receive_message("chat", "推翻重写成全新方案")
        ids2["m1"] = m3.id
        assert await router2.run_turn("chat")
        assert repo.get(Message, m3.id).state == "waiting_user"

        m4, _ = repo.receive_message("chat", "就是方案甲，停掉重做")
        assert await router2.run_turn("chat")

        assert repo.get(Task, t1).status == "cancelled"
        # Cold task was rejected cleanly with no quotes or mandate changes.
        assert not [
            e for e in repo.events(conversation_id="chat")
            if e.kind == "router.quote" and e.payload.get("task_id") == cold.id
        ]
        assert repo.current_mandate(cold.id) is None

        # New task created by authorized overturn anchors Mandate v1 on verified [m3, m4] in order.
        new_tasks = [
            task for task in repo.list(Task, conversation_id="chat")
            if task.id not in {t1, t2, cold.id}
        ]
        assert len(new_tasks) == 1
        new_mandate = repo.current_mandate(new_tasks[0].id)
        assert new_mandate is not None
        assert new_mandate.version == 1
        assert new_mandate.source_message_ids == [m3.id, m4.id]
        assert new_mandate.original_quote == f"{m3.content}\n{m4.content}"
        assert repo.get(Message, m3.id).state == "answered"
        assert repo.get(Message, m4.id).state == "answered"
    finally:
        await router2.close()
        await scheduler2.close()


async def test_completed_hot_dossier_silent_routing_and_act_binding(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    seen_contexts: list[dict] = []

    def capture_and_tune(request):
        assert request.phase == "act"
        seen_contexts.append(request.context)
        completed_hot = next(item for item in request.context["tasks"] if item["status"] == "completed")
        return ChatResponse(tool_calls=[ToolCall(
            name="give_feedback",
            arguments={
                "task_id": completed_hot["task_id"],
                "text": "补充一条结论",
                "level": "tune",
            },
        )])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            capture_and_tune,
            ChatResponse(text="已补充到刚才的结论里。"),
        ],
        now=lambda: now,
    )
    try:
        t_hot = await _seed_worker_dossier(router, repo, "已完工热点", "整理日报", status="completed")
        t_warm = repo.add(Task(
            conversation_id="chat",
            goal="温存已读任务",
            status="completed",
            created_at=now - timedelta(hours=30),
            viewed_at=now - timedelta(hours=2),
        ))
        repo.add(Result(task_id=t_warm.id, summary="旧结果", created_at=now - timedelta(hours=25)))

        m1, _ = repo.receive_message("chat", "加一段风险提示")
        assert await router.run_turn("chat")

        routed = [e for e in repo.events(conversation_id="chat") if e.kind == "correction.routed"]
        assert len(routed) == 1
        assert routed[0].trust == "core"
        assert routed[0].payload == {"message_id": m1.id, "task_id": t_hot}

        # Completed hot dossier appears in context["tasks"] with ID, while warm stays out and fact_cards stay ID-free.
        assert len(seen_contexts) == 1
        task_ids_in_ctx = {item["task_id"] for item in seen_contexts[0]["tasks"]}
        assert t_hot in task_ids_in_ctx
        assert t_warm.id not in task_ids_in_ctx
        assert all(set(card.keys()) == {"title", "dossier_state", "latest_result"} for card in seen_contexts[0]["fact_cards"])
        assert [e for e in repo.events(conversation_id="chat") if e.kind == "router.quote"][-1].payload["task_id"] == t_hot
    finally:
        await router.close()
        await scheduler.close()

    # Verify _act strictly enforces routed binding: no new task, no other task, no un-leveled give_feedback,
    # and overturn still blocked by W4c _authorize_cancel.
    other = repo.add(Task(conversation_id="chat", goal="冷归档旧单", status="completed",
                          created_at=now - timedelta(days=10), viewed_at=now - timedelta(days=9)))
    repo.add(Brief(task_id=other.id, version=1, goal=other.goal))

    for bad_call in (
        ToolCall(name="create_worker_task", arguments={"goal": "偷建新任务"}),
        ToolCall(name="give_feedback", arguments={"task_id": other.id, "text": "改别的", "level": "tune"}),
        ToolCall(name="give_feedback", arguments={"task_id": t_hot, "text": "绕过level", "mode": "immediate"}),
    ):
        r_bad, s_bad = _make_router(
            repo,
            tmp_path,
            [classify("correction"), ChatResponse(tool_calls=[bad_call])],
            now=lambda: now,
        )
        try:
            tasks_before = len(repo.list(Task, conversation_id="chat"))
            bad_msg, _ = repo.receive_message("chat", "改一下")
            with pytest.raises(ValueError, match="Silently routed corrections"):
                await r_bad.run_turn("chat")
            assert len(repo.list(Task, conversation_id="chat")) == tasks_before
            # Clean up open message so subsequent sub-cases run isolated.
            repo.reply("chat", "cancelled", [bad_msg.id])
        finally:
            await r_bad.close()
            await s_bad.close()

    # Overturn on silent_dossier still goes through _authorize_cancel and is blocked cleanly.
    r_ov, s_ov = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            ChatResponse(tool_calls=[ToolCall(
                name="give_feedback",
                arguments={"task_id": t_hot, "text": "推翻重做", "level": "overturn", "goal": "新目标"},
            )]),
            ChatResponse(text="未获取消授权，保持原任务。"),
        ],
        now=lambda: now,
    )
    try:
        m_ov, _ = repo.receive_message("chat", "重做")
        assert await r_ov.run_turn("chat")
        assert repo.get(Task, t_hot).status == "completed"
        assert repo.get(Message, m_ov.id).state == "waiting_user"
    finally:
        await r_ov.close()
        await s_ov.close()


async def test_handle_and_hot_dossier_priority(tmp_path):
    from lavender.db import Repository

    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    # 1) 1 unbound active handle + 1 hot dossier = 2 candidates -> ask_handle (neither silent_dossier nor handle_correction).
    repo1 = Repository(tmp_path / "case1.db")
    router1, sched1 = _make_router(repo1, tmp_path / "ws1", [classify("ambiguous")], now=lambda: now)
    try:
        h1_msg, _ = repo1.receive_message("chat", "运行慢工具")
        repo1.classify(h1_msg.id, "new_work")
        repo1.start_handle(Handle(conversation_id="chat", tool_name="slow", message_ids=[h1_msg.id]))
        repo1.reply("chat", "处理中。", [h1_msg.id], preserve_wait=True)
        await _seed_worker_dossier(router1, repo1, "热卷宗甲", "做甲")

        m_amb, _ = repo1.receive_message("chat", "改一下配置")
        assert await router1.run_turn("chat")
        assert repo1.get(Message, m_amb.id).state == "waiting_user"
        assert repo1.get(Message, m_amb.id).classification == "correction"
        assert not [e for e in repo1.events(conversation_id="chat") if e.kind in {"correction.routed", "handle.correction"}]
    finally:
        await router1.close()
        await sched1.close()
        repo1.close()

    # 2) Explicit target_handle_id missing active still goes to ask_handle even when 1 hot dossier + forward_message_id exist.
    repo2 = Repository(tmp_path / "case2.db")
    m_wait, _ = repo2.receive_message("chat", "之前那个改一下")
    repo2.classify(m_wait.id, "correction")
    repo2.reply("chat", "哪件？", [m_wait.id], waiting_user=True, trust="core")
    r_miss, s_miss = _make_router(
        repo2,
        tmp_path / "ws2",
        [lambda req: ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="correction",
                target_handle_id="nonexistent-handle",
                forward_message_id=m_wait.id,
            )
            for msg in req.messages
        ])],
        now=lambda: now,
    )
    try:
        await _seed_worker_dossier(r_miss, repo2, "热卷宗甲", "做甲")
        m_miss, _ = repo2.receive_message("chat", "就是那个")
        assert await r_miss.run_turn("chat")
        assert repo2.get(Message, m_miss.id).state == "waiting_user"
        assert not [e for e in repo2.events(conversation_id="chat") if e.kind == "correction.forwarded"]
        assert not [e for e in repo2.events(conversation_id="chat") if e.kind == "correction.routed"]
    finally:
        await r_miss.close()
        await s_miss.close()
        repo2.close()

    # 3) Bound active handle (same task_id as the 1 hot dossier) -> total 1 -> handle_correction without ask_handle.
    repo3 = Repository(tmp_path / "case3.db")
    r_bound, s_bound = _make_router(repo3, tmp_path / "ws3", [classify("correction")], now=lambda: now)
    try:
        t1 = await _seed_worker_dossier(r_bound, repo3, "热卷宗甲", "做甲")
        h_bound_msg, _ = repo3.receive_message("chat", "绑定句柄")
        repo3.classify(h_bound_msg.id, "new_work")
        h_bound = repo3.start_handle(Handle(
            conversation_id="chat",
            tool_name="give_feedback",
            arguments={"task_id": t1},
            message_ids=[h_bound_msg.id],
        ))
        repo3.reply("chat", "执行中。", [h_bound_msg.id], preserve_wait=True)

        m_bound, _ = repo3.receive_message("chat", "顺便改个参数")
        assert await r_bound.run_turn("chat")
        assert repo3.get(Message, m_bound.id).state == "answered"
        assert repo3.get(Message, m_bound.id).target_handle_id == h_bound.id
    finally:
        await r_bound.close()
        await s_bound.close()
        repo3.close()

    # 4) forward_to_act must NOT trigger when >=2 active handles exist (handle ambiguity) without target_handle_id.
    repo4 = Repository(tmp_path / "case4.db")
    for label in ("第一个活跃句柄", "第二个活跃句柄"):
        h_msg, _ = repo4.receive_message("chat", label)
        repo4.classify(h_msg.id, "new_work")
        repo4.start_handle(Handle(conversation_id="chat", tool_name="slow", message_ids=[h_msg.id]))
        repo4.reply("chat", "处理中。", [h_msg.id], preserve_wait=True)

    m_wait2, _ = repo4.receive_message("chat", "改其中一个")
    repo4.classify(m_wait2.id, "correction")
    repo4.reply("chat", "哪件？", [m_wait2.id], waiting_user=True, trust="core")

    r_fwd_amb, s_fwd_amb = _make_router(
        repo4,
        tmp_path / "ws4",
        [lambda req: ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="correction",
                forward_message_id=m_wait2.id,
            )
            for msg in req.messages
        ])],
        now=lambda: now,
    )
    try:
        m_ans, _ = repo4.receive_message("chat", "第二个")
        assert await r_fwd_amb.run_turn("chat")
        assert repo4.get(Message, m_ans.id).state == "waiting_user"
        assert not [e for e in repo4.events(conversation_id="chat") if e.kind == "correction.forwarded"]
    finally:
        await r_fwd_amb.close()
        await s_fwd_amb.close()
        repo4.close()


async def test_forward_replay_rejected(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    pending: dict[str, str] = {}

    def dup_in_batch(request):
        return ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="correction",
                forward_message_id=pending["id"],
            )
            for msg in request.messages
        ])

    def single_forward(request):
        return ChatResponse(classifications=[
            Classification(
                message_id=msg.id,
                kind="correction",
                forward_message_id=pending["id"],
            )
            for msg in request.messages
        ])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            dup_in_batch,
            single_forward,
            single_forward,
        ],
        now=lambda: now,
    )
    try:
        await _seed_worker_dossier(router, repo, "任务一", "做一")
        await _seed_worker_dossier(router, repo, "任务二", "做二")

        m1, _ = repo.receive_message("chat", "改下格式")
        pending["id"] = m1.id
        assert await router.run_turn("chat")
        assert repo.get(Message, m1.id).state == "waiting_user"

        # 1) Same-batch duplicate forward_message_id is rejected before classifying any message.
        m2, _ = repo.receive_message("chat", "第二个")
        m3, _ = repo.receive_message("chat", "还是第二个")
        with pytest.raises(ValueError, match="already been forwarded"):
            await router.classify_unread("chat")
        assert repo.get(Message, m2.id).classification is None
        assert repo.get(Message, m3.id).classification is None

        # Clear m3 so only m2 forwards m1 once (emitting core correction.forwarded while m1 stays waiting_user before _act).
        repo.classify(m3.id, "question")
        repo.reply("chat", "skip", [m3.id])
        await router.classify_unread("chat")
        forwarded = [e for e in repo.events(conversation_id="chat") if e.kind == "correction.forwarded"]
        assert len(forwarded) == 1
        assert repo.get(Message, m1.id).state == "waiting_user"

        # 2) Re-forwarding m1 while it still has state='waiting_user' is rejected by core ledger replay guard.
        m4, _ = repo.receive_message("chat", "再转发一次 m1")
        with pytest.raises(ValueError, match="already been forwarded"):
            await router.classify_unread("chat")
        assert repo.get(Message, m4.id).classification is None
        assert len([e for e in repo.events(conversation_id="chat") if e.kind == "correction.forwarded"]) == 1
    finally:
        await router.close()
        await scheduler.close()


async def test_mixed_batch_splits_routed_and_non_routed_without_message_ids(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    ids: dict[str, str] = {}

    def classify_mixed(request):
        assert request.phase == "classify"
        by_content = {msg.content: msg.id for msg in request.messages}
        return ChatResponse(classifications=[
            Classification(message_id=by_content["把热卷宗改成 CSV"], kind="ambiguous"),
            Classification(message_id=by_content["顺便建个新任务"], kind="new_work"),
        ])

    def act_mixed(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[
            ToolCall(
                name="give_feedback",
                arguments={"task_id": ids["t1"], "text": "改成 CSV", "level": "tune"},
            ),
            ToolCall(
                name="create_worker_task",
                arguments={"goal": "新建独立清理任务"},
            ),
        ])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [classify_mixed, act_mixed, ChatResponse(text="已微调热卷宗并新建独立任务。")],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "热点甲", "做热点甲")
        ids["t1"] = t1

        m_routed, _ = repo.receive_message("chat", "把热卷宗改成 CSV")
        m_plain, _ = repo.receive_message("chat", "顺便建个新任务")
        assert await router.run_turn("chat")

        quotes = [e for e in repo.events(conversation_id="chat") if e.kind == "router.quote"]
        assert len(quotes) == 1
        assert quotes[0].payload["task_id"] == t1
        assert quotes[0].payload["source_message_ids"] == [m_routed.id]

        new_tasks = [t for t in repo.list(Task, conversation_id="chat") if t.id != t1]
        assert len(new_tasks) == 1
        new_mandate = repo.current_mandate(new_tasks[0].id)
        assert new_mandate is not None
        assert new_mandate.source_message_ids == [m_plain.id]
        assert repo.get(Message, m_routed.id).state == "answered"
        assert repo.get(Message, m_plain.id).state == "answered"
    finally:
        await router.close()
        await scheduler.close()


async def test_cross_turn_waiting_user_routed_does_not_block_new_normal_message(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            # Turn 1: m1 routed silently to t1, _act asks a clarifying question (waiting_user=True).
            classify("ambiguous"),
            ChatResponse(text="要改成哪种格式？", waiting_user=True),
            # Turn 2: normal message m2 arrives while m1 is waiting_user; empty message_ids must exclude m1.
            classify("new_work"),
            ChatResponse(tool_calls=[ToolCall(name="create_worker_task", arguments={"goal": "独立新任务"})]),
            ChatResponse(text="好，已新建独立任务。"),
        ],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "热点甲", "做热点甲")

        m1, _ = repo.receive_message("chat", "改下热点甲格式")
        assert await router.run_turn("chat")
        assert repo.get(Message, m1.id).state == "waiting_user"

        m2, _ = repo.receive_message("chat", "另外帮我做个新东西")
        assert await router.run_turn("chat")

        new_tasks = [t for t in repo.list(Task, conversation_id="chat") if t.id != t1]
        assert len(new_tasks) == 1
        new_mandate = repo.current_mandate(new_tasks[0].id)
        assert new_mandate is not None
        assert new_mandate.source_message_ids == [m2.id]
        assert repo.get(Message, m2.id).state == "answered"
        assert repo.get(Message, m1.id).state == "waiting_user"
        assert _replies(repo)[-1].payload["message_ids"] == [m2.id]
    finally:
        await router.close()
        await scheduler.close()


async def test_multiple_routed_targets_bind_independently_in_one_turn(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    ids: dict[str, str] = {}

    def act_both_routed(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[
            ToolCall(name="give_feedback", arguments={"task_id": ids["t1"], "text": "微调一", "level": "tune"}),
            ToolCall(name="give_feedback", arguments={"task_id": ids["t2"], "text": "转向二", "level": "turn", "goal": "更新任务二"}),
        ])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            # Turn 1: only t1 is hot -> m1 routed to t1, _act waits on user.
            classify("ambiguous"),
            ChatResponse(text="需要补充哪项细节？", waiting_user=True),
            # Turn 2: t1 became warm (viewed + aged), only t2 is hot -> m2 routed to t2; _act updates both.
            classify("correction"),
            act_both_routed,
            ChatResponse(text="两件事都已分别按你的要求更新。"),
        ],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "卷宗一", "做一", status="completed")
        ids["t1"] = t1

        m1, _ = repo.receive_message("chat", "微调卷宗一")
        assert await router.run_turn("chat")
        assert repo.get(Message, m1.id).state == "waiting_user"

        # Transition t1 to warm (viewed 2h ago) so only t2 is hot in Turn 2.
        for run in repo.list(Run, task_id=t1):
            repo.update_run(run.id, status="delivered", created_at=now - timedelta(hours=25))
        repo.update_task(t1, created_at=now - timedelta(hours=30), viewed_at=now - timedelta(hours=2))
        repo.add(Result(task_id=t1, summary="一已完成", created_at=now - timedelta(hours=25)))
        t2 = await _seed_worker_dossier(router, repo, "卷宗二", "做二")
        ids["t2"] = t2

        m2, _ = repo.receive_message("chat", "把卷宗二目标改掉")
        assert await router.run_turn("chat")

        quotes = [e for e in repo.events(conversation_id="chat") if e.kind == "router.quote"]
        assert len(quotes) == 2
        by_task = {e.payload["task_id"]: e.payload["source_message_ids"] for e in quotes}
        assert by_task[t1] == [m1.id]
        assert by_task[t2] == [m2.id]
        assert repo.current_mandate(t2).version == 2
        assert repo.current_mandate(t2).source_message_ids == [m2.id]
        assert repo.get(Message, m1.id).state == "answered"
        assert repo.get(Message, m2.id).state == "answered"
    finally:
        await router.close()
        await scheduler.close()

    from lavender.db import Repository

    # Case A: When only routed messages remain, calling a non-give_feedback tool is still rejected.
    bad_repo1 = Repository(tmp_path / "bad_only_routed.db")
    r_bad1, s_bad1 = _make_router(
        bad_repo1,
        tmp_path / "ws_bad1",
        [
            classify("ambiguous"),
            ChatResponse(tool_calls=[ToolCall(name="create_worker_task", arguments={"goal": "越界新建"})]),
        ],
        now=lambda: now,
    )
    try:
        await _seed_worker_dossier(r_bad1, bad_repo1, "唯一热卷宗", "做唯一热卷宗")
        bad_repo1.receive_message("chat", "只剩这条路由消息")
        with pytest.raises(ValueError, match="Silently routed corrections"):
            await r_bad1.run_turn("chat")
    finally:
        await r_bad1.close()
        await s_bad1.close()
        bad_repo1.close()

    # Case B: Explicitly naming two routed messages targeting different dossiers in a single call is rejected.
    bad_repo2 = Repository(tmp_path / "bad_explicit_multi.db")
    bad_ids: dict[str, str] = {}

    def explicit_cross_target(request):
        return ChatResponse(tool_calls=[ToolCall(
            name="give_feedback",
            arguments={"task_id": bad_ids["t2"], "text": "混绑", "level": "tune"},
            message_ids=[bad_ids["m1"], bad_ids["m2"]],
        )])

    r_bad2, s_bad2 = _make_router(
        bad_repo2,
        tmp_path / "ws_bad2",
        [
            classify("ambiguous"),
            ChatResponse(text="补充哪一项？", waiting_user=True),
            classify("correction"),
            explicit_cross_target,
        ],
        now=lambda: now,
    )
    try:
        bt1 = await _seed_worker_dossier(r_bad2, bad_repo2, "卷宗甲", "做甲", status="completed")
        bad_ids["t1"] = bt1
        bm1, _ = bad_repo2.receive_message("chat", "微调甲")
        bad_ids["m1"] = bm1.id
        assert await r_bad2.run_turn("chat")

        for run in bad_repo2.list(Run, task_id=bt1):
            bad_repo2.update_run(run.id, status="delivered", created_at=now - timedelta(hours=25))
        bad_repo2.update_task(bt1, created_at=now - timedelta(hours=30), viewed_at=now - timedelta(hours=2))
        bad_repo2.add(Result(task_id=bt1, summary="甲完成", created_at=now - timedelta(hours=25)))
        bt2 = await _seed_worker_dossier(r_bad2, bad_repo2, "卷宗乙", "做乙")
        bad_ids["t2"] = bt2
        bm2, _ = bad_repo2.receive_message("chat", "微调乙")
        bad_ids["m2"] = bm2.id

        with pytest.raises(ValueError, match="Silently routed corrections"):
            await r_bad2.run_turn("chat")
    finally:
        await r_bad2.close()
        await s_bad2.close()
        bad_repo2.close()


async def test_mixed_batch_omitted_give_feedback_keeps_routed_waiting_user(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    def classify_mixed(request):
        assert request.phase == "classify"
        by_content = {msg.content: msg.id for msg in request.messages}
        return ChatResponse(classifications=[
            Classification(message_id=by_content["把热卷宗改成导出 JSON"], kind="ambiguous"),
            Classification(message_id=by_content["顺便建个新任务"], kind="new_work"),
        ])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify_mixed,
            # _act executes only create_worker_task and omits give_feedback for m_routed.
            ChatResponse(tool_calls=[ToolCall(name="create_worker_task", arguments={"goal": "独立新任务"})]),
            ChatResponse(text="已新建独立任务。"),
        ],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "热点甲", "做热点甲")

        m_routed, _ = repo.receive_message("chat", "把热卷宗改成导出 JSON")
        m_plain, _ = repo.receive_message("chat", "顺便建个新任务")
        assert await router.run_turn("chat")

        assert repo.get(Message, m_plain.id).state == "answered"
        assert repo.get(Message, m_routed.id).state == "waiting_user"
        assert not [e for e in repo.events(conversation_id="chat") if e.kind == "router.quote"]

        new_tasks = [t for t in repo.list(Task, conversation_id="chat") if t.id != t1]
        assert len(new_tasks) == 1
        assert repo.current_mandate(new_tasks[0].id).source_message_ids == [m_plain.id]

        replies = _replies(repo)
        answer_reply = next(r for r in replies if r.payload["text"] == "已新建独立任务。")
        assert answer_reply.payload["message_ids"] == [m_plain.id]
        follow_up = replies[-1]
        assert follow_up.trust == "core"
        assert follow_up.payload["waiting_user"] is True
        assert follow_up.payload["message_ids"] == [m_routed.id]
    finally:
        await router.close()
        await scheduler.close()


async def test_pure_routed_turn_empty_or_plain_reply_stays_waiting_user_without_false_confirm(tmp_path):
    from lavender.db import Repository

    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    for case_name, act_response in (
        ("empty_reply", ChatResponse(text="", waiting_user=False)),
        ("false_confirm_text", ChatResponse(text="已经按你的要求改好了。", waiting_user=False)),
    ):
        case_repo = Repository(tmp_path / f"{case_name}.db")
        router, scheduler = _make_router(
            case_repo,
            tmp_path / f"ws_{case_name}",
            [classify("ambiguous"), act_response],
            now=lambda: now,
        )
        try:
            await _seed_worker_dossier(router, case_repo, "热点甲", "做热点甲")
            m1, _ = case_repo.receive_message("chat", "把参数改一下")
            assert await router.run_turn("chat")

            assert case_repo.get(Message, m1.id).state == "waiting_user"
            assert not [e for e in case_repo.events(conversation_id="chat") if e.kind == "router.quote"]
            replies = _replies(case_repo)
            assert not any("已经按你的要求改好了" in r.payload["text"] for r in replies)
            follow_up = replies[-1]
            assert follow_up.trust == "core"
            assert follow_up.payload["waiting_user"] is True
            assert follow_up.payload["message_ids"] == [m1.id]
        finally:
            await router.close()
            await scheduler.close()
            case_repo.close()


async def test_routed_give_feedback_error_then_plain_text_stays_waiting_user(repo, tmp_path):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    ids: dict[str, str] = {}

    def failing_give_feedback(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[ToolCall(
            name="give_feedback",
            arguments={
                "task_id": ids["t1"],
                "text": "   ",
                "level": "tune",
            },
        )])

    router, scheduler = _make_router(
        repo,
        tmp_path,
        [
            classify("ambiguous"),
            failing_give_feedback,
            ChatResponse(text="已经帮你微调完成了。", waiting_user=False),
        ],
        now=lambda: now,
    )
    try:
        t1 = await _seed_worker_dossier(router, repo, "热点甲", "做热点甲")
        ids["t1"] = t1

        m1, _ = repo.receive_message("chat", "微调一下参数")
        assert await router.run_turn("chat")

        assert repo.get(Message, m1.id).state == "waiting_user"
        assert not [e for e in repo.events(conversation_id="chat") if e.kind == "router.quote"]
        replies = _replies(repo)
        assert not any("已经帮你微调完成了" in r.payload["text"] for r in replies)
        follow_up = replies[-1]
        assert follow_up.trust == "core"
        assert follow_up.payload["waiting_user"] is True
        assert follow_up.payload["message_ids"] == [m1.id]
    finally:
        await router.close()
        await scheduler.close()


