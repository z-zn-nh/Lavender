import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { JSDOM } from "jsdom";
import ts from "typescript";
import { DEFAULT_THEME_META_COLORS, DEFAULT_THEME_PREVIEW } from "../src/lotionThemesData.ts";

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
let Dialog;
let DialogContent;
let DialogTitle;
let Sheet;
let SheetContent;
let SheetTitle;
let sheetContentVariants;

try {
	const reactMod = await import("react");
	const reactDomClientMod = await import("react-dom/client");
	const dialogMod = await import("../src/components/ui/dialog.tsx");
	const sheetMod = await import("../src/components/ui/sheet.tsx");
	act = reactMod.act;
	createElement = reactMod.createElement;
	createRoot = reactDomClientMod.createRoot;
	Dialog = dialogMod.Dialog;
	DialogContent = dialogMod.DialogContent;
	DialogTitle = dialogMod.DialogTitle;
	Sheet = sheetMod.Sheet;
	SheetContent = sheetMod.SheetContent;
	SheetTitle = sheetMod.SheetTitle;
	sheetContentVariants = sheetMod.sheetContentVariants;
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
