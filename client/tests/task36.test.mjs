import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");
const taskBallMenu = read("../src/TaskBallMenu.tsx");

test("explicit route state mounts RightPanel Task progress only on task route, never on chat/automation/library/connectors (TASK-36 #1 & #4)", () => {
	// Route state explicitly separates chat/library/automation/connectors from task.
	assert.match(app, /const route:\s*AppRoute\s*=\s*view === "task" && selectedTaskId/);
	const panelExpr = /const panelContent:\s*PanelContent \| null =([\s\S]*?);/.exec(app);
	assert.ok(panelExpr, "App computes panelContent explicitly");
	assert.match(panelExpr[1], /route\.kind === "task"\s*\?\s*\{\s*kind:\s*"task",\s*taskId:\s*route\.taskId\s*\}\s*:\s*null/);
	assert.doesNotMatch(panelExpr[1], /activeTasks/, "non-task routes (chat, library, automation, connectors) never mount task panel from activeTasks");

	// Evaluate the exact route-to-panel gating rule across all 4 routes (with no doc/mail/browser overlay).
	const taskPanelForRoute = (route) => (route.kind === "task" ? { kind: "task", taskId: route.taskId } : null);
	assert.equal(taskPanelForRoute({ kind: "chat" }), null);
	assert.equal(taskPanelForRoute({ kind: "automation" }), null);
	assert.equal(taskPanelForRoute({ kind: "library" }), null);
	assert.equal(taskPanelForRoute({ kind: "connectors" }), null);
	assert.deepEqual(taskPanelForRoute({ kind: "task", taskId: "demo-task-1" }), { kind: "task", taskId: "demo-task-1" });

	// Existing task/document/mail/browser panel is mounted only when present; thread context has its own safe surface.
	assert.match(app, /: panelContent && panelContent\.kind !== "thread" && <RightPanel\b/);
	assert.match(app, /panelContent\?\.kind === "thread" && threadContextId \? <ThreadContextPanel/);
	assert.doesNotMatch(app, /panelTasks/);
});

test("RightPanel removes multi-task list mode and displays only current Task runs, steps and pending approvals (TASK-36 #2 & #4)", () => {
	assert.doesNotMatch(rightPanel, /个进行中|WorkPanel|tasks:\s*TaskView\[\]/);
	assert.match(rightPanel, /content\.kind === "task"\s*\?\s*<TaskProgressPanel\s+taskId=\{content\.taskId\}/);
	assert.match(rightPanel, /function TaskProgressPanel/);
	assert.match(rightPanel, /aria-label="运行记录"/);
	assert.match(rightPanel, /aria-label="步骤"/);
	assert.match(rightPanel, /aria-label="待审批"/);
	assert.match(rightPanel, /data-task-progress=\{currentTask\.id\}/);
});

test("Sidebar renders v5 folder-thread tree and footer without legacy placeholder copy (TASK-36 #4 / V5-4b)", () => {
	assert.match(sidebar, /aria-label="文件夹与线程"/);
	assert.match(sidebar, /aria-label="R 的产出"/);
	assert.doesNotMatch(sidebar, /还没有 Task/);
	assert.doesNotMatch(sidebar, /flex-1"\s+aria-hidden="true"|min-h-0 flex-1/, "Sidebar keeps no empty spacer placeholder between nav and bottom controls");
	assert.match(sidebar, /<SidebarContent[\s\S]*?aria-label="文件夹与线程"[\s\S]*?<\/SidebarContent>\s*<SidebarFooter/);
});

test("top-bar Task balls and dropdown render only when collapsed and activeTasks.length > 0 (TASK-37)", () => {
	assert.match(app, /const topBallsVisible = collapsed && activeTasks\.length > 0;/);
	assert.match(app, /\{renderTopBalls && [\s\S]*?<TaskBallMenu\b/);
	assert.match(taskBallMenu, /if \(activeTasks\.length === 0\) return null;/);
});
