import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { JSDOM } from "jsdom";
import ts from "typescript";

const srcRoot = new URL("../src/", import.meta.url);
const srcHref = srcRoot.href;
const clientRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function resolveTsTarget(basePath) {
	for (const candidate of [
		basePath,
		`${basePath}.tsx`,
		`${basePath}.ts`,
		`${basePath}/index.tsx`,
		`${basePath}/index.ts`,
	]) {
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
let ThreadView;
let ThreadStatusBall;
let apiMod;
let v5Model;

try {
	const [reactMod, reactDomClientMod, threadViewMod, sidebarHelpersMod, loadedApi, loadedV5] = await Promise.all([
		import("react"),
		import("react-dom/client"),
		import("../src/ThreadView.tsx"),
		import("../src/SidebarHelpers.tsx"),
		import("../src/api.ts"),
		import("../src/v5WorkspaceModel.ts"),
	]);
	act = reactMod.act;
	createElement = reactMod.createElement;
	createRoot = reactDomClientMod.createRoot;
	ThreadView = threadViewMod.default;
	ThreadStatusBall = sidebarHelpersMod.ThreadStatusBall;
	apiMod = loadedApi;
	v5Model = loadedV5;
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
	if (!window.HTMLElement.prototype.scrollIntoView) {
		window.HTMLElement.prototype.scrollIntoView = () => {};
	}
	if (!window.HTMLElement.prototype.hasPointerCapture) {
		window.HTMLElement.prototype.hasPointerCapture = () => false;
	}
	if (!window.HTMLElement.prototype.releasePointerCapture) {
		window.HTMLElement.prototype.releasePointerCapture = () => {};
	}
	if (!window.HTMLElement.prototype.scrollTo) {
		window.HTMLElement.prototype.scrollTo = () => {};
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
		container,
		setGlobal,
		render: async (node) => {
			await act(async () => {
				root.render(node);
			});
		},
		flush: async () => {
			await act(async () => {
				await new Promise((resolve) => setTimeout(resolve, 25));
			});
		},
	};
}

function jsonResponse(body, status = 200) {
	return {
		ok: status >= 200 && status < 300,
		status,
		statusText: status === 200 ? "OK" : "Error",
		json: async () => body,
	};
}

function makeThreadDetail(overrides = {}) {
	return {
		id: "thr-1",
		folder_id: "fld-1",
		task_id: "tsk-1",
		adapter: "codex_app_server",
		role: "writer",
		generation: 1,
		goal: "验证 F3 接口接线",
		status: "waiting_user",
		state: "idle",
		active: false,
		archived: false,
		pending_approvals: 0,
		created_at: "2026-12-02T10:00:00Z",
		latest_run: { id: "run-1", status: "delivered", created_at: "2026-12-02T10:01:00Z" },
		root_path: "D:\\Lavender",
		has_session: true,
		capabilities: {
			supports_resume: true,
			supports_steer: "queue_only",
			supports_usage: true,
			supports_pre_tool_hook: true,
		},
		directory_mode: "worktree",
		approvals: [],
		settings: { model: "gpt-5.3-codex", reasoning_effort: "high" },
		supported_reasoning_efforts: ["none", "minimal", "low", "medium", "high", "xhigh"],
		supports_model_selection: true,
		...overrides,
	};
}

test("F3 API helpers wire PATCH /settings, GET /usage, GET /history, and POST /prompt mode=auto", async (t) => {
	const calls = [];
	const origFetch = globalThis.fetch;
	globalThis.fetch = async (url, init = {}) => {
		calls.push({ url: String(url), method: init.method ?? "GET", body: init.body ? JSON.parse(String(init.body)) : null });
		if (String(url).endsWith("/settings")) {
			return jsonResponse({ model: "o3", reasoning_effort: "xhigh" });
		}
		if (String(url).endsWith("/usage")) {
			return jsonResponse({
				input_tokens: null,
				cached_tokens: null,
				output_tokens: null,
				cost_usd: null,
				observed_runs: 0,
				unobserved_runs: 1,
				unpriced_runs: 1,
			});
		}
		if (String(url).includes("/history")) {
			return jsonResponse({ entries: [], state: "idle" });
		}
		return jsonResponse({ mode: "queued_run", run_id: "run-2" });
	};
	t.after(() => {
		globalThis.fetch = origFetch;
	});

	const patched = await apiMod.patchThreadSettings("thr-1", { model: "o3" });
	assert.deepEqual(patched, { model: "o3", reasoning_effort: "xhigh" });

	const usage = await apiMod.getThreadUsage("thr-1");
	assert.equal(usage.input_tokens, null);
	assert.equal(usage.cost_usd, null);

	const history = await apiMod.getThreadHistory("thr-1", { limit: 20, mark_read: true });
	assert.equal(history.state, "idle");

	const promptRes = await apiMod.promptThread("thr-1", "继续实现");
	assert.deepEqual(promptRes, { mode: "queued_run", run_id: "run-2" });

	assert.equal(calls[0].method, "PATCH");
	assert.match(calls[0].url, /\/threads\/thr-1\/settings$/);
	assert.deepEqual(calls[0].body, { model: "o3" });

	assert.equal(calls[1].method, "GET");
	assert.match(calls[1].url, /\/threads\/thr-1\/usage$/);

	assert.equal(calls[2].method, "GET");
	assert.match(calls[2].url, /\/threads\/thr-1\/history\?limit=20&mark_read=true$/);

	assert.equal(calls[3].method, "POST");
	assert.match(calls[3].url, /\/threads\/thr-1\/prompt$/);
	assert.deepEqual(calls[3].body, { text: "继续实现", mode: "auto" });
});

test("ThreadView backfills settings, calls PATCH /settings and overwrites UI, handles unsupported disable, and reads GET /usage with null empty", async (t) => {
	const dom = setupDom(t);
	const requests = [];
	let currentUsage = {
		input_tokens: null,
		cached_tokens: null,
		output_tokens: null,
		cost_usd: null,
		observed_runs: 0,
		unobserved_runs: 1,
		unpriced_runs: 1,
	};
	const patchCalls = [];
	const promptCalls = [];

	const origFetch = globalThis.fetch;
	globalThis.fetch = async (url, init = {}) => {
		const urlStr = String(url);
		requests.push({ url: urlStr, method: init.method ?? "GET" });
		if (urlStr.includes("/events")) {
			return jsonResponse({ events: [], last_event_id: 0 });
		}
		if (urlStr.includes("/usage")) {
			return jsonResponse(currentUsage);
		}
		if (urlStr.includes("/history")) {
			return jsonResponse({ entries: [], state: "idle" });
		}
		return jsonResponse({});
	};
	t.after(() => {
		globalThis.fetch = origFetch;
	});

	const detail = makeThreadDetail();
	const baseProps = {
		threadId: "thr-1",
		threadSummary: detail,
		detail,
		folders: [{ id: "fld-1", root_path: "D:\\Lavender" }],
		events: [],
		decisions: {},
		busyApprovalIds: {},
		approvalReceipts: {},
		onLoadDetail: async () => detail,
		onDecide: async () => {},
		onPromptThread: async (id, text, mode) => {
			promptCalls.push({ id, text, mode });
			return { mode: "queued_run", run_id: "run-2" };
		},
		onUpdateThreadSettings: async (id, patch) => {
			patchCalls.push({ id, patch });
			// Server echoes canonical settings (overriding UI with full response)
			return { model: patch.model ?? "o3", reasoning_effort: patch.reasoning_effort ?? "xhigh" };
		},
		onCancelThread: async () => ({ cancelled: true, cancel_thread: false }),
		onAskRouter: () => {},
		onAskAboutApproval: () => {},
	};

	await dom.render(createElement(ThreadView, baseProps));
	await dom.flush();

	// 1. Backfilled from ThreadDetail.settings
	const modelBtn = dom.window.document.querySelector('button[aria-label="选择模型"]');
	const reasoningBtn = dom.window.document.querySelector('button[aria-label="选择推理强度"]');
	const usageEl = dom.window.document.querySelector('[data-slot="thread-usage-summary"]');
	assert.ok(modelBtn && reasoningBtn && usageEl);
	assert.equal(modelBtn.disabled, false);
	assert.equal(reasoningBtn.disabled, false);
	assert.match(modelBtn.textContent, /GPT-5\.3 Codex/);
	assert.match(reasoningBtn.textContent, /推理: 高/);

	// 2. Null usage fields render empty (NOT "0" or "$0.00")
	assert.equal(usageEl.textContent, "");
	assert.equal(usageEl.getAttribute("title"), null);

	// 3. Opening thread called GET /threads/thr-1/history with mark_read=true and GET /threads/thr-1/usage
	assert.ok(requests.some((r) => /\/threads\/thr-1\/history\?limit=200&mark_read=true$/.test(r.url)));
	assert.ok(requests.some((r) => /\/threads\/thr-1\/usage$/.test(r.url)));

	// 4. Open model dropdown and select "o3" -> PATCH /settings -> UI overwritten by response (both model and reasoning_effort!)
	await act(async () => {
		modelBtn.dispatchEvent(new dom.window.PointerEvent("pointerdown", { bubbles: true, button: 0, ctrlKey: false }));
		modelBtn.click();
	});
	await dom.flush();
	const radioItems = [...dom.window.document.querySelectorAll('[role="menuitemradio"]')];
	const o3Item = radioItems.find((el) => el.textContent?.includes("o3"));
	assert.ok(o3Item, "Model menu must include preset option o3");
	await act(async () => {
		o3Item.click();
	});
	await dom.flush();

	assert.deepEqual(patchCalls, [{ id: "thr-1", patch: { model: "o3" } }]);
	assert.match(modelBtn.textContent, /o3/);
	assert.match(reasoningBtn.textContent, /推理: 极高/);

	// 5. Usage with tokens non-null and cost_usd null renders tokens only (no $0.00)
	currentUsage = {
		input_tokens: 7000,
		cached_tokens: 600,
		output_tokens: 1400,
		cost_usd: null,
		observed_runs: 1,
		unobserved_runs: 0,
		unpriced_runs: 1,
	};
	const nextDetail = makeThreadDetail({
		state: "working",
		latest_run: { id: "run-2", status: "running", created_at: "2026-12-02T10:02:00Z" },
	});
	await dom.render(createElement(ThreadView, { ...baseProps, detail: nextDetail, threadSummary: nextDetail }));
	await dom.flush();
	assert.equal(usageEl.textContent, "8.4k");

	// 6. Usage with both tokens and cost renders both
	currentUsage = {
		input_tokens: 7000,
		cached_tokens: 600,
		output_tokens: 1400,
		cost_usd: 0.06,
		observed_runs: 2,
		unobserved_runs: 0,
		unpriced_runs: 0,
	};
	const doneDetail = makeThreadDetail({
		state: "idle",
		latest_run: { id: "run-2", status: "delivered", created_at: "2026-12-02T10:03:00Z" },
	});
	await dom.render(createElement(ThreadView, { ...baseProps, detail: doneDetail, threadSummary: doneDetail }));
	await dom.flush();
	assert.equal(usageEl.textContent, "8.4k · $0.06");

	// 7. Submit prompt passes mode="auto"
	const textarea = dom.window.document.querySelector('textarea[aria-label="向线程发送指令"]');
	const form = dom.window.document.querySelector('form[data-slot="thread-composer-card"]');
	assert.ok(textarea && form);
	const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value").set;
	await act(async () => {
		setter.call(textarea, "请继续执行测试");
		textarea.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
	});
	await act(async () => {
		form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
	});
	await dom.flush();
	assert.deepEqual(promptCalls, [{ id: "thr-1", text: "请继续执行测试", mode: "auto" }]);

	// 8. Unsupported adapter disables model & reasoning buttons without hiding them
	const unsupportedDetail = makeThreadDetail({
		adapter: "gemini_acp",
		settings: { model: null, reasoning_effort: null },
		supports_model_selection: false,
		supported_reasoning_efforts: [],
	});
	await dom.render(
		createElement(ThreadView, { ...baseProps, detail: unsupportedDetail, threadSummary: unsupportedDetail }),
	);
	await dom.flush();
	assert.equal(modelBtn.disabled, true);
	assert.equal(reasoningBtn.disabled, true);
	assert.match(modelBtn.textContent, /Gemini 默认/);
	assert.match(reasoningBtn.textContent, /推理: 默认/);
});

test("ThreadStatusBall and v5WorkspaceModel read ThreadView.state (working/needs_you/done_unread/idle) without altering layout", async (t) => {
	const dom = setupDom(t);

	const makeThread = (state, overrides = {}) => ({
		id: `thr-${state}`,
		folder_id: "fld-1",
		task_id: `tsk-${state}`,
		adapter: "pi_rpc",
		role: "writer",
		generation: 1,
		goal: `Thread ${state}`,
		// Deliberately set conflicting legacy fields to verify ThreadView.state is the source of truth
		status: state === "working" ? "completed" : "running",
		state,
		active: state !== "working",
		archived: false,
		pending_approvals: state === "needs_you" ? 0 : 2,
		created_at: "2026-12-02T10:00:00Z",
		latest_run: null,
		...overrides,
	});

	assert.equal(v5Model.threadStatusKind(makeThread("working")), "running");
	assert.equal(v5Model.threadStatusKind(makeThread("needs_you")), "waiting");
	assert.equal(v5Model.threadStatusKind(makeThread("done_unread")), "done_unread");
	assert.equal(v5Model.threadStatusKind(makeThread("idle")), "idle");

	// Render each state in ThreadStatusBall (Pine StatusMark: Pulse for working, Badge for needs_you/done_unread, muted dot for idle)
	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("working") }));
	assert.ok(dom.container.querySelector('[data-slot="status-mark"][data-thread-state="working"] [data-slot="pulse"]'));

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("needs_you") }));
	assert.ok(dom.container.querySelector('[data-slot="status-mark"][data-thread-state="needs_you"] [data-slot="badge"]'));

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("done_unread") }));
	assert.ok(dom.container.querySelector('[data-slot="status-mark"][data-thread-state="done_unread"] [data-slot="badge"]'));

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("idle") }));
	assert.ok(dom.container.querySelector('[data-slot="status-mark"][data-thread-state="idle"] .bg-status-idle'));

	// Folder grouping sorts needs_you > working > done_unread > idle and expands folders with done_unread
	const groups = v5Model.groupThreadsByFolder(
		[{ id: "fld-1", root_path: "D:\\Lavender" }],
		[
			makeThread("idle", { id: "t-idle", status: "completed" }),
			makeThread("done_unread", { id: "t-unread", status: "completed" }),
			makeThread("working", { id: "t-work" }),
			makeThread("needs_you", { id: "t-need" }),
		],
	);
	assert.deepEqual(
		groups[0].threads.map((item) => item.id),
		["t-need", "t-work", "t-unread", "t-idle"],
	);
	assert.equal(groups[0].defaultExpanded, true);

	// reconcileRefreshedThreads preserves fresher ThreadDetail.state & archived
	const reconciled = v5Model.reconcileRefreshedThreads({
		fetchedThreads: [makeThread("done_unread", { id: "thr-1", status: "completed", pending_approvals: 0 })],
		threadsFetchVersion: 1,
		cachedDetails: {
			"thr-1": makeThreadDetail({ id: "thr-1", state: "idle", archived: false }),
		},
		threadDetailVersions: { "thr-1": 2 },
		trackedThreadIds: new Set(["thr-1"]),
		locallyCancelledThreadIds: new Set(),
	});
	assert.equal(reconciled.threads[0].state, "idle");

	// Verify localStorage persistence is completely removed from composer model and ThreadView
	const composerSrc = fs.readFileSync(path.join(clientRoot, "src/threadComposerModel.ts"), "utf8");
	const threadViewSrc = fs.readFileSync(path.join(clientRoot, "src/ThreadView.tsx"), "utf8");
	assert.doesNotMatch(composerSrc, /localStorage|loadThreadComposerPreference|saveThreadComposerPreference/);
	assert.doesNotMatch(threadViewSrc, /localStorage|loadThreadComposerPreference|saveThreadComposerPreference|aggregateThreadUsage/);
});

