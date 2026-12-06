import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import { registerHooks } from "node:module";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { JSDOM } from "jsdom";
import ts from "typescript";
import { DEFAULT_THEME_META_COLORS, DEFAULT_THEME_PREVIEW } from "../src/lotionThemesData.ts";
import { deriveThemeCssVars, findLotionTheme } from "../src/lotionThemes.ts";

const read = (rel) => fs.readFileSync(new URL(rel, import.meta.url), "utf8");
const srcRoot = new URL("../src/", import.meta.url);
const srcHref = srcRoot.href;

function resolveTsTarget(basePath) {
	for (const candidate of [basePath, `${basePath}.tsx`, `${basePath}.ts`, `${basePath}/index.tsx`, `${basePath}/index.ts`]) {
		if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
			return pathToFileURL(candidate).href;
		}
	}
	return null;
}

const hooks = registerHooks({
	resolve(specifier, context, nextResolve) {
		if (specifier.startsWith("@/")) {
			const target = resolveTsTarget(fileURLToPath(new URL(specifier.slice(2), srcRoot)));
			if (target) return nextResolve(target, context);
		}
		if (context.parentURL?.startsWith(srcHref) && /^\.\.?\//.test(specifier) && !/\.[^/]+$/.test(specifier)) {
			const baseUrl = new URL(specifier, context.parentURL);
			const target = resolveTsTarget(fileURLToPath(baseUrl));
			if (target) return nextResolve(target, context);
		}
		return nextResolve(specifier, context);
	},
	load(url, context, nextLoad) {
		if (url.endsWith(".css")) {
			return { format: "module", source: "export default {};", shortCircuit: true };
		}
		if (url.startsWith(srcHref) && (url.endsWith(".tsx") || url.endsWith(".ts"))) {
			const source = fs.readFileSync(fileURLToPath(url), "utf8");
			const transpiled = ts.transpileModule(source, {
				fileName: fileURLToPath(url),
				compilerOptions: {
					target: ts.ScriptTarget.ES2022,
					module: ts.ModuleKind.ESNext,
					jsx: ts.JsxEmit.ReactJSX,
					esModuleInterop: true,
				},
			});
			return { format: "module", source: transpiled.outputText, shortCircuit: true };
		}
		return nextLoad(url, context);
	},
});

const bootstrapDom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost/" });
const bootstrapRestores = [
	["window", bootstrapDom.window],
	["document", bootstrapDom.window.document],
	["navigator", bootstrapDom.window.navigator],
].map(([name, value]) => {
	const desc = Object.getOwnPropertyDescriptor(globalThis, name);
	Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
	return () => (desc ? Object.defineProperty(globalThis, name, desc) : delete globalThis[name]);
});

let act;
let createElement;
let createRoot;
let AlertDialog;
let AlertDialogAction;
let AlertDialogCancel;
let AlertDialogContent;
let AlertDialogDescription;
let AlertDialogFooter;
let AlertDialogHeader;
let AlertDialogTitle;
let Dialog;
let DialogContent;
let DialogTitle;
let Sheet;
let SheetContent;
let SheetTitle;
let sheetContentVariants;
let Sidebar;
let TooltipProvider;
let SearchDialog;
let SettingsDialog;
let LocalDirectoryConnector;
let PageView;
let Bubble;
let BubbleContent;
let Message;
let StatusMark;

