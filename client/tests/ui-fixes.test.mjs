import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const settings = await readFile(new URL("../src/SettingsDialog.tsx", import.meta.url), "utf8");

test("Flash fallback preference is rendered as an accessible Pine Switch", () => {
  assert.match(settings, /<Switch[\s\S]*?checked=\{allowMainModel === true\}[\s\S]*?aria-label="未配置 Flash 时允许主力模型代审"/);
  assert.doesNotMatch(settings, /<input type="checkbox" role="switch"/);
  assert.doesNotMatch(settings, /<button[^>]*role="switch"/);
});
