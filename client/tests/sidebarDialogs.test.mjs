import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import { afterEach, test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { JSDOM } from "jsdom";
import ts from "typescript";

const srcRoot = new URL("../src/", import.meta.url);
const srcHref = srcRoot.href;
const srcPath = fileURLToPath(srcRoot);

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
const bootstrapPairs = [
	["window", bootstrapDom.window],
	["document", bootstrapDom.window.document],
	["navigator", bootstrapDom.window.navigator],
];
const bootstrapRestores = bootstrapPairs.map(([name, value]) => {
	const desc = Object.getOwnPropertyDescriptor(globalThis, name);
	Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
	return () => (desc ? Object.defineProperty(globalThis, name, desc) : delete globalThis[name]);
});

let act;
let createElement;
let createRoot;
let CreateThreadDialog;
let RegisterFolderDialog;
let RssRebindDialog;
let ThreadApprovalPlaceholder;
try {
	const [reactMod, reactDomClientMod, createThreadMod, registerFolderMod, rssRebindMod, approvalPlaceholderMod] = await Promise.all([
		import("react"),
		import("react-dom/client"),
		import("../src/CreateThreadDialog.tsx"),
		import("../src/RegisterFolderDialog.tsx"),
		import("../src/RssRebindDialog.tsx"),
		import("../src/ThreadApprovalPlaceholder.tsx"),
	]);
	act = reactMod.act;
	createElement = reactMod.createElement;
	createRoot = reactDomClientMod.createRoot;
	CreateThreadDialog = createThreadMod.CreateThreadDialog;
	RegisterFolderDialog = registerFolderMod.RegisterFolderDialog;
	RssRebindDialog = rssRebindMod.RssRebindDialog;
	ThreadApprovalPlaceholder = approvalPlaceholderMod.ThreadApprovalPlaceholder;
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
	if (!window.HTMLElement.prototype.hasPointerCapture) {
		window.HTMLElement.prototype.hasPointerCapture = () => false;
	}
	if (!window.HTMLElement.prototype.releasePointerCapture) {
		window.HTMLElement.prototype.releasePointerCapture = () => {};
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
		HTMLFormElement: window.HTMLFormElement,
		HTMLInputElement: window.HTMLInputElement,
		HTMLTextAreaElement: window.HTMLTextAreaElement,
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
		requestAnimationFrame: (cb) => setTimeout(() => cb(Date.now()), 0),
		cancelAnimationFrame: (id) => clearTimeout(id),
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
		setGlobal,
		render: async (node) => {
			await act(async () => {
				root.render(node);
			});
		},
		unmount: async () => {
			if (!mounted) return;
			await act(async () => {
				root.unmount();
			});
			mounted = false;
		},
	};
}

function setControlValue(window, element, value) {
	const proto = element instanceof window.HTMLTextAreaElement
		? window.HTMLTextAreaElement.prototype
		: window.HTMLInputElement.prototype;
	const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
	setter.call(element, value);
	element.dispatchEvent(new window.Event("input", { bubbles: true }));
}

function findButtonByText(doc, needle) {
	return [...doc.querySelectorAll("button")].find((btn) => btn.textContent?.includes(needle));
}

const makeFolder = (id, rootPath) => ({
	id,
	root_path: rootPath,
	created_at: "2026-12-02T00:00:00Z",
	thread_count: 0,
});

afterEach(() => {
	// Ensure clean environment marker does not persist across unrelated tests.
});

test("CreateThreadDialog: async runtime probe and folders refresh do not reset user form edits", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	let resolveRuntimes;
	const runtimesDeferred = new Promise((resolve) => {
		resolveRuntimes = resolve;
	});
	const restoreFetch = env.setGlobal("fetch", async (url) => {
		const path = new URL(String(url)).pathname;
		if (path === "/thread-runtimes") {
			return await runtimesDeferred;
		}
		if (/^\/folders\/[^/]+\/thread-directory-options$/.test(path)) {
			return Response.json({ shared_reason: null, worktree_reason: null });
		}
		throw new Error(`Unexpected fetch path: ${path}`);
	});
	t.after(restoreFetch);

	const initialFolders = [makeFolder("folder-1", "D:\\repo-a"), makeFolder("folder-2", "D:\\repo-b")];
	const submitted = [];
	const makeProps = (folders) => ({
		open: true,
		initialFolderId: "folder-2",
		folders,
		onOpenChange: () => {},
		onCreateThread: async (payload) => {
			submitted.push(payload);
			return {
				id: "thread-new",
				folder_id: payload.folder_id,
				task_id: "task-new",
				title: payload.goal,
				role: payload.role ?? "writer",
				adapter: payload.adapter ?? "pi_rpc",
				directory_mode: payload.directory_mode ?? "shared",
				generation: 1,
				status: "idle",
				active: false,
				pending_approvals: 0,
				latest_run: null,
				approvals: [],
			};
		},
		onCreated: () => {},
	});

	await env.render(createElement(CreateThreadDialog, makeProps(initialFolders)));

	const doc = env.window.document;
	const textarea = doc.querySelector("textarea");
	assert.ok(textarea, "goal textarea should render in open CreateThreadDialog");
	const reviewerButton = findButtonByText(doc, "审（reviewer");
	assert.ok(reviewerButton, "reviewer toggle button should render");

	await act(async () => {
		setControlValue(env.window, textarea, "实现线程表单防重置回归测试");
	});
	await act(async () => {
		reviewerButton.click();
	});

	assert.equal(textarea.value, "实现线程表单防重置回归测试");
	assert.equal(reviewerButton.getAttribute("data-state"), "on");

	// Resolve async runtime discovery AFTER the user has edited goal and role.
	await act(async () => {
		resolveRuntimes(
			Response.json({
				runtimes: [
					{ adapter: "pi_rpc", available: true },
					{ adapter: "claude_agent_sdk", available: true },
				],
			}),
		);
		await new Promise((resolve) => setTimeout(resolve, 0));
	});
	await act(async () => {
		await new Promise((resolve) => setTimeout(resolve, 0));
	});

	assert.equal(textarea.value, "实现线程表单防重置回归测试", "runtime probe resolution must not clear goal draft");
	assert.equal(reviewerButton.getAttribute("data-state"), "on", "runtime probe resolution must not reset role");

	const worktreeRadio = doc.querySelector('[role="radio"][value="worktree"]');
	assert.ok(worktreeRadio, "worktree radio button should render");
	await act(async () => {
		worktreeRadio.click();
	});
	assert.equal(worktreeRadio.getAttribute("aria-checked"), "true", `worktreeRadio was not checked: ${worktreeRadio.outerHTML}`);

	// Also simulate an async folders refresh arriving while the dialog stays open.
	const refreshedFolders = [
		makeFolder("folder-1", "D:\\repo-a"),
		makeFolder("folder-2", "D:\\repo-b"),
		makeFolder("folder-3", "D:\\repo-c"),
	];
	await env.render(createElement(CreateThreadDialog, makeProps(refreshedFolders)));

	assert.equal(textarea.value, "实现线程表单防重置回归测试", "folders refresh must not clear goal draft");
	assert.equal(reviewerButton.getAttribute("data-state"), "on", "folders refresh must not reset role");
	assert.equal(worktreeRadio.getAttribute("aria-checked"), "true", "folders refresh must not reset directory mode");

	const form = doc.querySelector("form");
	assert.ok(form);
	await act(async () => {
		form.dispatchEvent(new env.window.Event("submit", { bubbles: true, cancelable: true }));
	});

	assert.deepEqual(submitted, [
		{
			folder_id: "folder-2",
			goal: "实现线程表单防重置回归测试",
			adapter: "pi_rpc",
			role: "reviewer",
			directory_mode: "worktree",
		},
	]);
	assert.ok(fs.existsSync(srcPath));
});

