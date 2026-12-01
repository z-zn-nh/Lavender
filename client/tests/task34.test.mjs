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
const taskBallMenu = read("../src/TaskBallMenu.tsx");

test("Sidebar renders v5 folder-thread tree, Outputs view, and bottom Settings + Workers pill (V5-4b)", () => {
	assert.match(sidebar, /aria-label="文件夹与线程"/);
	assert.match(sidebar, /aria-label="R 的产出"/);
	assert.doesNotMatch(sidebar, /还没有 Task/);
	assert.match(sidebar, /aria-label="搜索"/);
	assert.match(sidebar, /aria-label="新建"/);
	assert.match(sidebar, /成果与历史任务/);
	assert.match(sidebar, /<span[^>]*>连接器<\/span>/);
	assert.match(sidebar, /<Badge[^>]*>后台 · \{workersCount\}<\/Badge>/);
	assert.match(app, /aria-label="设置"/);
});

test("Task balls appear in shared top bar only when collapsed; clicking a ball toggles dropdown while row click opens Task (TASK-37)", () => {
	// App gates top-bar TaskBallMenu on collapsed && activeTasks.length > 0 via renderTopBalls.
	assert.match(app, /const topBallsVisible = collapsed && activeTasks\.length > 0;/);
	const topBarMatch = /<div className=\{`pointer-events-none absolute inset-x-0 top-0 z-\[60\] flex h-10[\s\S]*?<TaskBallMenu[\s\S]*?<\/div>\s*<\/div>/.exec(app);
	assert.ok(topBarMatch, "App renders top bar with TaskBallMenu");
	assert.match(topBarMatch[0], /\{renderTopBalls &&[\s\S]*?<TaskBallMenu/, "TaskBallMenu renders inside topBallsVisible/renderTopBalls fade container");
	assert.match(topBarMatch[0], /collapsed && <button type="button" aria-label="搜索"[\s\S]*?<TaskBallMenu/);

	// Clicking ball buttons or +N only toggles menu, never calls onSelectTask directly.
	const triggers = [...taskBallMenu.matchAll(/className="task-ball-(?:trigger|overflow)[^"]*"/g)];
	assert.equal(triggers.length, 2);
	for (const block of taskBallMenu.matchAll(/<button[\s\S]*?task-ball-(?:trigger|overflow)[\s\S]*?>/g)) {
		assert.match(block[0], /onClick=\{toggleMenu\}/);
		assert.doesNotMatch(block[0], /onSelectTask/);
	}
	assert.match(taskBallMenu, /role="menuitem"[\s\S]*?onClick=\{\(\) => selectRow\(item\.task\.id\)\}/);
});

test("TaskBallMenu card uses light styling, hover bridge, ~120ms hover delay, elapsed time, and highlighted waiting status (TASK-34 #2)", () => {
	assert.match(taskBallMenu, /export const POPOVER_OPEN_DELAY_MS = 120;/);
	assert.match(taskBallMenu, /export const POPOVER_CLOSE_DELAY_MS = 150;/);
	assert.match(taskBallMenu, /className=\{`absolute left-0 top-full z-\[70\] pt-1\.5/);
	assert.match(taskBallMenu, /task-popover w-\[300px\] max-h-\[340px\] overflow-y-auto rounded-\[12px\] border border-border/);
	assert.match(taskBallMenu, /elapsedText\(item\.task\.created_at\)/);
	assert.match(taskBallMenu, /taskLatestProgress\(item, details, events\)/);
	assert.match(taskBallMenu, /isWaiting[\s\S]*?bg-warning\/20 font-semibold text-warning/);

	// Verify elapsedText formatting produces human-readable Chinese duration.
	const fiveMinutesAgo = new Date(Date.now() - 5 * 60_000).toISOString();
	assert.equal(elapsedText(fiveMinutesAgo), "5 分钟");
});

test("data-tauri-drag-region never covers top-bar Task balls or interactive controls (TASK-34 #2)", () => {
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
