import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { JSDOM } from "jsdom";
import ts from "typescript";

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
let StreamdownMarkdown;
let ActionApprovalCard;
let SoulEditCard;
let ThreadApprovalCard;

try {
	const [reactMod, reactDomClientMod, streamdownMod, chatMod, soulMod, threadApprovalMod] = await Promise.all([
		import("react"),
		import("react-dom/client"),
		import("../src/components/StreamdownMarkdown.tsx"),
		import("../src/Chat.tsx"),
		import("../src/SoulEditCard.tsx"),
		import("../src/ThreadApprovalCard.tsx"),
	]);
	act = reactMod.act;
	createElement = reactMod.createElement;
	createRoot = reactDomClientMod.createRoot;
	StreamdownMarkdown = streamdownMod.StreamdownMarkdown;
	ActionApprovalCard = chatMod.ActionApprovalCard;
	SoulEditCard = soulMod.default;
	ThreadApprovalCard = threadApprovalMod.default;
} finally {
	hooks.deregister();
	bootstrapDom.window.close();
	for (const undo of bootstrapRestores.reverse()) undo();
}

function setupDom(t) {
	const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
		url: "http://localhost/",
	});
	const { window } = dom;
	if (!window.ResizeObserver) {
		window.ResizeObserver = class {
			observe() {}
			unobserve() {}
			disconnect() {}
		};
	}
	if (!window.matchMedia) {
		window.matchMedia = () => ({
			matches: false,
			media: "",
			onchange: null,
			addListener() {},
			removeListener() {},
			addEventListener() {},
			removeEventListener() {},
			dispatchEvent() {
				return false;
			},
		});
	}
	if (!window.HTMLElement.prototype.scrollIntoView) {
		window.HTMLElement.prototype.scrollIntoView = () => {};
	}
	if (!window.requestAnimationFrame) {
		window.requestAnimationFrame = (cb) => setTimeout(() => cb(Date.now()), 0);
	}
	if (!window.cancelAnimationFrame) {
		window.cancelAnimationFrame = (id) => clearTimeout(id);
	}

	const setGlobal = (name, value) => {
		const descriptor = Object.getOwnPropertyDescriptor(globalThis, name);
		Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
		return () => (descriptor ? Object.defineProperty(globalThis, name, descriptor) : delete globalThis[name]);
	};

	const restores = Object.entries({
		window,
		document: window.document,
		HTMLElement: window.HTMLElement,
		HTMLButtonElement: window.HTMLButtonElement,
		Node: window.Node,
		NodeFilter: window.NodeFilter,
		Element: window.Element,
		DocumentFragment: window.DocumentFragment,
		SVGElement: window.SVGElement,
		MutationObserver: window.MutationObserver,
		Event: window.Event,
		CustomEvent: window.CustomEvent,
		FocusEvent: window.FocusEvent,
		MouseEvent: window.MouseEvent,
		KeyboardEvent: window.KeyboardEvent,
		PointerEvent: window.PointerEvent ?? window.MouseEvent,
		ResizeObserver: window.ResizeObserver,
		getComputedStyle: window.getComputedStyle.bind(window),
		requestAnimationFrame: window.requestAnimationFrame,
		cancelAnimationFrame: window.cancelAnimationFrame,
		IS_REACT_ACT_ENVIRONMENT: true,
	}).map(([name, value]) => setGlobal(name, value));

	const container = window.document.getElementById("root");
	const root = createRoot(container);
	let mounted = true;

	t.after(async () => {
		if (mounted) {
			await act(async () => {
				root.unmount();
			});
			mounted = false;
		}
		window.close();
		for (const undo of restores.reverse()) undo();
	});

	return {
		window,
		container,
		render: async (node) => {
			await act(async () => {
				root.render(node);
			});
		},
	};
}

function makeApproval(overrides = {}) {
	return {
		id: "apr-1",
		task_id: "task-1",
		thread_id: "thread-1",
		tool_name: "workspace_write",
		arguments: {
			path: "src/app.ts",
			diff: "--- a/src/app.ts\n+++ b/src/app.ts\n@@ -1,1 +1,1 @@\n-const UNIQUE_OLD_LINE = 1;\n+const UNIQUE_NEW_LINE = 2;",
		},
		action_tiers: ["workspace_write"],
		user_only: false,
		status: "pending",
		created_at: "2026-12-06T00:00:00Z",
		decided_at: null,
		...overrides,
	};
}

