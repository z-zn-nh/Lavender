import assert from "node:assert/strict";
import { test } from "node:test";
import { projectThreadContext, projectWorkerPanel } from "../src/threadContextModel.ts";

const date = "2026-12-01T12:00:00Z";
const run = (id, status) => ({ id, status, created_at: date });
const snapshot = (version, overrides = {}) => ({ version, thread: {
  id: "thread-a", task_id: "task-a", goal: "Review report", status: "running",
  latest_run: run("run-a", "running"), ...overrides,
} });
const event = (id, kind, payload) => ({ id, kind, payload, conversation_id: "default", created_at: date, trust: "untrusted" });
const result = (id, artifacts, overrides = {}) => event(id, "result.created", {
  result: { task_id: "task-a", run_id: "run-a", artifacts }, ...overrides,
});
const project = (options = {}) => projectThreadContext({ threadId: "thread-a", snapshots: [snapshot(1)], ...options });
const worker = (id, overrides = {}) => ({
  id, kind: "subscribe", executor: "rss_panel", status: "paused", active: false,
  output_target: "panel:rss", latest_run: run("worker-run", "delivered"), ...overrides,
});

test("the newest matching thread snapshot wins regardless of response arrival order", () => {
  const old = snapshot(1);
  const newest = snapshot(3, { status: "completed", latest_run: run("run-a", "delivered") });
  const foreign = snapshot(4, { id: "thread-b", task_id: "task-b", goal: "Other thread" });
  const expected = {
    threadId: "thread-a", name: "Review report", status: "completed",
    latestRun: { id: "run-a", status: "delivered", createdAt: date, isCurrent: false },
    approvalIds: [], artifacts: [], relatedWorkers: [],
  };
  assert.deepEqual(project({ snapshots: [newest, old, foreign] }), expected);
  assert.deepEqual(project({ snapshots: [foreign, old, newest] }), expected);
	const staleReply = event(1, "task.updated", { id: "task-a", status: "running" });
	const staleRun = event(2, "runs.created", { id: "old-run", task_id: "task-a", status: "running" });
	assert.equal(project({ snapshots: [newest, old], events: [staleReply, staleRun] }).status, "completed");
	assert.equal(project({ snapshots: [old, newest], events: [staleRun, staleReply] }).latestRun.status, "delivered");
  assert.equal(project({ snapshots: [foreign] }), null);
  assert.equal(project().latestRun.isCurrent, true);
  assert.equal(project({ snapshots: [snapshot(2, { latest_run: run("run-a", "pending") })] }).latestRun.isCurrent, true);
  const cancelled = project({ cancelled: true });
  assert.equal(cancelled.status, "cancelled");
  assert.equal(cancelled.latestRun.isCurrent, false);
});

test("missing or unsupported fields produce empty states without guessing", () => {
  assert.deepEqual(project({ snapshots: [snapshot(1, { goal: " ", status: "unknown", latest_run: null })] }), {
    threadId: "thread-a", name: null, status: null, latestRun: null,
    approvalIds: [], artifacts: [], relatedWorkers: [],
  });
  assert.equal(project({ snapshots: [snapshot(1, { task_id: "" })] }), null);
  assert.equal(project({ snapshots: [snapshot(1, { latest_run: { status: "running" } })] }).latestRun, null);
  assert.equal(project({ snapshots: [snapshot(1, { latest_run: { id: "run-a", status: "running" } })] }).latestRun.createdAt, null);
});

