import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { activeUsagePauses, dailyUsageWarning } from "../src/usageGuardModel.ts";
import { buildCards } from "../src/workspaceModel.ts";

function event(id, kind, payload, trust = "core", conversation_id = "chat") {
  return { id, kind, payload, trust, conversation_id, created_at: "2026-11-22T15:00:00Z" };
}

function pause(id, task_id, episode, trust = "core") {
  return event(id, "usage_guard.task_paused", { task_id, episode, goal: "测试任务", reasons: [
    { metric: "tokens", observed: 20_000_001, limit: 20_000_000, window_s: 3600 },
    { metric: "requests", observed: 4, limit: 3, window_s: 60 },
  ] }, trust);
}

function decision(id, task_id, episode, trust = "user_typed", choice = "continue") {
  return event(id, "usage_guard.task_decided", { task_id, episode, decision: choice }, trust);
}

test("replay yields only the current trusted pause per task with Chinese reasons", () => {
  const first = pause(1, "a", "first");
  const history = [first, first, pause(2, "b", "other"), decision(3, "a", "first"),
    pause(4, "a", "second"), decision(5, "a", "first"), decision(6, "a", "second", "untrusted"),
    pause(7, "c", "forge", "untrusted"), decision(8, "b", "other", "user_typed", "stop")];
  const active = activeUsagePauses([...history].reverse());
  assert.deepEqual([...active.keys()], ["a"]);
  assert.equal(active.get("a").episode, "second");
  assert.match(active.get("a").reasons[0], /1 小时.*20,000,001 Token.*20,000,000/);
  assert.match(active.get("a").reasons[1], /1 分钟.*4 次请求.*上限 3/);
  assert.equal(activeUsagePauses([...history, event(9, "task.cancelled", { task_id: "a" })]).size, 0);
});

test("a daily advisory is shown at most once per Shanghai date and is not a pause", () => {
  const e = event(1, "usage_guard.daily_warning", { day: "2026-11-23", tokens: 11, limit: 10 }, "core", "__usage_guard__");
  assert.equal(dailyUsageWarning([e], new Date("2026-11-22T15:59:59Z")), null);
  const midnight = new Date("2026-11-22T16:00:00Z");
  assert.deepEqual(dailyUsageWarning([e, e], midnight), e.payload);
  assert.equal(dailyUsageWarning([e], midnight, "2026-11-23"), null);
  assert.equal(dailyUsageWarning([{ ...e, trust: "untrusted" }], midnight), null);
  assert.equal(activeUsagePauses([e]).size, 0);
});

test("guard pause has one dedicated notice and refreshes inbox data without a generic stuck card", () => {
  const paused = pause(1, "a", "episode");
  const stuck = event(2, "card.inserted", { task_id: "a", kind: "task_stuck", question: "Which folder?" });
  const detail = { task: { id: "a", goal: "测试任务", status: "open" }, approvals: [], cards: [paused] };
  assert.deepEqual(buildCards([paused], [], [detail], new Set()), []);
  assert.equal(activeUsagePauses([paused]).get("a").episode, "episode");
  assert.equal(buildCards([], [], [{ ...detail, cards: [stuck, paused] }], new Set())[0].body, "Which folder?");
  const refresh = readFileSync(new URL("../src/useWorkspace.ts", import.meta.url), "utf8");
  assert.match(refresh, /if \(\/\^\([^\n]*\busage_guard\b[^\n]*\.test\(event\.kind\)\) scheduleRefresh\(\)/);
});

test("the workspace renders one action card per episode and binds both actions to that episode", () => {
  const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
  const notice = read("UsageGuardNotices.tsx");
  assert.match(notice, /\[\.\.\.pauses.values\(\)\].*key=\{pause.episode\}/);
  assert.match(notice, /postInboxAction\(pause.taskId, \{ action, episode: pause.episode \}\)/);
  assert.match(notice, /submit\("usage_continue"\).*继续/);
  assert.match(notice, /submit\("usage_stop"\).*停止/);
  assert.match(notice, /localStorage.setItem\(SHOWN_DAY, today.day\)/);
  assert.match(read("App.tsx"), /usagePauses\.has\(selectedTask.id\).*用量暂停/);
});
