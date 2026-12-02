import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("expanded SidebarFooter shows Settings + Workers pill while collapsed shows persistent Settings only without flicker", () => {
	// Persistent bottom-left Settings stays mounted in App across expand/collapse without bar-fade-enter remounts.
	assert.match(app, /<Button type="button" variant="outline" size="icon-sm" onClick=\{\(\) => setSettings\("settings"\)\} aria-label="设置"\s+className="sidebar-settings-toggle absolute bottom-2 left-3 z-50"\s+hidden=\{!collapsed\}>/);
	assert.doesNotMatch(app, /collapsed && <div[^>]*bottom-2 left-3/);
	assert.doesNotMatch(sidebar, /aria-label="设置"/, "Sidebar avoids rendering a duplicate collapsed Settings button");

	// Expanded SidebarFooter renders Settings button alongside Workers pill.
	assert.match(sidebar, /<SidebarFooter[^>]*>[\s\S]*?onOpenSettings\?\.\("settings"\)[\s\S]*?<span>设置<\/span>[\s\S]*?onOpenWorkers\?\.\(\)[\s\S]*?<Badge[^>]*>后台 · \{workersCount\}<\/Badge>[\s\S]*?<\/SidebarFooter>/);
});

test("sidebar v5 thread items keep 32px single-line truncation guards, hover meta, and real map calls", () => {
	const threadsTreeMatch = /aria-label="文件夹与线程"[\s\S]*?<\/SidebarContent>/.exec(sidebar);
	assert.ok(threadsTreeMatch, "Sidebar renders v5 folder-thread tree");
	const threadsTree = threadsTreeMatch[0];
	assert.match(threadsTree, /groups\.map\(\(group\) =>/);
	assert.match(threadsTree, /group\.threads\.map\(\(thread\) =>/);
	assert.match(threadsTree, /size="sm"[^\n]*className="[^"]*w-full min-w-0 items-center justify-start gap-2/);
	assert.match(threadsTree, /<ThreadStatusBall thread=\{thread\} \/>/);
	assert.match(threadsTree, /<span className="min-w-0 flex-1 truncate text-sm">\s*\{thread\.goal\}\s*<\/span>/);
	assert.match(threadsTree, /\{meta\}/);
	assert.match(threadsTree, /onSelectThread\(thread\.id\)/);

	const sidebarMount = /<Sidebar\b[\s\S]*?\/>/.exec(app);
	assert.ok(sidebarMount, "App.tsx must mount <Sidebar />");
	assert.match(sidebarMount[0], /\bonSelectThread=\{openThread\}/);
	assert.match(sidebarMount[0], /\bonSelectPanel=\{openPanel\}/);
});

test("RightPanel TaskProgressPanel uses simplified rounded cards without divider hairlines", () => {
	const panelBodyMatch = /function TaskProgressPanel[\s\S]*?(?=\nfunction BrowserPanel)/.exec(rightPanel);
	assert.ok(panelBodyMatch, "TaskProgressPanel is defined in RightPanel");
	assert.doesNotMatch(panelBodyMatch[0], /border-t border-white/);
	assert.doesNotMatch(panelBodyMatch[0], /currentTask\.goal/);
	assert.match(panelBodyMatch[0], /<article aria-label="运行记录" className="rounded-\[12px\] border border-border bg-card\/95 p-3/);
	assert.match(panelBodyMatch[0], /<article aria-label="步骤" className="rounded-\[12px\] border border-border bg-card\/95 p-3/);
	assert.match(panelBodyMatch[0], /steps\.slice\(-4\)/);
	assert.match(panelBodyMatch[0], /line-clamp-2/);
	assert.match(panelBodyMatch[0], /<article aria-label="待审批" className="rounded-\[12px\] border border-border bg-card\/95 p-3/);
});
