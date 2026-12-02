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

test("socket close cancels an active probe and pauses polling until reconnect", async () => {
  const h = harness();
  h.watcher.setConnected(true);
  const old = h.requests.at(-1);
  const count = h.requests.length;
  h.watcher.setConnected(false);
  assert.deepEqual(h.statuses, [true]);
  assert.equal(old.signal.aborted, true);
  assert.equal(h.timers.size, 0);
  h.tick(3 * HEARTBEAT_POLL_MS);
  h.watcher.setConnected(false);
  assert.equal(h.requests.length, count);

  h.watcher.setConnected(true);
  assert.equal(h.requests.length, count + 1);
  old.resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true]);
  h.requests.at(-1).resolve(true);
  await Promise.resolve();
  assert.deepEqual(h.statuses, [true, false]);
  h.tick(HEARTBEAT_POLL_MS);
  assert.equal(h.requests.length, count + 2);
  h.watcher.dispose();
});

test("socket close also cancels a poll scheduled after a successful heartbeat", async () => {
  const h = harness();
  h.watcher.setConnected(true);
  h.requests.at(-1).resolve(true);
  await Promise.resolve();
  assert.equal(h.timers.size, 1);
  const count = h.requests.length;
  h.watcher.setConnected(false);
  assert.equal(h.timers.size, 0);
  h.tick(3 * HEARTBEAT_POLL_MS);
  assert.equal(h.requests.length, count);
  assert.deepEqual(h.statuses, [true]);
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

test("the core notice is text-only and mounted once above all views and settings", () => {
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  const hook = readFileSync(new URL("../src/useWorkspace.ts", import.meta.url), "utf8");
  const dialog = readFileSync(new URL("../src/components/ui/dialog.tsx", import.meta.url), "utf8");
  const inboxDialog = readFileSync(new URL("../src/InboxDialog.tsx", import.meta.url), "utf8");
  const settingsDialog = readFileSync(new URL("../src/SettingsDialog.tsx", import.meta.url), "utf8");

  function extractZIndices(fragment) {
    const values = [];
    for (const match of fragment.matchAll(/(?:^|[\s"'`])(?:[a-z0-9\[\]-]+:)*!?z-(\d+|\[[^\]]+\]|auto)(?=$|[\s"'`])/g)) {
      const raw = match[1];
      if (raw === "auto") {
        values.push(Infinity);
        continue;
      }
      const bracket = /^\[(\d+)\]$/.exec(raw);
      values.push(bracket ? Number(bracket[1]) : /^\d+$/.test(raw) ? Number(raw) : NaN);
    }
    if (/\bzIndex\b/.test(fragment)) {
      values.push(Infinity);
    }
    return values;
  }

  function extractOpeningTag(src, tagName) {
    const start = src.indexOf(`<${tagName}`);
    if (start < 0) return null;
    let i = start + tagName.length + 1;
    let braceDepth = 0;
    let quote = null;
    while (i < src.length) {
      const ch = src[i];
      if (quote) {
        if (ch === "\\" && quote !== "`") {
          i += 2;
          continue;
        }
        if (ch === quote) quote = null;
      } else if (ch === "\"" || ch === "'" || ch === "`") {
        quote = ch;
      } else if (ch === "{") {
        braceDepth += 1;
      } else if (ch === "}") {
        braceDepth = Math.max(0, braceDepth - 1);
      } else if (ch === ">" && braceDepth === 0) {
        return src.slice(start, i + 1);
      }
      i += 1;
    }
    return null;
  }

  const bannerMatch = /<\/main>\s*\{data\.coreUnresponsive && <div className=\{`(pointer-events-none [^`]*z-\[80\][^`]*)`\}>\s*<Alert role="status"[^>]*>\s*<AlertDescription[^>]*>核心无响应，请重启<\/AlertDescription>\s*<\/Alert>\s*<\/div>\}\s*(?:\{inboxOpen && <InboxDialog[\s\S]*?\/>\s*\}\s*)?\{settings && <SettingsDialog/.exec(app);
  assert.ok(bannerMatch, "App.tsx must mount the coreUnresponsive banner above dialogs");
  const bannerZValues = extractZIndices(bannerMatch[1]);
  assert.deepEqual(bannerZValues, [80]);
  const bannerZ = bannerZValues[0];

  const overlayTag = extractOpeningTag(dialog, "DialogPrimitive.Overlay");
  const contentTag = extractOpeningTag(dialog, "DialogPrimitive.Content");
  assert.ok(overlayTag && contentTag, "dialog.tsx must render DialogPrimitive.Overlay and DialogPrimitive.Content");
  const overlayZ = extractZIndices(overlayTag);
  const contentZ = extractZIndices(contentTag);
  assert.ok(overlayZ.length > 0 && overlayZ.every(z => Number.isFinite(z) && z < bannerZ),
    `DialogOverlay z-index (${overlayZ.join(", ")}) must stay below banner z-${bannerZ}`);
  assert.ok(contentZ.length > 0 && contentZ.every(z => Number.isFinite(z) && z < bannerZ),
    `DialogContent z-index (${contentZ.join(", ")}) must stay below banner z-${bannerZ}`);

  for (const [name, src] of [["InboxDialog.tsx", inboxDialog], ["SettingsDialog.tsx", settingsDialog]]) {
    for (const tagName of ["DialogContent", "DialogOverlay"]) {
      let cursor = 0;
      while (true) {
        const next = src.indexOf(`<${tagName}`, cursor);
        if (next < 0) break;
        const tag = extractOpeningTag(src.slice(next), tagName);
        assert.ok(tag, `${name} contains unclosed <${tagName}>`);
        const overrides = extractZIndices(tag);
        assert.equal(overrides.length, 0, `${name} must not pass custom z-index/zIndex overrides to ${tagName}: ${tag}`);
        cursor = next + tag.length;
      }
    }
  }

  assert.equal(app.match(/核心无响应，请重启/g)?.length, 1);
  assert.match(app, /const showChatConnectionStatus = !data\.coreUnresponsive && \(data\.error \|\| !data\.connected\)/);
  assert.match(hook, /heartbeat\.setConnected\(value\)/);
  assert.match(hook, /heartbeat\.dispose\(\)/);
});
