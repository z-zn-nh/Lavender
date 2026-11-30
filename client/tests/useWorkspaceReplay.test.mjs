import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { EventStream } from "../src/events.ts";

// The production modules use Vite's extensionless TypeScript imports.
const src = new URL("../src/", import.meta.url).href;
const resolution = registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(src) && /^\.\.?\//.test(specifier) && !/\.[^/]+$/.test(specifier)) {
      return nextResolve(`${specifier}.ts`, context);
    }
    return nextResolve(specifier, context);
  },
});
const { useWorkspace } = await import("../src/useWorkspace.ts").finally(() => resolution.deregister());

const epoch = Date.UTC(2026, 0, 1);
const unavailable = () => Response.json({ detail: "temporarily unavailable" }, { status: 503 });
const thread = id => ({
  id, folder_id: "folder", task_id: `task-${id}`, title: id, role: "writer",
  generation: 1, status: "idle", active: false, pending_approvals: 0, latest_run: null,
});
const snapshots = {
  "/tasks": { tasks: [] }, "/automations": { automations: [] }, "/inbox": { tasks: [] },
  "/folders": { folders: [] }, "/workers": { workers: [], active_count: 0 }, "/panels": { panels: [] },
  "/heartbeat": { ok: true }, "/attention": { approvals: [], threshold_minutes: 30 },
};

async function setup(t, { eventsStatus = 503, threadStatuses = [], threads = [] } = {}) {
  const { window } = new JSDOM('<div id="root"></div>', { url: "http://localhost/" });
  const sockets = [];
  const requests = [];
  const unexpected = [];
  let state;
  let mounted = false;
  let threadReads = 0;
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: epoch });
  t.mock.method(globalThis.performance, "now", () => Date.now() - epoch);
  window.setTimeout = (...args) => globalThis.setTimeout(...args);
  window.clearTimeout = id => globalThis.clearTimeout(id);
  const setGlobal = (name, value) => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    return () => descriptor ? Object.defineProperty(globalThis, name, descriptor) : delete globalThis[name];
  };
  class MockSocket {
    constructor(url) {
      this.url = url;
      sockets.push(this);
    }
    open() { this.onopen?.(); }
    close() { this.onclose?.(); }
    sendFrame(frame) { this.onmessage?.({ data: JSON.stringify(frame) }); }
  }
  const restore = Object.entries({
    window, document: window.document, IS_REACT_ACT_ENVIRONMENT: true, WebSocket: MockSocket,
    fetch: async (url, options) => {
      const path = new URL(url).pathname;
      requests.push({ path, at: Date.now() - epoch });
      if (options?.method && options.method !== "GET") unexpected.push(`${options.method} ${path}`);
      if (path === "/events") return eventsStatus === 503 ? unavailable() : Response.json({ events: [] });
      if (path === "/threads") {
        return threadStatuses[threadReads++] === 503 ? unavailable() : Response.json({ threads });
      }
      if (/^\/threads\/[^/]+$/.test(path)) {
        return Response.json({ ...thread(decodeURIComponent(path.split("/").at(-1))), approvals: [] });
      }
      if (Object.hasOwn(snapshots, path)) return Response.json(snapshots[path]);
      unexpected.push(path);
      return new Response(null, { status: 404 });
    },
  }).map(([name, value]) => setGlobal(name, value));

  const reactRoot = createRoot(window.document.getElementById("root"));
  function Probe() {
    state = useWorkspace();
    return null;
  }
  const unmount = async () => {
    if (!mounted) return;
    await act(async () => reactRoot.unmount());
    mounted = false;
  };
  t.after(async () => {
    try {
      await unmount();
      assert.deepEqual(unexpected, []);
    } finally {
      window.close();
      for (const undo of restore.reverse()) undo();
    }
  });

  const tick = async ms => act(async () => t.mock.timers.tick(ms));
  mounted = true;
  await act(async () => reactRoot.render(createElement(Probe)));
  await tick(0); // Let the independent initial /attention read settle.
  assert.equal(sockets.length, 1);
  await act(async () => sockets[0].open());
  return {
    sockets, tick, unmount,
    get state() { return state; },
    times: path => requests.filter(request => request.path === path).map(request => request.at),
    details: () => requests.filter(request => request.path.startsWith("/threads/")).map(request => request.path),
  };
}

