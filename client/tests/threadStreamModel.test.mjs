import assert from "node:assert/strict";
import test from "node:test";
import { projectThreadStream } from "../src/threadStreamModel.ts";

function makeEvent(id, kind, payload = {}, created_at = `2026-12-02T10:00:${String(id).padStart(2, "0")}Z`) {
  return {
    id,
    conversation_id: "conv-1",
    kind,
    trust: "core",
    payload,
    created_at,
  };
}

function makeApproval(id, status = "pending", created_at = "2026-12-02T10:00:05Z") {
  return {
    id,
    created_at,
    conversation_id: "conv-1",
    tool_name: "shell",
    arguments: { command: "rm -rf build" },
    action_tiers: ["delete"],
    message_ids: [],
    handle_id: null,
    thread_id: "thread-1",
    status,
  };
}

test("empty events and empty approvals return isEmpty: true with empty items", () => {
  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "Fix lint",
    isRunning: false,
    events: [],
    approvals: [],
  });

  assert.equal(result.isEmpty, true);
  assert.deepEqual(result.items, []);
});

test("falls back to thread goal user item when events lack threads.created", () => {
  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "Inspect repository",
    isRunning: true,
    events: [makeEvent(1, "run.started", { run_id: "run-1" })],
    approvals: [],
  });

  assert.equal(result.isEmpty, false);
  assert.equal(result.items.length, 2);
  assert.deepEqual(result.items[0], {
    id: "user:goal:thread-1",
    kind: "user",
    text: "Inspect repository",
    createdAt: "2026-12-02T10:00:01Z",
  });
  assert.equal(result.items[1].kind, "work_group");
  assert.equal(result.items[1].isRunning, true);
});

test("projects chronological user messages, deduplicates assistant replies per run_id, and groups work steps", () => {
  const events = [
    makeEvent(5, "result.created", { run_id: "run-1", summary: "Final result", artifacts: ["dist/app.js", ""] }),
    makeEvent(1, "threads.created", { goal: "Initial thread goal" }),
    makeEvent(2, "run.started", { run_id: "run-1" }),
    makeEvent(4, "worker.report", { run_id: "run-1", summary: "Intermediate worker report" }),
    makeEvent(3, "thread.turn_summary", { run_id: "run-1", summary: "Turn summary fallback" }),
    makeEvent(6, "feedback.created", { text: "Follow-up feedback" }),
    makeEvent(7, "thread.prompt_queued", { text: "Queued follow-up" }),
    makeEvent(8, "pi.steer", { text: "Steer instruction" }),
    makeEvent(9, "run.failed", { run_id: "run-2", reason: "Command exited with status 1" }),
  ];

  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "Ignored because threads.created exists",
    isRunning: false,
    events,
    approvals: [],
  });

  assert.equal(result.isEmpty, false);
  assert.deepEqual(
    result.items.map(item => item.kind),
    ["user", "work_group", "assistant", "user", "user", "user", "assistant"],
  );

  assert.equal(result.items[0].text, "Initial thread goal");
  assert.deepEqual(
    result.items[1].steps.map(step => step.kind),
    ["run.started", "thread.turn_summary", "worker.report"],
  );
  assert.equal(result.items[1].isRunning, false);

  // result.created (priority 4) wins over worker.report (3) and thread.turn_summary (2) for run-1
  assert.deepEqual(result.items[2], {
    id: "assistant:5",
    kind: "assistant",
    text: "Final result",
    createdAt: "2026-12-02T10:00:05Z",
    isError: false,
    artifacts: ["dist/app.js"],
  });

  assert.equal(result.items[3].text, "Follow-up feedback");
  assert.equal(result.items[4].text, "Queued follow-up");
  assert.equal(result.items[5].text, "Steer instruction");

  assert.deepEqual(result.items[6], {
    id: "assistant:9",
    kind: "assistant",
    text: "Command exited with status 1",
    createdAt: "2026-12-02T10:00:09Z",
    isError: true,
    artifacts: [],
  });
});

