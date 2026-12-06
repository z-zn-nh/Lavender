import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const page = readFileSync(new URL("../src/PageView.tsx", import.meta.url), "utf8");

test("disabled legacy bindings open a separate confirmation dialog on matching tabs", () => {
  assert.match(page, /const showLegacyBindings = filter === "全部" \|\| filter === "未连接";/);
  assert.match(page, /\{showLegacyBindings && legacyBindings\.length > 0/);
  const rebind = page.match(/<RssRebindDialog[\s\S]*?\}\} \/>/)?.[0];
  assert.ok(rebind);
  assert.match(rebind, /initialUrl=\{binding\.rss_feed_url \?\? ""\} targets=\{rssTargets\}/);
  assert.match(rebind, /setRssBindings/);
  assert.doesNotMatch(rebind, /setRss(?:Url|Scope|Item|Task|Watch)\(/);
  assert.match(page, /const showSetup = filter !== "已连接";/);
  assert.match(page, /\{showSetup && <>[\s\S]*?aria-label="匹配范围"/);
  assert.match(page, /<SelectValue placeholder="选择范围" \/>/);
  assert.doesNotMatch(page, /setRssScope\("item"\)/);
});
