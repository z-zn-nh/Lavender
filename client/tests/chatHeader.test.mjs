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

const headerBlockMatch = /<header className="([^"]*)">\s*<Badge\b[^>]*variant="secondary"[^>]*className="([^"]*\bchat-header-pill\b[^"]*)"[^>]*>([\s\S]*?)<\/Badge>\s*<\/header>/.exec(app);
assert.ok(headerBlockMatch, "App.tsx must render the chat header with Badge.chat-header-pill");
const [, headerClass, capsuleClass, capsuleInner] = headerBlockMatch;

const headerPtToken = headerClass.split(/\s+/).find(t => /^pt-/.test(t));
const headerPt = headerPtToken ? parseTailwindPx(headerPtToken, "pt") : null;
assert.ok(headerPt !== null, `chat header must declare explicit px/spacing pt-* class: ${headerClass}`);

const badgeBaseMatch = /const badgeVariants = cva\(\s*"([^"]+)"/.exec(badgeTsx);
assert.ok(badgeBaseMatch, "badge.tsx must define badgeVariants base classes");
const badgeBaseTokens = badgeBaseMatch[1].split(/\s+/);

const capsuleTokens = [...badgeBaseTokens, ...capsuleClass.split(/\s+/)];
const stripVariant = (token) => token.replace(/^(?:[a-z0-9\[\]-]+:)*!?/, "");
const capsuleBaseTokens = capsuleTokens.map(stripVariant);

const capsulePyToken = capsuleBaseTokens.findLast(t => /^py-/.test(t));
const capsulePy = capsulePyToken ? parseTailwindPx(capsulePyToken, "py") : null;
assert.ok(capsulePy !== null, `.chat-header-pill must inherit or declare explicit py-* class: ${capsuleClass}`);

const TAILWIND_TEXT_PX = { xs: 12, sm: 14, base: 16 };
const capsuleTextToken = capsuleBaseTokens.findLast(t => /^text-(?:\[[\d.]+px\]|xs|sm|base)$/.test(t));
assert.ok(capsuleTextToken, `.chat-header-pill must have explicit font-size class: ${capsuleClass}`);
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
		assert.ok(px !== null, `unsupported leading-* class on .chat-header-pill: ${token}`);
		maxLineHeightPx = Math.max(maxLineHeightPx, px);
	}
}

const capsuleExplicitHeights = capsuleBaseTokens
	.filter(t => /^(?:min-)?h-/.test(t))
	.map(t => {
		const px = parseTailwindPx(t, "(?:min-)?h");
		assert.ok(px !== null, `unsupported height class on .chat-header-pill: ${t}`);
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

// Check index.css for any .chat-header-pill height/min-height/line-height/wrap overrides (semicolon optional).
for (const rule of css.matchAll(/\.chat-header-pill\s*\{([^}]*)\}/g)) {
	assert.doesNotMatch(rule[1], /flex-wrap:\s*wrap\b/, ".chat-header-pill CSS must stay single-line");
	for (const hMatch of rule[1].matchAll(/(?:min-)?height:\s*([^;}\r\n]+)/g)) {
		capsuleExplicitHeights.push(length(hMatch[1]));
	}
	for (const lhMatch of rule[1].matchAll(/line-height:\s*([^;}\r\n]+)/g)) {
		const raw = lhMatch[1].trim();
		const lhPx = /^\d+(?:\.\d+)?$/.test(raw) ? capsuleFontPx * Number(raw) : length(raw);
		maxLineHeightPx = Math.max(maxLineHeightPx, lhPx);
	}
}
assert.ok(!capsuleBaseTokens.includes("flex-wrap"), ".chat-header-pill must stay single-line without flex-wrap");

const capsuleLineBoxPx = Math.max(maxLineHeightPx, 16) + capsulePy * 2 + borderPx;
const capsuleHeightBound = Math.max(capsuleLineBoxPx, ...capsuleExplicitHeights);
const headerCenterY = headerPt + (headerH - headerPt) / 2;
const PILL = [headerCenterY - capsuleHeightBound / 2, headerCenterY + capsuleHeightBound / 2];

const veilCoverMatch = /<div\s+data-chat-veil=""\s+aria-hidden="true"\s+className="([^"]+)"\s*\/>/.exec(app);
assert.ok(veilCoverMatch, "App.tsx must render the opaque header boundary strip with data-chat-veil");
const veilCoverClasses = veilCoverMatch[1].split(/\s+/);

test("header boundary strip is solid and opaque behind the centered Lavender header pill", () => {
	assert.match(app, /flex h-\[var\(--chat-header-h\)\] items-center justify-center pt-2/);
	assert.doesNotMatch(app, /chat-status-capsule|size=\{44\}/, "old 44px avatar and second-row task capsule are removed");
	assert.ok(!capsuleTokens.includes("flex-wrap"), ".chat-header-pill must stay single-line without flex-wrap");
	assert.match(capsuleInner, /<Avatar\b[^>]*size=\{16\}[^>]*\/>/, ".chat-header-pill renders 16px Avatar");
	assert.match(capsuleInner, /<span[^>]*>Lavender<\/span>/, ".chat-header-pill keeps single-line Lavender label");
	assert.ok(PILL[0] >= headerPt, `pill top (${PILL[0]}px) must sit within pt-2 (${headerPt}px)`);
	assert.ok(PILL[1] <= headerH, `pill bottom (${PILL[1]}px) must sit within --chat-header-h (${headerH}px)`);
	assert.ok(PILL[1] <= contentTop, `pill bottom (${PILL[1]}px) must sit above --chat-content-top (${contentTop}px)`);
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
	// ... the solid header cover in the middle ...
	const veilTag = /data-chat-veil=""[^>]*className="pointer-events-none absolute inset-x-0 top-0 z-40 h-10 bg-background"/;
	assert.match(app, veilTag, "the solid header cover must be z-40, span the chat column and cover --chat-header-h (40px) without border-b");
	// ... and the header content on top.
	assert.match(app, /<header className="pointer-events-none absolute inset-x-0 top-0 z-50 flex h-\[var\(--chat-header-h\)\]/,
		"the header content must be z-50 above the cover");
	assert.match(chat, /createPortal\([\s\S]*?document\.body,/, "selection quote popup portals to document.body outside .conversation");
	const chatWithoutPortal = chat.replace(/createPortal\([\s\S]*?document\.body,\s*\)/, "");
	assert.doesNotMatch(chatWithoutPortal, /\bz-(?:4|5)\d\b/, "no message element may out-rank the header cover");
});
