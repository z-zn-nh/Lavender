import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { SIDEBAR_WIDTH_KEY, clampSidebarWidth, readSidebarWidth } from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const css = read("../src/index.css");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("expanded sidebar renders two-line Thread rows below nav without legacy placeholder copy (TASK-37 #1 / fix39)", () => {
	assert.match(sidebar, /export const MAX_SIDEBAR_TASKS = 6;/);
	assert.match(sidebar, /<SidebarGroup aria-label="Threads">/);
	assert.doesNotMatch(sidebar, /还没有 Task/);

	// Nav-row style: ThreadStatusIcon + ItemContent (ItemHeader title + tabular-nums timeText, ItemDescription metaText + pending approvals).
	assert.match(sidebar, /<SidebarMenuButton[\s\S]*?size="lg"[\s\S]*?isActive=\{isActive\}/);
	assert.match(sidebar, /<ThreadStatusIcon status=\{item\.task\.status\} \/>/);
	assert.match(sidebar, /<ItemTitle[^>]*>\s*\{item\.task\.goal\}\s*<\/ItemTitle>/);
	assert.match(sidebar, /className="[^"]*\btabular-nums\b[^"]*">\s*\{timeText\}/);
	assert.match(sidebar, /<ItemDescription[\s\S]*?\{metaText\}/);

	// Selected highlight uses view === "task" && selectedTaskId === item.task.id.
	assert.match(sidebar, /const isActive = view === "task" && selectedTaskId === item\.task\.id;/);
	assert.match(sidebar, /<span>暂无线程<\/span>/);

	// App passes tasks, activeTasks, selectedTaskId and onSelectTask={openTask}.
	assert.match(app, /tasks=\{data\.tasks\}/);
	assert.match(app, /activeTasks=\{activeTasks\} selectedTaskId=\{selectedTaskId\}/);
	assert.match(app, /onSelectTask=\{openTask\}/);
});

test("top-bar TaskBallMenu is shown only when collapsed with active tasks and uses ~150ms fade transition (TASK-37 #2 & #3)", () => {
	assert.match(app, /const topBallsVisible = collapsed && activeTasks\.length > 0;/);
	assert.match(app, /const \[renderTopBalls, setRenderTopBalls\] = useState\(topBallsVisible\);/);
	assert.match(app, /window\.setTimeout\(\(\) => setRenderTopBalls\(false\), 150\);/);
	assert.match(app, /transition-\[padding\] duration-200 ease-out \$\{collapsed \? "pl-12" : "pl-3"\}/);
	assert.match(app, /\{renderTopBalls && <div className=\{`transition-opacity duration-150 ease-out \$\{topBallsVisible \? "task-balls-fade-in opacity-100" : "pointer-events-none opacity-0"\}`\}>\s*<TaskBallMenu/);
	assert.match(css, /\.task-balls-fade-in\s*\{\s*animation:\s*lav-enter 150ms ease-out both;\s*\}/);
});

test("RightPanel remains single-Task on the task route (TASK-37 #4)", () => {
	assert.match(app, /const panelContent: PanelContent \| null = docPath \? \{ kind: "document", path: docPath \}/);
	assert.match(app, /: route\.kind === "task" \? \{ kind: "task", taskId: route\.taskId \} : null;/);
	assert.doesNotMatch(rightPanel, /个进行中|WorkPanel/);
});

test("sidebar width range clamps to 200-300px with 240px default, double-click reset, and clamps stale localStorage values (TASK-37 #5)", () => {
	assert.match(sidebar, /export const SIDEBAR_DEFAULT_WIDTH = 240;/);
	assert.match(sidebar, /export const SIDEBAR_MIN_WIDTH = 200;/);
	assert.match(sidebar, /export const SIDEBAR_MAX_WIDTH = 300;/);
	assert.match(css, /--left-w:\s*240px\s*;/);

	assert.equal(clampSidebarWidth(120), 200);
	assert.equal(clampSidebarWidth(240), 240);
	assert.equal(clampSidebarWidth(420), 300);
	assert.equal(clampSidebarWidth(Number.NaN), 240);

	const fakeStorage = (stored) => ({
		getItem: (key) => (key === SIDEBAR_WIDTH_KEY ? stored : null),
	});
	assert.equal(readSidebarWidth(fakeStorage(null)), 240);
	assert.equal(readSidebarWidth(fakeStorage("420")), 300);
	assert.equal(readSidebarWidth(fakeStorage("150")), 200);
	assert.equal(readSidebarWidth(fakeStorage("265")), 265);
	assert.equal(readSidebarWidth(fakeStorage("not-a-number")), 240);
});