test("RegisterFolderDialog: reopening via controlled open prop clears stale registration error", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	const doc = env.window.document;

	const renderDialog = (open) =>
		env.render(
			createElement(RegisterFolderDialog, {
				open,
				onOpenChange: () => {},
				onRegisterFolder: async () => {
					throw new Error("目录不存在");
				},
				onRegistered: () => {},
			}),
		);

	await renderDialog(true);

	const input = doc.querySelector('input[aria-label="文件夹路径"]');
	assert.ok(input, "folder path input should render");
	await act(async () => {
		setControlValue(env.window, input, "D:\\missing-folder");
	});

	const form = doc.querySelector("form");
	assert.ok(form);
	await act(async () => {
		form.dispatchEvent(new env.window.Event("submit", { bubbles: true, cancelable: true }));
	});

	const alertBeforeClose = doc.querySelector('[role="alert"]');
	assert.ok(alertBeforeClose, "failed registration should show alert");
	assert.match(alertBeforeClose.textContent ?? "", /目录不存在/);

	// Close directly via controlled `open={false}` (as Sidebar.tsx does), bypassing `onOpenChange`.
	await renderDialog(false);
	// Reopen directly via controlled `open={true}`.
	await renderDialog(true);

	const alertAfterReopen = doc.querySelector('[role="alert"]');
	assert.equal(alertAfterReopen, null, "reopening RegisterFolderDialog must clear stale error");
});

