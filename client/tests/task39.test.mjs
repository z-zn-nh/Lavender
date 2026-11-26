import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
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
	assert.match(app, /const splitRightPanel = Boolean\(panelContent && panelContent\.kind !== "task"\);/);
	assert.match(app, /splitRightPanel\s*\?\s*panelMaximized\s*\?\s*"grid-cols-\[minmax\(0,1fr\)_minmax\(0,1\.6fr\)\]"\s*:\s*"grid-cols-\[minmax\(0,1fr\)_320px\]"\s*:\s*"grid-cols-\[minmax\(0,1fr\)\]"/);
	assert.match(app, /const topBarRightReserve = splitRightPanel\s*\?/);
});

test("Task progress card floats below titlebar without top-edge collision or 任务进度 heading (TASK-39 #2)", () => {
	assert.match(rightPanel, /const isTask = content\.kind === "task";/);
	assert.match(rightPanel, /<aside data-floating-task=\{isTask \|\| undefined\}/);
	assert.match(rightPanel, /\{!isTask && <header\b/);
	assert.match(css, /\.right-panel-enter\[data-floating-task\]\s*\{[\s\S]*?position:\s*absolute;[\s\S]*?top:\s*56px;[\s\S]*?right:\s*12px;/);
});

test("Sidebar task list uses airy spacing + quiet header and centers Connectors label (TASK-39 #3 & #5)", () => {
	assert.match(sidebar, /任务 · \{activeTasks\.length\}/);
	assert.match(sidebar, /sidebar-task flex min-h-\[50px\][\s\S]*?size=\{18\}/);
	assert.match(sidebar, /flex h-8 min-w-0 flex-1 items-center justify-center gap-2[\s\S]*?连接器<\/span>/);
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

test("Sidebar places elapsed time on right, top-bar aligns ball gap with search/collapse, and Search UI animates (Round 3)", () => {
	// Right-aligned elapsed time on task rows + status-only subtitle
	assert.match(sidebar, /flex items-center justify-between gap-2[\s\S]*?tabular-nums[\s\S]*?\{elapsed\}/);
	assert.match(sidebar, /onClick=\{onOpenSearch\}/);

	// Collapsed Search adds mr-1.5 so first TaskBall matches 20px icon-to-icon spacing with toggle <-> search
	assert.match(app, /collapsed && <button type="button" aria-label="搜索" onClick=\{\(\) => setSearchOpen\(true\)\}\s+className="mr-1\.5 flex size-8/);
	assert.match(taskBallMenu, /<div className="flex items-center gap-1">/);
	assert.match(taskBallMenu, /task-ball-trigger flex size-6/);

	// Animated left-docked Search drawer (CAD prototype) wired to sidebar, top bar and Ctrl/Cmd+K
	assert.match(app, /<SearchDialog open=\{searchOpen\} collapsed=\{collapsed\}/);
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
	assert.match(app, /chat-status-capsule[\s\S]*?min-h-\[34px\][\s\S]*?px-4 py-1\.5/);
	assert.match(app, /\{!hasWorkContent \? <>\s*<span[^>]*>Lavender<\/span>/);
	assert.doesNotMatch(app, /running && background !== running\.task\.id && <span/, "duplicate floating task goal capsule removed");
});

const buttonTsx = read("../src/components/ui/button.tsx");

test("WindowControls stack above <main> veils and Light mode palette + theme toggle work cleanly (Round 4)", () => {
	// Window controls stack cleanly above <main> z-[60] header/veil layers
	assert.match(controls, /right-3 top-2 z-\[70\] flex h-8 items-center/);

	// Light mode palette CSS variables + pre-paint init + Settings toggle
	assert.match(css, /:root\[data-theme="light"\]/);
	assert.match(css, /--color-ink:\s*var\(--ink\)/);
	assert.match(css, /--color-dim:\s*var\(--dim\)/);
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

test("Chat background presets using user image, Rakazo bottom bar pill, and seamless flat Search rail work cleanly (Round 5)", () => {
	// Clean watermark-free user horizon wallpaper in client/public/wallpapers
	assert.equal(existsSync(new URL("../public/wallpapers/cosmos-horizon.jpg", import.meta.url)), true);

	// Model helpers & storage validation (all active styles built around user horizon image, defaulting to ascii)
	assert.deepEqual(CHAT_BG_OPTIONS.map(o => o.id), ["ascii", "clear", "grain", "frosted", "vignette", "none"]);
	assert.equal(readChatBg({ getItem: () => null }), "ascii");
	assert.equal(readChatBg({ getItem: (k) => (k === CHAT_BG_KEY ? "grain" : null) }), "grain");
	assert.equal(readChatBg({ getItem: () => "bogus" }), "ascii");

	// Settings dialog selector + quick trial bar + App ChatBackdrop integration
	assert.match(settingsDialog, /role="radiogroup" aria-label="聊天背景预设"/);
	assert.match(app, /role="radiogroup" aria-label="背景风格快速试用"/);
	assert.match(app, /const HORIZON_IMAGE = "\/wallpapers\/cosmos-horizon\.jpg";/);
	assert.match(app, /data-chat-bg=\{chatBg\}/);
	assert.match(app, /<ChatBackdrop preset=\{chatBg\} theme=\{theme\} \/>/);
	assert.match(app, /<AsciiBackdrop src=\{HORIZON_IMAGE\} theme=\{theme\} \/>/);
	assert.match(chat, /chat-user-bubble/);
	assert.match(chat, /chat-reply-card/);
	assert.match(css, /\.conversation\[data-chat-bg\]:not\(\[data-chat-bg="none"\]\) \[data-chat-veil\]\s*\{[\s\S]*?linear-gradient/);
	assert.match(css, /\.conversation\[data-chat-bg\]:not\(\[data-chat-bg="none"\]\) \.chat-reply-card\s*\{[\s\S]*?width:\s*fit-content;/);
	assert.match(css, /\.conversation\[data-chat-bg="ascii"\] \.chat-user-bubble/);
	assert.match(css, /\.conversation\[data-chat-bg="clear"\] \.chat-user-bubble/);
	assert.match(css, /\.conversation\[data-chat-bg="grain"\] \.chat-user-bubble/);
	assert.match(css, /\.conversation\[data-chat-bg="frosted"\] \.chat-user-bubble/);
	assert.match(css, /\.conversation\[data-chat-bg="vignette"\] \.chat-user-bubble/);
	assert.match(css, /\.conversation\[data-chat-bg\]:not\(\[data-chat-bg="none"\]\) \.chat-log\s*\{[\s\S]*mask-image:/);
	assert.match(css, /\.chat-grain-overlay/);
	assert.match(css, /\.conversation\[data-chat-bg="grain"\] \.chat-reply-card/);
	assert.match(css, /\.conversation\[data-chat-bg="frosted"\] \.chat-reply-card/);

	// Rakazo-style bottom sidebar bar (circular Settings badge + bordered Connectors pill)
	assert.match(app, /sidebar-settings-toggle[\s\S]*?rounded-full border/);
	assert.match(sidebar, /sidebar-connectors-pill[\s\S]*?rounded-full border/);

	// Seamless full-height Search rail without floating card box-shadow or nested card shadows
	assert.match(app, /sidebar-toggle[\s\S]*?z-\[65\]/);
	assert.match(searchDialog, /search-drawer absolute inset-y-0 left-0 z-\[55\][\s\S]*?pt-\[48px\]/);
	assert.doesNotMatch(searchDialog, /search-(?:pill|close-circle|date-picker)[^"]*shadow-xs/);
	const drawerRule = /\.search-drawer\s*\{([^}]*)\}/.exec(css);
	assert.ok(drawerRule, "index.css must style .search-drawer");
	assert.doesNotMatch(drawerRule[1], /box-shadow:/);
	assert.match(css, /\.app\.sidebar-collapsed\.search-open \.sidebar-top-search/);
});
