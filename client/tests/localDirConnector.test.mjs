import assert from "node:assert/strict";
import { test } from "node:test";
import { availableDirectoryFolders } from "../src/localDirConnectorModel.ts";

test("a registered folder stays selectable until a manual watch is created", () => {
  const folders = [{ id: "folder-a", root_path: "C:/private/a" }, { id: "folder-b", root_path: "C:/private/b" }];
  const watches = [{ id: "watch-a", folder_id: "folder-a", alias: "notes", enabled: false,
    interval_seconds: 30, generation: 1 }];
  assert.deepEqual(availableDirectoryFolders(folders, watches), [folders[1]]);
});

test("local-directory connector uses library controls, registered folder IDs and no path API payload", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async (_url, init = {}) => {
    if (!init.method) return Response.json({ watches: [], environment: [
      { alias: "legacy", enabled: true, interval_seconds: 30, read_only: true },
    ] });
    return Response.json({ id: "watch-a", folder_id: "folder-a", alias: "notes", enabled: true,
      interval_seconds: 30, generation: 0 });
  });
  const { getLocalDirWatches, setLocalDirWatch } = await import("../src/api.ts");
  await getLocalDirWatches();
  await setLocalDirWatch({ folder_id: "folder-a", alias: "notes", enabled: true, interval_seconds: 30 });
  const [read, write] = fetch.mock.calls;
  assert.match(read.arguments[0], /\/sources\/local-dir\/watches$/);
  assert.equal(read.arguments[1].cache, "no-store");
  assert.deepEqual(JSON.parse(write.arguments[1].body), {
    folder_id: "folder-a", alias: "notes", enabled: true, interval_seconds: 30,
  });
  assert.doesNotMatch(write.arguments[1].body, /root_path|C:\\private|secret contents/);

  const page = (await import("node:fs")).readFileSync(new URL("../src/PageView.tsx", import.meta.url), "utf8");
  const card = (await import("node:fs")).readFileSync(new URL("../src/LocalDirectoryConnector.tsx", import.meta.url), "utf8");
  assert.match(page, /<LocalDirectoryConnector filter=/);
  assert.match(card, /授权并开始监听/);
  assert.match(card, /只读，需修改 Core 配置管理/);
  assert.match(card, /Switch aria-label/);
  assert.doesNotMatch(card, /<(?:div|span|input|button|svg)\b|\b(?:style|className)=/);
});
