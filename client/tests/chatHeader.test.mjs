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

const badgeTsx = read("../src/components/ui/badge.tsx");
const buttonTsx = read("../src/components/ui/button.tsx");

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

const veilCoverMatch = /<div\s+data-chat-veil=""\s+aria-hidden="true"\s+className="([^"]+)"\s*\/>/.exec(app);
assert.ok(veilCoverMatch, "App.tsx must render the opaque header boundary strip with data-chat-veil");
const veilCoverClasses = veilCoverMatch[1].split(/\s+/);

test("header boundary strip is solid and opaque without floating Lavender pill or theme button (Pine #9)", () => {
	assert.doesNotMatch(app, /chat-header-pill/, "floating center Lavender header pill removed to match Pine");
	assert.doesNotMatch(app, /chat-status-capsule|size=\{44\}/, "old 44px avatar and second-row task capsule are removed");
	assert.doesNotMatch(app, /纯白|纯黑/, "top-right theme pill removed from main chat bar");
	assert.ok(veilCoverClasses.includes("bg-background"), "header cover must use opaque solid bg-background");
	assert.ok(!veilCoverClasses.includes("border-b") && !veilCoverClasses.includes("border-border"),
		"header cover must not add a border-b divider line");
	assert.ok(veilCoverClasses.includes("h-10"), "header cover height must match 40px (--chat-header-h)");
	assert.doesNotMatch(css, /\.(?:chat-veil|titlebar-veil)\s*\{[^}]*linear-gradient\(/,
		"decorative header linear-gradient veils must stay removed from index.css");
});

test("solid header boundary avoids gradient veil fade tokens while keeping content clearance", () => {
	assert.ok(fadeH > 0, "--chat-fade-h must create vertical clearance above the first message");
	assert.equal(contentTop, headerH + fadeH, "--chat-content-top must be header + fade clearance");
	assert.doesNotMatch(css, /--veil-(?:solid|transparent)/, "gradient veil stops must remain removed");
	assert.doesNotMatch(app, /className="[^"]*\b(?:chat-veil|titlebar-veil)\b/, "decorative veil classes must remain removed from App.tsx");
});

test("message list padding puts the first message below the 40px header", () => {
	assert.equal(headerH, 40, "the fixed header band aligns with --titlebar-h (40px)");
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
	// ... and the solid header cover sits cleanly at z-40 above the z-0 message layer (no floating Lavender pill header).
	const veilTag = /data-chat-veil=""[^>]*className="pointer-events-none absolute inset-x-0 top-0 z-40 h-10 bg-background"/;
	assert.match(app, veilTag, "the solid header cover must be z-40, span the chat column and cover --chat-header-h (40px) without border-b");
	assert.match(chat, /createPortal\([\s\S]*?document\.body,/, "selection quote popup portals to document.body outside .conversation");
	const chatWithoutPortal = chat.replace(/createPortal\([\s\S]*?document\.body,\s*\)/, "");
	assert.doesNotMatch(chatWithoutPortal, /\bz-(?:4|5)\d\b/, "no message element may out-rank the header cover");
});
