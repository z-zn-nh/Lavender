import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const panel = read("../src/RightPanel.tsx");
const css = read("../src/index.css");

test("thread context stays closed until a chat notice or thread-page control opens it", () => {
  assert.match(app, /const \[threadContextId, setThreadContextId\] = useState<string \| null>\(null\)/);
  assert.match(app, /onOpenThreadContext=\{openThreadContext\}/);
  assert.match(app, /aria-label="查看线程状态"[\s\S]*?openThreadContext\(selectedThreadId!/);
  assert.match(app, /panelContent\?\.kind === "thread" \? <ThreadContextPanel/);
  assert.match(app, /setThreadContextId\(null\)/);
});

test("the thread panel receives only a display name and safe status, never a transcript or memory", () => {
  const context = /type ThreadContextContent = \{[^}]+\};/.exec(panel)?.[0] ?? "";
  assert.match(context, /name: string/);
  assert.match(context, /status: string/);
  assert.doesNotMatch(context, /event|memory|summary|transcript|note/i);
  assert.match(panel, /<h3[^>]*>\{content\.name\}<\/h3>/);
  assert.match(panel, /role="status"[^>]*>\{status\}<\/span>/);
  assert.match(panel, /onCloseAutoFocus=\{event => \{ event\.preventDefault\(\); onRestoreFocus\(\); \}\}/);
  assert.match(panel, /onOpenAutoFocus=\{event => \{ event\.preventDefault\(\); closeRef\.current\?\.focus/);
  assert.match(chat, /onClick=\{event => onOpenThreadContext\?\.\(id, event\.currentTarget\)\}/);
  assert.match(chat, /onOpenThreadContext=\{onOpenThreadContext\}/);
  assert.match(css, /\.thread-context-drawer\s*\{[^}]*position:\s*fixed;[^}]*width:\s*min\(320px, 100%\)/);
});
