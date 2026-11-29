import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { SIDEBAR_WIDTH_KEY, clampSidebarWidth, readSidebarWidth } from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const css = read("../src/index.css");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("expanded sidebar renders full two-line Thread rows below nav across both scope branches (TASK-37 #1 / fix39)", () => {
	assert.match(sidebar, /const sortedTasks = useMemo\(\s*\(\) => \[\.\.\.tasks\]\.sort\(\(a, b\) => Date\.parse\(b\.task\.created_at\) - Date\.parse\(a\.task\.created_at\)\),\s*\[tasks\],\s*\);/);
	assert.doesNotMatch(sidebar, /sortedTasks[\s\S]*?(?:MAX_SIDEBAR_TASKS|\.slice\()/);

	const threadsGroupMatch = /<SidebarGroup aria-label="Threads">[\s\S]*?<\/SidebarGroupContent>\s*<\/SidebarGroup>\s*<\/SidebarContent>/.exec(sidebar);
	assert.ok(threadsGroupMatch, "Sidebar renders Threads SidebarGroup");
	const threadsGroup = threadsGroupMatch[0];
	assert.doesNotMatch(threadsGroup, /还没有 Task/);

	// Both projectScope branches ("all" and "none") must keep empty/non-empty polarity and render sortedTasks.map(renderThreadItem).
	assert.match(
		threadsGroup,
		/projectScope === "all" \? \([\s\S]*?sortedTasks\.length > 0 \? \([\s\S]*?<SidebarMenu>\s*\{sortedTasks\.map\(renderThreadItem\)\}\s*<\/SidebarMenu>[\s\S]*?\) : \([\s\S]*?<span>暂无线程<\/span>[\s\S]*?\)/,
	);
	assert.match(
		threadsGroup,
		/\)\s*:\s*\(\s*<SidebarMenu>\s*\{sortedTasks\.length === 0 \? \([\s\S]*?<span>暂无线程<\/span>[\s\S]*?\) : \(\s*sortedTasks\.map\(renderThreadItem\)\s*\)\}\s*<\/SidebarMenu>\s*\)/,
	);
	assert.equal(threadsGroup.match(/sortedTasks\.map\(renderThreadItem\)/g)?.length, 2);
	assert.equal(threadsGroup.match(/<span>暂无线程<\/span>/g)?.length, 2);

	// Nav-row style inside renderThreadItem: click handler, ThreadStatusIcon, ItemContent with whole-class min-w-0/truncate guards.
	const renderItemMatch = /const renderThreadItem = \(item: TaskView\) => \{[\s\S]*?<\/SidebarMenuItem>\s*\);\s*\};/.exec(sidebar);
	assert.ok(renderItemMatch, "Sidebar defines renderThreadItem");
	const renderItem = renderItemMatch[0];
	assert.match(renderItem, /<SidebarMenuButton[\s\S]*?size="lg"[\s\S]*?isActive=\{isActive\}[\s\S]*?onClick=\{\(\) => \{\s*onSelectTask\(item\.task\.id\);/);
	assert.match(renderItem, /<ThreadStatusIcon status=\{item\.task\.status\} \/>/);
	const hasAllClasses = (classAttr, expected) => {
		const tokens = new Set(classAttr.trim().split(/\s+/).filter(Boolean));
		return expected.every(cls => tokens.has(cls));
	};
	const itemContentCls = /<ItemContent className="([^"]*)">/.exec(renderItem)?.[1] ?? "";
	const itemHeaderCls = /<ItemHeader className="([^"]*)">/.exec(renderItem)?.[1] ?? "";
	const itemTitleCls = /<ItemTitle className="([^"]*)">\s*\{item\.task\.goal\}\s*<\/ItemTitle>/.exec(renderItem)?.[1] ?? "";
	const itemDescCls = /<ItemDescription className="([^"]*)">/.exec(renderItem)?.[1] ?? "";
	const metaSpanCls = /<span className="([^"]*)">\{metaText\}<\/span>/.exec(renderItem)?.[1] ?? "";
	assert.ok(hasAllClasses(itemContentCls, ["min-w-0"]), `ItemContent must include whole class min-w-0: ${itemContentCls}`);
	assert.ok(hasAllClasses(itemHeaderCls, ["min-w-0"]), `ItemHeader must include whole class min-w-0: ${itemHeaderCls}`);
	assert.ok(hasAllClasses(itemTitleCls, ["min-w-0", "truncate"]), `ItemTitle must include min-w-0 and truncate: ${itemTitleCls}`);
	assert.match(renderItem, /className="[^"]*(?:^|\s)tabular-nums(?=$|\s)[^"]*">\s*\{timeText\}/);
	assert.ok(hasAllClasses(itemDescCls, ["min-w-0"]), `ItemDescription must include whole class min-w-0: ${itemDescCls}`);
	assert.ok(hasAllClasses(metaSpanCls, ["min-w-0", "truncate"]), `metaText span must include min-w-0 and truncate: ${metaSpanCls}`);

	// Selected highlight uses view === "task" && selectedTaskId === item.task.id.
	assert.match(renderItem, /const isActive = view === "task" && selectedTaskId === item\.task\.id;/);

	// App passes tasks, activeTasks, selectedTaskId and onSelectTask={openTask} directly onto <Sidebar />.
	const sidebarMount = /<Sidebar\b[\s\S]*?\/>/.exec(app);
	assert.ok(sidebarMount, "App.tsx must mount <Sidebar />");
	assert.match(sidebarMount[0], /\btasks=\{data\.tasks\}/);
	assert.match(sidebarMount[0], /\bactiveTasks=\{activeTasks\}/);
	assert.match(sidebarMount[0], /\bselectedTaskId=\{selectedTaskId\}/);
	assert.match(sidebarMount[0], /\bonSelectTask=\{openTask\}/);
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
