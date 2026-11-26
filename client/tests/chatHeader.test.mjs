import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

// Regression guard for TASK-18e. The chat-top header used a gradient that was
// only opaque down to 55% of its height, so a user bubble scrolled under the
// header was clearly visible behind the avatar and the name. The header and the
// message list also relied on implicit painting order.
//
// These checks are static: they read the real CSS/TSX sources, resolve the
// declared length tokens and the veil gradient, and assert the geometry and the
// stacking contract that the browser layout probe confirmed.

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const css = read("../src/index.css");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");

function declaration(name) {
	const found = new RegExp(`--${name}:\\s*([^;]+);`).exec(css);
	assert.ok(found, `index.css must declare --${name}`);
	return found[1].trim();
}

/** Resolves `12px`, `var(--x)` and `calc(var(--x) + 12px)` against :root. */
function length(expr, seen = []) {
	const value = expr.trim();
	const calc = /^calc\((.*)\)$/.exec(value);
	if (calc) return calc[1].split("+").reduce((sum, part) => sum + length(part, seen), 0);
	const ref = /^var\(--([\w-]+)\)$/.exec(value);
	if (ref) {
		assert.ok(!seen.includes(ref[1]), `cyclic custom property --${ref[1]}`);
		return length(declaration(ref[1]), [...seen, ref[1]]);
	}
	const px = /^(-?[\d.]+)px$/.exec(value);
	assert.ok(px, `unsupported length in index.css: ${value}`);
	return Number(px[1]);
}

/** Splits a comma list at the top level, ignoring commas inside parentheses. */
function splitTop(source) {
	const parts = [];
	let depth = 0;
	let current = "";
	for (const char of source) {
		if (char === "(") depth += 1;
		if (char === ")") depth -= 1;
		if (char === "," && depth === 0) { parts.push(current); current = ""; continue; }
		current += char;
	}
	parts.push(current);
	return parts.map(part => part.trim());
}

const headerH = length(declaration("chat-header-h"));
const fadeH = length(declaration("chat-fade-h"));
const contentTop = length(declaration("chat-content-top"));

// Geometry of the header content, measured in the real window (Edge/WebView2 at
// the window size of the TASK-18e screenshot): avatar 12..84, "Lavender" 88..
// 105.5, status line 107.5..123.5.
const AVATAR = [12, 84];
const NAME = [88, 105.5];
// The status line's line box ends at ~123.5px, i.e. a few px past the 120px
// header box; only that descender band sits inside the fade.
const STATUS_BOTTOM = 123.5;

const veilSource = /const chatVeil = "([^"]+)";/.exec(app);
assert.ok(veilSource, "App.tsx must define the chatVeil gradient");
const veil = veilSource[1];

const body = veil.replace(/^linear-gradient\(/, "").replace(/\)$/, "");
const [direction, ...stops] = splitTop(body);