test("StreamdownMarkdown runtime: strips XSS vectors (<script>, <img onerror>, javascript: links, iframe, spoofed data-math)", async (t) => {
	const { window, container, render } = setupDom(t);
	const malicious = [
		'<script>window.__xss = "script";</script>',
		'<img src="https://evil.example/x.png" onerror="window.__xss = 2" alt="bad" />',
		"[点我](javascript:alert(1))",
		'<iframe src="https://evil.example/frame"></iframe>',
		'<span data-math="inline">\\text{spoof}</span>',
	].join("\n\n");

	await render(createElement(StreamdownMarkdown, { text: malicious }));

	assert.equal(container.querySelectorAll("script, iframe, object, embed, form, style").length, 0);
	assert.equal(window.__xss, undefined);
	for (const el of container.querySelectorAll("*")) {
		for (const attr of Array.from(el.attributes)) {
			assert.ok(!/^on/i.test(attr.name), `unexpected inline event handler: ${attr.name}`);
		}
	}
	for (const link of container.querySelectorAll("a")) {
		const href = link.getAttribute("href") ?? "";
		assert.ok(!/^\s*javascript:/i.test(href), `javascript: href must never survive: ${href}`);
	}
	assert.equal(
		container.querySelectorAll('[data-slot="markdown-math-inline"], [data-slot="markdown-math-block"]').length,
		0,
		"raw HTML must not spoof data-math spans",
	);
});

test("StreamdownMarkdown runtime: excludes currency amounts and escaped \\$ from KaTeX while keeping genuine math", async (t) => {
	const { container, render } = setupDom(t);

	for (const sample of [
		"花了 $5 和 $10",
		"Price is $5 and $10, range $5-$10",
		"转义金额 \\$5 和 \\$10，以及 \\$escaped\\$",
		"$10，按$",
	]) {
		await render(createElement(StreamdownMarkdown, { text: sample }));
		assert.equal(
			container.querySelectorAll(".katex, [data-slot='markdown-math-inline'], [data-slot='markdown-math-block']").length,
			0,
			`currency/escaped sample must not render KaTeX: ${sample}`,
		);
	}

	await render(createElement(StreamdownMarkdown, { text: "转义 \\$5 与 \\$escaped\\$" }));
	assert.ok(container.textContent.includes("$5"), "escaped \\$5 should render as literal $5");
	assert.ok(container.textContent.includes("$escaped$"), "escaped \\$escaped\\$ should render as literal $escaped$");
	assert.ok(!container.textContent.includes("\\$"), "escaped \\$ must not leak stray backslash in prose");

	await render(createElement(StreamdownMarkdown, { text: "花了 $5 和 $10，按$x$计算" }));
	assert.equal(container.querySelectorAll('[data-slot="markdown-math-inline"]').length, 1);
	assert.equal(container.querySelectorAll(".katex").length, 1);
	assert.ok(container.textContent.includes("花了 $5 和 $10，按"));

	await render(createElement(StreamdownMarkdown, { text: "费用 $5，折扣码 \\$OFF，按$x$计算" }));
	assert.equal(container.querySelectorAll('[data-slot="markdown-math-inline"]').length, 1);
	assert.ok(container.textContent.includes("费用 $5，折扣码 $OFF，按"));

	await render(createElement(StreamdownMarkdown, { text: "cost $5+tax and$\\alpha$" }));
	assert.equal(container.querySelectorAll('[data-slot="markdown-math-inline"]').length, 1);
	assert.ok(container.textContent.includes("cost $5+tax and"));
});

test("StreamdownMarkdown runtime: renders inline and block KaTeX formulas while shielding code spans and fences", async (t) => {
	const { container, render } = setupDom(t);
	const sample = [
		"行内公式 $x^2 + 1$ 与 $2\\text{元}$。",
		"",
		"$$E = mc^2$$",
		"",
		"$$",
		"\\frac{1}{2}",
		"$$",
		"",
		"行内代码 `$not_math$` 与 `\\$escaped_code`。",
		"",
		"```tex",
		"$fence_not_math$",
		"$$a + b$$",
		"```",
	].join("\n");

	await render(createElement(StreamdownMarkdown, { text: sample }));

	assert.equal(container.querySelectorAll('[data-slot="markdown-math-inline"]').length, 2, "two inline formulas render");
	assert.equal(container.querySelectorAll('[data-slot="markdown-math-block"]').length, 2, "two display formulas render");
	assert.equal(container.querySelectorAll(".katex").length, 4, "four total KaTeX trees render");
	assert.equal(container.querySelectorAll(".katex-display").length, 2, "two display KaTeX trees render");
	assert.ok(container.textContent.includes("$not_math$"), "inline code dollar text stays verbatim");
	assert.ok(container.textContent.includes("\\$escaped_code"), "escaped dollar inside code span stays verbatim");
	assert.ok(container.textContent.includes("$fence_not_math$"), "fenced code dollar text stays verbatim");
});

