import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";

// Regression guards for TASK-23 fix-1: the chat column used to slide to the
// right and clip the user bubble at the window edge because the left column
// (Sidebar/Inbox) and the chat column did not agree on their widths. The fix
// makes one token (`--left-w`) own that width, keeps every flex/grid edge
// shrinkable (`min-w-0` / `minmax(0, 1fr)`) and lets long tokens break inside
// the bubble instead of widening the column.

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const css = read("../src/index.css");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const sidebar = read("../src/Sidebar.tsx");
const panel = read("../src/RightPanel.tsx");
const streamdown = read("../src/components/StreamdownMarkdown.tsx");

test("the app grid and the sidebar share one width token", () => {
  // One declaration owns the width ...
  assert.match(css, /--left-w:\s*256px\s*;/, "index.css must declare the shared --left-w");
  // ... the app grid subtracts exactly that token from the chat track ...
  assert.match(css, /\.app\s*\{[^}]*grid-template-columns:\s*var\(--left-w\)\s+minmax\(0,\s*1fr\)/,
    "the app grid must reserve var(--left-w) and let the chat track shrink");
  // ... and the sidebar does not hard-code its own width.
  assert.match(sidebar, /w-\(--left-w\)/, "Sidebar must use the shared width");
  assert.doesNotMatch(sidebar, /w-\[\d+px\]/, "Sidebar must not hard-code a pixel width");
  // The narrow-screen overlay keeps the same width.
  assert.match(css, /\.sidebar\s*\{[^}]*width:\s*var\(--left-w\)/, "the overlay sidebar must reuse --left-w");
});

test("every chat flex/grid edge can shrink below its content", () => {
  assert.match(css, /\.sidebar,\s*\.conversation,\s*\.chat-log\s*\{[^}]*min-width:\s*0/,
    "the sidebar, chat column and scroll container must allow shrinking");
  assert.match(app, /<main className="[^"]*\bmin-w-0\b/, "main must allow shrinking");
  assert.match(app, /className="conversation[^"]*\brelative isolate flex min-h-0 min-w-0 flex-col"/,
    "the chat column must allow shrinking");
  assert.match(chat, /className="relative z-0 min-w-0 flex min-h-0 flex-1 flex-col"/,
    "the Chat root must allow shrinking");
  assert.match(chat, /chat-log min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden/,
    "the message list must clip horizontal overflow");
  // All three inner grid variants keep the chat track shrinkable.
  const variants = app.match(/grid-cols-\[minmax\(0,1fr\)[^`"']*\]/g) ?? [];
  assert.ok(variants.length >= 3, "App must render the chat/panel grid in all three states");
  for (const variant of variants) {
    assert.match(variant, /minmax\(0,1fr\)/, `inner grid track must stay shrinkable: ${variant}`);
  }
  const fnStart = panel.indexOf("export default function RightPanel");
  assert.ok(fnStart >= 0, "RightPanel must export default function RightPanel");
  const returnMatch = /\breturn\s*\(?\s*<aside\b/.exec(panel.slice(fnStart));
  assert.ok(returnMatch, "RightPanel must return a root <aside>");
  const tagStart = fnStart + returnMatch.index + returnMatch[0].lastIndexOf("<aside");
  let asideTag = "";
  let braceDepth = 0;
  let quote = null;
  for (let i = tagStart; i < panel.length; i += 1) {
    const ch = panel[i];
    if (quote) {
      if (ch === "\\" && quote !== "`") {
        i += 1;
        continue;
      }
      if (ch === quote) quote = null;
    } else if (ch === "\"" || ch === "'" || ch === "`") {
      quote = ch;
    } else if (ch === "{") {
      braceDepth += 1;
    } else if (ch === "}") {
      braceDepth = Math.max(0, braceDepth - 1);
    } else if (ch === ">" && braceDepth === 0) {
      asideTag = panel.slice(tagStart, i + 1);
      break;
    }
  }
  assert.ok(asideTag, "RightPanel root <aside> opening tag must close cleanly");
  const rightPanelAside = /\bclassName\s*=\s*(?:"([^"]*)"|\{\s*`([^`]*)`\s*\})/.exec(asideTag);
  assert.ok(rightPanelAside, "RightPanel root <aside> must declare className");
  const rawClasses = rightPanelAside[1] ?? rightPanelAside[2];
  let unconditional = "";
  for (let i = 0; i < rawClasses.length; i += 1) {
    if (rawClasses[i] === "$" && rawClasses[i + 1] === "{") {
      let depth = 1;
      i += 2;
      while (i < rawClasses.length && depth > 0) {
        if (rawClasses[i] === "{") depth += 1;
        else if (rawClasses[i] === "}") depth -= 1;
        i += 1;
      }
      i -= 1;
      unconditional += " ";
    } else {
      unconditional += rawClasses[i];
    }
  }
  const rootClasses = new Set(unconditional.trim().split(/\s+/).filter(Boolean));
  for (const cls of ["flex", "min-h-0", "min-w-0", "flex-col"]) {
    assert.ok(rootClasses.has(cls), `the right panel root must unconditionally include ${cls} outside \${...}`);
  }
});

test("nothing sizes itself off the viewport width", () => {
  const files = readdirSync(new URL("../src", import.meta.url)).filter(name => /\.(tsx?|css)$/.test(name));
  for (const name of files) {
    const source = read(`../src/${name}`);
    assert.doesNotMatch(source, /\bw-screen\b|\b100vw\b|max-w-screen|min-w-screen/,
      `${name} must not use viewport-width units for layout`);
  }
});

const bubble = read("../src/components/ai-elements/bubble.tsx");

test("user bubbles wrap long tokens and keep a right margin", () => {
  const surface = /export const USER_BUBBLE_SURFACE =\s*"([^"]+)"/.exec(chat);
  assert.ok(surface, "Chat.tsx must define USER_BUBBLE_SURFACE");
  assert.match(surface[1], /\bmin-w-0\b/, "the bubble must shrink");
  assert.match(surface[1], /\bmax-w-\[80%\]/, "the bubble must keep a right/side margin inside the column");
  assert.match(bubble, /\bmin-w-0\b[^"]*wrap-break-word/, "BubbleContent must break long tokens");
  assert.match(chat, /whitespace-pre-wrap break-words \[overflow-wrap:anywhere\]/, "user message spans must break long tokens");
  // TASK-27 B2: one shared .chat-column (max-width 760px, 24px side padding,
  // i.e. >= 16px margin, auto margins) centres the header, the sync pills, the
  // message list and the composer on the same axis.
  assert.match(css, /\.chat-column\s*\{[^}]*max-width:\s*760px[^}]*padding-inline:\s*24px/,
    "index.css must define the shared centred chat column");
  assert.match(chat, /chat-column flex min-h-full flex-col pt-\[var\(--chat-content-top\)\]/,
    "the message column must use the shared centred chat column");
  // Replies and quotes break unbreakable tokens too, so they cannot widen the column.
  assert.match(streamdown, /const LOOK = "[^"]*\bwrap-anywhere\b/,
    "StreamdownMarkdown root must break long tokens");
  assert.match(streamdown, /wrap-break-word \[_&:is\(a,code\)\]:wrap-anywhere|wrap-break-word \[&_:is\(a,code\)\]:wrap-anywhere/,
    "StreamdownMarkdown tables must break long tokens");
});
