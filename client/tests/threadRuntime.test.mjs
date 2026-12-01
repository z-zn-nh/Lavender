import assert from "node:assert/strict";
import test from "node:test";
import { threadRuntimeLabel, threadRuntimeOptionText, visibleThreadRuntimes } from "../src/threadRuntimeModel.ts";

const runtime = (adapter, overrides = {}) => ({
  adapter,
  label: adapter,
  available: true,
  version: "1.2.3",
  reason: null,
  ...overrides,
});

test("missing and unknown thread adapters display as Pi", () => {
  assert.equal(threadRuntimeLabel(undefined), "Pi");
  assert.equal(threadRuntimeLabel("legacy"), "Pi");
});

test("only Pi, Codex and Claude are exposed in the runtime selector", () => {
  assert.deepEqual(visibleThreadRuntimes([
    runtime("pi_rpc"), runtime("codex_app_server"), runtime("claude_agent_sdk"), runtime("gemini_acp"),
  ]).map(item => item.adapter), ["pi_rpc", "codex_app_server", "claude_agent_sdk"]);
});

test("unavailable selector option includes its reason", () => {
  assert.equal(threadRuntimeOptionText(runtime("claude_agent_sdk", {
    label: "Claude", available: false, version: null, reason: "CLI 未找到",
  })), "Claude — CLI 未找到");
});
