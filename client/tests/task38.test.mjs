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

	// Expanded SidebarFooter renders Settings button alongside Connectors action, while Workers stays in Threads menu.
	assert.match(sidebar, /<SidebarFooter[^>]*>[\s\S]*?onOpenSettings\?\.\("settings"\)[\s\S]*?<span>设置<\/span>[\s\S]*?onNavigate\("connectors"\)[\s\S]*?<span className="sr-only">连接器<\/span>[\s\S]*?<\/SidebarFooter>/);
	assert.match(sidebar, /onOpenWorkers\(\)/);
});

test("sidebar v5 thread items keep 2-line truncation guards, runtime metadata, and real map calls (fix39 + V5)", () => {
	const threadsTreeMatch = /aria-label="Threads"[\s\S]*?<\/SidebarContent>/.exec(sidebar);
	assert.ok(threadsTreeMatch, "Sidebar renders Threads section");
	const threadsTree = threadsTreeMatch[0];
	assert.match(threadsTree, /groups\.map\(\(group\) =>/);
	assert.match(threadsTree, /group\.threads\.map\(renderThreadItem\)/);
	assert.match(sidebar, /size="lg"/);
	assert.match(sidebar, /<ThreadStatusBall thread=\{thread\} \/>/);
	assert.match(sidebar, /<ItemTitle[^>]*>\s*\{thread\.goal\}\s*<\/ItemTitle>/);
	assert.match(sidebar, /formatThreadRuntime\(thread\)/);
	assert.match(sidebar, /onSelectThread\(thread\.id\)/);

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
