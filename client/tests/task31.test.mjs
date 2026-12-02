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
const demo = read("../src/demoTasks.ts");
const taskBallMenu = read("../src/TaskBallMenu.tsx");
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

test("top bar shows at most 4 colored bouncing Task balls plus +N overflow (TASK-31 / TASK-34)", () => {
	assert.match(taskBallMenu, /const MAX_TOP_TASK_BALLS = 4;/);
	assert.match(taskBallMenu, /const topTasks = activeTasks\.slice\(0, MAX_TOP_TASK_BALLS\);/);
	assert.match(taskBallMenu, /const overflowTasks = activeTasks\.length - topTasks\.length;/);
	assert.match(taskBallMenu, /\{overflowTasks > 0 && <Button[\s\S]*?className="task-ball-overflow"/);
	assert.match(taskBallMenu, /\+\{overflowTasks\}/);
	assert.match(ui, /export function TaskBall/);
	assert.match(css, /@keyframes lav-ball-bounce/);
	assert.match(css, /\.task-ball-bounce\s*\{/);
	assert.match(css, /@media \(prefers-reduced-motion: reduce\)/);
});

test("execution mode (Auto / 需确认) is completely removed; approvals relay inline in chat (TASK-31 #14)", () => {
	assert.doesNotMatch(chat, /ConfirmMode|Auto（自动执行）|需确认（动作前询问）|执行模式|DropdownMenuRadioGroup/);
	assert.match(chat, /function ActionApprovalCard/);
	assert.match(chat, /function chatApprovals/);
	assert.match(chat, /data-approval-card="action"/);
});

test("top-bar create inserts prompt templates into chat instead of opening a dialog (TASK-31 #8 #10)", () => {
	assert.equal(existsSync(new URL("../src/CreateAutomationDialog.tsx", import.meta.url)), false);
	assert.match(templates, /AUTOMATION_PROMPT_TEMPLATE/);
	assert.match(templates, /CONNECTOR_PROMPT_TEMPLATE/);
	assert.match(app, /function handleCreateFromTopBar/);
	assert.match(app, /setDraftRequest\(\{ key: Date\.now\(\), text: template \}\)/);
	assert.match(chat, /template\.indexOf\("【"\)/, "Chat places cursor inside first placeholder blank");
	assert.doesNotMatch(pageView, /aria-label="新建自动化"/, "PageView no longer owns a right-side + button");
});

test("all buttons have no title or Radix Tooltip hover hints while keeping aria-label (TASK-31 #12)", () => {
	for (const [name, src] of [
		["App.tsx", app],
		["Sidebar.tsx", sidebar],
		["Chat.tsx", chat],
		["RightPanel.tsx", rightPanel],
		["TaskBallMenu.tsx", taskBallMenu],
		["TaskDetail.tsx", taskDetail],
		["WindowControls.tsx", controls],
		["activityView.tsx", activityView],
	]) {
		if (name === "Sidebar.tsx") {
			assert.match(src, /aria-label="新建"[\s\S]*?<TooltipContent[^>]*>新建线程 \/ 登记文件夹<\/TooltipContent>/);
			assert.match(src, /<TooltipContent side="right">回到主聊天 · Ctrl\+0<\/TooltipContent>/);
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

test("chat header stacks big avatar above Lavender pill, Router avatar uses FLIP, and connectors is a page (TASK-31 / TASK-32)", () => {
	assert.match(app, /flex-col items-center pt-\[14px\]/);
	assert.match(app, /Lavender<\/span>/);
	assert.match(app, /useLayoutEffect\(/);
	assert.match(app, /prevAvatarRect\.current/);
	assert.match(sidebar, /<SidebarFooter[\s\S]*?<span>设置<\/span>[\s\S]*?<Badge[^>]*>后台 · \{workersCount\}<\/Badge>[\s\S]*?<\/SidebarFooter>/);
	assert.match(app, /sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.match(pageView, /export type PageKind = "library" \| "automation" \| "connectors";/);
	assert.match(pageView, /className="[^"]*\bjustify-center\b[^"]*pt-\[calc\(var\(--titlebar-h\)\+8px\)\]"/);
	assert.doesNotMatch(settings, /"connectors"/, "connectors moved out of SettingsDialog into PageView");
});

test("demo tasks mode injects 6 fake active tasks + 1 approval purely in frontend (TASK-31 #16)", () => {
	assert.match(demo, /lavender\.demo/);
	assert.match(demo, /demo-task-6/);
	assert.match(demo, /waiting_user/);
	assert.match(demo, /demo-approval-1/);
	assert.match(useWorkspace, /isTaskDemoEnabled/);
	assert.match(useWorkspace, /createDemoFixture/);
	assert.match(useWorkspace, /approval\.id\.startsWith\("demo-"\)/);
});
