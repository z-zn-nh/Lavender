import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { canScrollChat, chatDistanceFromBottom, isNearChatBottom, reduceChatAutoFollow } from "../src/chatScroll.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const chat = read("../src/Chat.tsx");
const contextMenu = read("../src/components/ui/context-menu.tsx");
const css = read("../src/index.css");
const markdown = read("../src/markdown.ts");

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
	assert.match(css, /\[data-slot="context-menu-content"\]\[data-state="open"\]/);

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
});

test("Chat assistant bubble and Markdown use Lotion theme tokens cleanly without title hints", () => {
	assert.match(chat, /export const ASSISTANT_BUBBLE_SURFACE =\s*"max-w-\[72%\] min-w-0 \*:data-\[slot=bubble-content\]:bg-bubble-agent"/);
	assert.match(markdown, /var\(--inline-code\)/);
	assert.match(markdown, /var\(--surface-code\)/);
	assert.match(markdown, /text-link/);
	assert.match(markdown, /marker:text-marker/);
	assert.doesNotMatch(markdown, /\btitle\s*:/, "markdown.ts buttons must use aria-label instead of title attributes");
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

test("Chat.tsx tracks content resizes, forces scroll on send, and renders 回到底部 button", () => {
	assert.match(chat, /new ResizeObserver\(/);
	assert.match(chat, /useLayoutEffect\(/);
	assert.match(chat, /snapLogToBottom\("auto"\)/);
	assert.match(chat, /aria-label="回到底部"/);
	assert.match(chat, /有新消息 · 回到底部/);
	assert.doesNotMatch(chat, /aria-label="回到底部"[^>]*\stitle=/);
});

test("Avatar and TaskBall render rounded hexagons with vertical bar eyes and hexagonal rings/halos", () => {
	const ui = read("../src/ui.tsx");

	assert.match(ui, /const HEXAGON_FACE_PATH =/);
	assert.match(ui, /<path className="avatar-face" d=\{HEXAGON_FACE_PATH\} \/>/);
	assert.doesNotMatch(ui, /<circle className="avatar-face"/);
	assert.doesNotMatch(ui, /<ellipse\b/);
	assert.match(ui, /<rect x="33" y="38\.5" width="9" height="22" rx="4\.5" \/>/);
	assert.match(ui, /<rect x="58" y="38\.5" width="9" height="22" rx="4\.5" \/>/);
	assert.match(ui, /state === "stuck"[\s\S]*?<path className="avatar-eyes"/);
	assert.match(ui, /function AvatarRing[\s\S]*?d=\{HEXAGON_FACE_PATH\}[\s\S]*?pathLength=\{100\}/);
	assert.match(ui, /function TaskBall[\s\S]*?task-ball-bounce[\s\S]*?<Avatar state=\{working \? "working" : "waiting"\} size=\{size\} color=\{color\} \/>/);

	const avatarSection = /\/\* The Lavender mascot[\s\S]*?\.avatar-badge/.exec(css)?.[0] ?? "";
	assert.ok(avatarSection.length > 0);
	assert.doesNotMatch(avatarSection, /border-radius:\s*50%/);
	assert.match(avatarSection, /\.avatar-face\s*\{\s*fill:\s*var\(--avatar-color,\s*var\(--foreground\)\);/);
	assert.match(avatarSection, /\.avatar-glow::before\s*\{[\s\S]*?clip-path:\s*polygon\(/);
	assert.match(avatarSection, /\.avatar-working \.avatar-ring-orbit\s*\{[\s\S]*?animation:\s*lav-orbit/);
	assert.match(css, /@keyframes lav-orbit\s*\{[\s\S]*?stroke-dashoffset:\s*-100;/);
});
