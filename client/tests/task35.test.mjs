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
	]) {
		assert.doesNotMatch(src, /\bborder-[rl](?:-\[[^\]]+\]|\b)/, `${name} must not render border-r or border-l dividers`);
	}
	// Existing RightPanel only adds a left divider for split views, never floating Task progress.
	assert.match(rightPanel, /\$\{!isTask \? "border-l border-border bg-background" : ""\}/);
	const existingPanel = rightPanel.slice(rightPanel.indexOf("export default function RightPanel")).replace(/\$\{!isTask \? "border-l border-border bg-background" : ""\}/, "");
	assert.doesNotMatch(existingPanel, /\bborder-[rl](?:-\[[^\]]+\]|\b)/, "existing RightPanel only adds the split divider");
	// Thread context intentionally has its own split divider.
	assert.match(rightPanel, /ThreadContextContent[\s\S]*?border-l border-border/);
});

test("collapsed top-left icons align on titlebar row and persistent bottom-left Settings clears chat without Connectors (TASK-35 #1 & #2)", () => {
	// Persistent collapse toggle sits at left-3 top-2; collapsed main top bar offsets by pl-12 and pt-2.
	assert.match(app, /sidebar-toggle absolute left-3 top-2/);
	assert.match(app, /className=\{`pointer-events-none absolute inset-x-0 top-0 z-\[60\] flex h-10 items-center gap-2 pt-2 \$\{topBarRightReserveClass\} transition-\[padding\] duration-200 ease-out \$\{collapsed \? "pl-12" : "pl-3"\}`\}/);
	// Persistent bottom-left Settings sits at bottom-2 left-3 without Connectors or vertical rail.
	assert.match(app, /<(?:button|Button) type="button"(?:\s+variant="outline"\s+size="icon-sm")? onClick=\{\(\) => setSettings\("settings"\)\} aria-label="设置"\s+className="sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
	assert.doesNotMatch(app, /collapsed && <div[^>]*bottom-2 left-3[\s\S]*?aria-label="连接器"/);
	// Minimal non-grid CSS padding clears bottom-left Settings button on narrow columns.
	assert.match(css, /\.app\.sidebar-collapsed \.chat-log,\s*\.app\.sidebar-collapsed \.chat-log \+ div\s*\{[^}]*padding-left:\s*clamp\(0px,\s*calc\(920px - 100%\),\s*48px\);/);
});

test("centered floating Lavender pill stays inside --chat-header-h and never overlaps chat bubbles (TASK-35 #5 / Round 3)", () => {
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

	assert.doesNotMatch(app, /chat-header-pill|chat-status-capsule|size=\{44\}/, "floating center pill and legacy status capsule stay removed");
	assert.match(app, /data-chat-veil=""/);
	assert.match(app, /data\.coreUnresponsive \? "top-\[calc\(var\(--chat-header-h\)\+2rem\)\]" : "top-\[var\(--chat-header-h\)\]"/);
});
