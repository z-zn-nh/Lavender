import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { SIDEBAR_WIDTH_KEY, clampSidebarWidth, readSidebarWidth } from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const css = read("../src/index.css");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("expanded sidebar renders two-line Task rows below nav without boxes/dividers, and omits section when empty (TASK-37 #1)", () => {
	assert.match(sidebar, /export const MAX_SIDEBAR_TASKS = 6;/);
	assert.match(sidebar, /<nav className="mt-2\.5 flex shrink-0 flex-col gap-0\.5" aria-label="导航">[\s\S]*?<\/nav>[\s\S]*?\{!collapsed && activeTasks\.length > 0 && <section aria-label="Task"/);
	assert.doesNotMatch(sidebar, /还没有 Task/);

	// Nav-row style: TaskBall + stacked title (with right elapsed time) and status line, no card border/shadow.
	assert.match(sidebar, /className=\{`sidebar-task flex min-h-\[50px\] shrink-0 items-center gap-2\.5 rounded-\[10px\] px-2\.5 py-2 text-left/);
	assert.match(sidebar, /<TaskBall working=\{status === "running"\} color=\{taskBallColor\(item\.task\.id\)\} size=\{18\} index=\{index\} \/>/);
	assert.match(sidebar, /<span className=\{`min-w-0 flex-1 truncate text-\[13px\] font-medium leading-\[1\.35\] \$\{selected \? "text-ink" : "text-ink\/90"\}`\}>\{item\.task\.goal\}<\/span>/);
	assert.match(sidebar, /\{elapsed && <span className="shrink-0 text-\[11px\] tabular-nums leading-\[1\.35\] text-dim\/75">\{elapsed\}<\/span>\}/);
	assert.match(sidebar, /\{statusText\}<\/span>/);

	// Selected highlight uses view === "task" && selectedTaskId === item.task.id.
	assert.match(sidebar, /const selected = view === "task" && selectedTaskId === item\.task\.id;/);
	assert.match(sidebar, /selected \? "bg-foreground\/\[0\.08\] text-ink" : "text-dim hover:bg-foreground\/\[0\.05\] hover:text-ink"/);

	// Cap at 6 rows with inline "还有 N 个" expansion.
	assert.match(sidebar, /const visibleTasks = showAllTasks \? activeTasks : activeTasks\.slice\(0, MAX_SIDEBAR_TASKS\);/);
	assert.match(sidebar, /\{hiddenTaskCount > 0 && <button type="button" onClick=\{\(\) => setShowAllTasks\(true\)\}/);
	assert.match(sidebar, /还有 \{hiddenTaskCount\} 个/);

	// App passes activeTasks, selectedTaskId and onSelectTask={openTask}.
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
