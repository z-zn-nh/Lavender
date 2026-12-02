import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { CHAT_BG_KEY, CHAT_BG_OPTIONS, THEME_KEY, readChatBg, readTheme } from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const controls = read("../src/WindowControls.tsx");
const css = read("../src/index.css");
const main = read("../src/main.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const searchDialog = read("../src/SearchDialog.tsx");
const settingsDialog = read("../src/SettingsDialog.tsx");
const sidebar = read("../src/Sidebar.tsx");
const taskBallMenu = read("../src/TaskBallMenu.tsx");
const taskDetail = read("../src/TaskDetail.tsx");

test("Task view stays centered in full-width grid without 320px squeeze (TASK-39 #1)", () => {
	assert.match(app, /const splitRightPanel = Boolean\(panelContent && panelContent\.kind !== "task" && !threadContextDrawer\);/);
	assert.match(app, /splitRightPanel\s*\?\s*panelMaximized\s*\?\s*"grid-cols-\[minmax\(0,1fr\)_minmax\(0,1\.6fr\)\]"\s*:\s*"grid-cols-\[minmax\(0,1fr\)_320px\]"\s*:\s*"grid-cols-\[minmax\(0,1fr\)\]"/);
	assert.match(app, /const topBarRightReserve = splitRightPanel\s*\?/);
});

test("Task progress card floats below titlebar without top-edge collision or 任务进度 heading (TASK-39 #2)", () => {
	assert.match(rightPanel, /const isTask = content\.kind === "task";/);
	assert.match(rightPanel, /<aside data-floating-task=\{isTask \|\| undefined\}/);
	assert.match(rightPanel, /\{!isTask && <header\b/);
	assert.match(css, /\.right-panel-enter\[data-floating-task\]\s*\{[\s\S]*?position:\s*absolute;[\s\S]*?top:\s*56px;[\s\S]*?right:\s*12px;/);
});

test("Sidebar fix39 Threads section uses quiet header/rows and keeps Settings + Connectors in SidebarFooter (TASK-39 #3 & #5 / fix39 + V5)", () => {
	assert.match(sidebar, /aria-label="Threads"/);
	assert.match(sidebar, /size="lg"/);
	assert.match(sidebar, /<SidebarFooter[^>]*>[\s\S]*?<span>设置<\/span>[\s\S]*?aria-label="连接器"[\s\S]*?<\/SidebarFooter>/);
});

test("TaskDetail anchors initial brief assignment at top, places C/W left and R/User right (TASK-39 #4)", () => {
	assert.match(taskDetail, /<article aria-label="任务布置" className="task-brief-card\b/);
	assert.doesNotMatch(taskDetail, /<div className="mt-auto flex flex-col gap-5 pb-6">/);
	assert.match(taskDetail, /stream\.filter\(item => item\.id !== `brief:\$\{initialBrief\.id\}`\)/);
	assert.match(taskDetail, /item\.sender === "user"[\s\S]*?flex justify-end/);
	assert.match(taskDetail, /item\.sender === "router"[\s\S]*?task-msg task-msg-router flex flex-col items-end gap-1\.5/);
	assert.match(taskDetail, /task-msg task-msg-\$\{item\.sender\} flex flex-col items-start gap-1\.5/);
	assert.match(css, /@container task-detail \(inline-size < 1200px\)/);
});

test("Sidebar renders thread elapsed time + runtime on 2 lines, top-bar aligns ball gap with search/collapse, and Search UI animates (Round 3 / fix39 + V5)", () => {
	// 2-line thread item shows tabular-nums elapsed time on line 1 and runtime/approvals on line 2
	assert.match(sidebar, /tabular-nums[^>]*>\s*\{timeText\}/);
	assert.match(sidebar, /formatThreadRuntime\(thread\)/);
	assert.match(sidebar, /onClick=\{\(\) => \{\s*onOpenSearch\?\.\(\);/);

	// Collapsed Search adds mr-1.5 so first TaskBall matches 20px icon-to-icon spacing with toggle <-> search
	assert.match(app, /collapsed && <Button type="button" variant="ghost" size="icon-sm" aria-label="搜索" onClick=\{\(\) => setSearchOpen\(true\)\}\s+className="sidebar-top-search mr-1\.5/);
	assert.match(taskBallMenu, /<div className="flex items-center gap-1">/);
	assert.match(taskBallMenu, /className="task-ball-trigger"/);

	// Animated left-docked Search drawer (CAD prototype) wired to sidebar, top bar and Ctrl/Cmd+K
	const searchMount = /(?:^|[\r\n>])[ \t]*(?:\{\s*searchOpen\s*&&\s*)?(<SearchDialog\b[\s\S]*?\/>)/.exec(app);
	assert.ok(searchMount, "App.tsx must mount <SearchDialog /> when searchOpen is true (not under a negated/falsy guard)");
	assert.match(searchMount[1], /\bopen=\{searchOpen\}/);
	assert.match(searchMount[1], /\bcollapsed=\{collapsed\}/);
	assert.match(searchMount[1], /\bonOpenChange=\{setSearchOpen\}/);
	assert.match(app, /key\.toLowerCase\(\) === "k"/);
	assert.match(searchDialog, /search-drawer/);
	assert.match(searchDialog, /search-pill/);
	assert.match(searchDialog, /search-close-circle/);
	assert.match(searchDialog, /aria-label="日期选择器"/);
	assert.doesNotMatch(searchDialog, /title=/);
	assert.match(css, /\.search-drawer\[data-state="open"\]/);
	assert.match(css, /@keyframes lav-search-in/);
	assert.match(css, /@keyframes lav-search-out/);

	// Single unified Muse-style chat header capsule & higher avatar: shows Lavender name only when there is no work content
	assert.match(app, /const hasWorkContent = Boolean\(running \|\| state !== "idle"\);/);
	assert.match(app, /<Badge variant="outline" className="chat-status-capsule[\s\S]*?bg-card">/);
	assert.match(app, /\{!hasWorkContent \? <>\s*<span[^>]*>Lavender<\/span>/);
	assert.doesNotMatch(app, /running && background !== running\.task\.id && <span/, "duplicate floating task goal capsule removed");
});

const buttonTsx = read("../src/components/ui/button.tsx");

test("WindowControls stack above <main> veils and Light mode palette + theme toggle work cleanly (Round 4)", () => {
	// Window controls stack cleanly above <main> z-[60] header/veil layers
	assert.match(controls, /right-3 top-2 z-\[70\] flex h-8 items-center/);

	// Light mode palette CSS variables + pre-paint init + Settings toggle
	assert.match(css, /:root\[data-theme="light"\]/);
	assert.match(css, /--color-foreground:\s*var\(--foreground\)/);
	assert.match(css, /--color-muted-foreground:\s*var\(--muted-foreground\)/);
	assert.doesNotMatch(css, /--color-(?:ink|dim)\b/);
	assert.match(css, /--bubble-user:/);
	assert.match(main, /applyTheme\(readTheme\(\), false\)/);
	assert.match(settingsDialog, /role="radiogroup" aria-label="外观模式"/);
	assert.match(settingsDialog, /"亮色"/);
	assert.match(buttonTsx, /bg-primary\s+text-primary-foreground/);
	assert.match(chat, /bg-bubble-user/);
	assert.match(app, /handleThemeChange\(theme === "dark" \? "light" : "dark"\)/);

	assert.equal(readTheme({ getItem: () => null }), "dark");
	assert.equal(readTheme({ getItem: (k) => (k === THEME_KEY ? "light" : null) }), "light");
	assert.equal(readTheme({ getItem: () => "invalid" }), "dark");
});

test("Solid theme chat background (fix37), default Settings button, and seamless flat Search rail work cleanly (Round 5 / fix37)", () => {
	// Solid theme background replaced wallpaper presets in fix37; legacy stored keys fall back to "none".
	assert.deepEqual(CHAT_BG_OPTIONS.map(o => o.id), ["none"]);
	assert.equal(readChatBg({ getItem: () => null }), "none");
	assert.equal(readChatBg({ getItem: (k) => (k === CHAT_BG_KEY ? "grain" : null) }), "none");
	assert.equal(readChatBg({ getItem: () => "bogus" }), "none");
	assert.match(app, /className="conversation[^"]*\bbg-background\b/);
	assert.match(chat, /USER_BUBBLE_SURFACE/);
	assert.match(chat, /ASSISTANT_BUBBLE_SURFACE/);

	// Bottom-left Settings badge when collapsed uses default Button size="icon-sm"; SidebarFooter renders Settings + Connectors while Workers lives in Threads menu
	assert.match(app, /<Button type="button" variant="outline" size="icon-sm"[\s\S]*?className="sidebar-settings-toggle/);
	assert.doesNotMatch(app, /sidebar-settings-toggle[^"]*rounded-full/);
	assert.match(sidebar, /<SidebarFooter[^>]*>[\s\S]*?<span>设置<\/span>[\s\S]*?aria-label="连接器"[\s\S]*?<\/SidebarFooter>/);
	assert.match(sidebar, /onOpenWorkers\(\)/);

	// Seamless full-height Search rail without floating card box-shadow or nested card shadows
	assert.match(app, /sidebar-toggle[\s\S]*?z-\[65\]/);
	assert.match(searchDialog, /search-drawer absolute inset-y-0 left-0 z-\[55\][\s\S]*?pt-\[48px\]/);
	assert.doesNotMatch(searchDialog, /search-(?:pill|close-circle|date-picker)[^"]*shadow-xs/);
	const drawerRule = /\.search-drawer\s*\{([^}]*)\}/.exec(css);
	assert.ok(drawerRule, "index.css must style .search-drawer");
	assert.doesNotMatch(drawerRule[1], /box-shadow:/);
	assert.match(css, /\.app\.sidebar-collapsed\.search-open \.sidebar-top-search/);
});
