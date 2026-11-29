import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { activityStatusToStepStatus } from "../src/activity.ts";

// Regression guards for TASK-23 fix-3:
//   1. the top bar is one shared `--titlebar-h` row, so the left expand/search/
//      create icons and the right window controls share a vertical centre;
//   2. the right panel is reserved for workers/documents/mail/browser, while
//      r's fast tools live in the chat's live status card.
// TASK-26 step 3 removed the Inbox: the collapsed top bar is now expand,
// search and create plus up to three running-Task avatars.

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const css = read("../src/index.css");
const app = read("../src/App.tsx");
const sidebar = read("../src/Sidebar.tsx");
const panel = read("../src/RightPanel.tsx");
const chat = read("../src/Chat.tsx");
const activityView = read("../src/activityView.tsx");
const controls = read("../src/WindowControls.tsx");
const taskBallMenu = read("../src/TaskBallMenu.tsx");

test("window controls and the top-left icons share the same titlebar row", () => {
  assert.match(css, /--titlebar-h:\s*40px\s*;/, "index.css must declare --titlebar-h");
  assert.match(css, /--titlebar-x:\s*12px\s*;/, "index.css must declare --titlebar-x");
  // Window controls, top bar, and sidebar top row share the 40px top titlebar band.
  assert.match(controls, /right-3 top-2 z-\[70\] flex h-8 items-center/,
    "the window controls must sit on the top-2 h-8 row above main top veils");
  assert.doesNotMatch(controls, /right-1\.5 top-1\b/, "the old top-1 offset is gone");
  assert.match(app, /inset-x-0 top-0 z-\[60\] flex h-10 items-center/,
    "the main top bar shares the top 40px titlebar row");
  assert.match(sidebar, /flex h-8 shrink-0 items-center justify-between/,
    "the sidebar top row must align with the top-2 h-8 row");
  assert.doesNotMatch(sidebar, /h-11 shrink-0 items-center justify-end gap-1 pt-1\.5/,
    "the sidebar must not use the old 44px + pt-1.5 row");
});

test("the top bar has expand/search plus TaskBallMenu dropdown (TASK-34)", () => {
  assert.match(app, /aria-label=\{collapsed \? "展开侧边栏" : "收起侧边栏"\}/, "persistent toggle button owns expand/collapse");
  assert.match(app, /aria-label="搜索"/, "collapsed bar includes search");
  assert.match(taskBallMenu, /topTasks = activeTasks\.slice\(0, MAX_TOP_TASK_BALLS\)/, "at most four running-Task balls");
  assert.match(taskBallMenu, /MAX_TOP_TASK_BALLS = 4/);
  assert.match(app, /<TaskBallMenu[\s\S]*?onSelectTask=\{openTask\}/, "selecting a task row opens its detail page");
  // Legacy inline Inbox UI is gone from App (W5aa uses a dedicated InboxDialog for screening); settings stays bottom-left.
  assert.doesNotMatch(app, /InboxButton|InboxCards|toggleInbox/, "the legacy Inbox is gone from App");
  assert.match(app, /aria-label="设置"/);
});

test("App renders no Inbox; approvals live in the chat, TaskDetail and Router badge", () => {
  assert.doesNotMatch(app, /from "\.\/Inbox"/, "App no longer imports the legacy Inbox");
  assert.doesNotMatch(app, /InboxCards|InboxPanel/, "App mounts no legacy Inbox panel UI");
  assert.match(app, /function openTask\(taskId: string\)/);
  assert.match(app, /switchView\("task"\);/);
  // The Router avatar badge counts only overdue/pending approval attention and uses a single persistent Avatar.
  assert.match(app, /const \{ count: approvalCount, waiting: approvalDot \} = data\.approvalAttention;/);
  assert.match(app, /<Avatar state=\{approvalDot \? "waiting" : state\} size=\{26\} badge=\{approvalCount\} dot=\{approvalDot\} \/>/);
  assert.match(app, /<Avatar state=\{state\} size=\{44\} badge=\{approvalCount\} \/>/);
  assert.doesNotMatch(app, /badge=\{data\.pending\.length\}/);
});

test("the right panel is reserved for workers, documents, mail and the browser", () => {
  assert.match(panel, /kind: "mail"; card: AttentionCard/);
  assert.match(panel, /kind: "browser"/);
  assert.match(panel, /MailDetail/);
  assert.match(panel, /浏览器画面会显示在这里/);
  assert.match(app, /event\.kind\.startsWith\("browser\."\)/, "the browser event entry is wired");
  // r's fast tools stay out of the panel ...
  assert.doesNotMatch(panel, /runningActivities|finishedActivities|ActionChecklist|liveTraceRows|刚刚/,
    "the work panel must show worker status only");
  // ... and live in the chat's status card instead.
  assert.match(chat, /<ActionChecklist[\s\S]*?rows=\{liveTraceRows\}/);
});

test("the chat shows a live status card with per-step icons, error states, expandable output and file pills", () => {
  assert.equal(activityStatusToStepStatus("running"), "active");
  assert.equal(activityStatusToStepStatus("ok"), "complete");
  assert.equal(activityStatusToStepStatus("failed"), "error");
  assert.match(chat, /status:\s*activityStatusToStepStatus\(item\.status\)/, "liveTraceRows must map running/ok/failed to active/complete/error");

  assert.match(activityView, /export const toolIcons/);
  assert.match(activityView, /export function toolLucideIcon/);
  assert.match(activityView, /export function OutputBlock/);
  assert.match(chat, /function ActionChecklist/);
  assert.match(chat, /toolLucideIcon\(step\.tool\)/, "every step carries a tool icon");
  assert.match(chat, /正在\$\{latestActive\.label\}…/, "the running header names the current step");
  assert.match(chat, /row\.step\.status === "error"/, "failed step count must derive from error status");
  assert.match(chat, /<TraceLine status=\{!allStepsDone \? "running" : failedCount > 0 \? "error" : undefined\}/, "failed steps drive TraceLine error state");
  assert.match(chat, /aria-expanded=\{expanded\}[\s\S]*?setExpanded\(prev => !prev\)/, "step header toggles expanded state");
  assert.match(chat, /\{expanded && hasExpandableOutput && <OutputBlock item=\{outputItem\} \/>\}/, "step output renders only when expanded");
  assert.match(chat, /activityArtifact/, "finished writes surface as file pills");
  assert.match(chat, /<AttachmentPill path=\{step\.artifact\} onOpen=\{onOpenArtifact\} \/>/, "step artifacts open via onOpenArtifact");
  assert.match(chat, /else if \(!wasDone && allStepsDone && !userExpandedRef\.current\) \{\s*setOpen\(false\);/, "finished turn auto-collapses unless user expanded");
  assert.match(chat, /用时 \$\{elapsedSec\} 秒 · \$\{stepCount\} 步/, "a finished turn collapses to one summary line");
  assert.match(chat, /<ActionChecklist[\s\S]*?rows=\{liveTraceRows\}[\s\S]*?artifacts=\{liveActivityArtifacts\}/);
  assert.doesNotMatch(chat, /ActivityStrip|FinishedActivities/, "the old strip/completed rows are replaced");
});
