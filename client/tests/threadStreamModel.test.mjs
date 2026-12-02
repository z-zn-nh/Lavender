import assert from "node:assert/strict";
import test from "node:test";
import { computeThreadDiffStats, projectThreadStream } from "../src/threadStreamModel.ts";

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

test("empty events and empty approvals return isEmpty: true with zeroed diff stats", () => {
  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "Fix lint",
    isRunning: false,
    events: [],
    approvals: [],
    threadDiff: null,
  });

  assert.equal(result.isEmpty, true);
  assert.deepEqual(result.items, []);
  assert.deepEqual(result.diffStats, { fileCount: 0, additions: 0, deletions: 0 });
});

test("falls back to thread goal user item when events lack threads.created", () => {
  const result = projectThreadStream({
    threadId: "thread-1",
    goal: "Inspect repository",
    isRunning: true,
    events: [makeEvent(1, "run.started", { run_id: "run-1" })],
    approvals: [],
    threadDiff: null,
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
    threadDiff: null,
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
    threadDiff: null,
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
    threadDiff: null,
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
    threadDiff: null,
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

test("computeThreadDiffStats counts files and diff additions/deletions excluding headers", () => {
  assert.deepEqual(
    computeThreadDiffStats({
      thread_id: "thread-1",
      scope: "worktree",
      state: "unavailable",
      reason: "no_git",
      base_commit: null,
      files: [{ path: "a.ts", change: "modified", content: "patch", patch: "+foo\n-bar\n" }],
      truncated: false,
    }),
    { fileCount: 0, additions: 0, deletions: 0 },
  );

  const patchA = [
    "--- a/src/a.ts",
    "+++ b/src/a.ts",
    "@@ -1,3 +1,4 @@",
    " const x = 1;",
    "-const y = 2;",
    "+const y = 3;",
    "+const z = 4;",
  ].join("\n");

  const stats = computeThreadDiffStats({
    thread_id: "thread-1",
    scope: "worktree",
    state: "ready",
    reason: null,
    base_commit: "a".repeat(40),
    files: [
      { path: "src/a.ts", change: "modified", content: "patch", patch: patchA },
      { path: "assets/logo.png", change: "modified", content: "binary", patch: null },
    ],
    truncated: false,
  });

  assert.deepEqual(stats, { fileCount: 2, additions: 2, deletions: 1 });
});
