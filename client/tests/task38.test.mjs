import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");

test("expanded Connectors fills remaining bottom width while collapsed shows persistent Settings only without flicker", () => {
	// Persistent bottom-left Settings stays mounted in App across expand/collapse without bar-fade-enter remounts.
	assert.match(app, /<button type="button" onClick=\{\(\) => setSettings\("settings"\)\} aria-label="设置"\s+className="sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.doesNotMatch(app, /collapsed && <div[^>]*bottom-2 left-3/);
	assert.doesNotMatch(sidebar, /aria-label="设置"/, "Sidebar avoids rendering a duplicate Settings button that would flicker on collapse");

	// Expanded Sidebar reserves size-8 slot on left and stretches Connectors across the rest of the row.
	assert.match(sidebar, /<div className="mt-auto flex h-8 shrink-0 items-center gap-1\.5">\s*<span className="size-8 shrink-0" aria-hidden="true" \/>\s*<button type="button" onClick=\{\(\) => onNavigate\("connectors"\)\}[\s\S]*?flex-1[\s\S]*?连接器<\/span>/);
});

test("sidebar Task items are larger with stacked title above status", () => {
	assert.match(sidebar, /sidebar-task flex min-h-\[50px\] shrink-0 items-center gap-2\.5/);
	assert.match(sidebar, /<TaskBall working=\{status === "running"\} color=\{taskBallColor\(item\.task\.id\)\} size=\{18\} index=\{index\} \/>/);
	assert.match(sidebar, /<span className="flex min-w-0 flex-1 flex-col gap-0\.5">\s*<span className="flex items-center justify-between gap-2">\s*<span className=\{`min-w-0 flex-1 truncate text-\[13px\] font-medium leading-\[1\.35\] \$\{selected \? "text-ink" : "text-ink\/90"\}`\}>\{item\.task\.goal\}<\/span>\s*\{elapsed && <span className="shrink-0 text-\[11px\] tabular-nums leading-\[1\.35\] text-dim\/75">\{elapsed\}<\/span>\}\s*<\/span>\s*<span className=\{`truncate text-\[11px\] leading-\[1\.3\] \$\{status === "waiting_user" \? "text-warning" : "text-dim\/85"\}`\}>\{statusText\}<\/span>/);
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
