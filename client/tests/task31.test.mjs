import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const sidebar = read("../src/Sidebar.tsx");
const pageView = read("../src/PageView.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const controls = read("../src/WindowControls.tsx");
const activityView = read("../src/activityView.tsx");
const settings = read("../src/SettingsDialog.tsx");
const templates = read("../src/promptTemplates.ts");
const taskDetail = read("../src/TaskDetail.tsx");
const useWorkspace = read("../src/useWorkspace.ts");
const ui = read("../src/ui.tsx");
const css = read("../src/index.css");

test("collapse button is a single persistent toggle in App and never remounts (TASK-31 #4)", () => {
	const toggles = app.match(/className="sidebar-toggle\b/g) ?? [];
	assert.equal(toggles.length, 1, "App mounts one single persistent collapse toggle");
	assert.doesNotMatch(sidebar, /onCollapse|展开侧边栏|收起侧边栏/, "Sidebar no longer renders a duplicate toggle");
	assert.match(app, /return <div[\s\S]*?className=\{`app \$\{collapsed \? "sidebar-collapsed" : "sidebar-expanded"\}(?:[^`]*)`\}(?:[\s\S]*?)>\s*(?:\{\/\*[\s\S]*?\*\/\}\s*)?<(?:button|Button) type="button"(?:\s+variant="ghost"\s+size="icon-sm")? onClick=\{\(\) => setCollapsed\(value => !value\)\}/);
});

test("v4 TaskBall and bouncing top bar task ball animation are removed", () => {
	assert.equal(existsSync(new URL("../src/TaskBallMenu.tsx", import.meta.url)), false);
	assert.doesNotMatch(ui, /export function TaskBall/);
	assert.doesNotMatch(css, /@keyframes lav-ball-bounce|\.task-ball-bounce/);
});

test("execution mode (Auto / 需确认) is completely removed; approvals relay inline in chat (TASK-31 #14)", () => {
	assert.doesNotMatch(chat, /ConfirmMode|Auto（自动执行）|需确认（动作前询问）|执行模式|DropdownMenuRadioGroup/);
	assert.match(chat, /function ActionApprovalCard/);
	assert.match(chat, /function chatApprovals/);
	assert.match(chat, /data-approval-card="action"/);
});

test("legacy CreateAutomationDialog stays removed and PageView keeps prompt templates cleanly wired", () => {
	assert.equal(existsSync(new URL("../src/CreateAutomationDialog.tsx", import.meta.url)), false);
	assert.match(templates, /AUTOMATION_PROMPT_TEMPLATE/);
	assert.match(templates, /CONNECTOR_PROMPT_TEMPLATE/);
	assert.match(chat, /template\.indexOf\("【"\)/, "Chat places cursor inside first placeholder blank");
	assert.doesNotMatch(pageView, /aria-label="新建自动化"/, "PageView no longer owns a right-side + button");
});

test("all buttons have no title or Radix Tooltip hover hints while keeping aria-label (TASK-31 #12)", () => {
	for (const [name, src] of [
		["App.tsx", app],
		["Sidebar.tsx", sidebar],
		["Chat.tsx", chat],
		["RightPanel.tsx", rightPanel],
		["TaskDetail.tsx", taskDetail],
		["WindowControls.tsx", controls],
		["activityView.tsx", activityView],
	]) {
		if (name === "Sidebar.tsx") {
			assert.match(src, /aria-label="新建线程"[\s\S]*?<TooltipContent>\{folders\.length === 0 \? "先登记文件夹" : "新建线程"\}<\/TooltipContent>/);
		} else {
			assert.doesNotMatch(src, /TooltipProvider|TooltipContent|TooltipTrigger|<Tooltip\b/, `${name} must not render Radix Tooltip`);
		}
		assert.doesNotMatch(src, /<(?:button|span|textarea)\b[^>]*\stitle=/, `${name} must not set button/control title attributes`);
	}
	assert.match(app, /aria-label="设置"/);
	assert.match(sidebar, /onNavigate\("connectors"\)[\s\S]*?<span[^>]*>连接器<\/span>/);
	assert.match(chat, /aria-label="发送消息"/);
	assert.match(controls, /aria-label="关闭窗口"/);
});

test("chat header centers compact Lavender pill without 44px avatar, and connectors is a page (TASK-31 / TASK-32)", () => {
	assert.match(app, /flex h-\[var\(--chat-header-h\)\] items-center justify-center pt-2/);
	assert.match(app, /<Badge variant="secondary" className="chat-header-pill/);
	assert.match(app, /<Avatar state=\{approvalDot \? "waiting" : state\} size=\{16\} \/>/);
	assert.match(app, /Lavender<\/span>/);
	assert.doesNotMatch(app, /size=\{44\}|chat-status-capsule/);
	assert.match(sidebar, /<SidebarFooter[^>]*>[\s\S]*?<span>设置<\/span>[\s\S]*?aria-label="连接器"[\s\S]*?<\/SidebarFooter>/);
	assert.match(app, /sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.match(pageView, /export type PageKind = "library" \| "automation" \| "connectors";/);
	assert.match(pageView, /className="[^"]*\bjustify-center\b[^"]*pt-\[calc\(var\(--titlebar-h\)\+8px\)\]"/);
	assert.doesNotMatch(settings, /"connectors"/, "connectors moved out of SettingsDialog into PageView");
});

test("v4 demo tasks mode and demoTasks.ts fixture are completely removed", () => {
	assert.equal(existsSync(new URL("../src/demoTasks.ts", import.meta.url)), false);
	assert.doesNotMatch(useWorkspace, /isTaskDemoEnabled|createDemoFixture|demoTasks/);
});
