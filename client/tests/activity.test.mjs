import assert from "node:assert/strict";
import { test } from "node:test";
import {
  activityArtifact, activitiesSince, elapsedSeconds, finishedActivities, formatDuration, reduceActivity,
  runningActivities, visibleRunning,
} from "../src/activity.ts";

const started = (id, extra = {}) => ({
  seq: 1, kind: "activity.started", activity_id: id, tool: "ws_write",
  summary: "写入 a.txt", message_ids: ["m1"], started_at: "2026-11-11T12:00:00Z", ...extra,
});
const output = (id, chunk, stream = "stdout", seq = 2) => ({
  seq, kind: "activity.output", activity_id: id, stream, chunk,
});
const finished = (id, extra = {}) => ({
  seq: 3, kind: "activity.finished", activity_id: id, tool: "ws_write",
  ok: true, duration_ms: 420, short_result: "a.txt · 2 字节", ...extra,
});

test("turn boundary retains message-less task activities from the latest turn", () => {
  const old = reduceActivity(
    reduceActivity([], started("task-old", { message_ids: [], started_at: "2026-11-11T11:59:00Z" })),
    finished("task-old"),
  );
  const recent = reduceActivity(old, started("task-current", { message_ids: [], started_at: "2026-11-11T12:01:00Z" }));
  assert.deepEqual(activitiesSince(recent, Date.parse("2026-11-11T12:00:00Z")).map(item => item.id), ["task-current"]);
});

test("running activities remain visible across a newer turn boundary", () => {
  const prior = reduceActivity([], started("still-running", {
    message_ids: [], started_at: "2026-11-11T11:59:00Z",
  }));
  const mixed = reduceActivity(prior, started("finished-earlier", {
    message_ids: [], started_at: "2026-11-11T11:58:00Z",
  }));
  const finishedItems = reduceActivity(mixed, finished("finished-earlier"));
  assert.deepEqual(activitiesSince(finishedItems, Date.parse("2026-11-11T12:00:00Z")).map(item => item.id), ["still-running"]);
});

test("start, output and finish reduce into one row", () => {
  let items = reduceActivity([], started("a"));
  assert.equal(items.length, 1);
  assert.equal(items[0].status, "running");
  assert.equal(items[0].summary, "写入 a.txt");
  assert.deepEqual(items[0].messageIds, ["m1"]);
  items = reduceActivity(items, output("a", "hello "));
  items = reduceActivity(items, output("a", "world"));
  assert.equal(items[0].output, "hello world");
  assert.deepEqual(items[0].chunks, [{ stream: "stdout", text: "hello world" }]);
  items = reduceActivity(items, finished("a"));
  assert.equal(items[0].status, "ok");
  assert.equal(items[0].durationMs, 420);
  assert.equal(items[0].shortResult, "a.txt · 2 字节");
  assert.equal(runningActivities(items).length, 0);
  assert.equal(finishedActivities(items).length, 1);
});

test("a failed activity becomes a failed finished row", () => {
  const items = reduceActivity(reduceActivity([], started("a")), finished("a", { ok: false, short_result: null }));
  assert.equal(items[0].status, "failed");
  assert.equal(items[0].shortResult, "");
});

test("output arriving before its start is kept and still running", () => {
  let items = reduceActivity([], output("a", "early", "stderr"));
  assert.equal(items.length, 1);
  assert.equal(items[0].status, "running");
  assert.equal(items[0].output, "early");
  items = reduceActivity(items, started("a"));
  assert.equal(items[0].summary, "写入 a.txt");
  assert.equal(items[0].status, "running");
  assert.equal(items[0].output, "early");
});

test("finish arriving before start creates a terminal row", () => {
  const items = reduceActivity([], finished("a"));
  assert.equal(items.length, 1);
  assert.equal(items[0].status, "ok");
  assert.equal(items[0].durationMs, 420);
  assert.equal(runningActivities(items).length, 0);
});

test("late output and duplicate finishes never reopen a finished row", () => {
  let items = reduceActivity([], started("a"));
  items = reduceActivity(items, finished("a"));
  const afterFinish = items;
  assert.equal(reduceActivity(items, output("a", "late")), afterFinish);
  assert.equal(reduceActivity(items, started("a")), afterFinish);
  assert.equal(reduceActivity(items, finished("a", { ok: false })), afterFinish);
});

test("distinct streams stay ordered and never mix", () => {
  let items = reduceActivity([], started("a"));
  items = reduceActivity(items, output("a", "out", "stdout"));
  items = reduceActivity(items, output("a", "err", "stderr"));
  items = reduceActivity(items, output("a", "more", "stdout"));
  assert.deepEqual(items[0].chunks, [
    { stream: "stdout", text: "out" },
    { stream: "stderr", text: "err" },
    { stream: "stdout", text: "more" },
  ]);
  assert.equal(items[0].output, "outerrmore");
});

test("at most three running rows are visible and the rest collapse to +N", () => {
  let items = [];
  for (const id of ["a", "b", "c", "d", "e"]) {
    items = reduceActivity(items, started(id, { started_at: `2026-11-11T12:00:0${"abcde".indexOf(id)}Z` }));
  }
  const { visible, hidden } = visibleRunning(items);
  assert.equal(visible.length, 3);
  assert.equal(hidden, 2);
  assert.deepEqual(visible.map(item => item.id), ["e", "d", "c"]);
  // Finished rows are not part of the running strip.
  const mixed = reduceActivity(items, finished("a"));
  assert.equal(runningActivities(mixed).length, 4);
  assert.equal(visibleRunning(mixed).hidden, 1);
});

test("duration and elapsed formatting are stable", () => {
  assert.equal(formatDuration(420), "0.4s");
  assert.equal(formatDuration(0), "0.0s");
  assert.equal(formatDuration(null), "");
  const item = { startedAt: 1_000 };
  assert.equal(elapsedSeconds(item, 3_500), 2.5);
  assert.equal(elapsedSeconds(item, 500), 0);
});

test("a finished write exposes its workspace file for the preview pill", () => {
  const write = reduceActivity(reduceActivity([], started("a", { tool: "ws_write", summary: "写入 docs/notes.md" })), finished("a"));
  assert.equal(activityArtifact(write[0]), "docs/notes.md");
  const edit = reduceActivity([], {
    seq: 1, kind: "activity.started", activity_id: "b", tool: "ws_edit",
    summary: "修改 src/main.py", started_at: "2026-11-11T12:00:00Z",
  });
  assert.equal(activityArtifact(edit[0]), null, "a running write has no artifact yet");
  const done = reduceActivity(edit, { seq: 2, kind: "activity.finished", activity_id: "b", ok: true, duration_ms: 10 });
  assert.equal(activityArtifact(done[0]), "src/main.py");
  const fetch = reduceActivity(reduceActivity([], started("c", { tool: "web_fetch", summary: "抓取 example.com" })), finished("c", { tool: "web_fetch" }));
  assert.equal(activityArtifact(fetch[0]), null, "only write tools produce a file");
});
