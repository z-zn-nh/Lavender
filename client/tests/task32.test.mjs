import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const soulEdit = read("../src/SoulEditCard.tsx");
const sidebar = read("../src/Sidebar.tsx");
const pageView = read("../src/PageView.tsx");
const controls = read("../src/WindowControls.tsx");
const settings = read("../src/SettingsDialog.tsx");
const useWorkspace = read("../src/useWorkspace.ts");
const routerCore = read("../../src/lavender/router/core.py");
const routerText = read("../../src/lavender/router/text.py");

test("compact outer spacing and shadcn sidebar nav rows (TASK-32 #1 / TASK-35 / fix39)", () => {
	assert.match(app, /sidebar-toggle absolute left-3 top-2/);
	assert.match(app, /sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.match(controls, /right-3 top-2 z-\[70\] flex h-8 items-center/);
	assert.match(sidebar, /bg-sidebar/);
	assert.match(sidebar, /<SidebarHeader[\s\S]*?flex h-8 shrink-0 items-center justify-between gap-1 px-1/);
	assert.match(sidebar, /<SidebarContent[\s\S]*?aria-label="Threads"/);
	assert.match(chat, /<div className="(?=[^"]*\bshrink-0\b)(?=[^"]*\bmin-w-0\b)(?=[^"]*\bpb-5\b)(?=[^"]*\bpt-2\b)[^"]*">/);
});

test("page title sits inside top bar row both expanded and collapsed (TASK-32 #2 / TASK-34)", () => {
	assert.match(app, /PAGE_TITLES:\s*Record<NavTarget,\s*string>/);
	assert.match(app, /z-\[60\] flex h-10 items-center[\s\S]*?<h1 className="pageview-title/);
	assert.doesNotMatch(pageView, /<header\b|<h1\b/, "PageView no longer renders a duplicate body header");
	assert.match(pageView, /pt-\[calc\(var\(--titlebar-h\)\+8px\)\]/);
});

test("fix39 top nav entries (without v4 自动化), Threads menu Workers action, and bottom Settings + Connectors row render cleanly", () => {
	assert.match(sidebar, /onNavigate\("plugins"\)[\s\S]*?<span>插件<\/span>/);
	assert.match(sidebar, /onNavigate\("library"\)[\s\S]*?<span>空间<\/span>/);
	assert.doesNotMatch(sidebar, /onNavigate\("automation"\)|<span>自动化<\/span>/);
	assert.match(sidebar, /onOpenWorkers\(\)[\s\S]*?后台 Worker · \$\{workersCount\}/);
	const footerMatch = /<SidebarFooter[^>]*>([\s\S]*?)<\/SidebarFooter>/.exec(sidebar);
	assert.ok(footerMatch, "Sidebar renders SidebarFooter");
	assert.match(footerMatch[1], /<span>设置<\/span>/);
	assert.match(footerMatch[1], /aria-label="连接器"/);
	assert.doesNotMatch(footerMatch[1], /后台 · \{workersCount\}/);
	assert.match(app, /aria-label="设置"\s+className="sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.doesNotMatch(app, /collapsed && <div[^>]*bottom-2 left-3[\s\S]*?aria-label="连接器"/, "collapsed bottom-left shows Settings only without Connectors");
});

test("chat header renders floating 16px Lavender pill and top-right avatar centers with controls on non-chat non-thread views (TASK-32 #4)", () => {
	assert.match(app, /<Badge variant="secondary" className="chat-header-pill/);
	assert.match(app, /<Avatar state=\{approvalDot \? "waiting" : state\} size=\{16\} \/>/);
	assert.doesNotMatch(app, /size=\{44\}/);
	assert.match(app, /\{view !== "thread" && \(\s*<div className=\{`pointer-events-none absolute inset-x-0 top-0 z-\[60\]/);
	assert.match(app, /view !== "chat" && view !== "thread" && \(\s*<div\s+className=\{`router-avatar-slot router-avatar-enter pointer-events-auto absolute top-2 z-50 flex size-8 items-center justify-center \$\{desktop \? "right-35" : "right-3"\}`\}/);
	assert.match(app, /<Avatar state=\{approvalDot \? "waiting" : state\} size=\{26\} badge=\{approvalCount\} dot=\{approvalDot\} \/>/);
});

test("SettingsDialog omits removed v4 演示 Task 动画 toggle", () => {
	assert.doesNotMatch(settings, /演示 Task 动画|onToggleDemo|demoEnabled/);
	assert.doesNotMatch(useWorkspace, /setDemoEnabled/);
	assert.doesNotMatch(app, /demoEnabled=|onToggleDemo=/);
	assert.doesNotMatch(settings, /fetch\(|post/);
});

test("persona and ordinary chat approvals use Pine Card headers without duplicate outer avatar (W5c / Pine Slice 2)", () => {
	const personaCard = /data-approval-card="soul"[\s\S]*?<span>修改人设<\/span>/.exec(soulEdit)?.[0];
	assert.ok(personaCard, "SoulEditCard must include data-approval-card=\"soul\" header");
	assert.match(personaCard, /<CardTitle/);
	assert.match(personaCard, /<TriangleAlert/);
	assert.doesNotMatch(personaCard, />\s*r\s*</);

	const actionCard = /data-approval-card="action"[\s\S]*?<span>需要你的确认<\/span>/.exec(chat)?.[0];
	assert.ok(actionCard, "ActionApprovalCard must include data-approval-card=\"action\" header");
	assert.match(actionCard, /<CardTitle/);
	assert.match(actionCard, /<TriangleAlert/);

	const leftoversBlock = /\{leftovers\.map\(approval => \([\s\S]*?\)\)\}/.exec(chat)?.[0];
	assert.ok(leftoversBlock, "Chat renders standalone leftovers approvals");
	assert.match(leftoversBlock, /\{renderApproval\(approval\)\}/);
	assert.doesNotMatch(leftoversBlock, /<Avatar\b/, "leftovers wrapper must not draw a duplicate outer avatar");
});

test("Router error reply unifies to Chinese and parses 429 quota reset info (TASK-32 #5)", () => {
	assert.doesNotMatch(routerCore, /Something went wrong/);
	assert.match(routerCore, /format_router_error\(exc\)/);
	assert.match(routerText, /def format_router_error/);
	assert.match(routerText, /当前模型额度已用完/);
	assert.match(routerText, /INFERENCE_CAP_ERROR|inference_cap_error/);
});