const marker = (cursor = null, count = 0) => ({ type: "replay_complete", cursor, count });
const send = async (socket, ...frames) => act(async () => frames.forEach(frame => socket.sendFrame(frame)));
const approval = (id, threadId, created_at, kind = "approvals.created", approvalId = `a${id}`) => ({
  type: "event",
  event: {
    id, kind, created_at,
    payload: kind === "approval.decided"
      ? { approval_id: approvalId, thread_id: threadId, status: "approved" }
      : { id: approvalId, thread_id: threadId },
  },
});

for (const skew of [1_000, -1_000]) {
  test(`useWorkspace merges two replay batches with server clock offset ${skew}ms and only debounces live details`, { concurrency: false }, async t => {
    const h = await setup(t);
    const threads = Array.from({ length: 16 }, (_, i) => thread(`t${i}`));
    const [socket] = h.sockets;
    const created = new Date(epoch + skew - 50).toISOString();
    const decided = new Date(epoch + skew - 10).toISOString();
    assert.deepEqual(h.times("/events"), [0]); // /events returned 503; WS still opens.
    await send(socket, ...threads.map(({ id }, i) => approval(i + 1, id, created)));
    await h.tick(510);
    await send(socket, ...threads.map(({ id }, i) => approval(i + 17, id, decided, "approval.decided", `a${i + 1}`)));
    await h.tick(300); // Both the detail and workspace debounce would have fired by now.
    assert.deepEqual(h.state.events.map(event => event.id), Array.from({ length: 32 }, (_, i) => i + 1));
    assert.equal(h.state.approvalHints.a16.thread_id, "t15");
    assert.deepEqual(h.details(), []);
    assert.deepEqual(h.times("/threads"), [0]);
    assert.deepEqual(h.times("/attention"), [0]);

    await send(socket, marker(32, 32));
    await h.tick(180);
    assert.deepEqual(h.times("/threads"), [0, 990]); // One authoritative completion refresh.
    await send(socket, marker(32, 32)); // Not allowed to complete again, even after refresh has settled.
    await h.tick(10); // Attention's min request gap.
    await h.tick(1000); // Includes the canceled 2s fallback deadline.
    assert.deepEqual(h.times("/threads"), [0, 990]);
    assert.deepEqual(h.times("/attention"), [0, 1000]);
    assert.deepEqual(h.details(), []);

    // Identical historical-looking timestamps, but stream order makes these live.
    const priorThreadRefreshes = h.times("/threads");
    const priorDetailReads = h.details();
    await send(socket, ...[33, 34, 35].map(id => approval(id, "t-live", decided)));
    await h.tick(99);
    assert.deepEqual(h.details(), priorDetailReads);
    await h.tick(1);
    assert.equal(h.details().length, priorDetailReads.length + 1);
    assert.equal(h.details().at(-1), "/threads/t-live");
    await h.tick(180);
    assert.deepEqual(h.times("/threads").slice(0, 2), [0, 990]);
    await send(socket, approval(36, "t-live", decided));
    const detailsBeforeDebounce = h.details().length;
    await h.tick(99);
    assert.equal(h.details().length, detailsBeforeDebounce);
    await h.tick(1);
    assert.equal(h.details().length, detailsBeforeDebounce + 1);
    assert.equal(h.details().at(-1), "/threads/t-live");
    assert.deepEqual(h.times("/threads").slice(0, 2), [0, 990]);
    assert.ok(h.times("/threads").length >= priorThreadRefreshes.length);
  });
}

test("useWorkspace with successful HTTP catch-up still waits for a WS marker, or uses the 2s legacy fallback", async t => {
  const h = await setup(t, { eventsStatus: 200, threads: [thread("t0")] });
  const [socket] = h.sockets;
  const time = new Date(epoch).toISOString();
  await send(socket, approval(1, "t0", time));
  await h.tick(1999);
  assert.deepEqual(h.times("/threads"), [0]);
  assert.deepEqual(h.details(), []);
  await h.tick(1);
  await h.tick(0);
  assert.deepEqual(h.times("/attention"), [0, 2000]);
  await h.tick(179);
  assert.deepEqual(h.times("/threads"), [0]);
  await h.tick(1);
  assert.deepEqual(h.times("/threads"), [0, 2180]);
  assert.deepEqual(h.details(), []);
  await send(socket, marker(1, 1)); // A late marker cannot duplicate the fallback completion.
  await h.tick(180);
  assert.deepEqual(h.times("/threads"), [0, 2180]);
  await send(socket, approval(2, "t0", time));
  await h.tick(100);
  assert.deepEqual(h.details(), ["/threads/t0"]);
});

