import assert from "node:assert/strict";
import { test } from "node:test";
import { buildEntries, projectChatBlocks } from "../src/chatBlocks.ts";
import { entriesFromBlocks } from "../src/chatBlocks.ts";
import { createRecommendCard } from "../src/cards/presets.ts";

const event = (id, kind, payload, conversation_id = "default") => ({
  id, kind, payload, conversation_id, trust: "core", created_at: "2026-12-01T00:00:00Z",
});

const card = createRecommendCard({
  id: "choose", title: "Choose an item",
  items: [{ id: "one", title: "One", value: "one" }],
});

test("Chat materializes the typed projection for existing bubble, card and attachment components", () => {
  const user = event(1, "message.received", { message: {
    id: "user-1", content: "Look at this", attachments: [{ id: "att", filename: "file.txt", size: 12 }],
  } });
  const reply = event(2, "reply.created", { text: "Result", message_ids: ["user-1"], card });
  const entries = entriesFromBlocks(projectChatBlocks([user, reply]));
  assert.deepEqual(entries.map(item => item.id), ["user-1", "evt-2", "evt-2-card"]);
  assert.equal(entries[0].role, "user");
  assert.equal(entries[0].attachments[0].filename, "file.txt");
  assert.equal(entries[1].text, "Result");
  assert.equal(entries[2].validatedCard.id, "choose");
});

test("Chat materialization hides standalone approvals and thread notices but keeps thread notice text", () => {
  const summary = event(1, "thread.turn_summary", { thread_id: "thread-1", task_id: "task-1" });
  const approval = event(2, "approvals.created", { id: "approval-1" });
  const reply = event(3, "reply.created", { text: "A useful update", source_event_ids: [1] });
  const blocks = projectChatBlocks([summary, approval, reply]);
  assert.ok(blocks.some(item => item.kind === "approval"));
  assert.ok(blocks.some(item => item.kind === "thread-notice"));
	assert.deepEqual(entriesFromBlocks(blocks).map(item => item.text), ["A useful update"]);
	assert.deepEqual(entriesFromBlocks(blocks)[0].threadIds, ["thread-1"]);
	assert.equal(JSON.stringify(entriesFromBlocks(blocks)).includes("private summary"), false);
});

test("projects one message into ordered blocks with stable anchors across replay", () => {
  const user = event(1, "message.received", { message: {
    id: "user-1", content: "Look at this", reply_to: { message_id: "earlier", quote_text: "quoted" },
    attachments: [{ id: "att", filename: "file.txt", size: 12 }],
  } });
  const reply = event(2, "reply.created", { text: "Result", message_ids: ["user-1"], card });
  const blocks = projectChatBlocks([reply, user, reply]);
  assert.deepEqual(blocks, projectChatBlocks([user, reply]));
  assert.deepEqual(blocks.map(b => b.kind), ["text", "attachments", "text", "card"]);
  assert.equal(new Set(blocks.map(b => b.key)).size, blocks.length);
  assert.deepEqual(blocks.slice(0, 2).map(b => b.entryId), ["user-1", "user-1"]);
  assert.equal(blocks[0].replyTo.message_id, "earlier");
  assert.equal(blocks[1].attachments[0].filename, "file.txt");
  assert.deepEqual(blocks[2].messageIds, ["user-1"]);
  assert.equal(blocks[3].card.id, "choose");
  assert.deepEqual(buildEntries([user, reply], new Map(), {}).map(e => e.id), ["user-1", "evt-2", "evt-2-card"]);
});

test("keeps attachment-only messages and artifact-only results", () => {
  const user = event(1, "message.received", { message: { id: "user-1", content: "" } });
  const attachment = { id: "a", filename: "image.png", url: "/attachments/a", mediaType: "image/png", size: 5 };
  const result = event(2, "result.created", { task_id: "job", result: { artifacts: ["result.txt"] } });
  const blocks = projectChatBlocks([user, result], {
    localMeta: { "user-1": { attachments: [attachment] } }, taskNameMap: new Map([["job", "Report"]]),
  });
  assert.deepEqual(blocks.map(b => b.kind), ["attachments", "attachments"]);
  assert.deepEqual(blocks[0].attachments, [attachment]);
  assert.deepEqual(blocks[1].artifacts, ["result.txt"]);
  assert.equal(blocks[1].forwardedFrom.taskName, "Report");
});

test("bad cards from all three event types fall back to plain text", () => {
  const bad = { ...card, preset: "not-a-preset" };
  const blocks = projectChatBlocks([
    event(1, "reply.created", { card: bad }),
    event(2, "card.inserted", { spec: bad }),
    event(3, "result.created", { result: { card: bad, artifacts: ["result.txt"] } }),
  ]);
  assert.deepEqual(blocks.map(b => b.kind), ["text", "text", "text", "attachments"]);
  assert.ok(blocks.slice(0, 3).every(b => b.plainTextOnly && b.text));
  assert.deepEqual(blocks[3].artifacts, ["result.txt"]);
});

test("approval blocks share one ID, independent of later receipts", () => {
  const approval = event(1, "approvals.created", { approval_id: "review-1", thread_id: "thread-1" });
  const before = projectChatBlocks([approval]);
  const after = projectChatBlocks([
    approval,
    event(2, "approvals.created", { id: "review-1" }),
    event(3, "approval.decided", { id: "review-1", status: "approved" }),
  ]);
  assert.deepEqual(after, before);
  assert.equal(after[0].kind, "approval");
  assert.equal(after[0].approvalId, "review-1");
});

test("only sent replies can link a thread summary, without exposing the underlying events", () => {
  const summary = event(1, "thread.turn_summary", { thread_id: "thread-1", task_id: "thread-task", summary: "private summary" });
  const events = [summary,
    event(2, "result.created", { task_id: "thread-task", result: { summary: "thread result" } }),
    event(3, "tool.completed", { output: "raw tool output" }),
    event(4, "reply.suppressed", { text: "suppressed reply", source_event_ids: [1] }),
    event(5, "thread.turn_summary", { thread_id: "other-thread" }, "other"),
    event(6, "reply.created", { text: "An approved update", source_event_ids: [1, 1, 5, 99],
      trace: { steps: [{ label: "Checked", detail: "raw detail", output: "raw output", short_result: "Done" }] },
    }),
  ];
  assert.deepEqual(projectChatBlocks(events.slice(0, -1)), []);
  const blocks = projectChatBlocks(events);
  assert.deepEqual(blocks.map(b => b.kind), ["tool-summary", "text", "thread-notice"]);
  assert.equal(blocks[2].threadId, "thread-1");
  assert.equal(blocks[2].sourceEventId, 1);
  assert.equal(blocks[2].eventId, 6);
  assert.doesNotMatch(JSON.stringify(blocks), /private summary|thread result|raw (tool output|output|detail)|suppressed reply/);
});