try {
	const reactMod = await import("react");
	const reactDomClientMod = await import("react-dom/client");
	const alertDialogMod = await import("../src/components/ui/alert-dialog.tsx");
	const dialogMod = await import("../src/components/ui/dialog.tsx");
	const sheetMod = await import("../src/components/ui/sheet.tsx");
	const tooltipMod = await import("../src/components/ui/tooltip.tsx");
	const sidebarMod = await import("../src/Sidebar.tsx");
	const searchMod = await import("../src/SearchDialog.tsx");
	const settingsMod = await import("../src/SettingsDialog.tsx");
	const localDirMod = await import("../src/LocalDirectoryConnector.tsx");
	const pageViewMod = await import("../src/PageView.tsx");
	const bubbleMod = await import("../src/components/ai-elements/bubble.tsx");
	const messageMod = await import("../src/components/ai-elements/message.tsx");
	const statusMarkMod = await import("../src/components/status-mark.tsx");
	act = reactMod.act;
	createElement = reactMod.createElement;
	createRoot = reactDomClientMod.createRoot;
	AlertDialog = alertDialogMod.AlertDialog;
	AlertDialogAction = alertDialogMod.AlertDialogAction;
	AlertDialogCancel = alertDialogMod.AlertDialogCancel;
	AlertDialogContent = alertDialogMod.AlertDialogContent;
	AlertDialogDescription = alertDialogMod.AlertDialogDescription;
	AlertDialogFooter = alertDialogMod.AlertDialogFooter;
	AlertDialogHeader = alertDialogMod.AlertDialogHeader;
	AlertDialogTitle = alertDialogMod.AlertDialogTitle;
	Dialog = dialogMod.Dialog;
	DialogContent = dialogMod.DialogContent;
	DialogTitle = dialogMod.DialogTitle;
	Sheet = sheetMod.Sheet;
	SheetContent = sheetMod.SheetContent;
	SheetTitle = sheetMod.SheetTitle;
	sheetContentVariants = sheetMod.sheetContentVariants;
	TooltipProvider = tooltipMod.TooltipProvider;
	Sidebar = sidebarMod.default;
	SearchDialog = searchMod.default;
	SettingsDialog = settingsMod.default;
	LocalDirectoryConnector = localDirMod.LocalDirectoryConnector;
	PageView = pageViewMod.default;
	Bubble = bubbleMod.Bubble;
	BubbleContent = bubbleMod.BubbleContent;
	Message = messageMod.Message;
	StatusMark = statusMarkMod.StatusMark;
} finally {
	hooks.deregister();
	for (const restore of bootstrapRestores.reverse()) restore();
	bootstrapDom.window.close();
}

function setupDom(t) {
	const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "http://localhost/" });
	const { window } = dom;
	const originals = new Map();
	const setGlobal = (name, value) => {
		originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
		Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
	};
	if (!window.matchMedia) {
		window.matchMedia = () => ({
			matches: false,
			media: "",
			onchange: null,
			addListener() {},
			removeListener() {},
			addEventListener() {},
			removeEventListener() {},
			dispatchEvent() { return false; },
		});
	}
	window.HTMLElement.prototype.scrollIntoView = () => {};
	setGlobal("IS_REACT_ACT_ENVIRONMENT", true);
	setGlobal("window", window);
	setGlobal("document", window.document);
	setGlobal("navigator", window.navigator);
	setGlobal("Element", window.Element);
	setGlobal("HTMLElement", window.HTMLElement);
	setGlobal("HTMLButtonElement", window.HTMLButtonElement);
	setGlobal("HTMLFormElement", window.HTMLFormElement);
	setGlobal("HTMLInputElement", window.HTMLInputElement);
	setGlobal("HTMLTextAreaElement", window.HTMLTextAreaElement);
	setGlobal("SVGElement", window.SVGElement);
	setGlobal("Node", window.Node);
	setGlobal("DocumentFragment", window.DocumentFragment);
	setGlobal("NodeFilter", window.NodeFilter);
	setGlobal("Event", window.Event);
	setGlobal("CustomEvent", window.CustomEvent);
	setGlobal("FocusEvent", window.FocusEvent);
	setGlobal("KeyboardEvent", window.KeyboardEvent);
	setGlobal("MouseEvent", window.MouseEvent);
	setGlobal("PointerEvent", window.MouseEvent);
	setGlobal("MutationObserver", window.MutationObserver);
	setGlobal("getComputedStyle", window.getComputedStyle.bind(window));
	setGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
	setGlobal("requestAnimationFrame", (cb) => setTimeout(() => cb(Date.now()), 0));
	setGlobal("cancelAnimationFrame", (id) => clearTimeout(id));

	const container = window.document.getElementById("root");
	const root = createRoot(container);
	t.after(async () => {
		await act(async () => { root.unmount(); });
		window.close();
		for (const [name, desc] of originals.entries()) {
			if (desc) Object.defineProperty(globalThis, name, desc);
			else delete globalThis[name];
		}
	});
	return {
		document: window.document,
		async render(el) {
			await act(async () => { root.render(el); });
		},
	};
}