const veilStops = stops.map(stop => {
	// Stops use theme-aware CSS variables (`var(--veil-solid)` -> opaque,
	// `var(--veil-transparent)` -> transparent) across dark and light themes.
	const match = /^(var\(--veil-(?:solid|transparent)\)|#0b0b0e|rgba\(11,\s*11,\s*14,\s*0\))\s+(.+)$/.exec(stop);
	assert.ok(match, `unsupported veil stop: ${stop}`);
	const opaque = match[1] === "var(--veil-solid)" || match[1] === "#0b0b0e";
	return { alpha: opaque ? 1 : 0, at: length(match[2]) };
});

function veilAlpha(y) {
	if (y <= veilStops[0].at) return veilStops[0].alpha;
	for (let i = 1; i < veilStops.length; i += 1) {
		const from = veilStops[i - 1];
		const to = veilStops[i];
		if (y <= to.at) {
			const t = (y - from.at) / (to.at - from.at);
			return from.alpha + (to.alpha - from.alpha) * t;
		}
	}
	return veilStops[veilStops.length - 1].alpha;
}

test("veil is opaque black behind the whole avatar and name", () => {
	assert.match(direction, /^to bottom$/, "the veil must fade downward");
	assert.equal(veilStops[0].at, 0, "the veil must start at the top of the header");
	// Opaque for at least the full header band: nothing may show through.
	for (let y = 0; y <= headerH; y += 1) {
		assert.equal(veilAlpha(y), 1, `veil must be opaque at y=${y}`);
	}
	for (const y of [...AVATAR, ...NAME]) {
		assert.equal(veilAlpha(y), 1, `veil must be opaque behind the header content at y=${y}`);
	}
	// The status line's line box overflows the 120px header box by a few px; that
	// sliver may sit at the very top of the fade, but must stay imperceptible.
	assert.ok(veilAlpha(STATUS_BOTTOM) >= 0.85, `status band must stay near-opaque (got ${veilAlpha(STATUS_BOTTOM)})`);
});

test("veil fades out below the header, before the first message", () => {
	assert.ok(fadeH > 0, "--chat-fade-h must create a fade band");
	assert.equal(contentTop, headerH + fadeH, "--chat-content-top must be header + fade tail");
	// There is a real ramp between the opaque header and the transparent tail.
	assert.ok(veilAlpha(headerH + fadeH / 2) > 0 && veilAlpha(headerH + fadeH / 2) < 1,
		"the veil must be partially transparent inside the fade band");
	assert.equal(veilAlpha(headerH), 1, "the fade must not start inside the header band");
	assert.equal(veilAlpha(contentTop), 0, "the veil must be fully transparent where the list starts");
	assert.ok(veilStops[veilStops.length - 1].at >= contentTop,
		"the fade must not finish above the top of the message list");
});

test("message list padding puts the first message below the 120px header", () => {
	assert.equal(headerH, 120, "the fixed header band is 120px");
	assert.ok(contentTop >= headerH, `first message top (${contentTop}) must not sit inside the header (${headerH})`);
	// The padding must be the shared token on the scrollable content, and the
	// stale header-height padding must be gone.
	assert.match(chat, /min-h-full[^"]*pt-\[var\(--chat-content-top\)\]/, "Chat must pad the scroll content with --chat-content-top");
	assert.doesNotMatch(chat, /pt-\[var\(--chat-header-h\)\]/, "Chat must not pad by the header height alone");
	assert.match(chat, /chat-log[^"]*overflow-y-auto/, "the padding must live inside the real scroll container");
});

test("header is a stacking layer above the message layer", () => {
	// The chat column is isolated, so the header z-index stays scoped to it.
	assert.match(app, /className="conversation[^"]*\bisolate\b/, "the chat column must isolate its stacking context");
	// Message list is pinned to the bottom of that context ...
	assert.match(chat, /className="relative z-0[^"]*min-w-0[^"]*flex min-h-0 flex-1 flex-col"/, "the message layer must be z-0");
	// ... the veil in the middle ...
	const veilTag = new RegExp(`className="pointer-events-none absolute inset-x-0 top-0 z-40 h-\\[var\\(--chat-content-top\\)\\]"`);
	assert.match(app, veilTag, "the veil must be z-40, span the chat column and cover header + fade band");
	assert.match(app, /style=\{\{ background: chatVeil \}\}/, "the veil must carry the gradient");
	// ... and the header content on top.
	assert.match(app, /<header className="pointer-events-none absolute inset-x-0 top-0 z-50 flex h-\[var\(--chat-header-h\)\]/,
		"the header content must be z-50 above the veil");
	assert.match(chat, /createPortal\([\s\S]*?document\.body,/, "selection quote popup portals to document.body outside .conversation");
	const chatWithoutPortal = chat.replace(/createPortal\([\s\S]*?document\.body,\s*\)/, "");
	assert.doesNotMatch(chatWithoutPortal, /\bz-(?:4|5)\d\b/, "no message element may out-rank the veil");
});