test("F4: ThreadView renders needs_you adapter question after step summary without raw event kinds and allows direct reply", async (t) => {
	const dom = setupDom(t);
	const promptCalls = [];
	const origFetch = globalThis.fetch;
	globalThis.fetch = async (url) => {
		const urlStr = String(url);
		if (urlStr.includes("/events")) {
			return jsonResponse({
				events: [
					{ id: 1, conversation_id: "thread:thr-q", kind: "threads.created", trust: "core", created_at: "2026-12-02T10:00:01Z", payload: { thread_id: "thr-q" } },
					{ id: 2, conversation_id: "thread:thr-q", kind: "thread.message", trust: "core", created_at: "2026-12-02T10:00:02Z", payload: { speaker: "user", text: "帮我检查 notes.md" } },
					{ id: 3, conversation_id: "thread:thr-q", kind: "worker.progress", trust: "core", created_at: "2026-12-02T10:00:03Z", payload: { run_id: "run-1", message: 'Pi tool read started: {"path": "notes.md"}' } },
					{ id: 4, conversation_id: "thread:thr-q", kind: "card.inserted", trust: "core", created_at: "2026-12-02T10:00:04Z", payload: { kind: "info" } },
				],
				last_event_id: 4,
			});
		}
		if (urlStr.includes("/history")) {
			return jsonResponse({
				entries: [
					{
						event_id: 5,
						run_id: "run-1",
						kind: "question",
						speaker: "adapter",
						text: "你要覆盖原文件还是新建副本？",
						created_at: "2026-12-02T10:00:05Z",
					},
				],
				state: "needs_you",
			});
		}
		if (urlStr.includes("/usage")) {
			return jsonResponse({
				input_tokens: 1000,
				cached_tokens: 0,
				output_tokens: 200,
				cost_usd: 0.01,
				observed_runs: 1,
				unobserved_runs: 0,
				unpriced_runs: 0,
			});
		}
		return jsonResponse({});
	};
	t.after(() => {
		globalThis.fetch = origFetch;
	});

	const detail = makeThreadDetail({
		id: "thr-q",
		goal: "帮我检查 notes.md",
		status: "waiting_user",
		state: "needs_you",
		active: false,
	});
	await dom.render(
		createElement(ThreadView, {
			threadId: "thr-q",
			threadSummary: detail,
			detail,
			folders: [{ id: "fld-1", root_path: "D:\\Lavender" }],
			events: [],
			decisions: {},
			busyApprovalIds: {},
			approvalReceipts: {},
			onLoadDetail: async () => detail,
			onDecide: async () => {},
			onPromptThread: async (id, text, mode) => {
				promptCalls.push({ id, text, mode });
				return { mode: "queued_run", run_id: "run-2" };
			},
			onCancelThread: async () => ({ cancelled: false, cancel_thread: false }),
			onAskRouter: () => {},
			onAskAboutApproval: () => {},
		}),
	);
	await dom.flush();

	const bodyText = dom.container.textContent ?? "";
	// Step summary shows only "已完成 1 步" without raw event kinds
	const workTrigger = dom.container.querySelector('[data-slot="thread-work-collapsible"] button');
	assert.ok(workTrigger, "Finished work_group collapsible trigger must render");
	assert.equal(workTrigger.textContent.trim(), "已完成 1 步");
	assert.doesNotMatch(bodyText, /card\.inserted|thread\.message/);

	// Adapter question renders inside shared ghost Bubble after work_group
	const ghostBubble = dom.container.querySelector('[data-slot="bubble"][data-variant="ghost"]');
	assert.ok(ghostBubble, "Assistant question must render in ghost Bubble");
	assert.match(ghostBubble.textContent, /你要覆盖原文件还是新建副本？/);
	const workEl = dom.container.querySelector('[data-slot="thread-work-collapsible"]');
	assert.ok(
		workEl.compareDocumentPosition(ghostBubble) & dom.window.Node.DOCUMENT_POSITION_FOLLOWING,
		"Assistant question must appear after the turn work_group",
	);

	// Directly reply via composer
	const textarea = dom.container.querySelector('textarea[aria-label="向线程发送指令"]');
	assert.ok(textarea);
	assert.match(textarea.getAttribute("placeholder") ?? "", /回复线程继续执行/);
	await act(async () => {
		const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value").set;
		setter.call(textarea, "新建副本即可");
		textarea.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
	});
	await dom.flush();
	const form = dom.container.querySelector('form[data-slot="thread-composer-card"]');
	await act(async () => {
		form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
	});
	await dom.flush();
	assert.deepEqual(promptCalls, [{ id: "thr-q", text: "新建副本即可", mode: "auto" }]);
});

