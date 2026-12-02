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

function parseTailwindPx(token, prefix) {
	const match = new RegExp(`^${prefix}-(?:\\[(\\d+(?:\\.\\d+)?)px\\]|(\\d+(?:\\.\\d+)?))$`).exec(token);
	if (!match) return null;
	return match[1] !== undefined ? Number(match[1]) : Number(match[2]) * 4;
}

const headerBlockMatch = /<header className="([^"]*)">\s*(?:\{\/\*[\s\S]*?\*\/\}\s*)?<div className="([^"]*)"[^>]*\/>\s*<Badge\b[^>]*className="([^"]*\bchat-status-capsule\b[^"]*)"[^>]*>([\s\S]*?)<\/Badge>\s*<\/header>/.exec(app);
assert.ok(headerBlockMatch, "App.tsx must render the chat header with avatar spacer and Badge.chat-status-capsule");
const [, headerClass, avatarSpacerClass, capsuleClass, capsuleInner] = headerBlockMatch;

const headerPtToken = headerClass.split(/\s+/).find(t => /^pt-/.test(t));
const headerPt = headerPtToken ? parseTailwindPx(headerPtToken, "pt") : null;
assert.ok(headerPt !== null, `chat header must declare explicit px/spacing pt-* class: ${headerClass}`);

const avatarHToken = avatarSpacerClass.split(/\s+/).find(t => /^h-/.test(t));
const avatarH = avatarHToken ? parseTailwindPx(avatarHToken, "h") : null;
assert.ok(avatarH !== null, `avatar spacer must declare explicit px/spacing h-* class: ${avatarSpacerClass}`);

const badgeBaseMatch = /const badgeVariants = cva\(\s*"([^"]+)"/.exec(badgeTsx);
assert.ok(badgeBaseMatch, "badge.tsx must define badgeVariants base classes");
const badgeBaseTokens = badgeBaseMatch[1].split(/\s+/);

const capsuleTokens = [...badgeBaseTokens, ...capsuleClass.split(/\s+/)];
const stripVariant = (token) => token.replace(/^(?:[a-z0-9\[\]-]+:)*!?/, "");
const capsuleBaseTokens = capsuleTokens.map(stripVariant);
const capsuleMtToken = capsuleBaseTokens.findLast(t => /^mt-/.test(t));
const capsuleMt = capsuleMtToken ? parseTailwindPx(capsuleMtToken, "mt") : null;
assert.ok(capsuleMt !== null, `.chat-status-capsule must declare explicit mt-* class: ${capsuleClass}`);

const capsulePyToken = capsuleBaseTokens.findLast(t => /^py-/.test(t));
const capsulePy = capsulePyToken ? parseTailwindPx(capsulePyToken, "py") : null;
assert.ok(capsulePy !== null, `.chat-status-capsule must inherit or declare explicit py-* class: ${capsuleClass}`);

const TAILWIND_TEXT_PX = { xs: 12, sm: 14, base: 16 };
const capsuleTextToken = capsuleBaseTokens.findLast(t => /^text-(?:\[[\d.]+px\]|xs|sm|base)$/.test(t));
assert.ok(capsuleTextToken, `.chat-status-capsule must have explicit font-size class: ${capsuleClass}`);
const capsuleFontPx = /^text-\[([\d.]+)px\]$/.test(capsuleTextToken)
	? Number(/^text-\[([\d.]+)px\]$/.exec(capsuleTextToken)[1])
	: TAILWIND_TEXT_PX[/^text-(xs|sm|base)$/.exec(capsuleTextToken)[1]];

const LEADING_RATIO = { none: 1, tight: 1.25, snug: 1.375, normal: 1.5, relaxed: 1.625, loose: 2 };
let maxLineHeightPx = capsuleFontPx * 1.6;
for (const token of capsuleBaseTokens) {
	const lead = /^leading-(.+)$/.exec(token);
	if (!lead) continue;
	if (lead[1] in LEADING_RATIO) {
		maxLineHeightPx = Math.max(maxLineHeightPx, capsuleFontPx * LEADING_RATIO[lead[1]]);
	} else {
		const px = parseTailwindPx(token, "leading");
		assert.ok(px !== null, `unsupported leading-* class on .chat-status-capsule: ${token}`);
		maxLineHeightPx = Math.max(maxLineHeightPx, px);
	}
}

const capsuleExplicitHeights = capsuleBaseTokens
	.filter(t => /^(?:min-)?h-/.test(t))
	.map(t => {
		const px = parseTailwindPx(t, "(?:min-)?h");
		assert.ok(px !== null, `unsupported height class on .chat-status-capsule: ${t}`);
		return px;
	});

const buttonXsMatch = /\bxs:\s*"([^"]+)"/.exec(buttonTsx);
assert.ok(buttonXsMatch, "button.tsx must define xs size");
const buttonXsHeightToken = buttonXsMatch[1].split(/\s+/).find(t => /^h-/.test(t));
const buttonXsHeight = buttonXsHeightToken ? parseTailwindPx(buttonXsHeightToken, "h") : null;
assert.ok(buttonXsHeight !== null, "button.tsx xs size must define height");
const borderPx = capsuleBaseTokens.includes("border") ? 2 : 0;
if (/<Button\b[^>]*size="xs"/.test(capsuleInner)) {
	capsuleExplicitHeights.push(buttonXsHeight + capsulePy * 2 + borderPx);
}

