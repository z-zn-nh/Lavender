import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { API_BASE, getThreadDiff } from "../src/api.ts";
import { diffChangeLabel, diffContentLabel } from "../src/threadDiffModel.ts";

const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("thread diff requests are scoped to one encoded thread and abortable", async t => {
  const payload = { thread_id: "thread-a", scope: "worktree", state: "ready", reason: null,
    base_commit: "a".repeat(40), files: [], truncated: false };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(payload));
  const controller = new AbortController();
  assert.deepEqual(await getThreadDiff("thread/a", controller.signal), payload);
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    `${API_BASE}/threads/thread%2Fa/diff`, { cache: "no-store", signal: controller.signal },
  ]);
});

test("file states distinguish metadata-only, binary, omitted, and never imply write actions", () => {
  assert.equal(diffChangeLabel("untracked"), "未跟踪（不读取内容）");
  assert.equal(diffContentLabel("binary"), "二进制文件（不显示内容）");
  assert.equal(diffContentLabel("omitted"), "文件过大或结果已截断");
  assert.equal(diffContentLabel("metadata"), "仅检测到文件变化");
  const view = read("ThreadView.tsx");
  assert.match(view, /getThreadDiff\(activeId, controller\.signal\)/);
  assert.match(view, /return \(\) => controller\.abort\(\)/);
  assert.match(view, /diffThreadIdRef\.current === activeId/);
  assert.match(view, /刷新差异/);
  assert.match(view, /parseDiff\(file\.patch\)/);
  assert.doesNotMatch(view, /applyPatch|git\s+(?:add|commit|push|merge)|onApplyDiff/);
});
