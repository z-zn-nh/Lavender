import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { CHAT_BG_KEY, CHAT_BG_OPTIONS, applyChatBg, readChatBg } from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

test("readChatBg and applyChatBg gracefully fall back to solid theme background for legacy presets", () => {
	assert.deepEqual(CHAT_BG_OPTIONS.map((o) => o.id), ["none"]);
	assert.equal(readChatBg({ getItem: () => null }), "none");
	for (const legacy of ["photo", "clear", "frosted", "vignette", "grain", "ascii", "none", "unknown"]) {
		assert.equal(
			readChatBg({ getItem: (k) => (k === CHAT_BG_KEY ? legacy : null) }),
			"none",
			`legacy preset "${legacy}" must fall back to "none"`,
		);
	}
	assert.equal(
		readChatBg({
			getItem() {
				throw new Error("storage blocked");
			},
		}),
		"none",
	);
	assert.equal(applyChatBg("none", false), "none");
});

test("chat view uses solid theme background with zero background images while preserving header veil", () => {
	const app = read("../src/App.tsx");
	const settings = read("../src/SettingsDialog.tsx");
	const css = read("../src/index.css");

	assert.doesNotMatch(app, /PhotoBackground|AsciiBackdrop|ChatBackdrop/);
	assert.doesNotMatch(app, /切换聊天背景|data-chat-bg/);
	assert.match(app, /className="conversation[^"]*\bbg-background\b/);
	assert.match(app, /data-chat-veil=""[^\n]*className="pointer-events-none absolute inset-x-0 top-0 z-40 h-10 bg-background"/);
	assert.doesNotMatch(app, /data-chat-veil=""[^\n]*\bborder-b\b/);
	assert.doesNotMatch(css, /\.(?:chat-veil|titlebar-veil)\s*\{/);

	assert.doesNotMatch(settings, /聊天背景图片|聊天背景预设|CHAT_WALLPAPERS|BG_SWATCH/);
	assert.match(settings, /aria-label="外观模式"/);
	assert.match(settings, /aria-label="配色主题"/);

	assert.match(css, /\.conversation\s*\{\s*background:\s*var\(--background\);/);
	assert.doesNotMatch(css, /data-chat-bg|chat-grain-overlay/);

	assert.equal(existsSync(new URL("../src/components/photo-background.tsx", import.meta.url)), false);
	assert.equal(existsSync(new URL("../src/AsciiBackdrop.tsx", import.meta.url)), false);
	assert.equal(existsSync(new URL("../src/assets/dot-src.jpg", import.meta.url)), false);
	assert.equal(existsSync(new URL("../public/wallpapers/lavender-mist.svg", import.meta.url)), false);
	assert.equal(existsSync(new URL("../public/wallpapers/cosmos-horizon.jpg", import.meta.url)), false);
});