test("artifacts require the selected task and an independently known Run, and dedupe across replay", () => {
  const ownHistoricRun = event(1, "runs.created", { id: "run-history", task_id: "task-a" });
  const otherRun = event(2, "runs.created", { id: "run-other", task_id: "task-b" });
  const first = result(3, ["./reports\\note.md", "reports/note.md"], { task_id: "task-a", run_id: "run-a" });
  const historical = event(4, "result.created", { task_id: "task-a", run_id: "run-history", artifacts: ["figures/summary.pdf"] });
  const events = [historical, first, otherRun, ownHistoricRun, first, result(5, ["reports/note.md"]),
    result(6, ["wrong-task.md"], { task_id: "task-b" }), result(7, ["conflicting-run.md"], { run_id: "run-other" }),
    result(8, ["wrong-thread.md"], { thread_id: "thread-b" }),
    event(9, "result.created", { task_id: "task-a", run_id: "run-other", artifacts: ["wrong-run.md"] }),
    event(10, "result.created", { task_id: "task-a", artifacts: ["missing-run.md"] }),
    event(11, "result.created", { task_id: "task-a", run_id: "run-a", summary: "fallback.md", card: { artifacts: ["not-public.md"] } }),
  ];
  const expected = [
    { runId: "run-a", path: "reports/note.md", name: "note.md", kind: "markdown" },
    { runId: "run-history", path: "figures/summary.pdf", name: "summary.pdf", kind: "pdf" },
  ];
  assert.deepEqual(project({ events }).artifacts, expected);
  assert.deepEqual(project({ events: [...events].reverse() }).artifacts, expected);
});

test("the thread projection excludes private fields, raw events and unsafe references", () => {
  const secret = "PRIVATE_SENTINEL";
  const latest_run = { ...run("run-a", "delivered"), snapshot_ref: secret, stderr: secret };
  const approval = { id: "keep", thread_id: "thread-a", task_id: "task-a", arguments: { output: secret }, authorizing_quote: secret };
  const context = project({
    snapshots: [snapshot(1, { latest_run, root_path: secret, session_id: secret, summary: secret, memory: secret })],
    approvals: [approval, approval, { ...approval, id: "foreign-thread", thread_id: "thread-b" }, { ...approval, id: "foreign-task", task_id: "task-b" }],
    events: [event(1, "thread.turn_summary", { summary: secret, task_id: "task-a", run_id: "run-a", artifacts: [`${secret}.md`] }),
      result(2, ["../outside.md", "C:\\abs.md", "C:relative.md", "/outside.md", "\\\\host\\outside.md", "https://example.test/file.md",
        "docs/../hidden.md", `%2e%2e/${secret}.md`, "memory/secret.md", "p/MeMoRy/secret.md", "PROFILE.md", "topics/secret.md",
        ".lavender-cli-tmp/secret.txt", "report.md:stream", ".failed_runs/secret.md", `memory./${secret}.md`, 123], { output: secret }),
    ],
  });
  assert.deepEqual(context.approvalIds, ["keep"]);
  assert.deepEqual(context.artifacts, []);
  assert.doesNotMatch(JSON.stringify(context), /PRIVATE_SENTINEL|snapshot_ref|authorizing_quote|root_path|session_id/);
});

test("Workers are associated only by an explicit thread-to-Worker link", () => {
  const workers = [worker("task-a", { output_target: "thread-a" }), worker("w1"), worker("w2")];
  assert.deepEqual(project({ workers }).relatedWorkers, []);
  const workerLinks = [{ threadId: "thread-b", workerId: "w2" }, { threadId: "thread-a", workerId: "w1" },
    { threadId: "thread-a", workerId: "w1" }, { threadId: "thread-a", workerId: "absent" }];
  assert.deepEqual(project({ workers, workerLinks }).relatedWorkers.map(row => row.id), ["w1"]);
});

test("Worker panel preserves the Core count and drops unexposed fields", () => {
  const latest_run = { ...run("worker-run", "delivered"), transcript: "PRIVATE_SENTINEL" };
  const view = projectWorkerPanel({ active_count: 2, workers: [worker("w1", { latest_run, budget: 7, memory: "PRIVATE_SENTINEL" }), { id: "" }] });
  assert.deepEqual(view, { activeCount: 2, workers: [{ id: "w1", kind: "subscribe", executor: "rss_panel",
    status: "paused", outputTarget: "panel:rss", active: false,
    latestRun: { id: "worker-run", status: "delivered", createdAt: date, isCurrent: false },
  }] });
  assert.deepEqual(projectWorkerPanel(), { activeCount: null, workers: [] });
  assert.deepEqual(projectWorkerPanel({ active_count: 0, workers: [] }), { activeCount: 0, workers: [] });
});
