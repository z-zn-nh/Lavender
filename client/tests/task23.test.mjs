import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

// Static regression guards for TASK-23. The hand-drawn layout put the
// document/task panel on the right of the chat. TASK-26 then removed the
// Inbox: the collapsed top bar is expand / search / create plus running-Task
// avatars, and the chat-top avatar no longer toggles the sidebar.

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const sidebar = read("../src/Sidebar.tsx");
const chat = read("../src/Chat.tsx");
const panel = read("../src/RightPanel.tsx");
const soul = read("../src/SoulEditCard.tsx");
const taskBallMenu = read("../src/TaskBallMenu.tsx");

test("the collapse toggle persists in App without remounting (TASK-31)", () => {
  assert.doesNotMatch(sidebar, /aria-label="收起侧边栏"/, "Sidebar no longer owns a separate collapse button");
  assert.match(sidebar, /aria-label="搜索"/, "search stays in sidebar top row");
  assert.doesNotMatch(app, /toggleAvatar/, "the chat-top avatar toggle is gone");
  assert.match(app, /className="sidebar-toggle [^"]*"/);
  assert.match(app, /onClick=\{\(\) => setCollapsed\(value => !value\)\}/);
});

test("the sidebar shows fix39 nav and Threads section without legacy Inbox, 订阅, or bottom switcher (TASK-37 / fix39 + V5)", () => {
  assert.match(sidebar, /aria-label="Threads"/, "fix39 sidebar renders Threads section");
  assert.match(sidebar, /onNavigate\("plugins"\)/, "top nav binds plugins view");
  assert.match(sidebar, /onNavigate\("library"\)/, "top nav binds space/library view");
  assert.match(sidebar, /onNavigate\("automation"\)/, "top nav binds automation view");
  assert.match(sidebar, /onNavigate\("connectors"\)/, "footer action binds connectors view");
  assert.doesNotMatch(sidebar, /aria-label="侧栏视图切换"/, "fix39 sidebar omits the bottom segmented view switcher");
  assert.doesNotMatch(sidebar, /还没有 Task/, "empty Task state still omits placeholder copy");
  assert.doesNotMatch(sidebar, /<span>订阅<\/span>/, "the legacy 订阅 nav section is gone");
  assert.doesNotMatch(sidebar, /InboxButton/, "the Inbox button is gone");
  assert.doesNotMatch(app, /CreateSubscriptionDialog|CreateAutomationDialog/, "create inserts a prompt template instead of opening a dialog");
  assert.match(app, /<Sidebar view=\{view\}/, "App passes view and handlers to the sidebar");
});

test("the top bar renders search plus TaskBallMenu dropdown when collapsed (TASK-37)", () => {
  assert.match(app, /aria-label="搜索"/);
  assert.match(app, /handleCreateFromTopBar/);
  assert.match(app, /const topBallsVisible = collapsed && activeTasks\.length > 0;/);
  assert.match(taskBallMenu, /activeTasks\.slice\(0, MAX_TOP_TASK_BALLS\)/, "up to four running-Task balls");
  assert.match(taskBallMenu, /onSelectTask\(taskId\)/, "selecting a row opens the task");
  assert.doesNotMatch(app, /InboxButton|InboxCards/, "the Inbox is gone from App");
  assert.doesNotMatch(app, /from "\.\/Inbox"/, "App no longer imports the Inbox");
});

test("the right panel only takes space when there is something to show", () => {
	assert.match(app, /const panelContent: PanelContent \| null = threadContextId \?/);
	assert.match(app, /: docPath \? \{ kind: "document", path: docPath \}/);
	assert.match(app, /panelContent\?\.kind === "thread" && threadContextId \? <ThreadContextPanel/);
	assert.match(app, /: panelContent && panelContent\.kind !== "thread" && <RightPanel/);
	assert.match(app, /grid-cols-\[minmax\(0,1fr\)\]/, "the chat stays full width when the panel is closed");
	assert.match(app, /: panelContent && panelContent\.kind !== "thread" && <RightPanel/, "existing non-thread panels keep their conditional mount");
	// Context panel is separately mounted; all other surfaces keep their existing behavior.
  // TASK-25: the work panel header follows a.html — "任务" + running count.
  assert.match(panel, /任务/);
  assert.match(panel, /aria-label="关闭面板"/);
});

test("chat attachments open the document panel", () => {
  assert.match(chat, /function AttachmentPill/);
  assert.match(chat, /workspaceRawUrl/);
  assert.match(chat, /onOpenArtifact/);
});

test("the persona approval card renders reason, diff and decisions inline", () => {
  assert.match(soul, /修改人设/);
  assert.match(soul, /parseDiff/);
  assert.match(soul, /已同意/);
  assert.match(soul, /已拒绝/);
  assert.match(chat, /<SoulEditCard/);
});

const bubble = read("../src/components/ai-elements/bubble.tsx");

test("user bubbles can never be clipped at the right edge (TASK-21b)", () => {
  // The bubble must be allowed to shrink, wrap anywhere and carry a max-width margin.
  const surface = /export const USER_BUBBLE_SURFACE =\s*"([^"]+)"/.exec(chat);
  assert.ok(surface, "Chat.tsx must define USER_BUBBLE_SURFACE");
  assert.match(surface[1], /\bmin-w-0\b/, "the bubble must be allowed to shrink");
  assert.match(surface[1], /\bmax-w-\[72%\]/, "the bubble must leave side clearance");
  assert.match(bubble, /\bmin-w-0\b[^"]*wrap-break-word/, "BubbleContent must shrink and wrap long tokens");
  assert.match(chat, /whitespace-pre-wrap break-words \[overflow-wrap:anywhere\]/, "long tokens must wrap inside the bubble");
  // Long unbreakable text in the log scrolls vertically, never horizontally.
  assert.match(chat, /chat-log[^"]*overflow-y-auto overflow-x-hidden/);
  // Entries and the chat column are shrinkable flex/grid children.
  assert.match(chat, /className=\{`flex w-full items-center \$\{/);
  assert.match(app, /className="conversation[^"]*\brelative isolate flex min-h-0 min-w-0 flex-col"/);
});
