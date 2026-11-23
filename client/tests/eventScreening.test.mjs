import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { getEventScreeningSettings, getInbox, patchAutomation, retryExternalScreening, setEventScreeningSettings } from "../src/api.ts";

const read = name => readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8");

test("W5aa persists explicit Boolean opt-in and edits only the event rule trigger", async t => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push([new URL(url).pathname, options?.method ?? "GET", options?.body && JSON.parse(options.body)]);
    return Response.json({ allow_main_model: options?.method === "PATCH" });
  });
  assert.deepEqual(await getEventScreeningSettings(), { allow_main_model: false });
  assert.deepEqual(await setEventScreeningSettings(true), { allow_main_model: true });
  const trigger = { source: "rss", include: ["Lavender"], exclude: ["ads"], from: ["author"], deterministic: true };
  await patchAutomation("rule/one", { trigger });
  assert.deepEqual(calls, [
    ["/settings/event-screening", "GET", undefined],
    ["/settings/event-screening", "PATCH", { allow_main_model: true }],
    ["/automations/rule%2Fone", "PATCH", { trigger }],
  ]);
  assert.match(read("SettingsDialog.tsx"), /未配置 Flash 时允许主力模型代审/);
  assert.match(read("SettingsDialog.tsx"), /checked=\{allowMainModel === true\}/);
  assert.match(read("PageView.tsx"), /item.trigger_kind === "event" && item.action_kind === "router_work" && onDeterministicRule/);
  assert.match(read("PageView.tsx"), /checked=\{deterministic\}/);
  assert.match(read("App.tsx"), /trigger: \{ \.\.\.item.trigger, source, deterministic \}/);
});

test("W5aa inbox shows external text by stable receipt ID and only retries retained receipts", async t => {
  const item = { source_event_id: 14, source: "rss", title: "<script>untrusted</script>",
    body: "external data", author: "author", retryable: true, received_at: "2026-01-02T00:00:00Z" };
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push([new URL(url).pathname, options?.method ?? "GET"]);
    return Response.json({ tasks: [], external_events: [item] });
  });
  assert.deepEqual((await getInbox()).external_events, [item]);
  await retryExternalScreening(item.source_event_id);
  assert.deepEqual(calls, [["/inbox", "GET"], ["/inbox/external/14/retry", "POST"]]);
  assert.match(read("useWorkspace.ts"), /external\\\.inbox_/);
  assert.match(read("App.tsx"), /<InboxDialog inbox=\{data.inbox\}/);
  const inbox = read("InboxDialog.tsx");
  assert.match(inbox, /key=\{item.source_event_id\}/);
  assert.match(inbox, /item.retryable && <button/);
  assert.match(inbox, /\{item.body\}/);
  assert.doesNotMatch(inbox, /dangerouslySetInnerHTML|Markdown/);
  assert.doesNotMatch(read("Chat.tsx"), /external\.inbox_pending|external_events/);
});
