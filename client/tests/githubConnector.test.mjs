import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { API_BASE, ApiError, getGitHubBindings, getGitHubSourceStatus, setGitHubBinding } from "../src/api.ts";
import { githubBindingRequest, githubStatusLabel } from "../src/githubConnectorModel.ts";

const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("GitHub status distinguishes unconfigured, baseline, healthy, throttled and failed polls", () => {
  const configured = status => ({ enabled: true, participating: false, status });
  assert.equal(githubStatusLabel({ enabled: false, status: "disabled", reason: "missing_token" }), "未配置");
  assert.equal(githubStatusLabel({ enabled: false, status: "disabled", reason: "invalid_token_config" }), "配置无效");
  assert.match(githubStatusLabel(configured("baseline")), /已建立基线/);
  for (const status of ["processed", "unchanged"]) assert.equal(githubStatusLabel(configured(status)), "正常");
  assert.match(githubStatusLabel(configured("backoff")), /限流/);
  assert.equal(githubStatusLabel(configured("failed")), "轮询失败");
  assert.equal(githubStatusLabel(configured("offline-secret-canary")), "状态未知");
});

test("binding requires an eligible target and preserves notification IDs as strings", () => {
  const targets = new Map([["lead-task", {}]]);
  const thread_id = "00123456789012345678901234567890";
  assert.deepEqual(githubBindingRequest(` ${thread_id} `, "lead-task", targets), { thread_id, task_id: "lead-task" });
  assert.equal(githubBindingRequest("123", "stale-target", targets), null);
  for (const invalid of ["", "#42", "0123.0", "１２３", "1".repeat(33)]) {
    assert.equal(githubBindingRequest(invalid, "lead-task", targets), null);
  }
});

test("GitHub connector uses only the local Core endpoints and never sends credential fields", async t => {
  const payload = { thread_id: "123", task_id: "lead-task" };
  const binding = { ...payload, created_at: "2026-01-02T00:00:00Z" };
  const status = { enabled: true, status: "backoff", participating: false };
  const reply = [Response.json(status), Response.json({ bindings: [] }), Response.json(binding),
    Response.json({ detail: "target unavailable" }, { status: 422 })];
  const fetch = t.mock.method(globalThis, "fetch", async () => reply.shift());
  const signal = new AbortController().signal;
  assert.deepEqual(await getGitHubSourceStatus(signal), status);
  assert.deepEqual(await getGitHubBindings(signal), { bindings: [] });
  assert.deepEqual(await setGitHubBinding({ ...payload, token: "offline-secret-canary" }), binding);
  await assert.rejects(() => setGitHubBinding(payload), error => error instanceof ApiError && error.status === 422);
  assert.deepEqual(fetch.mock.calls.map(({ arguments: [url, init] }) => [url, init.method ?? "GET"]), [
    [API_BASE + "/sources/github/status", "GET"], [API_BASE + "/sources/github/bindings", "GET"],
    [API_BASE + "/sources/github/bindings", "POST"], [API_BASE + "/sources/github/bindings", "POST"],
  ]);
  assert.equal(fetch.mock.calls[0].arguments[1].signal, signal);
  for (const { arguments: [, init] } of fetch.mock.calls.slice(2)) {
    assert.deepEqual(JSON.parse(init.body), payload);
    assert.deepEqual(init.headers, { "content-type": "application/json" });
  }
});

test("the connectors page mounts a library-only GitHub card with the filtered target list", () => {
  assert.match(read("PageView.tsx"), /else if \(isConnectors\)[\s\S]*?<GitHubConnector[^>]*targets=\{rssTargets\}/);
  const connector = read("GitHubConnector.tsx");
  assert.match(connector, /githubBindingRequest\(thread, task, targets\)/);
  assert.match(connector, /setGitHubBinding\(payload\)/);
  assert.doesNotMatch(connector, /<(?:div|span|input|button|select|svg)\b|\b(?:style|className)=/);
});
