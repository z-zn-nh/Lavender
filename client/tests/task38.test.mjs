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

test("sidebar Thread items are larger with stacked title above status", () => {
	assert.match(sidebar, /<SidebarMenuButton[\s\S]*?size="lg"[\s\S]*?isActive=\{isActive\}/);
	assert.match(sidebar, /<ThreadStatusIcon status=\{item\.task\.status\} \/>/);
	assert.match(sidebar, /<ItemContent[^>]*>[\s\S]*?<ItemHeader[^>]*>[\s\S]*?<ItemTitle[^>]*>\s*\{item\.task\.goal\}\s*<\/ItemTitle>[\s\S]*?tabular-nums[^>]*>\s*\{timeText\}[\s\S]*?<\/ItemHeader>[\s\S]*?<ItemDescription[^>]*>[\s\S]*?\{metaText\}[\s\S]*?<\/ItemDescription>[\s\S]*?<\/ItemContent>/);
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