test("Pine fidelity #1: ui/dialog mounts modal overlay by default with Pine backdrop and sm:max-w-sm width", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	await env.render(
		createElement(Dialog, { open: true },
			createElement(DialogContent, null,
				createElement(DialogTitle, null, "Modal Check"),
			),
		),
	);
	const overlay = env.document.querySelector('[data-slot="dialog-overlay"]');
	const content = env.document.querySelector('[data-slot="dialog-content"]');
	assert.ok(overlay, "Dialog must mount DialogOverlay by default (modal=true)");
	assert.match(overlay.className, /\bbg-black\/10\b/);
	assert.match(overlay.className, /supports-backdrop-filter:backdrop-blur-xs/);
	assert.ok(content, "DialogContent must mount");
	assert.match(content.className, /\bsm:max-w-sm\b/);
	assert.doesNotMatch(content.className, /\bsm:max-w-md\b/);
});

test("Pine fidelity #2: ui/sheet defaults to right side with bg-popover, translucent overlay, and slide animation", { concurrency: false }, async (t) => {
	const defaultClasses = sheetContentVariants();
	assert.match(defaultClasses, /\bbg-popover\b/);
	assert.match(defaultClasses, /\btext-popover-foreground\b/);
	assert.match(defaultClasses, /\bright-0\b/);
	assert.match(defaultClasses, /\bsm:max-w-sm\b/);
	assert.match(defaultClasses, /slide-in-from-right/);
	assert.doesNotMatch(defaultClasses, /\bbg-sidebar\b/);

	const env = setupDom(t);
	await env.render(
		createElement(Sheet, { open: true },
			createElement(SheetContent, null,
				createElement(SheetTitle, null, "Sheet Check"),
			),
		),
	);
	const overlay = env.document.querySelector('[data-slot="sheet-overlay"]');
	const content = env.document.querySelector('[data-slot="sheet-content"]');
	assert.ok(overlay, "SheetOverlay must mount");
	assert.match(overlay.className, /\bbg-black\/10\b/);
	assert.match(overlay.className, /supports-backdrop-filter:backdrop-blur-xs/);
	assert.equal(content?.getAttribute("data-side"), "right");
});

test("Pine fidelity #3: default dark theme metadata and preview match Pine Poimandres #1b1e28 / #e4f0fb", () => {
	assert.equal(DEFAULT_THEME_META_COLORS.dark, "#1b1e28");
	assert.equal(DEFAULT_THEME_PREVIEW.dark.background, "#1b1e28");
	assert.equal(DEFAULT_THEME_PREVIEW.dark.text, "#e4f0fb");
	assert.equal(DEFAULT_THEME_PREVIEW.dark.accent, "#e4f0fb");
});

test("Pine fidelity #4: global * scrollbar rules are removed in favor of opt-in scrollbar-thin and ScrollArea", () => {
	const css = read("../src/index.css");
	const baseStarBlock = /@layer base\s*\{[\s\S]*?\*\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
	assert.doesNotMatch(baseStarBlock, /scrollbar-width|scrollbar-color/);
	assert.doesNotMatch(css, /\*::-webkit-scrollbar/);
	assert.match(css, /@utility scrollbar-thin\b/);
	assert.match(css, /\[data-slot="scroll-area-scrollbar"\]/);
});

test("Pine fidelity #5: SearchDialog uses Pine CommandDialog, Kbd, no double close buttons, and on-demand Calendar popover", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	await env.render(
		createElement(SearchDialog, {
			open: true,
			onOpenChange: () => {},
			tasks: [],
			archivedTasks: [],
			events: [],
			threads: [],
			folders: [],
			onSelectTask: () => {},
			onNavigate: () => {},
			onGoChat: () => {},
			onOpenSettings: () => {},
		}),
	);
	const dialog = env.document.querySelector('[data-slot="dialog-content"]');
	assert.ok(dialog, "SearchDialog mounts inside DialogContent");
	assert.ok(dialog.querySelector('[data-slot="command"]'), "SearchDialog uses Command");
	assert.ok(dialog.querySelector('[data-slot="command-input"]'), "SearchDialog uses CommandInput");
	assert.ok(dialog.querySelector('[data-slot="kbd"]'), "SearchDialog renders Kbd shortcuts");
	assert.equal(dialog.querySelector('[data-slot="dialog-close"]'), null, "CommandDialog has no redundant close button");
	assert.equal(dialog.querySelector('.search-close-circle'), null, "Legacy close circle removed");
	assert.equal(env.document.querySelector('[aria-label="日期选择器"]'), null, "Calendar is not always visible");
});

