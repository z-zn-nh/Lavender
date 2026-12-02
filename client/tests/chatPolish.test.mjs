import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { avatarEyeMetrics, pickContrastEyeColor } from "../src/avatarMetrics.ts";
import { canScrollChat, chatDistanceFromBottom, isNearChatBottom, reduceChatAutoFollow } from "../src/chatScroll.ts";
import { TASK_BALL_COLORS } from "../src/demoTasks.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const chat = read("../src/Chat.tsx");
const contextMenu = read("../src/components/ui/context-menu.tsx");
const css = read("../src/index.css");
const markdown = read("../src/markdown.ts");

function contrastRatio(hexA, hexB) {
	const lum = (hex) => {
		const h = hex.replace("#", "");
		const rgb = [0, 2, 4].map((idx) => {
			const c = Number.parseInt(h.slice(idx, idx + 2), 16) / 255;
			return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
	};
	const la = lum(hexA);
	const lb = lum(hexB);
	return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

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

test("Chat assistant bubble and Markdown use Lotion theme tokens cleanly without title hints", () => {
	assert.match(chat, /export const ASSISTANT_BUBBLE_SURFACE =\s*"max-w-\[72%\] min-w-0 \*:data-\[slot=bubble-content\]:bg-bubble-agent"/);
	assert.match(markdown, /var\(--inline-code\)/);
	assert.match(markdown, /\bbg-muted\b/);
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
	const blockRule = /\.markdown \.katex-display\s*\{[^}]*\}/.exec(css)?.[0] ?? "";
	assert.ok(blockRule.length > 0);
	assert.match(blockRule, /width:\s*max-content;/);
	assert.match(blockRule, /min-width:\s*100%;/);
	assert.doesNotMatch(blockRule, /overflow-x:\s*auto/);
	assert.match(markdown, /"data-slot": "markdown-math-block"[\s\S]*?overflow-x-auto/);
});

test("Avatar and TaskBall render rounded hexagons with contrast-safe eyes, thickened small eyes, and hexagonal ring track", () => {
	const ui = read("../src/ui.tsx");

	assert.match(ui, /const HEXAGON_FACE_PATH =/);
	assert.match(ui, /<path className="avatar-face" d=\{HEXAGON_FACE_PATH\} \/>/);
	assert.doesNotMatch(ui, /<circle className="avatar-face"/);
	assert.doesNotMatch(ui, /<ellipse\b/);
	assert.match(ui, /function AvatarRing[\s\S]*?d=\{HEXAGON_FACE_PATH\}[\s\S]*?pathLength=\{100\}/);
	assert.doesNotMatch(ui, /avatar-glow-halo/);
	assert.match(ui, /avatarEyeMetrics\(size\)/);
	assert.match(ui, /"--avatar-eyes": eyeColor/);
	assert.match(ui, /function TaskBall[\s\S]*?task-ball-bounce[\s\S]*?<Avatar state=\{working \? "working" : "waiting"\} size=\{size\} color=\{color\} \/>/);

	for (const bg of [...TASK_BALL_COLORS, "#18181b", "#312e81", "#7c3aed", "#ffffff"]) {
		const eye = pickContrastEyeColor(bg);
		assert.ok(contrastRatio(bg, eye) >= 3, `eye ${eye} on ${bg} must have >= 3:1 contrast`);
	}
	assert.equal(pickContrastEyeColor("#86efac"), "#09090b");
	assert.equal(pickContrastEyeColor("#18181b"), "#ffffff");

	const largeEyes = avatarEyeMetrics(48);
	assert.equal(largeEyes.eyeWidth, 9);
	assert.equal(largeEyes.leftEyeX, 33);
	assert.equal(largeEyes.rightEyeX, 58);

	for (const smallSize of [18, 16, 14]) {
		const metrics = avatarEyeMetrics(smallSize);
		const renderedPx = (metrics.eyeWidth * smallSize) / 100;
		assert.ok(renderedPx >= 2, `size ${smallSize} eye width should be >= 2px, got ${renderedPx}px`);
	}

	const avatarSection = /\/\* The Lavender mascot[\s\S]*?\.avatar-badge/.exec(css)?.[0] ?? "";
	assert.ok(avatarSection.length > 0);
	assert.doesNotMatch(avatarSection, /border-radius:\s*50%/);
	assert.doesNotMatch(avatarSection, /clip-path:\s*polygon\(/);
	assert.doesNotMatch(avatarSection, /avatar-glow-halo|filter:\s*blur\(/);
	assert.match(avatarSection, /\.avatar-large \.avatar-ring-track\s*\{[\s\S]*?stroke:/);
	assert.match(avatarSection, /\.avatar-face\s*\{\s*fill:\s*var\(--avatar-color,\s*var\(--foreground\)\);/);
	assert.match(avatarSection, /\.avatar-working \.avatar-ring-orbit\s*\{[\s\S]*?animation:\s*lav-orbit/);
	assert.match(css, /@keyframes lav-orbit\s*\{[\s\S]*?stroke-dashoffset:\s*-100;/);
});