test("F5: ThreadView shows human-readable prompt feedback without internal ids and dismisses on next event or timeout", async (t) => {
	const dom = setupDom(t);
	let modeToReturn = "queued_run";
	const origFetch = globalThis.fetch;
	globalThis.fetch = async (url) => {
		const urlStr = String(url);
		if (urlStr.includes("/events")) {
			return jsonResponse({ events: [], next_after: 0, has_more: false });
		}
		if (urlStr.includes("/history")) {
			return jsonResponse({ thread_id: "thr-f5", entries: [], state: "working" });
		}
		if (urlStr.includes("/usage")) {
			return jsonResponse({
				input_tokens: null,
				cached_tokens: null,
				output_tokens: null,
				cost_usd: null,
				observed_runs: 0,
				unobserved_runs: 0,
				unpriced_runs: 0,
			});
		}
		return jsonResponse({});
	};
	t.after(() => {
		globalThis.fetch = origFetch;
	});

	const detail = makeThreadDetail({
		id: "thr-f5",
		goal: "",
		status: "running",
		state: "working",
		active: true,
	});
	const baseProps = {
		threadId: "thr-f5",
		threadSummary: detail,
		detail,
		folders: [{ id: "fld-1", root_path: "D:\\Lavender" }],
		events: [],
		decisions: {},
		busyApprovalIds: {},
		approvalReceipts: {},
		onLoadDetail: async () => detail,
		onDecide: async () => {},
		onPromptThread: async () => ({ mode: modeToReturn, run_id: "run-f5" }),
		onCancelThread: async () => ({ cancelled: false, cancel_thread: false }),
		onAskRouter: () => {},
		onAskAboutApproval: () => {},
	};

	await dom.render(createElement(ThreadView, baseProps));
	await dom.flush();

	// Empty goal falls back to human-readable Chinese title instead of raw threadId
	const heading = dom.container.querySelector("header h1");
	assert.equal(heading?.textContent?.trim(), "未命名线程");
	assert.doesNotMatch(dom.container.textContent ?? "", /thr-f5/);

	const submitMessage = async (text) => {
		const textarea = dom.container.querySelector('textarea[aria-label="向线程发送指令"]');
		assert.ok(textarea);
		await act(async () => {
			const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value").set;
			setter.call(textarea, text);
			textarea.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
		});
		await dom.flush();
		const form = dom.container.querySelector('form[data-slot="thread-composer-card"]');
		await act(async () => {
			form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
		});
		await dom.flush();
	};

	// 1. queued_run shows "已排到下一轮" (never "queued_run") and clears on next non-echo event
	modeToReturn = "queued_run";
	await submitMessage("下一轮再跑");
	assert.equal(dom.container.querySelector('p[role="status"]')?.textContent?.trim(), "已排到下一轮");
	assert.doesNotMatch(dom.container.textContent ?? "", /queued_run|queued_steer/);

	await dom.render(
		createElement(ThreadView, {
			...baseProps,
			events: [
				{
					id: 501,
					conversation_id: "thread:thr-f5",
					kind: "worker.progress",
					trust: "core",
					created_at: "2026-12-03T01:00:00Z",
					payload: { thread_id: "thr-f5", message: 'Pi tool read started: {"path": "README.md"}' },
				},
			],
		}),
	);
	await dom.flush();
	assert.equal(dom.container.querySelector('p[role="status"]'), null);

	// 2. queued_steer shows "已发送给当前轮" (never "queued_steer") and auto-dismisses after timeout
	const origSetTimeout = dom.window.setTimeout;
	const scheduledDismiss = [];
	dom.window.setTimeout = (cb, ms, ...args) => {
		if (ms >= 3000) {
			scheduledDismiss.push(cb);
			return 9999;
		}
		return origSetTimeout.call(dom.window, cb, ms, ...args);
	};
	t.after(() => {
		dom.window.setTimeout = origSetTimeout;
	});

	modeToReturn = "queued_steer";
	await submitMessage("顺便检查单测");
	assert.equal(dom.container.querySelector('p[role="status"]')?.textContent?.trim(), "已发送给当前轮");
	assert.doesNotMatch(dom.container.textContent ?? "", /queued_run|queued_steer/);
	assert.ok(scheduledDismiss.length >= 1, "Prompt feedback must schedule auto-dismiss timer");

	await act(async () => {
		scheduledDismiss.at(-1)();
	});
	assert.equal(dom.container.querySelector('p[role="status"]'), null);
});
