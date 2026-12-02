import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { SIDEBAR_WIDTH_KEY, clampSidebarWidth, readSidebarWidth } from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const css = read("../src/index.css");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("expanded sidebar puts v5 folders in All projects dropdown and renders flat 2-line fix39 threads under Threads (fix39 + V5)", () => {
	assert.match(sidebar, /groupThreadsByFolder\(folders,\s*threads\)/);
	assert.doesNotMatch(sidebar, /sortedTasks[\s\S]*?(?:MAX_SIDEBAR_TASKS|\.slice\()/);
	assert.match(
		sidebar,
		/<span>All projects<\/span>[\s\S]*?<span>No project<\/span>[\s\S]*?folders\.map\(\(folder\) =>[\s\S]*?<DropdownMenuRadioItem key=\{folder\.id\} value=\{folder\.id\}/,
	);

	const threadsTreeMatch = /aria-label="Threads"[\s\S]*?<\/SidebarContent>/.exec(sidebar);
	assert.ok(threadsTreeMatch, "Sidebar renders Threads view");
	const threadsTree = threadsTreeMatch[0];
	assert.doesNotMatch(threadsTree, /还没有 Task/);
	assert.doesNotMatch(threadsTree, /groups\.map\(/);
	assert.match(threadsTree, /visibleThreads\.map\(renderThreadItem\)/);
	assert.match(sidebar, /onSelectThread\(thread\.id\)/);
	assert.match(sidebar, /const isActive = view === "thread" && selectedThreadId === thread\.id;/);
	assert.match(sidebar, /<ItemTitle[^>]*>\s*\{thread\.goal\}\s*<\/ItemTitle>/);
	assert.match(sidebar, /formatThreadRuntime\(thread\)/);

	// App passes folders, threads, panels, selectedThreadId and onSelectThread={openThread} onto <Sidebar />.
	const sidebarMount = /<Sidebar\b[\s\S]*?\/>/.exec(app);
	assert.ok(sidebarMount, "App.tsx must mount <Sidebar />");
	assert.match(sidebarMount[0], /\bfolders=\{data\.folders\}/);
	assert.match(sidebarMount[0], /\bthreads=\{data\.threads\}/);
	assert.match(sidebarMount[0], /\bselectedThreadId=\{selectedThreadId\}/);
	assert.match(sidebarMount[0], /\bonSelectThread=\{openThread\}/);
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
	assert.match(app, /const panelContent: PanelContent \| null = threadContextId \?/);
	assert.match(app, /: docPath \? \{ kind: "document", path: docPath \}/);
	assert.match(app, /: route\.kind === "task" \? \{ kind: "task", taskId: route\.taskId \} : null;/);
	assert.doesNotMatch(rightPanel, /个进行中|WorkPanel/);
});

test("sidebar width range clamps to 220-320px with 256px default, double-click reset, and clamps stale localStorage values (TASK-37 #5 / V5-4b)", () => {
	assert.match(sidebar, /export const SIDEBAR_DEFAULT_WIDTH = 256;/);
	assert.match(sidebar, /export const SIDEBAR_MIN_WIDTH = 220;/);
	assert.match(sidebar, /export const SIDEBAR_MAX_WIDTH = 320;/);
	assert.match(css, /--left-w:\s*256px\s*;/);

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
