import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("expanded SidebarFooter shows Settings + Connectors while collapsed shows persistent Settings only without flicker", () => {
	// Persistent bottom-left Settings stays mounted in App across expand/collapse without bar-fade-enter remounts.
	assert.match(app, /<Button type="button" variant="outline" size="icon-sm" onClick=\{\(\) => setSettings\("settings"\)\} aria-label="设置"\s+className="sidebar-settings-toggle absolute bottom-2 left-3 z-50 rounded-full"\s+hidden=\{!collapsed\}>/);
	assert.doesNotMatch(app, /collapsed && <div[^>]*bottom-2 left-3/);
	assert.doesNotMatch(sidebar, /aria-label="设置"/, "Sidebar avoids rendering a duplicate collapsed Settings button");

	// Expanded SidebarFooter renders Settings button alongside Connectors action.
	assert.match(sidebar, /<SidebarFooter>[\s\S]*?<SidebarMenuButton[\s\S]*?<span>设置<\/span>[\s\S]*?<SidebarMenuAction[\s\S]*?aria-label="连接器"[\s\S]*?连接器<\/span>[\s\S]*?<\/SidebarFooter>/);
});

test("sidebar Thread items are larger with stacked title above status, truncation guards, and real map calls", () => {
	const threadsGroupMatch = /<SidebarGroup aria-label="Threads">[\s\S]*?<\/SidebarGroupContent>\s*<\/SidebarGroup>\s*<\/SidebarContent>/.exec(sidebar);
	assert.ok(threadsGroupMatch, "Sidebar renders Threads SidebarGroup");
	const threadsGroup = threadsGroupMatch[0];
	assert.match(
		threadsGroup,
		/projectScope === "all" \? \([\s\S]*?sortedTasks\.length > 0 \? \([\s\S]*?<SidebarMenu>\s*\{sortedTasks\.map\(renderThreadItem\)\}\s*<\/SidebarMenu>[\s\S]*?\) : \([\s\S]*?<span>暂无线程<\/span>[\s\S]*?\)/,
	);
	assert.match(
		threadsGroup,
		/\)\s*:\s*\(\s*<SidebarMenu>\s*\{sortedTasks\.length === 0 \? \([\s\S]*?<span>暂无线程<\/span>[\s\S]*?\) : \(\s*sortedTasks\.map\(renderThreadItem\)\s*\)\}\s*<\/SidebarMenu>\s*\)/,
	);
	assert.equal(threadsGroup.match(/sortedTasks\.map\(renderThreadItem\)/g)?.length, 2);

	const renderItemMatch = /const renderThreadItem = \(item: TaskView\) => \{[\s\S]*?<\/SidebarMenuItem>\s*\);\s*\};/.exec(sidebar);
	assert.ok(renderItemMatch, "Sidebar defines renderThreadItem");
	const renderItem = renderItemMatch[0];
	assert.match(renderItem, /<SidebarMenuButton[\s\S]*?size="lg"[\s\S]*?isActive=\{isActive\}[\s\S]*?onClick=\{\(\) => \{\s*onSelectTask\(item\.task\.id\);/);
	assert.match(renderItem, /<ThreadStatusIcon status=\{item\.task\.status\} \/>/);
	const hasAllClasses = (classAttr, expected) => {
		const tokens = new Set(classAttr.trim().split(/\s+/).filter(Boolean));
		return expected.every(cls => tokens.has(cls));
	};
	const layoutMatch = /<ItemContent className="([^"]*)">[\s\S]*?<ItemHeader className="([^"]*)">[\s\S]*?<ItemTitle className="([^"]*)">\s*\{item\.task\.goal\}\s*<\/ItemTitle>[\s\S]*?className="([^"]*)">\s*\{timeText\}[\s\S]*?<\/ItemHeader>[\s\S]*?<ItemDescription className="([^"]*)">[\s\S]*?<span className="([^"]*)">\{metaText\}<\/span>[\s\S]*?<\/ItemDescription>[\s\S]*?<\/ItemContent>/.exec(renderItem);
	assert.ok(layoutMatch, "renderThreadItem must keep stacked ItemHeader/ItemDescription layout");
	assert.ok(hasAllClasses(layoutMatch[1], ["min-w-0"]));
	assert.ok(hasAllClasses(layoutMatch[2], ["min-w-0"]));
	assert.ok(hasAllClasses(layoutMatch[3], ["min-w-0", "truncate"]));
	assert.ok(hasAllClasses(layoutMatch[4], ["tabular-nums"]));
	assert.ok(hasAllClasses(layoutMatch[5], ["min-w-0"]));
	assert.ok(hasAllClasses(layoutMatch[6], ["min-w-0", "truncate"]));

	const sidebarMount = /<Sidebar\b[\s\S]*?\/>/.exec(app);
	assert.ok(sidebarMount, "App.tsx must mount <Sidebar />");
	assert.match(sidebarMount[0], /\bonSelectTask=\{openTask\}/);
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