// Check index.css for any .chat-status-capsule height/min-height/line-height/wrap overrides (semicolon optional).
for (const rule of css.matchAll(/\.chat-status-capsule\s*\{([^}]*)\}/g)) {
	assert.doesNotMatch(rule[1], /flex-wrap:\s*wrap\b/, ".chat-status-capsule CSS must stay single-line");
	for (const hMatch of rule[1].matchAll(/(?:min-)?height:\s*([^;}\r\n]+)/g)) {
		capsuleExplicitHeights.push(length(hMatch[1]));
	}
	for (const lhMatch of rule[1].matchAll(/line-height:\s*([^;}\r\n]+)/g)) {
		const raw = lhMatch[1].trim();
		const lhPx = /^\d+(?:\.\d+)?$/.test(raw) ? capsuleFontPx * Number(raw) : length(raw);
		maxLineHeightPx = Math.max(maxLineHeightPx, lhPx);
	}
}
assert.ok(!capsuleBaseTokens.includes("flex-wrap"), ".chat-status-capsule must stay single-line without flex-wrap");

const capsuleLineBoxPx = maxLineHeightPx + capsulePy * 2 + borderPx;
const capsuleHeightBound = Math.max(capsuleLineBoxPx, ...capsuleExplicitHeights);
const AVATAR = [headerPt, headerPt + avatarH];
const capsuleTop = headerPt + avatarH + capsuleMt;
const CAPSULE = [capsuleTop, capsuleTop + capsuleHeightBound];

const veilSource = /\.chat-veil\s*\{[^}]*background:\s*([^;]+);/.exec(css);
assert.ok(veilSource, "index.css must define .chat-veil background gradient");
const veil = veilSource[1].trim();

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
			const t = (y - from.at) / (to.alpha === from.alpha ? Math.max(1, to.at - from.at) : (to.at - from.at));
			return from.alpha + (to.alpha - from.alpha) * t;
		}
	}
	return veilStops[veilStops.length - 1].alpha;
}

test("veil is opaque black behind the whole avatar and name", () => {
	assert.match(direction, /^to bottom$/, "the veil must fade downward");
	assert.equal(veilStops[0].at, 0, "the veil must start at the top of the header");
	assert.match(app, /flex h-\[var\(--chat-header-h\)\] flex-col items-center pt-\[14px\]/);
	assert.match(app, /<div className="h-\[44px\] w-\[44px\] shrink-0"/);
	assert.ok(!capsuleTokens.includes("flex-wrap"), ".chat-status-capsule must stay single-line without flex-wrap");
	const goalButtons = [...capsuleInner.matchAll(/<Button\b[\s\S]*?<\/Button>/g)]
		.map(m => m[0])
		.filter(btn => /\.task\.goal\b/.test(btn));
	assert.equal(goalButtons.length, 2, ".chat-status-capsule must truncate both foreground and background task goals");
	for (const btn of goalButtons) {
		const cls = /className="([^"]*)"/.exec(btn)?.[1] ?? "";
		assert.match(cls, /\bmin-w-0\b/);
		assert.match(btn, /\btruncate\b/);
	}
	assert.ok(CAPSULE[1] <= headerH, `capsule bottom (${CAPSULE[1]}px) must sit within --chat-header-h (${headerH}px)`);
	assert.ok(CAPSULE[1] <= contentTop, `capsule bottom (${CAPSULE[1]}px) must sit above --chat-content-top (${contentTop}px)`);
	// Opaque for at least the full header band: nothing may show through.
	for (let y = 0; y <= headerH; y += 1) {
		assert.equal(veilAlpha(y), 1, `veil must be opaque at y=${y}`);
	}
	for (const y of [...AVATAR, ...CAPSULE]) {
		assert.equal(veilAlpha(y), 1, `veil must be opaque behind the header content at y=${y}`);
	}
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

test("message list padding puts the first message below the 102px header", () => {
	assert.equal(headerH, 102, "the fixed header band is 102px");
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
	const veilTag = /className="chat-veil pointer-events-none absolute inset-x-0 top-0 z-40 h-\[var\(--chat-content-top\)\]"/;
	assert.match(app, veilTag, "the veil must be z-40, span the chat column and cover header + fade band");
	assert.match(css, /\.chat-veil\s*\{[^}]*background:\s*linear-gradient\(/, "the veil must carry the gradient");
	// ... and the header content on top.
	assert.match(app, /<header className="pointer-events-none absolute inset-x-0 top-0 z-50 flex h-\[var\(--chat-header-h\)\]/,
		"the header content must be z-50 above the veil");
	assert.match(chat, /createPortal\([\s\S]*?document\.body,/, "selection quote popup portals to document.body outside .conversation");
	const chatWithoutPortal = chat.replace(/createPortal\([\s\S]*?document\.body,\s*\)/, "");
	assert.doesNotMatch(chatWithoutPortal, /\bz-(?:4|5)\d\b/, "no message element may out-rank the veil");
});
