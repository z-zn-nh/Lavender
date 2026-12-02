import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { API_BASE, getThreadDirectoryOptions } from "../src/api.ts";

const dialog = readFileSync(new URL("../src/CreateThreadDialog.tsx", import.meta.url), "utf8");

test("directory probe is scoped to the selected folder and runtime and is abortable", async t => {
  const options = { shared_reason: null, worktree_reason: "Git baseline missing" };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(options));
  const { signal } = new AbortController();
  assert.deepEqual(await getThreadDirectoryOptions("folder/id", "pi_rpc", signal), options);
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    `${API_BASE}/folders/folder%2Fid/thread-directory-options?adapter=pi_rpc`, { cache: "no-store", signal },
  ]);
  assert.match(dialog, /directoryProbe\?\.key === probeKey/);
  assert.match(dialog, /return \(\) => controller\.abort\(\)/);
});

test("creation keeps auto by default and never silently submits a blocked explicit mode", () => {
  assert.match(dialog, /setDirectoryMode\("auto"\)/);
  assert.match(dialog, /value="worktree" disabled=\{!probe\?\.options \|\| !!probe\.options\.worktree_reason\}/);
  assert.match(dialog, /if \(busy \|\| !onCreateThread \|\| directoryBlocked\) return/);
  assert.match(dialog, /directory_mode: directoryMode/);
  assert.match(dialog, /重试目录检查/);
  assert.match(dialog, /正在检查目录选项/);
});
