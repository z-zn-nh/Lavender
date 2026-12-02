import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { elapsedText } from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const css = read("../src/index.css");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("Sidebar renders fix39 top nav, Threads list with project scope & Workers menu, and bottom Settings + Connectors footer (fix39 + V5)", () => {
	assert.match(sidebar, /aria-label="Threads"/);
	assert.doesNotMatch(sidebar, /还没有 Task/);
	assert.match(sidebar, /aria-label="搜索"/);
	assert.match(sidebar, /aria-label="登记文件夹"/);
	assert.match(sidebar, /aria-label="新建线程"/);
	assert.match(sidebar, /<span>空间<\/span>/);
	assert.match(sidebar, /<span className="sr-only">连接器<\/span>/);
	assert.match(sidebar, /后台 Worker · \$\{workersCount\}/);
	assert.match(app, /aria-label="设置"/);
});

test("v4 TaskBallMenu is removed from top bar while elapsedText formatting stays intact", () => {
	assert.doesNotMatch(app, /TaskBallMenu|renderTopBalls/);
	assert.doesNotMatch(css, /\.task-popover\b/);
	const fiveMinutesAgo = new Date(Date.now() - 5 * 60_000).toISOString();
	assert.equal(elapsedText(fiveMinutesAgo), "5 分钟");
});

test("data-tauri-drag-region never covers top-bar interactive controls (TASK-34 #2)", () => {
	// Only the flex-1 middle spacer carries data-tauri-drag-region in App top bar, not a full-width inset-x-0 strip.
	assert.doesNotMatch(app, /inset-x-0 top-0[^\n>]*data-tauri-drag-region/);
	assert.match(app, /<div className="pointer-events-auto h-full min-w-3 flex-1" data-tauri-drag-region=\{desktop \|\| undefined\}/);
});

test("collapsed chat and composer clear floating bottom-left Settings without altering single-row grid (TASK-35)", () => {
	assert.doesNotMatch(css, /--rail-w/);
	assert.match(css, /\.app\.sidebar-collapsed\s*\{\s*grid-template-columns:\s*0\s+minmax\(0,\s*1fr\);/);
	assert.match(css, /\.app\.sidebar-collapsed \.chat-log,\s*\.app\.sidebar-collapsed \.chat-log \+ div\s*\{[^}]*padding-left:/);
	assert.match(app, /sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.match(chat, /<div className="(?=[^"]*\bshrink-0\b)(?=[^"]*\bmin-w-0\b)(?=[^"]*\bpb-5\b)(?=[^"]*\bpt-2\b)[^"]*">/);
});

test("RightPanel header aligns on the top-2 h-8 titlebar row and reserves clearance for desktop WindowControls (TASK-34 #4)", () => {
	assert.match(rightPanel, /<header className="mt-2 flex h-8 shrink-0 items-center gap-1\.5 pl-3" style=\{\{ paddingRight \}\}/);
	assert.match(rightPanel, /const paddingRight = headerRightReserve \?\? \(desktop \? 140 : 12\);/);
	assert.match(app, /const rightPanelHeaderReserve = \(desktop \? 136 : 12\)/);
	assert.match(app, /headerRightReserve=\{rightPanelHeaderReserve\}/);
});
