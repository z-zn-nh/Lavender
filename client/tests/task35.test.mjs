import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const css = read("../src/index.css");
const pageView = read("../src/PageView.tsx");
const rightPanel = read("../src/RightPanel.tsx");
const sidebar = read("../src/Sidebar.tsx");
const taskBallMenu = read("../src/TaskBallMenu.tsx");
const taskDetail = read("../src/TaskDetail.tsx");

const badgeTsx = read("../src/components/ui/badge.tsx");
const buttonTsx = read("../src/components/ui/button.tsx");

test("single-row grid layout and main row-start-1 pin content to top edge without collapsed-rail (TASK-35 #1 & #6)", () => {
	assert.match(css, /\.app\s*\{[^}]*grid-template-rows:\s*minmax\(0,\s*1fr\);/);
	assert.match(css, /\.app\.sidebar-collapsed\s*\{\s*grid-template-columns:\s*0\s+minmax\(0,\s*1fr\);\s*\}/);
	assert.match(css, /@media \(max-width:\s*760px\)\s*\{\s*\.app\s*\{\s*grid-template-columns:\s*0\s+minmax\(0,\s*1fr\);\s*\}/);
	assert.match(app, /<main className="relative col-start-2 row-start-1 min-h-0 min-w-0 overflow-x-clip">/);
	assert.match(sidebar, /<aside id="sidebar" className="sidebar col-start-1 row-start-1 min-w-0 overflow-hidden"/);

	for (const src of [app, css, sidebar, rightPanel]) {
		assert.doesNotMatch(src, /collapsed-rail|--rail-w/, "TASK-34 vertical collapsed-rail and --rail-w must be removed");
	}
});

test("no border-r or border-l divider classes remain across layout and page components (TASK-35 #4 & #6)", () => {
	for (const [name, src] of [
		["App.tsx", app],
		["Sidebar.tsx", sidebar],
		["Chat.tsx", chat],
		["TaskDetail.tsx", taskDetail],
		["PageView.tsx", pageView],
		["TaskBallMenu.tsx", taskBallMenu],
	]) {
		assert.doesNotMatch(src, /\bborder-[rl](?:-\[[^\]]+\]|\b)/, `${name} must not render border-r or border-l dividers`);
	}
	// Existing RightPanel only adds a left divider for split views, never floating Task progress.
	assert.match(rightPanel, /\$\{!isTask \? "border-l border-border bg-background\/95" : ""\}/);
	const existingPanel = rightPanel.slice(rightPanel.indexOf("export default function RightPanel")).replace(/\$\{!isTask \? "border-l border-border bg-background\/95" : ""\}/, "");
	assert.doesNotMatch(existingPanel, /\bborder-[rl](?:-\[[^\]]+\]|\b)/, "existing RightPanel only adds the split divider");
	// Thread context intentionally has its own split divider.
	assert.match(rightPanel, /ThreadContextContent[\s\S]*?border-l border-border/);
});