test("folds events preceding threads.created into the first work_group after the initial user goal", () => {
  const events = [
    makeEvent(1, "task.created", { goal: "Setup project" }),
    makeEvent(2, "brief.created", { title: "Worker brief" }),
    makeEvent(3, "threads.created", { goal: "Setup project" }),
    makeEvent(4, "run.started", { run_id: "run-1" }),
    makeEvent(5, "result.created", { run_id: "run-1", summary: "All set" }),
  ];

  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "Setup project",
    isRunning: false,
    events,
    approvals: [],
  });

  assert.deepEqual(
    result.items.map(item => item.kind),
    ["user", "work_group", "assistant"],
  );
  assert.equal(result.items[0].text, "Setup project");
  assert.deepEqual(
    result.items[1].steps.map(step => step.kind),
    ["task.created", "brief.created", "run.started"],
  );
});

test("thread.turn_summary with status failed marks assistant item as isError when no higher candidate exists", () => {
  const result = projectThreadStream({
    threadId: "thread-1",
    events: [
      makeEvent(1, "threads.created", { goal: "Run failing check" }),
      makeEvent(2, "thread.turn_summary", { run_id: "run-fail", summary: "Checks failed", status: "failed" }),
    ],
    approvals: [],
  });

  assert.equal(result.items.length, 2);
  assert.equal(result.items[1].kind, "assistant");
  assert.equal(result.items[1].isError, true);
  assert.equal(result.items[1].text, "Checks failed");
});

test("places inline approvals at matching event anchor without duplicate steps and appends unanchored approvals chronologically", () => {
  const aprAnchored = makeApproval("apr-1", "approved", "2026-12-02T10:00:03Z");
  const aprTailA = makeApproval("apr-2", "pending", "2026-12-02T10:00:10Z");
  const aprTailB = makeApproval("apr-3", "pending", "2026-12-02T10:00:08Z");

  const events = [
    makeEvent(1, "threads.created", { goal: "Deploy script" }),
    makeEvent(2, "run.started", { run_id: "run-1" }),
    makeEvent(3, "approvals.created", { id: "apr-1" }),
    makeEvent(4, "approval.reassigned", { approval_id: "apr-1" }),
    makeEvent(5, "run.cancelled", { run_id: "run-1" }),
  ];

  const result = projectThreadStream({
    threadId: "thread-1",
    isRunning: true,
    events,
    approvals: [aprAnchored, aprTailA, aprTailB],
  });

  assert.deepEqual(
    result.items.map(item => item.kind),
    ["user", "work_group", "approval", "work_group", "approval", "approval"],
  );
  // Duplicate approvals.created / approval.reassigned for apr-1 do not leak into work_group steps
  assert.equal(result.items[1].steps.map(s => s.kind).join(","), "run.started");
  assert.equal(result.items[2].approval.id, "apr-1");
  // Trailing work group ends with run.cancelled, so isRunning stays false
  assert.equal(result.items[3].steps.map(s => s.kind).join(","), "run.cancelled");
  assert.equal(result.items[3].isRunning, false);
  // Unanchored approvals sorted chronologically
  assert.equal(result.items[4].approval.id, "apr-3");
  assert.equal(result.items[5].approval.id, "apr-2");
});

test("F4: needs_you thread renders adapter question as final assistant message after work_group without raw event kinds", () => {
  const events = [
    makeEvent(1, "threads.created", { thread_id: "thread-1", task_id: "task-1" }),
    makeEvent(2, "runs.created", { run_id: "run-1" }),
    makeEvent(3, "thread.message", { speaker: "user", text: "帮我整理 notes.md 的待办" }),
    makeEvent(4, "run.started", { run_id: "run-1" }),
    makeEvent(5, "worker.progress", { run_id: "run-1", message: 'Pi tool read started: {"path": "notes.md"}' }),
    makeEvent(6, "worker.progress", { run_id: "run-1", message: "Pi RPC still running (12s)" }),
    makeEvent(7, "worker.usage", { run_id: "run-1", total_tokens: 1200 }),
    makeEvent(8, "worker.report", { run_id: "run-1", type: "stuck", question: "请问你要按截止日期还是按项目分组？" }),
    makeEvent(9, "thread.state_changed", {
      run_id: "run-1",
      from: "working",
      to: "needs_you",
      reason: "question",
      question: "请问你要按截止日期还是按项目分组？",
    }),
    makeEvent(10, "task.updated", { status: "waiting_user" }),
    makeEvent(11, "card.inserted", { kind: "task_stuck", question: "请问你要按截止日期还是按项目分组？" }),
  ];

  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "帮我整理 notes.md 的待办",
    isRunning: false,
    events,
    approvals: [],
  });

  assert.deepEqual(
    result.items.map(item => item.kind),
    ["user", "work_group", "assistant"],
  );
  assert.equal(result.items[0].text, "帮我整理 notes.md 的待办");
  assert.deepEqual(
    result.items[1].steps.map(step => step.title),
    ["已创建执行轮次", "开始执行轮次", "读取 notes.md"],
  );
  // Raw kinds like card.inserted / task.updated / worker.usage must never leak into steps
  for (const step of result.items[1].steps) {
    assert.ok(!/^[a-z][a-z0-9_]*\.[a-z][a-z0-9_.-]*$/i.test(step.title), `unexpected raw event kind in step title: ${step.title}`);
  }
  const last = result.items[result.items.length - 1];
  assert.equal(last.kind, "assistant");
  assert.equal(last.isError, false);
  assert.equal(last.text, "请问你要按截止日期还是按项目分组？");
});

