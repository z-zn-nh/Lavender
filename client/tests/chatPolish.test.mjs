import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { canScrollChat, chatDistanceFromBottom, isNearChatBottom, reduceChatAutoFollow } from "../src/chatScroll.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const taskDetail = read("../src/TaskDetail.tsx");
const contextMenu = read("../src/components/ui/context-menu.tsx");
const css = read("../src/index.css");
const streamdown = read("../src/components/StreamdownMarkdown.tsx");

test("Chat hides bubble timestamps by default and toggles on safe bubble click", () => {
	assert.match(chat, /const \[visibleTimestamps, setVisibleTimestamps\] = useState<Record<string, boolean>>\(\{\}\);/);
	assert.match(chat, /entry\.timestamp && showTimestamp && \(/);
	assert.match(chat, /data-timestamp-visible=\{showTimestamp \? "true" : "false"\}/);
	assert.match(chat, /isInteractiveBubbleTarget\(event\.target\)/);
	assert.match(chat, /Math\.hypot\(event\.clientX - down\.x, event\.clientY - down\.y\) > 5/);
	assert.match(chat, /window\.getSelection\(\)\?\.toString\(\)\.trim\(\)/);
	assert.match(chat, /onToggleTimestamp\(entry\.id\)/);
});

test("Chat wraps message bubbles with Radix ContextMenu for copy, quote, timestamp toggle and source task", () => {
	assert.match(contextMenu, /from "radix-ui"/);
	assert.match(contextMenu, /data-slot="context-menu-content"/);
	assert.match(contextMenu, /data-open:animate-in/);
	assert.doesNotMatch(css, /\[data-slot="context-menu-content"\]\[data-state="open"\]/);

	assert.match(chat, /<ContextMenu>/);
	assert.match(chat, /<ContextMenuTrigger asChild>/);
	assert.match(chat, /onContextMenu=\{captureContextSelection\}/);
	assert.match(chat, /复制选中文本/);
	assert.match(chat, /引用选中文本/);
	assert.match(chat, /复制整条消息/);
	assert.match(chat, /复制内容/);
	assert.match(chat, /引用回复/);
	assert.match(chat, /showTimestamp \? "隐藏时间" : "显示时间"/);
	assert.match(chat, /查看来源任务/);
	assert.doesNotMatch(chat, /\bquoteButton\b|aria-label="引用此消息"|group\/msg-row/);
});

test("Chat wraps multi-image ScatteredPhotoStack branch with shared ContextMenu including 引用回复", () => {
	const sharedMenu = /function MessageContextMenuContent\([\s\S]*?\r?\n\}\r?\n/.exec(chat)?.[0] ?? "";
	assert.ok(sharedMenu.length > 0, "Chat.tsx must extract shared MessageContextMenuContent");
	assert.match(sharedMenu, /引用回复/, "shared context menu must include 引用回复");
	assert.match(sharedMenu, /复制内容/, "shared context menu must include 复制内容");
	assert.match(sharedMenu, /showTimestamp \? "隐藏时间" : "显示时间"/, "shared context menu must include timestamp toggle");

	const scatteredBranch = /\{hasScatteredPhotos && \([\s\S]*?\{hasBubbleContent && \(/.exec(chat)?.[0] ?? "";
	assert.ok(scatteredBranch.length > 0, "ChatBubbleRow must render hasScatteredPhotos branch");
	assert.match(
		scatteredBranch,
		/<ContextMenu>[\s\S]*?<ContextMenuTrigger asChild>[\s\S]*?<ScatteredPhotoStack[\s\S]*?onOpenImagePreview=\{onOpenImagePreview\}[\s\S]*?<\/ContextMenuTrigger>[\s\S]*?<MessageContextMenuContent[\s\S]*?onQuoteWhole=\{onQuoteWhole\}[\s\S]*?<\/ContextMenu>/,
		"multi-image ScatteredPhotoStack branch must wrap with ContextMenu + shared MessageContextMenuContent while preserving left-click preview",
	);

	// Single-image and file-only messages share the hasBubbleContent branch which also uses MessageContextMenuContent.
	assert.match(chat, /const hasBubbleAttachments = singleImages\.length > 0 \|\| otherAttachments\.length > 0;/);
	assert.match(chat, /const hasBubbleContent = hasBubbleAttachments \|\| hasBody;/);
	const bubbleBranch = /\{hasBubbleContent && \([\s\S]*?\{bottomSlot\}/.exec(chat)?.[0] ?? "";
	assert.match(bubbleBranch, /<ContextMenu>[\s\S]*?<Bubble[\s\S]*?<MessageContextMenuContent[\s\S]*?<\/ContextMenu>/);
});

test("Chat assistant bubble and StreamdownMarkdown use Pine/Lotion theme tokens cleanly", () => {
	assert.match(chat, /export const ASSISTANT_BUBBLE_SURFACE =\s*"w-full max-w-full min-w-0"/);
	assert.match(streamdown, /--code-\$\{name\}/);
	assert.match(streamdown, /text-link/);
	assert.match(streamdown, /border-border/);
	assert.doesNotMatch(streamdown, /aria-label="[^"]*"[^>]*\stitle=/, "StreamdownMarkdown buttons must use aria-label without redundant title hints");
});

test("chatScroll helpers follow bottom on send, follow when near bottom, and surface button when scrolled away", () => {
	assert.equal(chatDistanceFromBottom({ scrollTop: 900, scrollHeight: 1600, clientHeight: 700 }), 0);
	assert.equal(isNearChatBottom({ scrollTop: 840, scrollHeight: 1600, clientHeight: 700 }), true);
	assert.equal(isNearChatBottom({ scrollTop: 400, scrollHeight: 1600, clientHeight: 700 }), false);
	assert.equal(canScrollChat({ scrollTop: 0, scrollHeight: 710, clientHeight: 700 }), false);

	const scrolledUp = reduceChatAutoFollow(
		{ autoFollow: true, showScrollToBottom: false },
		{ scrollTop: 300, scrollHeight: 1600, clientHeight: 700 },
		"scroll",
	);
	assert.deepEqual(scrolledUp, { autoFollow: false, showScrollToBottom: true });

	const newMsgWhileAway = reduceChatAutoFollow(
		scrolledUp,
		{ scrollTop: 300, scrollHeight: 1900, clientHeight: 700 },
		"content",
	);
	assert.deepEqual(newMsgWhileAway, { autoFollow: false, showScrollToBottom: true });

	const newMsgWhileNear = reduceChatAutoFollow(
		{ autoFollow: true, showScrollToBottom: false },
		{ scrollTop: 850, scrollHeight: 1900, clientHeight: 700 },
		"content",
	);
	assert.deepEqual(newMsgWhileNear, { autoFollow: true, showScrollToBottom: false });

	const sentWhileAway = reduceChatAutoFollow(
		scrolledUp,
		{ scrollTop: 300, scrollHeight: 1600, clientHeight: 700 },
		"send",
	);
	assert.deepEqual(sentWhileAway, { autoFollow: true, showScrollToBottom: false });
});

test("Chat.tsx updates nearBottom on ResizeObserver, cancels smooth scroll on scrollend/input, and scrolls on send in useLayoutEffect", () => {
	assert.match(chat, /new ResizeObserver\(/);
	assert.match(chat, /const near = isNearChatBottom\(currentLog\);[\s\S]*?nearBottom\.current = next\.autoFollow;/);
	assert.match(chat, /addEventListener\("scrollend", onScrollEnd\)/);
	assert.match(chat, /onKeyDown=\{event => \{[\s\S]*?clearSmoothScroll\(\)/);
	assert.match(chat, /pendingSendScrollRef\.current = true;[\s\S]*?setOptimistic\(/);
	assert.match(chat, /useLayoutEffect\(\(\) => \{[\s\S]*?if \(pendingSendScrollRef\.current\) \{[\s\S]*?snapLogToBottom\("auto"\)/);
	assert.doesNotMatch(chat, /forceFollowUntilRef|Date\.now\(\)\s*\+\s*600/);
	assert.match(chat, /aria-label="回到底部"/);
	assert.match(chat, /有新消息 · 回到底部/);
	assert.doesNotMatch(chat, /aria-label="回到底部"[^>]*\stitle=/);
});

test("Block math delegates scrolling to outer container while inner .katex-display spans max-content", () => {
	const blockRule = /\[data-slot="markdown"\] \.katex-display\s*\{[^}]*\}/.exec(css)?.[0] ?? "";
	assert.ok(blockRule.length > 0);
	assert.match(blockRule, /width:\s*max-content;/);
	assert.match(blockRule, /min-width:\s*100%;/);
	assert.doesNotMatch(blockRule, /overflow-x:\s*auto/);
	assert.match(streamdown, /data-slot=\{mode === "block" \? "markdown-math-block" : "markdown-math-inline"\}[\s\S]*?overflow-x-auto/);
});

test("Legacy hexagon ui.tsx / avatarMetrics.ts are removed and App / TaskDetail use Pine shadcn Avatar and StatusMark", () => {
	assert.equal(existsSync(new URL("../src/ui.tsx", import.meta.url)), false);
	assert.equal(existsSync(new URL("../src/avatarMetrics.ts", import.meta.url)), false);
	assert.equal(existsSync(new URL("../src/markdown.ts", import.meta.url)), false);

	assert.match(app, /from "@\/components\/ui\/avatar"/);
	assert.match(app, /from "@\/components\/status-mark"/);
	assert.match(taskDetail, /from "@\/components\/ui\/avatar"/);
	assert.doesNotMatch(app, /from "\.\/ui"/);
	assert.doesNotMatch(taskDetail, /from "\.\/ui"/);

	assert.doesNotMatch(css, /\.avatar\b|\.avatar-face|\.avatar-eyes|\.avatar-badge/);
	assert.doesNotMatch(css, /@keyframes lav-orbit|@keyframes lav-ripple/);
	assert.doesNotMatch(css, /--status-(?:running|attention|error)/);
	assert.doesNotMatch(css, /--avatar-(?:eyes|size)/);
});