test("useWorkspace recovers from post-replay /threads 503 on its first retry", async t => {
  const h = await setup(t, { threadStatuses: [200, 503, 200] });
  await send(h.sockets[0], marker());
  await h.tick(180);
  assert.equal(h.state.resourceErrors.threads?.status, 503);
  await h.tick(499);
  assert.deepEqual(h.times("/threads"), [0, 180]);
  await h.tick(1);
  assert.equal(h.state.resourceErrors.threads, null);
  await h.tick(20_000);
  assert.deepEqual(h.times("/threads"), [0, 180, 680]);
});

test("a successful manual workspace refresh cancels a pending /threads retry", async t => {
  const h = await setup(t, { threadStatuses: [200, 503, 200] });
  await send(h.sockets[0], marker());
  await h.tick(180);
  await h.tick(200);
  await act(async () => { await h.state.refresh(); });
  assert.equal(h.state.resourceErrors.threads, null);
  await h.tick(20_000);
  assert.deepEqual(h.times("/threads"), [0, 180, 380]);
});

test("useWorkspace exhausts exactly five /threads retries at 500/1000/2000/4000/8000ms", async t => {
  const h = await setup(t, { threadStatuses: Array(8).fill(503) });
  await send(h.sockets[0], marker());
  await h.tick(180);
  const expected = [0, 180];
  for (const delay of [500, 1000, 2000, 4000, 8000]) {
    await h.tick(delay - 1);
    assert.deepEqual(h.times("/threads"), expected);
    await h.tick(1);
    expected.push(expected.at(-1) + delay);
    assert.deepEqual(h.times("/threads"), expected);
  }
  await h.tick(20_000);
  assert.deepEqual(h.times("/threads"), expected);
  assert.equal(h.state.resourceErrors.threads?.status, 503);
  assert.deepEqual(h.details(), []);
});

test("disconnect cancels the pending retry; reconnect replays again and resets the backoff", async t => {
  const h = await setup(t, { threadStatuses: [200, 503, 503, 503, 200] });
  const [first] = h.sockets;
  await send(first, marker());
  await h.tick(180);
  await h.tick(500); // First retry fails; the next would be due in 1000ms.
  await act(async () => first.close());
  assert.equal(h.state.connected, false);
  await h.tick(1000);
  assert.deepEqual(h.times("/threads"), [0, 180, 680]);
  assert.equal(h.sockets.length, 2);
  const second = h.sockets[1];
  await act(async () => second.open());
  await send(first, marker()); // A stale socket cannot complete the new connection's replay.
  await send(second, approval(1, "t0", new Date(epoch).toISOString()));
  await h.tick(250);
  assert.deepEqual(h.details(), []);
  assert.deepEqual(h.times("/threads"), [0, 180, 680]);
  await send(second, marker(1, 1));
  await h.tick(180);
  assert.equal(h.state.resourceErrors.threads?.status, 503);
  await h.tick(499);
  assert.deepEqual(h.times("/threads"), [0, 180, 680, 2110]);
  await h.tick(1);
  assert.deepEqual(h.times("/threads"), [0, 180, 680, 2110, 2610]);
  assert.equal(h.state.resourceErrors.threads, null);
});

test("unmount cancels a pending /threads retry", async t => {
  const h = await setup(t, { threadStatuses: [200, 503] });
  await send(h.sockets[0], marker());
  await h.tick(180);
  assert.equal(h.state.resourceErrors.threads?.status, 503);
  await h.unmount();
  await h.tick(20_000);
  assert.deepEqual(h.times("/threads"), [0, 180]);
});

test("EventStream forwards replay_complete cursor and count without advancing the event cursor", async t => {
  const h = await setup(t);
  const stream = new EventStream(0);
  t.after(() => stream.close());
  const received = [];
  stream.onReplayComplete(frame => received.push(frame));
  await stream.start();
  const socket = h.sockets[1];
  socket.open();
  socket.sendFrame(marker());
  socket.sendFrame(marker(42, 2));
  assert.deepEqual(received, [marker(), marker(42, 2)]);
  assert.equal(stream.lastEventId, 0);
});
