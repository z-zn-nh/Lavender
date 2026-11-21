import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { providerWaitLabel } from "../src/workspaceModel.ts";

const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("provider queue names the supplier, origin and each active cap in Chinese", () => {
  const wait = { id: "not-for-display", provider: "chatflowsai", source: "pi", reasons: ["concurrency", "rpm"] };
  assert.equal(providerWaitLabel(wait), "chatflowsai · Pi · 并发已满、每分钟请求数已达上限");
  assert.equal(providerWaitLabel({ ...wait, source: "router", reasons: ["fifo"] }), "chatflowsai · 对话 · 等候前序请求");
  assert.equal(providerWaitLabel({ ...wait, source: "flash", reasons: ["rpm"] }), "chatflowsai · 事件判定 · 每分钟请求数已达上限");
});

test("live queue snapshots replace stale rows and Chat cancels only the chosen wait", () => {
  const api = read("api.ts");
  const stream = read("events.ts");
  const workspace = read("useWorkspace.ts");
  const chat = read("Chat.tsx");
  assert.match(api, /&provider_waits=true/);
  assert.match(stream, /frame.type === "provider_waits" && Array.isArray\(frame.waits\)/);
  assert.match(stream, /socket\.onclose[\s\S]*?listener\(\[\]\)/);
  assert.match(workspace, /onProviderWaits\(waits => \{\s*if \(!disposed\) setProviderWaits\(waits\)/);
  assert.match(stream, /onProviderWaits[\s\S]*?return \(\) => \{ this\.providerWaitListeners\.delete\(listener\)/);
  assert.match(workspace, /unsubscribeProviderWaits\(\);\s*stream\.close\(\)/);
  assert.match(read("App.tsx"), /providerWaits=\{data\.providerWaits\}/);
  assert.match(chat, /providerWaits.length > 0[\s\S]*?key=\{wait.id\}/);
  assert.match(chat, /await cancelProviderWait\(wait\.id\)/);
  assert.match(chat, /cancelled \? "cancelled" : "gone"/);
  assert.match(chat, /aria-label=\{`取消等待：\$\{label\}`\}/);
  assert.match(api, /waits\/\$\{encodeURIComponent\(id\)\}\/cancel`, \{ method: "POST" \}/);
});
