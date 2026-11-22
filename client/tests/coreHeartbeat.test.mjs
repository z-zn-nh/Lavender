import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { HEARTBEAT_POLL_MS, HEARTBEAT_TIMEOUT_MS, probeCore, watchCoreHeartbeat } from "../src/coreHeartbeat.ts";

function harness() {
  const requests = [];
  const statuses = [];
  const timers = new Map();
  let time = 0;
  let nextId = 0;
  const clock = {
    now: () => time,
    setTimeout(callback, delay) {
      const id = ++nextId;
      timers.set(id, { callback, at: time + delay });
      return id;
    },
    clearTimeout: id => timers.delete(id),
  };
  function tick(ms) {
    const end = time + ms;
    for (;;) {
      const due = [...timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      const [id, timer] = due;
      time = Math.max(time, timer.at);
      timers.delete(id);
      timer.callback();
    }
    time = end;
  }
  const watcher = watchCoreHeartbeat(signal => new Promise((resolve, reject) => {
    requests.push({ signal, resolve, reject });
  }), value => statuses.push(value), clock);
  return { requests, statuses, watcher, timers, tick, jump: ms => { time += ms; } };
}

test("a silent transport reports timeout with the socket still connected; only a fresh beat clears it", async () => {
  const h = harness();
  h.watcher.setConnected(true);
  const hung = h.requests.at(-1);
  h.tick(HEARTBEAT_TIMEOUT_MS - 1);
  assert.deepEqual(h.statuses, []);
  h.tick(1);
  assert.deepEqual(h.statuses, [true]);
  assert.equal(hung.signal.aborted, true);
  hung.resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true]);
  h.tick(HEARTBEAT_POLL_MS);
  h.requests.at(-1).resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true, false]);
  h.watcher.dispose();
  assert.equal(h.timers.size, 0);
});

test("socket close shows the notice despite successful HTTP; reconnect invalidates older probes", async () => {
  const h = harness();
  h.watcher.setConnected(true);
  const old = h.requests.at(-1);
  h.watcher.setConnected(false);
  assert.deepEqual(h.statuses, [true]);
  assert.equal(old.signal.aborted, true);
  h.requests.at(-1).resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true]);
  h.tick(HEARTBEAT_POLL_MS);
  const disconnected = h.requests.at(-1);
  h.watcher.setConnected(true);
  assert.equal(disconnected.signal.aborted, true);
  old.resolve(true);
  disconnected.resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true]);
  h.requests.at(-1).resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true, false]);
  h.watcher.dispose();
});

test("a delayed timer cannot make a late success timely; disposal aborts pending work", async () => {
  const h = harness();
  h.jump(HEARTBEAT_TIMEOUT_MS + 1);
  h.requests[0].resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true]);
  h.tick(HEARTBEAT_POLL_MS);
  const pending = h.requests.at(-1);
  h.watcher.dispose();
  pending.resolve(true);
  await Promise.resolve();
  assert.equal(pending.signal.aborted, true);
  assert.deepEqual(h.statuses, [true]);
  assert.equal(h.timers.size, 0);
});

test("HTTP failure and probe rejection stay unresponsive until a good heartbeat", async () => {
  const h = harness();
  h.requests.at(-1).reject(new Error("fake transport error"));
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true]);
  h.tick(HEARTBEAT_POLL_MS);
  h.requests.at(-1).resolve(false);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true]);
  h.tick(HEARTBEAT_POLL_MS);
  h.requests.at(-1).resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true, false]);
  h.watcher.dispose();
});

test("heartbeat explicitly probes the local core with no cached response", async t => {
  const signal = new AbortController().signal;
  const base = "http://fake-core.invalid";
  let body = { ok: true, loop_stalled: true };
  let ok = true;
  const fakeFetch = t.mock.method(globalThis, "fetch", async () => ({ ok, json: async () => body }));
  assert.equal(await probeCore(base, signal), true, "past loop lag does not invalidate current liveness");
  assert.deepEqual(fakeFetch.mock.calls[0].arguments, [`${base}/heartbeat`, { signal, cache: "no-store" }]);
  body = { ok: false };
  assert.equal(await probeCore(base, signal), false);
  ok = false;
  body = { ok: true };
  assert.equal(await probeCore(base, signal), false);
});

test("the existing connection status renders a text-only core notice", () => {
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  const hook = readFileSync(new URL("../src/useWorkspace.ts", import.meta.url), "utf8");
  assert.match(app, /data\.coreUnresponsive\) && <span[^>]*role="status">\s*<span>\{data\.coreUnresponsive \? "核心无响应，请重启"/);
  assert.match(app, /data\.error && !data\.coreUnresponsive && <button/);
  assert.match(hook, /heartbeat\.setConnected\(value\)/);
  assert.match(hook, /heartbeat\.dispose\(\)/);
});