test("Pine fidelity #6: SettingsDialog has zero nested Cards, uses ToggleGroup + FieldSeparator, and no h-auto Button overrides", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	t.mock.method(globalThis, "fetch", async () => Response.json({ allow_main_model: false }));
	await env.render(
		createElement(SettingsDialog, {
			page: "settings",
			connected: true,
			theme: "dark",
			colorTheme: "default",
			onChangeTheme: () => {},
			onChangeColorTheme: () => {},
			onClose: () => {},
		}),
	);
	const dialog = env.document.querySelector('[data-slot="dialog-content"]');
	assert.ok(dialog, "SettingsDialog mounts");
	assert.equal(dialog.querySelectorAll('[data-slot="card"]').length, 0, "SettingsDialog must not nest Card inside Dialog");
	assert.ok(dialog.querySelector('[data-slot="toggle-group"][aria-label="外观模式"]'), "Appearance mode uses ToggleGroup");
	assert.ok(dialog.querySelectorAll('[data-slot="field-separator"]').length >= 3, "Settings rows are separated by FieldSeparator");
	const swatchButtons = Array.from(dialog.querySelectorAll('[role="radiogroup"][aria-label="配色主题"] button'));
	assert.ok(swatchButtons.length > 0);
	for (const btn of swatchButtons) {
		assert.doesNotMatch(btn.className, /\bh-auto\b/, "Theme swatch buttons must not override stock height with h-auto");
	}
});

test("Pine fidelity #7: LocalDirectoryConnector keeps primary button in CardFooter with Skeleton/Empty and PageView uses ItemGroup without h-7 override", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	const resolvers = [];
	t.mock.method(globalThis, "fetch", () => new Promise((resolve) => {
		resolvers.push(() => resolve(Response.json({ folders: [], watches: [], environment: [] })));
	}));

	await env.render(createElement(LocalDirectoryConnector, { filter: "all" }));
	assert.ok(env.document.querySelector('[data-slot="skeleton"]'), "LocalDirectoryConnector renders Skeleton while loading");

	const card = env.document.querySelector('[data-slot="card"]');
	const fieldGroup = card.querySelector('[data-slot="field-group"]');
	const footer = card.querySelector('[data-slot="card-footer"]');
	const submitBtn = Array.from(card.querySelectorAll("button")).find((b) => b.textContent?.includes("授权并开始监听"));
	assert.ok(submitBtn, "Submit button renders");
	assert.ok(footer.contains(submitBtn), "Primary submit button must live in CardFooter, not stretched full-width inside FieldGroup");
	assert.equal(fieldGroup.contains(submitBtn), false, "Primary submit button must not be inside FieldGroup");

	for (const flush of resolvers) flush();
	await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
	assert.ok(card.querySelector('[data-slot="empty"]'), "Empty watch list renders Pine Empty");

	await env.render(
		createElement(PageView, {
			kind: "library",
			tasks: [{ task: { id: "t1", goal: "测试任务", status: "completed", created_at: "2026-05-12T10:00:00Z" }, archived_at: null }],
			archivedTasks: [],
			automations: [],
			onTask: () => {},
		}),
	);
	assert.ok(env.document.querySelector('[data-slot="item-group"]'), "PageView renders ItemGroup");
	assert.equal(env.document.querySelector(".pageview-row"), null, "Legacy .pageview-row class removed");
	const pageViewSrc = read("../src/PageView.tsx");
	assert.doesNotMatch(pageViewSrc, /\bh-7\b/, "PageView must not override Input height with h-7");
});