test("RSS rebind requires explicit choices, keeps the draft on error and retries only binding", async (t) => {
	const env = setupDom(t);
	const doc = env.window.document;
	const feed = "https://feed.test/rebind.xml";
	const targets = new Map([["target-1", { task: { id: "target-1", goal: "Replacement dossier" } }]]);
	const attempts = [];
	const saved = [];
	let rejectFirst;
	t.after(env.setGlobal("fetch", async (url, init) => {
		assert.equal(new URL(String(url)).pathname, "/sources/rss/bindings");
		assert.equal(init.method, "POST");
		const payload = JSON.parse(init.body);
		attempts.push(payload);
		if (attempts.length === 1) return new Promise(resolve => { rejectFirst = resolve; });
		return Response.json({ ...payload, created_at: "2026-12-02T00:00:00Z" });
	}));
	const click = element => act(async () => { element.click(); });
	const button = label => findButtonByText(doc, label);
	const render = initialUrl => env.render(createElement(RssRebindDialog, { initialUrl, targets,
		onSaved: binding => saved.push(binding) }));
	await render(feed);
	await click(button("手动重绑到 RSS 资源"));
	assert.equal(doc.querySelector('input[type="url"]').value, feed);
	assert.equal(doc.querySelector('[role="radio"][aria-checked="true"]'), null);
	assert.ok(button("选择有效目标卷宗"));
	assert.equal(button("确认并保存重绑").disabled, true);
	assert.deepEqual(attempts, []);
	await click(doc.querySelector('[role="radio"][value="item"]'));
	await act(async () => {
		button("选择有效目标卷宗").dispatchEvent(new env.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
	});
	await click(doc.querySelector('[role="menuitemradio"]'));
	assert.equal(button("确认并保存重绑").disabled, true);
	await act(async () => {
		setControlValue(env.window, doc.querySelector('input[id$="-item-id"]'), " article-7 ");
	});
	await click(button("确认并保存重绑"));
	assert.equal(button("保存中…").disabled, true);
	assert.equal(button("取消").disabled, true);
	const payload = { feed_url: feed, scope: "item", task_id: "target-1", item_id: "article-7" };
	assert.deepEqual(attempts, [payload]);
	await act(async () => { rejectFirst(Response.json({ detail: "Target temporarily unavailable" }, { status: 422 })); });
	assert.match(doc.querySelector('[role="alert"]').textContent, /Target temporarily unavailable/);
	assert.equal(doc.querySelector('input[type="url"]').value, feed);
	assert.equal(doc.querySelector('input[id$="-item-id"]').value, " article-7 ");
	assert.ok(button("Replacement dossier"));
	assert.deepEqual(saved, []);
	await click(button("确认并保存重绑"));
	assert.equal(doc.querySelector('[role="dialog"]'), null);
	assert.deepEqual(attempts, [payload, payload]);
	assert.deepEqual(saved, [{ ...payload, created_at: "2026-12-02T00:00:00Z" }]);
	await render("");
	await click(button("手动重绑到 RSS 资源"));
	assert.equal(doc.querySelector('input[type="url"]').value, "");
	assert.equal(doc.querySelector('[role="radio"][aria-checked="true"]'), null);
	assert.equal(button("确认并保存重绑").disabled, true);
});

test("thread approval placeholder defaults off, persists per thread, and makes no requests", async (t) => {
	const env = setupDom(t);
	const doc = env.window.document;
	const requests = t.mock.fn(async () => { throw new Error("Switch must stay local"); });
	t.after(env.setGlobal("fetch", requests));
	const view = id => createElement(ThreadApprovalPlaceholder, { key: id, threadId: id });
	const control = () => doc.querySelector('[role="switch"]');
	const isChecked = () => control().getAttribute("aria-checked") === "true";
	const toggle = () => act(async () => { control().click(); });
	await env.render(view("thread-a"));
	assert.equal(isChecked(), false);
	assert.match(control().labels[0].textContent, /免审批（占位）/);
	assert.match(doc.getElementById(control().getAttribute("aria-describedby")).textContent, /不会改变任何审批要求/);
	await toggle();
	assert.equal(isChecked(), true);
	await env.render(view("thread-b"));
	assert.equal(isChecked(), false);
	await env.render(null);
	await env.render(view("thread-a"));
	assert.equal(isChecked(), true);
	await toggle();
	await env.render(null);
	await env.render(view("thread-a"));
	assert.equal(isChecked(), false);
	assert.equal(requests.mock.callCount(), 0);
});

test("thread approval placeholder retains its value if storage fails and allows retry", async (t) => {
	const env = setupDom(t);
	const doc = env.window.document;
	await env.render(createElement(ThreadApprovalPlaceholder, { threadId: "thread-a" }));
	const control = doc.querySelector('[role="switch"]');
	const write = t.mock.method(env.window.Storage.prototype, "setItem", () => { throw new Error("Storage unavailable"); });
	await act(async () => { control.click(); });
	assert.equal(control.getAttribute("aria-checked"), "false");
	assert.match(doc.querySelector('[role="alert"]').textContent, /无法保存本机偏好/);
	write.mock.restore();
	await act(async () => { control.click(); });
	assert.equal(control.getAttribute("aria-checked"), "true");
	assert.equal(doc.querySelector('[role="alert"]'), null);
});
