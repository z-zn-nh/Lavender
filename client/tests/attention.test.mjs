import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { setImmediate as flush } from "node:timers/promises";
import { API_BASE, getAttention } from "../src/api.ts";
import { approvalIndicator, watchAttention } from "../src/approvalAttention.ts";
import { buildCards } from "../src/workspaceModel.ts";

const NOW = Date.parse("2026-11-22T12:00:00Z");
const MINUTE = 60_000;

function fakeClock(wallOffset = 0) {
  let time = 0;
  let nextId = 0;
  const timers = new Map();
  return {
    now: () => NOW + time + wallOffset,
    monotonic: () => time,
    setTimeout(fn, delay) {
      const id = ++nextId;
      timers.set(id, { fn, at: time + delay });
      return id;
    },
    clearTimeout: id => timers.delete(id),
    async tick(ms) {
      const end = time + ms;
      for (;;) {
        const due = [...timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        const [id, timer] = due;
        time = timer.at;
        timers.delete(id);
        timer.fn();
        await flush();
      }
      time = end;
    },
  };
}

function approval(id, age, scope = {}) {
  return { id, status: "pending", created_at: new Date(NOW - age).toISOString(),
    conversation_id: "default", task_id: null, action_tiers: [], arguments: {},
    tool_name: "test_tool", message_ids: [], handle_id: null, ...scope };
}

const event = (id, kind, payload) => ({ id, kind, payload, conversation_id: payload.conversation_id,
  trust: "core", created_at: payload.created_at });
const pendingFrom = (events, decisions = {}) => buildCards(events, [], [], new Set(), decisions).flatMap(card =>
  !card.read && card.approval ? [card.approval] : []);
const response = (approvals, threshold_minutes = 30) => ({ approvals, threshold_minutes });
const dot = { count: 0, waiting: true };
const clear = { count: 0, waiting: false };
const badge = count => ({ count, waiting: false });

function harness(clock, fetcher) {
  const calls = [];
  const snapshots = [];
  const feed = watchAttention(signal => {
    calls.push(clock.monotonic());
    return fetcher(signal);
  }, snapshot => snapshots.push(snapshot), clock);
  return { feed, calls, snapshots, indicator: pending => approvalIndicator(pending, snapshots.at(-1) ?? null) };
}

test("an approval is actionable immediately, and one dot becomes a badge exactly at the UTC threshold without a new event", async () => {
  const clock = fakeClock();
  const item = approval("one", 30 * MINUTE - 1_000);
  const created = event(1, "approvals.created", item);
  const pending = pendingFrom([created, created]);
  const { feed, calls, indicator } = harness(clock, async () =>
    response(clock.monotonic() >= 1_000 ? [item] : []));

  feed.refresh();
  feed.refresh();
  feed.setPending(pending);
  assert.deepEqual(pending.map(item => item.id), ["one"]);
  assert.deepEqual(indicator(pending), dot);
  assert.deepEqual(calls, []);
  await clock.tick(999);
  assert.deepEqual(indicator(pending), dot);
  await clock.tick(1);
  assert.deepEqual(calls, [0, 1_000]);
  assert.deepEqual(indicator(pending), badge(1));
  assert.deepEqual(pendingFrom([created, created]).map(item => item.id), ["one"]);
  feed.dispose();
});

test("the badge deduplicates and intersects pending cards by scope; deciding older items reveals the remaining dot", () => {
  const old = approval("old", 40 * MINUTE);
  const otherOld = approval("task-old", 35 * MINUTE, { task_id: "task-1", conversation_id: "task-conversation" });
  const young = approval("young", MINUTE);
  const hidden = approval("hidden", 40 * MINUTE, { conversation_id: "other-conversation" });
  const reassigned = approval("reassigned", 45 * MINUTE, { task_id: "new-task" });
  const events = [old, otherOld, young, hidden, reassigned].map((item, i) => event(i, "approvals.created", item));
  const stale = response([old, old, otherOld, hidden, { ...reassigned, task_id: "old-task" },
    { ...young, conversation_id: "other-conversation" }]);

  assert.deepEqual(approvalIndicator(pendingFrom(events), stale), badge(2));
  events.push(event(10, "approval.decided", { ...old, status: "approved" }));
  assert.deepEqual(approvalIndicator(pendingFrom(events), stale), badge(1));
  const local = { [otherOld.id]: "denied", [reassigned.id]: "approved" };
  assert.deepEqual(approvalIndicator(pendingFrom(events, local), stale), dot);
  assert.deepEqual(approvalIndicator(pendingFrom(events, { ...local, [young.id]: "approved" }), stale), clear);
});

test("a skewed client cannot mark approvals overdue; the bounded poll recovers without events", async () => {
  const clock = fakeClock(5 * MINUTE);
  const pending = [approval("skew", 30 * MINUTE - 1_000)];
  const { feed, calls, indicator } = harness(clock, async () => response(clock.monotonic() >= 1_000 ? pending : []));
  feed.setPending(pending);
  await clock.tick(29_999);
  assert.deepEqual(calls, [0]);
  assert.deepEqual(indicator(pending), dot);
  await clock.tick(1);
  assert.deepEqual(calls, [0, 30_000]);
  assert.deepEqual(indicator(pending), badge(1));
  feed.setPending([]);
  await clock.tick(MINUTE);
  assert.equal(calls.length, 2, "no timed polling without visible real approvals");
  feed.dispose();
});

test("the server's configured threshold supplies a scheduling hint", async () => {
  const clock = fakeClock();
  const pending = [approval("configured", 15 * MINUTE - 5_000)];
  const { feed, calls, indicator } = harness(clock, async () => response(clock.monotonic() >= 5_000 ? pending : [], 15));
  feed.setPending(pending);
  await clock.tick(4_999);
  assert.deepEqual(indicator(pending), dot);
  await clock.tick(1);
  assert.deepEqual(calls, [0, 5_000]);
  assert.deepEqual(indicator(pending), badge(1));
  feed.dispose();
});

test("reconnect invalidates an old in-flight GET even if a fake transport resolves it later", async () => {
  const clock = fakeClock();
  const pending = [approval("reconnect", 60 * MINUTE)];
  const requests = [];
  const { feed, calls, snapshots, indicator } = harness(clock, signal => new Promise(resolve => {
    requests.push({ signal, resolve });
  }));
  feed.setPending(pending);
  await clock.tick(0);
  feed.setConnected(false);
  assert.equal(requests[0].signal.aborted, true);
  await clock.tick(MINUTE);
  assert.deepEqual(calls, [0]);
  feed.setConnected(true);
  await clock.tick(0);
  requests[1].resolve(response([]));
  await flush();
  requests[0].resolve(response(pending));
  await flush();
  assert.deepEqual(snapshots, [null, response([])]);
  assert.deepEqual(indicator(pending), dot);
  feed.dispose();
});

test("approval bursts and foreground refreshes coalesce, including during a hung request", async () => {
  const clock = fakeClock();
  const requests = [];
  const { feed, calls, snapshots } = harness(clock, signal => new Promise(resolve => requests.push({ signal, resolve })));
  await clock.tick(0);
  for (let i = 0; i < 10; i++) feed.refresh();
  await clock.tick(7_999);
  assert.deepEqual(calls, [0]);
  await clock.tick(1);
  assert.equal(requests[0].signal.aborted, true);
  assert.deepEqual(calls, [0, 8_000]);
  assert.deepEqual(snapshots, [null]);
  feed.dispose();
  assert.equal(requests[1].signal.aborted, true);
  requests[1].resolve(response([]));
  await flush();
  await clock.tick(MINUTE);
  assert.deepEqual(snapshots, [null]);
  assert.equal(calls.length, 2);
});

test("missing or malformed /attention responses leave the card usable and recover independently", async t => {
  const clock = fakeClock();
  const item = approval("legacy", 40 * MINUTE);
  const created = event(1, "approvals.created", item);
  const pending = pendingFrom([created]);
  const fetch = t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(url, `${API_BASE}/attention`);
    assert.equal(init.cache, "no-store");
    assert.ok(init.signal instanceof AbortSignal);
    if (clock.monotonic() === 0) return new Response(null, { status: 404 });
    if (clock.monotonic() === 1_000) return Response.json({ approvals: null });
    return Response.json(response([item]));
  });
  const { feed, indicator } = harness(clock, getAttention);
  feed.setPending(pending);
  await clock.tick(0);
  assert.deepEqual(indicator(pending), dot);
  feed.refresh(); // Focus/visibility or an approval event can recover before the next poll.
  feed.refresh();
  await clock.tick(1_000);
  assert.equal(fetch.mock.callCount(), 2);
  assert.deepEqual(indicator(pending), dot);
  assert.deepEqual(pendingFrom([created]).map(item => item.id), [item.id]);
  await clock.tick(30_000);
  assert.equal(fetch.mock.callCount(), 3);
  assert.deepEqual(indicator(pending), badge(1));
  feed.dispose();
});

