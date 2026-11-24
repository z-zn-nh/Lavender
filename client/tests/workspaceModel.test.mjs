import assert from "node:assert/strict";
import { test } from "node:test";
import { approvalPreview, buildCards, conversationState, needsConnection } from "../src/workspaceModel.ts";

const stamp = "2026-11-10T12:00:00Z";
const event = (id, kind, payload, conversation_id = "default") => ({ id, kind, payload, conversation_id, created_at: stamp, trust: "core" });
const approval = { id: "approval-one", created_at: stamp, conversation_id: "default", task_id: null,
  tool_name: "send_email", arguments: { to: "review@example.test", subject: "Review", body: "First line\nSecond line" },
  action_tiers: ["send"], message_ids: [], handle_id: null, status: "pending" };
const result = event(4, "result.created", { task_id: "task-one", result: { id: "result-one", summary: "One\nTwo" } });

test("approval reassignment and decisions produce one actionable card", () => {
  const events = [event(1, "approvals.created", { ...approval, task_id: "old-task" }), event(2, "approval.reassigned", approval)];
  assert.equal(buildCards(events, [], [], new Set()).length, 1);
  assert.equal(buildCards(events, [], [], new Set())[0].taskId, null);
  assert.equal(buildCards([...events, event(3, "approval.decided", { ...approval, status: "approved" })], [], [], new Set()).length, 0);
  assert.equal(buildCards(events, [], [], new Set(), { [approval.id]: "denied" }).length, 0);
});

test("result read state clears attention while keeping the letter and ignores silent results", () => {
  const events = [result, event(5, "card.inserted", { kind: "task_result", task_id: "task-one" }),
    event(6, "result.silent", { task_id: "task-two", result: { id: "silent" } })];
  const cards = buildCards(events, [], [], new Set());
  assert.equal(cards.length, 1);
  assert.equal(cards[0].body, "One\nTwo");
  const read = buildCards(events, [], [], new Set([cards[0].id]));
  assert.equal(read.length, 1);
  assert.equal(read.filter(card => !card.read).length, 0);
});

test("result titles prefer the task name, then the first summary sentence, without truncating the result", () => {
  const summary = "检查已完成。第一项通过。\n第二项需要处理，详情保留在结果中。";
  const delivered = event(1, "result.created", { task_id: "task-one", result: { id: "report", summary } });
  const card = buildCards([delivered], [], [], new Set())[0];
  assert.equal(card.title, "检查已完成。");
  assert.equal(card.body, summary);
  const task = { task: { id: "task-one", goal: "检查发布结果", status: "completed" } };
  assert.equal(buildCards([delivered], [task], [], new Set())[0].title, "检查发布结果");
  assert.equal(buildCards([result], [], [], new Set())[0].title, "One");
  const versioned = event(2, "result.created", { task_id: "task-two", result: { summary: "版本 1.2 检查完成。详情如下。" } });
  assert.equal(buildCards([versioned], [], [], new Set())[0].title, "版本 1.2 检查完成。");
});

test("result cards carry their artifacts for the Inbox preview (TASK-23)", () => {
  const withFiles = event(1, "result.created", { task_id: "task-one",
    result: { id: "r1", summary: "报告好了", artifacts: ["bg/t1/report.md", 7, "shot.png"] } });
  const card = buildCards([withFiles], [], [], new Set())[0];
  assert.deepEqual(card.artifacts, ["bg/t1/report.md", "shot.png"]);
  assert.deepEqual(buildCards([result], [], [], new Set())[0].artifacts, []);
});

test("retry, answer and cancellation remove obsolete pause cards", () => {
  const pause = event(1, "card.inserted", { task_id: "task-one", kind: "task_stuck", question: "Which folder?" });
  for (const kind of ["task.retried", "task.answer", "task.cancelled", "runs.created"]) {
    assert.equal(buildCards([pause, event(2, kind, { task_id: "task-one" })], [], [], new Set()).length, 0);
  }
  assert.equal(buildCards([pause, event(3, "task.updated", { id: "task-one", status: "completed" })], [], [], new Set()).length, 0);
});

test("external send preview preserves recipient and full draft before approval", () => {
  const preview = approvalPreview(approval);
  assert.equal(preview.recipient, "review@example.test");
  assert.equal(preview.draft, "First line\nSecond line");
  assert.equal(preview.outbound, true);
});

test("workspace delivery preview shows the target, operation, size and excerpt without exposing hashes", () => {
  const delivery = { ...approval, tool_name: "workspace_delivery", action_tiers: [], task_id: "task-one",
    arguments: { path: "reports/research.md", operation: "overwrite", size: 20, baseline_size: 12,
      preview: "Research summary", sha256: "private-hash" } };
  assert.equal(approvalPreview(delivery).description,
    "覆盖工作区文件\nreports/research.md\n20 字节（原文件 12 字节）\nResearch summary");
  const events = [event(1, "approvals.created", delivery), event(2, "task.updated", { id: "task-one", status: "cancelled" })];
  assert.deepEqual(buildCards(events, [], [], new Set()), []);
});

test("connection failures keep the connection action without displaying raw diagnostics", () => {
  assert.equal(needsConnection("Missing account credentials"), true);
  assert.equal(needsConnection("未连接邮箱账号"), true);
  assert.equal(needsConnection("permission_revoked"), false);
  for (const payload of [{ reason: "API key not configured" }, { reason: "", error: "Missing account credentials" }]) {
    const failed = event(1, "router.error", payload);
    const [card] = buildCards([failed], [], [], new Set());
    assert.equal(card.kind, "connection");
    assert.equal(card.body, "请检查账号或密钥配置，连接后再试。");
    assert.equal(buildCards([failed, event(2, "reply.created", { text: "Recovered" })], [], [], new Set()).length, 0);
  }
});

test("default error cards use fixed Chinese copy for English, empty and missing reasons", () => {
  for (const payload of [{ reason: "TimeoutError: upstream leaked debug details" }, { reason: "" }, { error: "Upstream error" }, {}]) {
    for (const kind of ["router.error", "epoch.failed"]) {
      const failure = event(1, kind, payload);
      const [card] = buildCards([failure], [], [], new Set());
      assert.equal(card.kind, "error");
      assert.equal(card.body, "这次请求未完成，请稍后重试。");
      assert.equal(buildCards([failure], [], [], new Set([card.id])).length, 0);
    }
  }
});

test("thinking tracks real message states and does not stick after a failed turn", () => {
  const received = event(1, "message.received", { message: { id: "message-one", state: "open" } });
  assert.equal(conversationState([received]).thinking, true);
  assert.equal(conversationState([received, event(2, "reply.created", { text: "Hello", message_ids: ["message-one"] })]).thinking, false);
  assert.equal(conversationState([received, event(2, "router.error", { reason: "Timeout" })]).thinking, false);
  assert.equal(conversationState([received, event(2, "message.updated", { message: { id: "message-one", state: "waiting_handle" } })]).thinking, false);
});

test("conversation approvals from another conversation do not leak into the default chat", () => {
  assert.equal(buildCards([event(1, "approvals.created", { ...approval, conversation_id: "another" }, "another")], [], [], new Set()).length, 0);
});