test("Pine fidelity #8: Bubble and Message retain Pine text-sm defaults while conversation containers opt into text-read", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	await env.render(
		createElement("div", null,
			createElement(Bubble, { variant: "muted" },
				createElement(BubbleContent, null, "User prompt"),
			),
			createElement(Bubble, { variant: "tinted" },
				createElement(BubbleContent, null, "Tinted prompt"),
			),
			createElement(Message, { from: "assistant" }, "Assistant output"),
		),
	);
	const bubbleRoots = env.document.querySelectorAll('[data-slot="bubble"]');
	const bubbles = env.document.querySelectorAll('[data-slot="bubble-content"]');
	assert.equal(bubbleRoots.length, 2);
	assert.equal(bubbles.length, 2);
	assert.match(bubbles[0].className, /\btext-sm\b/);
	assert.match(bubbles[0].className, /\brounded-2xl\b/);
	assert.match(bubbleRoots[0].className, /bg-muted/);
	assert.match(bubbleRoots[1].className, /oklch\(/);

	const msg = env.document.querySelector('[data-slot="message"]');
	assert.ok(msg);
	assert.match(msg.className, /\btext-sm\b/);

	for (const rel of ["../src/Chat.tsx", "../src/ThreadView.tsx", "../src/TaskDetail.tsx"]) {
		const src = read(rel);
		assert.match(src, /\[&_\[data-slot=bubble-content\]\]:text-read/, `${rel} should set bubble-content text-read on container`);
		assert.match(src, /\[&_\[data-slot=message\]\]:text-read/, `${rel} should set message text-read on container`);
	}
});

test("Pine fidelity #9: user bubbles, composer buttons, clean header, and ThreadView max-w-3xl match Pine", () => {
	const appSrc = read("../src/App.tsx");
	assert.doesNotMatch(appSrc, /chat-header-pill/, "Main chat header must not render floating Lavender pill");
	assert.doesNotMatch(appSrc, /纯白|纯黑/, "Main chat header must not render floating theme toggle pill");

	const chatSrc = read("../src/Chat.tsx");
	assert.doesNotMatch(chatSrc, /bg-bubble-user/, "Chat user bubble must use Pine Bubble variant=muted without bg-bubble-user");
	assert.doesNotMatch(chatSrc, /<InputGroup[^>]*bg-card/, "Chat composer InputGroup must not override stock surface with bg-card");
	assert.match(chatSrc, /size="icon-sm"[^>]*rounded-full|rounded-full[^>]*size="icon-sm"/, "Chat composer action buttons use circular icon-sm");

	const threadSrc = read("../src/ThreadView.tsx");
	assert.match(threadSrc, /max-w-3xl/, "ThreadView uses Pine max-w-3xl");
	assert.doesNotMatch(threadSrc, /max-w-\[46rem\]/, "ThreadView no longer uses 46rem");
	assert.doesNotMatch(threadSrc, /bg-bubble-user/, "ThreadView user bubble uses stock muted surface");
	assert.match(threadSrc, /size="icon-sm"[^>]*rounded-full|rounded-full[^>]*size="icon-sm"/, "ThreadView composer buttons use circular icon-sm");
});

test("Pine fidelity #10: Sidebar uses Pine muted foreground, stock item metrics, and StatusMark hides idle dots", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	await env.render(createElement(StatusMark, { standing: "idle" }));
	assert.equal(env.document.getElementById("root").innerHTML, "", "StatusMark idle must render null");

	await env.render(createElement(StatusMark, { standing: "working" }));
	assert.ok(env.document.querySelector('[data-slot="status-mark"] [data-slot="pulse"]'));

	const css = read("../src/index.css");
	const lightSidebarFg = css.match(/--sidebar-foreground:\s*var\(--text-muted\)/g) ?? [];
	assert.ok(lightSidebarFg.length >= 2, "Both light and dark --sidebar-foreground must resolve to var(--text-muted)");

	const themesSrc = read("../src/lotionThemes.ts");
	assert.match(themesSrc, /sidebarForeground\s*=\s*palette\.secondary/, "Custom themes map --sidebar-foreground to palette.secondary");

	const sidebarUi = read("../src/components/ui/sidebar.tsx");
	assert.match(sidebarUi, /gap-0/, "Pine SidebarMenu uses gap-0");
	assert.match(sidebarUi, /\bh-8\b/, "Pine SidebarMenuButton default uses h-8");
	assert.match(sidebarUi, /size-4/, "Pine SidebarMenuButton icons use size-4");
});