test("the UI only consumes attention for the avatar, leaving chat and sidebar approval sources intact", () => {
  const source = file => readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8");
  const workspace = source("useWorkspace.ts");
  assert.match(workspace, /watchAttention\(getAttention, setAttention\)/);
  assert.match(workspace, /stream\.on\(event => \{[\s\S]*?setEvents\([\s\S]*?feed\.refresh\(\)/);
  assert.match(workspace, /if \(value\) \{[\s\S]*?\} else \{[\s\S]*?feed\.setConnected\(false\)/);
  assert.match(workspace, /addEventListener\("focus", refreshVisibleAttention\)/);
  assert.match(workspace, /addEventListener\("visibilitychange", refreshVisibleAttention\)/);
  assert.match(source("App.tsx"), /<Avatar state=\{approvalDot \? "waiting" : state\} size=\{26\} badge=\{approvalCount\} dot=\{approvalDot\} \/>[\s\S]*?<Avatar state=\{approvalDot \? "waiting" : state\} size=\{16\} \/>/);
  assert.doesNotMatch(source("App.tsx"), /size=\{44\}/);
  assert.match(source("ui.tsx"), /badge > 0 \? <span className="avatar-badge">\{badge\}<\/span>\s*: dot && state === "waiting"/);
  assert.match(source("Chat.tsx"), /chatApprovals\(events\)/);
  assert.match(source("RightPanel.tsx"), /collectPendingApprovals\(taskId, detail, liveEvents, decisions\)/);
  for (const file of ["Chat.tsx", "RightPanel.tsx"]) assert.doesNotMatch(source(file), /getAttention|approvalAttention/);
});
