import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const page = readFileSync(new URL("../src/PageView.tsx", import.meta.url), "utf8");
const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");

test("RSS controls use each persisted feed interval without enabling mail or connector prompts", () => {
  assert.match(page, /trigger\.seconds \/ 60/);
  assert.match(page, /rssIntervalDrafts\[feedUrl\]/);
  assert.match(page, /setRssWatch\(\{ feed_url: feedUrl, enabled, interval_minutes: intervalMinutes \}\)/);
  assert.match(page, /item\.archived_at === null/);
  assert.doesNotMatch(page, /邮箱（Mail）|onCreatePrompt/);
  assert.doesNotMatch(app, /CONNECTOR_PROMPT_TEMPLATE/);
});

test("RSS watch rows do not use the generic automation PATCH toggle", () => {
  assert.match(page, /item\.action_kind !== "rss_watch" && onToggleAutomation/);
  assert.match(page, /在连接器中管理/);
});
