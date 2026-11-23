import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const page = readFileSync(new URL("../src/PageView.tsx", import.meta.url), "utf8");

test("disabled legacy bindings appear on matching tabs and rebind opens an empty RSS form", () => {
  assert.match(page, /const showLegacyBindings = filter === "全部" \|\| filter === "未连接";/);
  assert.match(page, /\{showLegacyBindings && legacyBindings\.length > 0/);
  assert.match(page, /onClick=\{\(\) => \{ setFilter\("全部"\); setRssUrl\(""\); setRssScope\(""\); setRssItem\(""\); setRssTask\(""\); \}\}/);
  assert.match(page, /const showSetup = filter !== "已连接";/);
  assert.match(page, /\{showSetup && <>[\s\S]*?aria-label="匹配范围"/);
  assert.match(page, /<option value="">选择范围<\/option>/);
  assert.doesNotMatch(page, /setRssScope\("item"\)/);
});
