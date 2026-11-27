import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const chat = read("../src/Chat.tsx");
const cards = read("../src/components/chat/ChatAttachmentCards.tsx");

test("ScatteredPhotoStack renders 2-4 angled vertical cards, +N badge for >4, and zero title hints", () => {
	assert.match(cards, /export function ScatteredPhotoStack/);
	assert.match(cards, /data-slot="scattered-photo-stack"/);
	assert.match(cards, /const visibleImages = images\.slice\(0, 4\)/);
	assert.match(cards, /const extraCount = images\.length > 4 \? images\.length - 4 : 0/);
	assert.match(cards, /h-\[148px\] w-\[104px\][\s\S]*?rounded-\[20px\][\s\S]*?sm:h-\[170px\] sm:w-\[120px\]/);
	assert.match(cards, /-ml-9 sm:-ml-10/);
	assert.match(cards, /-ml-10 sm:-ml-12/);
	assert.match(cards, /-ml-12 sm:-ml-14/);
	assert.match(cards, /\+\{extraCount\}/);
	const photoStackSection = /export function ScatteredPhotoStack[\s\S]*?(?=\nexport function |\nfunction |$)/.exec(cards)?.[0] ?? "";
	assert.ok(photoStackSection.length > 0);
	assert.doesNotMatch(photoStackSection, /\stitle=/);
});

test("ImagePreviewDialog supports multi-image navigation, keyboard arrows, and thumbnail strip", () => {
	assert.match(cards, /export function ImagePreviewDialog/);
	assert.match(cards, /event\.key === "ArrowLeft"/);
	assert.match(cards, /event\.key === "ArrowRight"/);
	assert.match(cards, /aria-label="上一张"/);
	assert.match(cards, /aria-label="下一张"/);
	assert.match(cards, /data-slot="image-preview-thumbnails"/);
});

test("Chat.tsx renders HarkQuoteClone and higher-contrast thicker HarkQuoteHook outside reply bubble", () => {
	assert.match(chat, /function HarkQuoteClone/);
	assert.match(chat, /data-slot="hark-quote-clone"/);
	assert.match(chat, /opacity-50 transition-opacity duration-150 hover:opacity-75/);
	assert.match(chat, /leading-\[1\.5\][\s\S]*?max-h-\[6lh\][\s\S]*?linear-gradient\(to bottom, black 0%, black 66%, transparent 100%\)/);
	assert.match(chat, /getAttachmentQuoteLabel/);
	assert.match(chat, /quote\.targetRole === "user"\s*\?\s*"bg-bubble-user text-foreground"\s*:\s*"bg-bubble-agent text-foreground"/);
	assert.match(chat, /function HarkQuoteHook/);
	assert.match(chat, /data-slot="hark-quote-hook"[\s\S]*?text-foreground\/45[\s\S]*?strokeWidth=\{2\}/);
	assert.match(chat, /data-slot="hark-quote-group"[\s\S]*?<HarkQuoteClone[\s\S]*?<HarkQuoteHook/);
	assert.doesNotMatch(chat, /function QuoteBlock/);
	assert.match(chat, /hasScatteredPhotos = imageAttachments\.length >= 2/);
	assert.match(chat, /<ScatteredPhotoStack[\s\S]*?<Bubble/);
	assert.match(chat, /data-slot="quote-preview-bar"[\s\S]*?opacity-80[\s\S]*?handleJumpToMessage/);
	assert.doesNotMatch(chat, /<(?:button|span|textarea)\b[^>]*\stitle=/);
	const chatWithoutPortal = chat.replace(/createPortal\([\s\S]*?document\.body,\s*\)/, "");
	assert.doesNotMatch(chatWithoutPortal, /\bz-(?:4|5)\d\b/);
});
