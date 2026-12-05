import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

const css = read("../src/index.css");
const streamdown = read("../src/components/StreamdownMarkdown.tsx");
const printed = read("../src/components/printed.tsx");
const trace = read("../src/components/ai-elements/trace.tsx");
const chat = read("../src/Chat.tsx");
const activityView = read("../src/activityView.tsx");
const soulEdit = read("../src/SoulEditCard.tsx");
const threadApproval = read("../src/ThreadApprovalCard.tsx");
const notices = read("../THIRD_PARTY_NOTICES.md");

test("Pine Slice 2: StreamdownMarkdown uses unified --code-* Shiki CSS variables with zero pink", () => {
	assert.match(streamdown, /from "streamdown"/);
	assert.match(streamdown, /createCodePlugin/);
	assert.match(streamdown, /`var\(--code-\$\{name\}\)`/);
	assert.match(streamdown, /v\("keyword"\)/);
	assert.match(css, /@source "\.\.\/node_modules\/streamdown\/dist\/\*\.js"/);
	assert.match(css, /--code-text:/);
	assert.match(css, /--code-keyword:/);
	assert.doesNotMatch(css, /#d0679d|#f087bd|#e84a72|#e95378|#d32a61/i, "no pink syntax or accent tokens");
});

test("Pine Slice 2: single-step completed tool traces auto-unwrap without collapsible wrapper", () => {
	assert.match(chat, /data-trace-unwrapped="true"/);
	assert.match(activityView, /data-unwrapped="true"/);
	assert.match(chat, /<Pulse\b/);
	assert.match(trace, /\bfunction TraceLine\b/);
	assert.match(trace, /\bfunction TraceCollapsible\b/);
	assert.match(trace, /export\s*\{[\s\S]*\bTraceLine\b[\s\S]*\bTraceCollapsible\b[\s\S]*\}/);
});

test("Pine Slice 2: decided approval cards collapse into single-line Trace receipts", () => {
	assert.match(chat, /data-approval-card="action-receipt"/);
	assert.match(soulEdit, /data-approval-card="soul-receipt"/);
	assert.match(threadApproval, /data-approval-card="thread-receipt"/);
	assert.match(printed, /export function DiffView/);
});

test("Pine Slice 2: Chat uses Pine flat assistant Bubble and InputGroup Composer", () => {
	assert.match(chat, /variant=\{isUser \? "muted" : "ghost"\}/);
	assert.match(chat, /<InputGroup[\s\S]*?data-slot="composer"/);
	assert.match(chat, /<InputGroupTextarea/);
	assert.match(chat, /<InputGroupAddon align="block-end"/);
	assert.match(chat, /<InputGroupButton/);
});

test("Pine Slice 2: THIRD_PARTY_NOTICES lists newly ported Pine Slice 2 files", () => {
	assert.match(notices, /StreamdownMarkdown\.tsx/);
	assert.match(notices, /printed\.tsx/);
	assert.match(notices, /trace\.tsx/);
	assert.match(notices, /code-block\.tsx/);
});
