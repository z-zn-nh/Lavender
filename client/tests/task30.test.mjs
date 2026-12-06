import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const sidebar = read("../src/Sidebar.tsx");
const settings = read("../src/SettingsDialog.tsx");
const pageView = read("../src/PageView.tsx");
const css = read("../src/index.css");

test("obsolete Inbox, CreateSubscriptionDialog, and CreateAutomationDialog files are removed from src", () => {
	assert.equal(existsSync(new URL("../src/Inbox.tsx", import.meta.url)), false);
	assert.equal(existsSync(new URL("../src/CreateSubscriptionDialog.tsx", import.meta.url)), false);
	assert.equal(existsSync(new URL("../src/CreateAutomationDialog.tsx", import.meta.url)), false);
});

test("Sidebar omits empty Task placeholder and has no bottom hairline divider (TASK-30 / TASK-37)", () => {
	assert.doesNotMatch(sidebar, /还没有 Task/);
	assert.doesNotMatch(sidebar, /border-t border-white/);
});

test("SettingsDialog uses Pine flat FieldSeparator layout and removes Inbox copy (TASK-30 / Pine)", () => {
	assert.match(settings, /FieldSeparator/);
	assert.doesNotMatch(settings, /<Card\b/);
	assert.doesNotMatch(settings, /回到 Inbox/);
});

test("Composer uses Pine InputGroup flat container without bottom shortcut line (TASK-30 / Pine Slice 2)", () => {
	assert.match(css, /\.composer\s*\{[^}]*border-radius:\s*var\(--radius\)\s*;/);
	assert.match(chat, /<InputGroup[\s\S]*?data-slot="composer"/);
	assert.match(chat, /rows=\{1\}/);
	assert.doesNotMatch(chat, /Shift\+Enter 换行<\/span>/);
});

test("PageView merges archived tasks and uses ToggleGroup filter tabs (TASK-30)", () => {
	assert.match(pageView, /archivedTasks/);
	assert.match(pageView, /<ToggleGroup[\s\S]*?type="single"/);
	assert.match(app, /sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
});

test("TASK-30 animations respect prefers-reduced-motion without breaking transform layout", () => {
	assert.match(css, /@media \(prefers-reduced-motion: reduce\)/);
	assert.match(css, /\.view-enter\b/);
	assert.match(css, /\.right-panel-enter\b/);
});