test("collapsed top-left icons align on titlebar row and persistent bottom-left Settings clears chat without Connectors (TASK-35 #1 & #2)", () => {
	// Persistent collapse toggle sits at left-3 top-2; collapsed main top bar offsets by pl-12 and pt-2.
	assert.match(app, /sidebar-toggle absolute left-3 top-2/);
	assert.match(app, /className=\{`pointer-events-none absolute inset-x-0 top-0 z-\[60\] flex h-10 items-center gap-2 pt-2(?:\s+pr-\[var\(--titlebar-right-reserve\)\])?(?:\s+transition-\[padding\] duration-200 ease-out)? \$\{collapsed \? "pl-12" : "pl-3"\}`\}/);
	// Persistent bottom-left Settings sits at bottom-2 left-3 without Connectors or vertical rail.
	assert.match(app, /<(?:button|Button) type="button"(?:\s+variant="outline"\s+size="icon-sm")? onClick=\{\(\) => setSettings\("settings"\)\} aria-label="设置"\s+className="sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.doesNotMatch(app, /collapsed && <div[^>]*bottom-2 left-3[\s\S]*?aria-label="连接器"/);
	// Minimal non-grid CSS padding clears bottom-left Settings button on narrow columns.
	assert.match(css, /\.app\.sidebar-collapsed \.chat-log,\s*\.app\.sidebar-collapsed \.chat-log \+ div\s*\{[^}]*padding-left:\s*clamp\(0px,\s*calc\(920px - 100%\),\s*48px\);/);
});

test("unified Task status capsule stays inside --chat-header-h and never overlaps chat bubbles (TASK-35 #5 / Round 3)", () => {
	const declaration = (name) => {
		const found = new RegExp(`--${name}:\\s*([^;]+);`).exec(css);
		assert.ok(found, `index.css must declare --${name}`);
		return found[1].trim();
	};
	const length = (expr, seen = []) => {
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
	};
	const parseTailwindPx = (token, prefix) => {
		const m = new RegExp(`^${prefix}-(?:\\[(\\d+(?:\\.\\d+)?)px\\]|(\\d+(?:\\.\\d+)?))$`).exec(token);
		if (!m) return null;
		return m[1] !== undefined ? Number(m[1]) : Number(m[2]) * 4;
	};

	const headerH = length(declaration("chat-header-h"));
	const fadeH = length(declaration("chat-fade-h"));
	const contentTop = length(declaration("chat-content-top"));
	assert.equal(contentTop, headerH + fadeH, "--chat-content-top in index.css must equal --chat-header-h + --chat-fade-h");
	assert.ok(fadeH > 0 && contentTop > headerH, `message list start (${contentTop}px) must sit below ${headerH}px header`);

	const headerBlockMatch = /<header className="([^"]*h-\[var\(--chat-header-h\)\][^"]*)">\s*(?:\{\/\*[\s\S]*?\*\/\}\s*)?<div className="([^"]*)"[^>]*\/>\s*<Badge\b[^>]*className="([^"]*\bchat-status-capsule\b[^"]*)"[^>]*>([\s\S]*?)<\/Badge>\s*<\/header>/.exec(app);
	assert.ok(headerBlockMatch, "App.tsx must render chat header with avatar spacer and Badge.chat-status-capsule");
	const [, headerClass, avatarSpacerClass, capsuleClass, capsuleInner] = headerBlockMatch;
	assert.match(capsuleInner, /foregroundTask\.task\.goal/);

	const badgeBaseMatch = /const badgeVariants = cva\(\s*"([^"]+)"/.exec(badgeTsx);
	assert.ok(badgeBaseMatch, "badge.tsx must define badgeVariants base classes");
	const headerPt = parseTailwindPx(headerClass.split(/\s+/).find(t => /^pt-/.test(t)) ?? "", "pt");
	const avatarH = parseTailwindPx(avatarSpacerClass.split(/\s+/).find(t => /^h-/.test(t)) ?? "", "h");
	const capsuleTokens = [...badgeBaseMatch[1].split(/\s+/), ...capsuleClass.split(/\s+/)];
	const stripVariant = (token) => token.replace(/^(?:[a-z0-9\[\]-]+:)*!?/, "");
	const capsuleBaseTokens = capsuleTokens.map(stripVariant);
	const capsuleMt = parseTailwindPx(capsuleBaseTokens.findLast(t => /^mt-/.test(t)) ?? "", "mt");
	const capsulePy = parseTailwindPx(capsuleBaseTokens.findLast(t => /^py-/.test(t)) ?? "", "py");
	const TAILWIND_TEXT_PX = { xs: 12, sm: 14, base: 16 };
	const capsuleFontToken = capsuleBaseTokens.findLast(t => /^text-(?:\[[\d.]+px\]|xs|sm|base)$/.test(t)) ?? "";
	assert.ok(headerPt !== null && avatarH !== null && capsuleMt !== null && capsulePy !== null && capsuleFontToken !== "");

	const capsuleFontPx = /^text-\[([\d.]+)px\]$/.test(capsuleFontToken)
		? Number(/^text-\[([\d.]+)px\]$/.exec(capsuleFontToken)[1])
		: TAILWIND_TEXT_PX[/^text-(xs|sm|base)$/.exec(capsuleFontToken)[1]];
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
	const buttonXsHeight = parseTailwindPx(buttonXsMatch[1].split(/\s+/).find(t => /^h-/.test(t)) ?? "", "h");
	assert.ok(buttonXsHeight !== null);
	const borderPx = capsuleBaseTokens.includes("border") ? 2 : 0;
	if (/<Button\b[^>]*size="xs"/.test(capsuleInner)) {
		capsuleExplicitHeights.push(buttonXsHeight + capsulePy * 2 + borderPx);
	}
	for (const rule of css.matchAll(/\.chat-status-capsule\s*\{([^}]*)\}/g)) {
		assert.doesNotMatch(rule[1], /flex-wrap:\s*wrap\b/);
		for (const hMatch of rule[1].matchAll(/(?:min-)?height:\s*([^;}\r\n]+)/g)) {
			capsuleExplicitHeights.push(length(hMatch[1]));
		}
		for (const lhMatch of rule[1].matchAll(/line-height:\s*([^;}\r\n]+)/g)) {
			const raw = lhMatch[1].trim();
			const lhPx = /^\d+(?:\.\d+)?$/.test(raw) ? capsuleFontPx * Number(raw) : length(raw);
			maxLineHeightPx = Math.max(maxLineHeightPx, lhPx);
		}
	}
	assert.ok(!capsuleBaseTokens.includes("flex-wrap"), ".chat-status-capsule must stay single-line");
	assert.match(capsuleInner, /\bmin-w-0\b[^\n]*[\s\S]*?\btruncate\b/);

	const capsuleLineBoxPx = maxLineHeightPx + capsulePy * 2 + borderPx;
	const capsuleBottom = headerPt + avatarH + capsuleMt + Math.max(capsuleLineBoxPx, ...capsuleExplicitHeights);
	assert.ok(capsuleBottom <= headerH, `capsule bottom (${capsuleBottom}px) must fit within --chat-header-h (${headerH}px)`);
	assert.ok(capsuleBottom <= contentTop, `capsule bottom (${capsuleBottom}px) must sit above --chat-content-top (${contentTop}px)`);
	assert.match(app, /data\.coreUnresponsive \? "top-\[calc\(var\(--chat-header-h\)\+2rem\)\]" : "top-\[var\(--chat-header-h\)\]"/);
});