test("F4: merges B2 history entries (question & enriched text) when event stream omits or truncates text", () => {
  const events = [
    makeEvent(1, "threads.created", { goal: "分析日志" }),
    makeEvent(2, "run.started", { run_id: "run-1" }),
    makeEvent(3, "thread.turn_summary", { run_id: "run-1", summary: "简短摘要" }),
  ];
  const history = [
    {
      event_id: 3,
      created_at: "2026-12-02T10:00:03Z",
      speaker: "adapter",
      kind: "result",
      text: "完整的 8000 字最终回复内容",
      run_id: "run-1",
    },
    {
      event_id: 20,
      created_at: "2026-12-02T10:00:20Z",
      speaker: "adapter",
      kind: "question",
      text: "需要继续检查生产日志吗？",
      run_id: "run-2",
    },
  ];

  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "分析日志",
    isRunning: false,
    events,
    history,
    approvals: [],
  });

  assert.deepEqual(
    result.items.map(item => item.kind),
    ["user", "work_group", "assistant", "assistant"],
  );
  assert.equal(result.items[2].text, "完整的 8000 字最终回复内容");
  assert.equal(result.items[3].text, "需要继续检查生产日志吗？");
});

test("F4: suppresses post-winner turn_summary after result.created and deduplicates paired feedback + thread.message", () => {
  const events = [
    makeEvent(1, "threads.created", { goal: "排查构建失败" }),
    makeEvent(2, "thread.message", { speaker: "user", text: "排查构建失败" }),
    makeEvent(3, "run.started", { run_id: "run-1" }),
    makeEvent(4, "result.created", { run_id: "run-1", summary: "构建已修复" }),
    makeEvent(5, "thread.turn_summary", { run_id: "run-1", summary: "构建已修复" }),
    makeEvent(6, "feedback.created", { text: "再跑一次测试" }),
    makeEvent(7, "task.updated", { status: "running" }),
    makeEvent(8, "runs.created", { run_id: "run-2" }),
    makeEvent(9, "thread.message", { speaker: "user", text: "再跑一次测试" }),
    makeEvent(10, "unknown.internal_event", { note: "raw" }),
    makeEvent(11, "result.created", { run_id: "run-2", summary: "测试全部通过" }),
    // Repeating the same prompt in a later turn after assistant reply must still appear
    makeEvent(12, "feedback.created", { text: "再跑一次测试" }),
  ];

  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "排查构建失败",
    isRunning: false,
    events,
    approvals: [],
  });

  assert.deepEqual(
    result.items.map(item => item.kind),
    ["user", "work_group", "assistant", "user", "work_group", "assistant", "user"],
  );
  assert.equal(result.items[0].text, "排查构建失败");
  assert.equal(result.items[2].text, "构建已修复");
  assert.equal(result.items[3].text, "再跑一次测试");
  assert.deepEqual(result.items[4].steps.map(step => step.title), ["已创建执行轮次"]);
  assert.equal(result.items[5].text, "测试全部通过");
  assert.equal(result.items[6].text, "再跑一次测试");
});