test("StreamdownMarkdown runtime: preserves code fence metastring title through CLEAN sanitization", async (t) => {
	const { container, render } = setupDom(t);
	const sample = '```ts title="demo-file.ts"\nconst answer = 42;\n```';

	await render(createElement(StreamdownMarkdown, { text: sample }));

	const title = container.querySelector('[data-slot="code-block-title"]');
	assert.ok(title, "fenced code block renders CodeBlockTitle");
	assert.ok(title.textContent.includes("demo-file.ts"), `expected metastring title demo-file.ts, got: ${title.textContent}`);
});

test("Approval cards runtime: collapse to single-line receipt without buttons once decided and never duplicate diffs", async (t) => {
	const { container, render } = setupDom(t);
	const approval = makeApproval();
	const noop = async () => {};

	// 1) ActionApprovalCard pending vs approved vs denied
	await render(createElement(ActionApprovalCard, { approval, decision: null, onDecide: noop }));
	assert.ok(container.querySelector('[data-approval-card="action"]'), "pending ActionApprovalCard renders card");
	const actionButtons = Array.from(container.querySelectorAll("button")).map((b) => b.textContent.trim());
	assert.ok(actionButtons.includes("同意") && actionButtons.includes("拒绝"), "pending ActionApprovalCard has approve/reject buttons");
	assert.equal(
		(container.textContent.match(/UNIQUE_NEW_LINE/g) ?? []).length,
		1,
		"ActionApprovalCard renders diff exactly once",
	);

	await render(createElement(ActionApprovalCard, { approval, decision: "approved", onDecide: noop }));
	assert.ok(container.querySelector('[data-approval-card="action-receipt"]'), "decided ActionApprovalCard collapses to receipt");
	assert.equal(container.querySelectorAll("button").length, 0, "decided ActionApprovalCard removes approve/reject buttons");

	// 2) SoulEditCard pending vs denied
	const soulApproval = makeApproval({
		tool_name: "soul_edit",
		arguments: {
			reason: "调整语气更克制",
			diff: "--- a/SOUL.md\n+++ b/SOUL.md\n@@ -1,1 +1,1 @@\n-old\n+new",
		},
	});
	await render(createElement(SoulEditCard, { approval: soulApproval, decision: null, onDecide: noop }));
	assert.ok(container.querySelector('[data-approval-card="soul"]'));
	const soulButtons = Array.from(container.querySelectorAll("button")).map((b) => b.textContent.trim());
	assert.ok(soulButtons.includes("同意") && soulButtons.includes("拒绝"));

	await render(createElement(SoulEditCard, { approval: soulApproval, decision: "denied", onDecide: noop }));
	assert.ok(container.querySelector('[data-approval-card="soul-receipt"]'));
	assert.equal(container.querySelectorAll("button").length, 0, "decided SoulEditCard removes approve/reject buttons");

	// 3) ThreadApprovalCard pending (full & compact) has single diff, decided collapses to receipt without buttons
	await render(createElement(ThreadApprovalCard, { approval, surface: "chat", onDecide: noop }));
	assert.ok(container.querySelector('[data-approval-card="thread-action"]'));
	const threadButtons = Array.from(container.querySelectorAll("button")).map((b) => b.textContent.trim());
	assert.ok(threadButtons.includes("批准") && threadButtons.includes("拒绝"));
	assert.equal(
		(container.textContent.match(/UNIQUE_NEW_LINE/g) ?? []).length,
		1,
		"ThreadApprovalCard full mode must not duplicate diff above DiffView",
	);

	await render(createElement(ThreadApprovalCard, { approval, surface: "right-panel", compact: true, onDecide: noop }));
	assert.equal(
		(container.textContent.match(/UNIQUE_NEW_LINE/g) ?? []).length,
		1,
		"ThreadApprovalCard compact mode must not duplicate diff above DiffView",
	);

	const decidedThreadApproval = makeApproval({ status: "approved", decided_at: "2026-12-06T01:00:00Z" });
	await render(createElement(ThreadApprovalCard, { approval: decidedThreadApproval, surface: "thread", onDecide: noop }));
	assert.ok(container.querySelector('[data-approval-card="thread-receipt"]'), "decided ThreadApprovalCard collapses to receipt");
	assert.equal(container.querySelectorAll("button").length, 0, "decided ThreadApprovalCard removes approve/reject buttons");
});