test("Pine fidelity #11: tokens, @theme static typography, custom theme derivation, dead CSS cleanup, and Lucide icon migration", () => {
	const css = read("../src/index.css");
	assert.match(css, /@theme static\s*\{[\s\S]*--font-sans:/, "Fonts live in @theme static");
	assert.doesNotMatch(css, /--font-sans:\s*var\(--font-sans\)/, "No self-referencing --font-sans");
	assert.match(css, /--plan:\s*#0284c7;/, "Light --plan token defined");
	assert.match(css, /--plan:\s*#89ddff;/, "Dark --plan token defined");
	assert.match(css, /--color-chart-1:\s*var\(--chart-1\)/, "Chart palette wired in @theme inline");
	assert.match(css, /--color-chart-5:\s*var\(--chart-5\)/, "Chart-5 wired in @theme inline");
	const popoverMatches = css.match(/--popover:\s*var\(--surface\);/g) ?? [];
	assert.equal(popoverMatches.length, 2, "Both light and dark --popover map to var(--surface)");

	// Removed parallel private tokens and dead legacy rules
	for (const removed of [
		"--bubble-user:",
		"--bubble-agent:",
		"--composer-border:",
		"--sidebar-hover:",
		"--sidebar-folder:",
		"--sidebar-row-h:",
		"--status-idle:",
		".search-drawer",
		".thinking-dot",
		".breathe",
		".bar-fade-enter",
		".hint-fade",
		'[data-slot="dialog-content"][data-state="open"]',
	]) {
		assert.equal(css.includes(removed), false, `index.css should not retain ${removed}`);
	}
	assert.doesNotMatch(css, /^\s*kbd\s*\{/m, "Bare kbd rule must be removed so ui/kbd.tsx stays unpolluted");
	assert.match(css, /#root\s*\{\s*@apply isolate;/, "#root uses @apply isolate");
	assert.match(css, /body\s*\{[\s\S]*select-none cursor-default/, "body applies Pine select-none cursor-default");
	assert.doesNotMatch(css, /body\s*\{[^}]*font-size:\s*14px/, "body does not hardcode 14px");

	// Custom theme derivation covers semantic + --code-* syntax tokens
	const nord = findLotionTheme("nord");
	assert.ok(nord?.dark);
	const nordVars = deriveThemeCssVars(nord.dark);
	for (const key of [
		"--warn",
		"--warn-soft",
		"--bad",
		"--destructive",
		"--info",
		"--plan",
		"--add",
		"--del",
		"--chart-1",
		"--chart-5",
		"--code-text",
		"--code-keyword",
		"--code-string",
		"--code-function",
		"--code-comment",
	]) {
		assert.ok(nordVars[key], `Nord theme must derive ${key}`);
	}

	// Remaining legacy <Icon> calls migrated to Lucide
	for (const rel of ["../src/WindowControls.tsx", "../src/App.tsx", "../src/Chat.tsx"]) {
		assert.doesNotMatch(read(rel), /<Icon\b/, `${rel} must not use legacy <Icon>`);
	}

	// ui/select.tsx carries Pine MIT license header
	const selectSrc = read("../src/components/ui/select.tsx");
	assert.match(selectSrc, /MIT License[\s\S]*Paul Henschel/, "ui/select.tsx must include Pine MIT header");
});

test("Pine fidelity round 2 #9: ui/alert-dialog matches Pine without shadows and ThreadView replaces window.confirm and icon strokeWidth={1.75}", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	let confirmed = 0;
	await env.render(
		createElement(AlertDialog, { open: true },
			createElement(AlertDialogContent, null,
				createElement(AlertDialogHeader, null,
					createElement(AlertDialogTitle, null, "取消整个线程？"),
					createElement(AlertDialogDescription, null, "确认取消后无法继续发送指令。"),
				),
				createElement(AlertDialogFooter, null,
					createElement(AlertDialogCancel, null, "保留线程"),
					createElement(AlertDialogAction, { variant: "destructive", onClick: () => { confirmed += 1; } }, "确认取消"),
				),
			),
		),
	);

	const overlay = env.document.querySelector('[data-slot="alert-dialog-overlay"]');
	const content = env.document.querySelector('[data-slot="alert-dialog-content"]');
	const footer = env.document.querySelector('[data-slot="alert-dialog-footer"]');
	const action = env.document.querySelector('[data-slot="alert-dialog-action"]');
	assert.ok(overlay, "AlertDialogOverlay must mount");
	assert.match(overlay.className, /\bbg-black\/10\b/);
	assert.match(overlay.className, /supports-backdrop-filter:backdrop-blur-xs/);
	assert.ok(content, "AlertDialogContent must mount");
	assert.match(content.className, /\brounded-xl\b/);
	assert.match(content.className, /\bbg-popover\b/);
	assert.match(content.className, /\bring-1\b/);
	assert.doesNotMatch(content.className, /\bshadow-/);
	assert.ok(footer, "AlertDialogFooter must mount");
	assert.match(footer.className, /\bbg-muted\/50\b/);
	assert.ok(action, "AlertDialogAction must mount");
	await act(async () => { action.click(); });
	assert.equal(confirmed, 1);

	const alertDialogSrc = read("../src/components/ui/alert-dialog.tsx");
	assert.match(alertDialogSrc, /MIT License[\s\S]*Paul Henschel/, "ui/alert-dialog.tsx must include Pine MIT header");
	const threadSrc = read("../src/ThreadView.tsx");
	assert.doesNotMatch(threadSrc, /window\.confirm/, "ThreadView must not call window.confirm");
	assert.match(threadSrc, /<AlertDialog\s+open=\{cancelConfirmOpen\}/, "ThreadView must use AlertDialog for cancel confirmation");
	assert.doesNotMatch(threadSrc, /strokeWidth=\{1\.75\}/, "ThreadView header/menu icons must not hardcode strokeWidth={1.75}");
});

test("Pine fidelity round 2 #10: Sidebar renders Pine single-line thread rows with SidebarMenuBadge and zero strokeWidth={1.5}", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	let selectedId = null;
	await env.render(
		createElement(TooltipProvider, null,
			createElement(Sidebar, {
				view: "thread",
				selectedThreadId: "th-1",
				folders: [{ id: "f-1", root_path: "D:/repo/lavender", created_at: "2026-05-12T00:00:00Z" }],
				threads: [
					{
						id: "th-1",
						folder_id: "f-1",
						goal: "修复线程侧栏单行对齐",
						role: "writer",
						adapter: "pi_rpc",
						status: "running",
						state: "working",
						pending_approvals: 2,
						created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
					},
				],
				onNavigate: () => {},
				onSelectThread: (id) => { selectedId = id; },
			}),
		),
	);

	const rowTitle = env.document.querySelector('[data-slot="row-title"]');
	assert.ok(rowTitle, "Thread row must render single-line row-title");
	assert.equal(rowTitle.textContent, "修复线程侧栏单行对齐");
	const rowBtn = rowTitle.closest('[data-slot="sidebar-menu-button"]');
	assert.ok(rowBtn, "row-title must sit inside SidebarMenuButton");
	assert.equal(rowBtn.getAttribute("data-size"), "default", "Sidebar thread row must use default single-line height, not size=lg");
	assert.match(rowBtn.getAttribute("title") ?? "", /修复线程侧栏单行对齐[\s\S]*2 项待审批/);
	assert.equal(rowBtn.querySelector('[data-slot="item-description"]'), null, "Sidebar thread row must not render 2-line ItemDescription");

	const badge = rowBtn.parentElement?.querySelector('[data-slot="sidebar-menu-badge"]');
	assert.ok(badge, "Sidebar thread row must render SidebarMenuBadge");
	assert.ok(badge.querySelector('[data-slot="row-time"]'), "Badge must show elapsed time");
	assert.equal(badge.querySelector('[data-slot="row-pending"]')?.textContent?.trim(), "2", "Badge must show pending approval count");

	await act(async () => { rowBtn.click(); });
	assert.equal(selectedId, "th-1");

	const sidebarSrc = read("../src/Sidebar.tsx");
	assert.doesNotMatch(sidebarSrc, /strokeWidth=\{1\.5\}/, "Sidebar must not hardcode strokeWidth={1.5}");
});

test("Pine fidelity round 2 #2 & #5: non-Pine shadows are removed from ui primitives and ui-lint enforces shadow whitelist on src/components/ui and business files", (t) => {
	const calendarSrc = read("../src/components/ui/calendar.tsx");
	const radioSrc = read("../src/components/ui/radio-group.tsx");
	assert.doesNotMatch(calendarSrc, /\bshadow-xs\b/, "calendar.tsx must not carry non-Pine shadow-xs");
	assert.doesNotMatch(radioSrc, /\bshadow-xs\b/, "radio-group.tsx must not carry non-Pine shadow-xs");

	const clientDir = fileURLToPath(new URL("../", import.meta.url));
	const lintScript = path.join(clientDir, "scripts", "ui-lint.mjs");
	const cleanOut = execFileSync(process.execPath, [lintScript, "--strict", "--json"], {
		cwd: clientDir,
		encoding: "utf8",
	});
	const cleanJson = JSON.parse(cleanOut);
	assert.equal(cleanJson.totalViolations, 0, "ui-lint --strict must pass with 0 violations");
	assert.equal(cleanJson.byRule["disallowed-shadow"], 0);

	// Verify disallowed-shadow catches a non-whitelisted shadow in a business file and in a synthetic ui/ file.
	const tmpBiz = path.join(os.tmpdir(), `ui-lint-biz-${process.pid}-${Date.now()}.tsx`);
	fs.writeFileSync(tmpBiz, 'export function Demo() { return <div className="shadow-md">hi</div>; }\n', "utf8");
	t.after(() => { fs.rmSync(tmpBiz, { force: true }); });
	const bizOut = execFileSync(process.execPath, [lintScript, "--json", tmpBiz], {
		cwd: clientDir,
		encoding: "utf8",
	});
	const bizJson = JSON.parse(bizOut);
	assert.equal(bizJson.byRule["disallowed-shadow"], 1, "ui-lint must flag shadow-md in business code");

	const tmpUi = path.join(clientDir, "src", "components", "ui", `_tmp_shadow_check_${process.pid}.tsx`);
	fs.writeFileSync(tmpUi, 'export function FakeUi() { return <div className="shadow-xs">hi</div>; }\n', "utf8");
	t.after(() => { fs.rmSync(tmpUi, { force: true }); });
	const uiOut = execFileSync(process.execPath, [lintScript, "--json", tmpUi], {
		cwd: clientDir,
		encoding: "utf8",
	});
	const uiJson = JSON.parse(uiOut);
	assert.equal(uiJson.byRule["disallowed-shadow"], 1, "ui-lint must flag non-whitelisted shadow-xs in src/components/ui");
});

test("Pine fidelity round 2 #4: legacy ui.tsx, avatarMetrics.ts, markdown.ts, unused --status-* tokens, and .avatar* CSS are removed", () => {
	assert.equal(fs.existsSync(new URL("../src/ui.tsx", import.meta.url)), false, "legacy ui.tsx must be deleted");
	assert.equal(fs.existsSync(new URL("../src/avatarMetrics.ts", import.meta.url)), false, "legacy avatarMetrics.ts must be deleted");
	assert.equal(fs.existsSync(new URL("../src/markdown.ts", import.meta.url)), false, "legacy markdown.ts must be deleted");
	assert.equal(fs.existsSync(new URL("../src/proseMath.ts", import.meta.url)), true, "pure proseMath.ts helper must remain");

	const css = read("../src/index.css");
	assert.doesNotMatch(css, /--status-(?:running|attention|error)/, "unused --status-* tokens must be removed");
	assert.doesNotMatch(css, /--color-status-/, "unused --color-status-* tokens must be removed");
	assert.doesNotMatch(css, /@keyframes lav-orbit|@keyframes lav-ripple/, "unused mascot keyframes must be removed");
	assert.doesNotMatch(css, /\.avatar(?:\b|-face|-eyes|-gaze|-ring|-badge)/, "legacy .avatar* CSS rules must be removed");
	assert.doesNotMatch(css, /\.markdown \.katex/, "legacy .markdown .katex* selectors must be removed");
	assert.match(css, /\[data-slot="markdown"\] \.katex/, "StreamdownMarkdown KaTeX rule must remain");

	const appSrc = read("../src/App.tsx");
	const taskDetailSrc = read("../src/TaskDetail.tsx");
	const activitySrc = read("../src/activityView.tsx");
	const lotionThemesSrc = read("../src/lotionThemes.ts");
	const lintSrc = read("../scripts/ui-lint.mjs");
	assert.match(appSrc, /from "@\/components\/ui\/avatar"/);
	assert.match(taskDetailSrc, /from "@\/components\/ui\/avatar"/);
	assert.doesNotMatch(appSrc, /from "\.\/ui"/);
	assert.doesNotMatch(taskDetailSrc, /from "\.\/ui"/);
	assert.doesNotMatch(activitySrc, /from "\.\/ui"/);
	assert.doesNotMatch(lotionThemesSrc, /--avatar-eyes/);
	assert.doesNotMatch(lintSrc, /src\/ui\.tsx|src\/avatarMetrics\.ts/);
});




