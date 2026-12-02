import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = rel => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const model = read("../src/threadContextModel.ts");
const panel = read("../src/ThreadContextPanel.tsx");
const eventsHook = read("../src/useThreadContextEvents.ts");
const approvalCard = read("../src/ThreadApprovalCard.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const threadView = read("../src/ThreadView.tsx");

test("thread context mounts only when explicitly opened and reuses live per-thread event sync", () => {
  assert.match(app, /const \[threadContextId, setThreadContextId\] = useState<string \| null>\(null\)/);
  assert.match(app, /onOpenThreadContext=\{openThreadContext\}/);
  assert.match(app, /onOpenThreadContext=\{opener => openThreadContext\(selectedThreadId!, opener\)\}/);
  assert.match(threadView, /onOpenThreadContext\(moreButtonRef\.current\)/);
  assert.match(threadView, /<span>查看线程状态<\/span>/);
  assert.match(app, /panelContent\?\.kind === "thread" && threadContextId \? <ThreadContextPanel/);
  assert.match(app, /: panelContent && panelContent\.kind !== "thread" && <RightPanel/);
  assert.match(app, /void data\.loadThreadDetail\(threadId\)/);
  assert.match(eventsHook, /createThreadEventSyncRunner/);
  assert.match(eventsHook, /getThreadEvents\(threadId, after, limit, signal\)/);
  assert.match(eventsHook, /sync\.dispose\(\)/);
  assert.match(eventsHook, /mergeThreadEvents\(current\.events, relevant\(rows\)\)/);
  assert.match(chat, /onClick=\{event => onOpenThreadContext\?\.\(id, event\.currentTarget\)\}/);
});

test("the compact right-panel approval card shares the existing decision, receipt, 409 and user-only logic", () => {
  assert.match(approvalCard, /if \(compact\)/);
  assert.match(approvalCard, /mergeApprovalRecord\(/);
  assert.match(approvalCard, /receipt \?\? approval/);
  assert.match(approvalCard, /data-approval-id=\{effective\.id\}/);
  assert.match(approvalCard, /disabled=\{busy \|\| reconcileFailed\}/);
  assert.match(approvalCard, /!effective\.user_only && onAskRouter/);
  assert.match(approvalCard, /onRefreshState && <Button/);
  assert.match(approvalCard, /<Collapsible/);
  assert.match(app, /approvalState\.byId\.values\(\)/);
  assert.match(app, /receipts=\{data\.approvalReceipts\} decisions=\{data\.decisions\}/);
  assert.match(app, /onDecide=\{\(approval, action, surface\) => data\.decide\(approval, action, \{ surface \}\)\}/);
});

test("the panel uses approved Card/Item/Sheet primitives for Run, approvals and artifacts", () => {
  for (const name of ["Card", "CardHeader", "CardTitle", "CardDescription", "CardContent", "CardAction", "Badge", "ItemGroup", "Item", "ItemTitle", "ItemActions", "ScrollArea", "Separator", "Skeleton", "Alert", "Sheet", "SheetContent"]) {
    assert.match(panel, new RegExp(`<${name}\\b`), `${name} should compose the panel UI`);
  }
	assert.match(approvalCard, /<CardFooter\b/);
  assert.match(panel, /run && !run\.isCurrent \? "最近 Run" : "当前 Run"/);
  assert.match(panel, /run \? null : "暂无运行记录"/);
  assert.match(panel, /<ThreadApprovalCard[\s\S]*?compact/);
  assert.match(panel, /<DocumentPanel key=\{artifact\.path\} path=\{artifact\.path\}/);
  assert.match(panel, /setPath\(item\.path\)/);
  assert.match(panel, /returnToArtifact\.current/);
  assert.match(panel, /onCloseAutoFocus=\{restoreFocus\}/);
  assert.match(panel, /onRestoreFocus\(\)/);
  assert.doesNotMatch(panel, /<img|<iframe|<pre|dangerouslySetInnerHTML|innerHTML/);
  assert.match(rightPanel, /export function DiffBlock/);
  assert.match(rightPanel, /export function DocumentPanel/);
});

test("no memory, transcript, summaries or raw thread event objects enter the panel projection", () => {
  assert.match(app, /projectThreadContext\(/);
  assert.match(app, /threadContextEvents\.events/);
  assert.match(app, /approvals: contextApprovalLinks/);
	assert.match(app, /selectedContextDetail\?\.approvals/);
  assert.match(app, /approvals=\{threadApprovals\}/);
  assert.match(model, /approvalIds: \[\.\.\.approvalIds\]/);
  assert.match(model, /artifacts: projectArtifacts/);
  assert.doesNotMatch(panel, /threadContextEvents|LavenderEvent|rawOutput|transcript|memory|summary/i);
  assert.doesNotMatch(panel, /innerHTML|dangerouslySetInnerHTML|<svg/);
});
