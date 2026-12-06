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
let StatusMark;
let ThreadStatusBall;
let ThreadView;
let ThreadContextPanel;
let RightPanel;
let DiffBlock;
let parseDiff;
let TaskDetail;

try {
	const reactMod = await import("react");
	const reactDomClientMod = await import("react-dom/client");
	const statusMarkMod = await import("../src/components/status-mark.tsx");
	const sidebarHelpersMod = await import("../src/SidebarHelpers.tsx");
	const threadViewMod = await import("../src/ThreadView.tsx");
	const threadContextMod = await import("../src/ThreadContextPanel.tsx");
	const rightPanelMod = await import("../src/RightPanel.tsx");
	const panelMod = await import("../src/panel.ts");
	const taskDetailMod = await import("../src/TaskDetail.tsx");
	act = reactMod.act;
	createElement = reactMod.createElement;
	createRoot = reactDomClientMod.createRoot;
	StatusMark = statusMarkMod.StatusMark;
	ThreadStatusBall = sidebarHelpersMod.ThreadStatusBall;
	ThreadView = threadViewMod.default;
	ThreadContextPanel = threadContextMod.default;
	RightPanel = rightPanelMod.default;
	DiffBlock = rightPanelMod.DiffBlock;
	parseDiff = panelMod.parseDiff;
	TaskDetail = taskDetailMod.default;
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
	window.requestAnimationFrame = (cb) => {
		cb(0);
		return 1;
	};
	window.cancelAnimationFrame = () => {};

	const restores = [
		["IS_REACT_ACT_ENVIRONMENT", true],
		["window", window],
		["document", window.document],
		["navigator", window.navigator],
		["HTMLElement", window.HTMLElement],
		["HTMLInputElement", window.HTMLInputElement],
		["HTMLTextAreaElement", window.HTMLTextAreaElement],
		["Node", window.Node],
		["Element", window.Element],
		["Event", window.Event],
		["MouseEvent", window.MouseEvent],
		["KeyboardEvent", window.KeyboardEvent],
		["ResizeObserver", window.ResizeObserver],
		["getComputedStyle", window.getComputedStyle.bind(window)],
		["SVGElement", window.SVGElement],
		["requestAnimationFrame", window.requestAnimationFrame],
		["cancelAnimationFrame", window.cancelAnimationFrame],
	].map(([name, value]) => {
		const desc = Object.getOwnPropertyDescriptor(globalThis, name);
		Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
		return () => (desc ? Object.defineProperty(globalThis, name, desc) : delete globalThis[name]);
	});

	const container = window.document.getElementById("root");
	const root = createRoot(container);

	t.after(async () => {
		await act(async () => {
			root.unmount();
		});
		window.close();
		for (const undo of restores.reverse()) undo();
	});

	return {
		window,
		document: window.document,
		container,
		async render(element) {
			await act(async () => {
				root.render(element);
			});
		},
	};
}

function mockJsonFetch(t, handler) {
	const origFetch = globalThis.fetch;
	globalThis.fetch = async (url, init) => {
		const body = await handler(String(url), init);
		return {
			ok: true,
			status: 200,
			headers: { get: () => "application/json" },
			json: async () => body,
			text: async () => JSON.stringify(body),
		};
	};
	t.after(() => {
		globalThis.fetch = origFetch;
	});
}

test("StatusMark & ThreadStatusBall render Pine Pulse, destructive Badges, and muted idle mark", async (t) => {
	const dom = setupDom(t);

	await dom.render(createElement(StatusMark, { standing: undefined }));
	assert.equal(dom.container.innerHTML, "");

	const makeThread = (state, overrides = {}) => ({
		id: `thr-${state}`,
		folder_id: "fld-1",
		role: "writer",
		goal: "Slice 3 thread",
		status: state === "error" ? "failed" : state === "working" ? "running" : "completed",
		state,
		active: state !== "working",
		archived: false,
		pending_approvals: 0,
		created_at: "2026-12-06T09:00:00Z",
		latest_run: null,
		...overrides,
	});

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("working") }));
	assert.ok(dom.container.querySelector('[data-slot="status-mark"][data-standing="working"][data-thread-state="working"]'));
	assert.ok(dom.container.querySelector('[data-slot="pulse"]'));

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("needs_you") }));
	const waitsBadge = dom.container.querySelector('[data-slot="status-mark"][data-standing="waits"] [data-slot="badge"][data-variant="destructive"]');
	assert.ok(waitsBadge);
	assert.equal(waitsBadge.textContent.trim(), "!");

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("error", { state: undefined, status: "failed", active: false }) }));
	const failedBadge = dom.container.querySelector('[data-slot="status-mark"][data-standing="failed"] [data-slot="badge"][data-variant="destructive"]');
	assert.ok(failedBadge);
	assert.ok(failedBadge.querySelector("svg"));

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("done_unread", { active: false }) }));
	assert.ok(dom.container.querySelector('[data-slot="status-mark"][data-standing="unread"] [data-slot="badge"]'));

	await dom.render(createElement(ThreadStatusBall, { thread: makeThread("idle", { active: false }) }));
	assert.ok(dom.container.querySelector('[data-slot="status-mark"][data-standing="idle"] .bg-status-idle'));
});

test("ThreadView renders Pine Empty state, StreamdownMarkdown assistant output, and TraceCollapsible / Pulse work groups", async (t) => {
	const dom = setupDom(t);
	let eventsPayload = [];
	mockJsonFetch(t, (url) => {
		if (url.includes("/events")) {
			return { events: eventsPayload, last_event_id: eventsPayload.at(-1)?.id ?? 0 };
		}
		if (url.includes("/history")) return { entries: [] };
		if (url.includes("/usage")) return { input_tokens: 1200, output_tokens: 340, total_tokens: 1540 };
		return {};
	});

	const makeDetail = (id, overrides = {}) => ({
		id,
		folder_id: "fld-1",
		role: "writer",
		goal: "检查 Pine 线程流",
		status: "completed",
		state: "idle",
		active: false,
		archived: false,
		pending_approvals: 0,
		created_at: "2026-12-06T09:00:00Z",
		latest_run: null,
		approvals: [],
		runs: [],
		settings: { adapter: "codex_app_server" },
		...overrides,
	});

	const baseDetail = makeDetail("thr-s3-empty");
	const baseProps = {
		threadId: "thr-s3-empty",
		threadSummary: baseDetail,
		detail: baseDetail,
		folders: [{ id: "fld-1", root_path: "D:\\Lavender-pine" }],
		events: [],
		connected: true,
		decisions: {},
		busyApprovalIds: {},
		reconcileFailedApprovalIds: new Set(),
		approvalHints: {},
		approvalReceipts: {},
		approvalStateById: new Map(),
		approvalStateDecided: {},
		suppressedPendingApprovalIds: new Set(),
		cancelledThreadIds: new Set(),
		cancelledTaskIds: new Set(),
		detailError: null,
		onLoadDetail: async () => baseDetail,
		onDecide: async () => {},
		onPromptThread: async () => ({ queued: false, steered: false }),
		onUpdateThreadSettings: async () => baseDetail,
		onCancelThread: async () => ({ cancelled: true }),
		onAskRouter: () => {},
		onAskAboutApproval: () => {},
	};

	// 1. Empty state renders Pine Empty
	await dom.render(createElement(ThreadView, baseProps));
	assert.ok(dom.container.querySelector('[data-slot="empty"]'), "Empty thread should render Pine Empty");
	assert.match(dom.container.textContent, /在下方输入开始/);

	// 2. Populated stream: completed TraceCollapsible + StreamdownMarkdown assistant output
	eventsPayload = [
		{
			id: 1,
			conversation_id: "default",
			kind: "worker.progress",
			trust: "untrusted",
			created_at: "2026-12-06T09:01:00Z",
			payload: { thread_id: "thr-s3-done", run_id: "run-1", message: "读取 Sidebar.tsx", detail: "检查 624 行布局" },
		},
		{
			id: 2,
			conversation_id: "default",
			kind: "worker.progress",
			trust: "untrusted",
			created_at: "2026-12-06T09:01:05Z",
			payload: { thread_id: "thr-s3-done", run_id: "run-1", message: "校验 UI lint" },
		},
		{
			id: 3,
			conversation_id: "default",
			kind: "result.created",
			trust: "core",
			created_at: "2026-12-06T09:01:10Z",
			payload: {
				thread_id: "thr-s3-done",
				run_id: "run-1",
				summary: "已完成更新，费用约 $50 到 $60，详情见 `src/Sidebar.tsx`。",
			},
		},
	];

	const doneDetail = makeDetail("thr-s3-done");
	await dom.render(
		createElement(ThreadView, {
			...baseProps,
			threadId: "thr-s3-done",
			detail: doneDetail,
			threadSummary: doneDetail,
			events: eventsPayload,
		}),
	);

	// StreamdownMarkdown rendered inside assistant bubble with currency preserved
	const assistantMd = dom.container.querySelector('[data-slot="bubble"][data-variant="ghost"] [data-slot="markdown"]');
	assert.ok(assistantMd, "Assistant message should render via StreamdownMarkdown");
	assert.match(assistantMd.textContent, /\$50 到 \$60/);
	assert.equal(assistantMd.querySelector(".katex"), null, "Currency range must not trigger KaTeX");

	// TraceCollapsible renders and expands steps on click
	const collapsible = dom.container.querySelector('[data-slot="thread-work-collapsible"]');
	assert.ok(collapsible, "Finished work group should render TraceCollapsible");
	const trigger = collapsible.querySelector('[data-slot="trace-collapsible-trigger"]');
	assert.ok(trigger);
	assert.equal(trigger.textContent.trim(), "已完成 2 步");

	await act(async () => {
		trigger.click();
	});
	assert.match(collapsible.textContent, /读取 Sidebar\.tsx/);
	assert.match(collapsible.textContent, /校验 UI lint/);

	// 3. Running work group renders Pine Pulse (no old animate-pulse-steps dot)
	eventsPayload = [
		{
			id: 10,
			conversation_id: "default",
			kind: "worker.progress",
			trust: "untrusted",
			created_at: "2026-12-06T09:02:00Z",
			payload: { thread_id: "thr-s3-running", run_id: "run-2", message: "正在运行构建检查" },
		},
	];
	const runningDetail = makeDetail("thr-s3-running", {
		status: "running",
		state: "working",
		active: true,
		latest_run: { id: "run-2", status: "running", created_at: "2026-12-06T09:02:00Z", retry_count: 0 },
	});
	await dom.render(
		createElement(ThreadView, {
			...baseProps,
			threadId: "thr-s3-running",
			detail: runningDetail,
			threadSummary: runningDetail,
			events: eventsPayload,
		}),
	);
	const runningTrace = dom.container.querySelector('[data-slot="thread-work-running"]');
	assert.ok(runningTrace, "Running work group should render Trace");
	assert.ok(runningTrace.querySelector('[data-slot="pulse"]'), "Running work group should show Pine Pulse");
	assert.match(runningTrace.textContent, /正在运行构建检查/);
});

test("ThreadContextPanel renders solid bg-background, sized Skeleton while loading, and AlertAction on failure", async (t) => {
	const dom = setupDom(t);
	let retried = 0;

	await dom.render(
		createElement(ThreadContextPanel, {
			context: {
				id: "thr-1",
				name: "测试线程",
				status: "running",
				latestRun: { id: "r1", status: "running", isCurrent: true, createdAt: "2026-12-06T09:00:00Z" },
				artifacts: [],
			},
			drawer: false,
			approvals: [],
			receipts: {},
			decisions: {},
			busy: {},
			reconcileFailed: new Set(),
			loading: true,
			loadFailed: true,
			hasMore: false,
			onRetry: () => { retried += 1; },
			onMore: () => {},
			onDecide: async () => {},
			onRefresh: async () => {},
			onAskRouter: () => {},
			onOpenWorkers: () => {},
			onClose: () => {},
			onRestoreFocus: () => {},
		}),
	);

	const aside = dom.container.querySelector('aside[aria-label="线程状态"]');
	assert.ok(aside);
	assert.ok(aside.className.includes("bg-background"));
	assert.ok(!aside.className.includes("bg-background/95"));

	const skel = dom.container.querySelector('[data-slot="skeleton"][role="status"]');
	assert.ok(skel, "Loading state should render sized Skeleton");
	assert.ok(skel.className.includes("h-16") && skel.className.includes("w-full"));

	const retryBtn = dom.container.querySelector('[data-slot="alert-action"] button');
	assert.ok(retryBtn, "Load failure should place retry button in AlertAction");
	await act(async () => {
		retryBtn.click();
	});
	assert.equal(retried, 1);
});

test("RightPanel renders DiffBlock via CodeBlock, BrowserPanel via Empty, and TaskProgressPanel via Card + Progress", async (t) => {
	const dom = setupDom(t);

	// 1. DiffBlock on CodeBlock
	await dom.render(
		createElement(DiffBlock, {
			diff: [
				{ type: "hunk", text: "@@ -1,2 +1,2 @@" },
				{ type: "del", text: "-const oldVal = 1;" },
				{ type: "add", text: "+const newVal = 2;" },
			],
		}),
	);
	assert.ok(dom.container.querySelector('[data-slot="code-block"][aria-label="改动"]'));
	assert.ok(dom.container.querySelector('[data-slot="code-block-line"][data-variant="added"]'));
	assert.ok(dom.container.querySelector('[data-slot="code-block-line"][data-variant="removed"]'));

	// 2. BrowserPanel uses Pine Empty & solid bg-background + Button close control
	await dom.render(
		createElement(RightPanel, {
			content: { kind: "browser" },
			onDecide: async () => {},
			onConnect: () => {},
			onOpenArtifact: () => {},
			maximized: false,
			onToggleMaximize: () => {},
			onClose: () => {},
		}),
	);
	const aside = dom.container.querySelector('aside[aria-label="浏览器"]');
	assert.ok(aside.className.includes("bg-background") && !aside.className.includes("bg-background/95"));
	assert.ok(dom.container.querySelector('[data-slot="empty"]'));
	assert.ok(dom.container.querySelector('button[data-slot="button"][aria-label="关闭面板"]'));

	// 3. TaskProgressPanel uses Card + Progress + Pulse
	await dom.render(
		createElement(RightPanel, {
			content: { kind: "task", taskId: "task-1" },
			task: {
				task: { id: "task-1", goal: "迁移进度面板", status: "running", created_at: "2026-12-06T09:00:00Z" },
				brief: {
					id: "b1",
					task_id: "task-1",
					version: 1,
					goal: "迁移进度面板",
					context: { steps: [{ title: "第一步", status: "done" }, { title: "第二步", status: "running" }] },
					created_at: "2026-12-06T09:00:00Z",
				},
				runs: [{ id: "run-1", task_id: "task-1", status: "running", retry_count: 0, created_at: "2026-12-06T09:00:00Z" }],
			},
			liveEvents: [],
			decisions: {},
			onDecide: async () => {},
			onConnect: () => {},
			onOpenArtifact: () => {},
			maximized: false,
			onToggleMaximize: () => {},
			onClose: () => {},
		}),
	);
	assert.ok(dom.container.querySelector('[data-slot="card"][aria-label="运行记录"]'));
	assert.ok(dom.container.querySelector('[data-slot="progress"]'));
	assert.ok(dom.container.querySelector('[data-slot="pulse"]'));
});

test("TaskDetail renders StreamdownMarkdown, Pine InputGroup composer, and submits instructions", async (t) => {
	const dom = setupDom(t);
	const sent = [];

	await dom.render(
		createElement(TaskDetail, {
			taskId: "task-42",
			detail: {
				task: { id: "task-42", goal: "统一任务详情页", status: "running", created_at: "2026-12-06T09:00:00Z" },
				briefs: [{
					id: "br-1",
					task_id: "task-42",
					version: 1,
					goal: "统一任务详情页",
					context: { instructions: "使用 Pine 原语" },
					verify: [["npm test", "全通过"]],
					created_at: "2026-12-06T09:00:00Z",
				}],
				runs: [{ id: "r-1", task_id: "task-42", status: "running", retry_count: 0, created_at: "2026-12-06T09:00:00Z" }],
				approvals: [],
				events: [
					{
						id: 1,
						kind: "worker.result",
						created_at: "2026-12-06T09:01:00Z",
						payload: { task_id: "task-42", summary: "已升级 `TaskDetail.tsx`。" },
					},
				],
			},
			taskView: null,
			liveEvents: [],
			decisions: {},
			onDecide: async () => {},
			onOpenArtifact: () => {},
			onSendInstruction: async (id, text) => {
				sent.push({ id, text });
			},
		}),
	);

	assert.ok(dom.container.querySelector('article[aria-label="任务布置"].task-brief-card'));
	assert.ok(dom.container.querySelector('[data-slot="markdown"]'), "TaskDetail should render markdown via StreamdownMarkdown");
	assert.ok(dom.container.querySelector('[data-slot="input-group"]'), "TaskDetail composer should use Pine InputGroup");

	const textarea = dom.container.querySelector('textarea[aria-label="追加指令"]');
	assert.ok(textarea);

	const nativeSetter = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value").set;
	await act(async () => {
		nativeSetter.call(textarea, "请补齐单元测试");
		textarea.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
	});

	const submitBtn = dom.container.querySelector('button[type="submit"][aria-label="发送指令"]');
	assert.ok(submitBtn && !submitBtn.disabled);
	await act(async () => {
		submitBtn.click();
	});

	assert.deepEqual(sent, [{ id: "task-42", text: "请补齐单元测试" }]);
});

test("DiffBlock strips leading +/- and context space from rendered lines while keeping rawCopy intact", async (t) => {
	const dom = setupDom(t);
	let copiedText = null;
	Object.defineProperty(dom.window.navigator, "clipboard", {
		configurable: true,
		value: {
			writeText: async (value) => {
				copiedText = value;
			},
		},
	});

	const rawDiff = [
		"--- a/src/demo.ts",
		"+++ b/src/demo.ts",
		"@@ -1,4 +1,5 @@",
		" const keep = 1;",
		"  const indented = 2;",
		"-const oldVal = 1;",
		"+const newVal = 2;",
		"+",
	].join("\n");

	await dom.render(createElement(DiffBlock, { diff: parseDiff(rawDiff) }));

	const lines = Array.from(dom.container.querySelectorAll('[data-slot="code-block-line"]'));
	assert.equal(lines.length, 8);

	const lineData = lines.map((el) => ({
		variant: el.getAttribute("data-variant"),
		text: el.querySelector('[data-slot="code-block-line-content"]')?.textContent ?? "",
	}));

	assert.deepEqual(lineData, [
		{ variant: "highlighted", text: "--- a/src/demo.ts" },
		{ variant: "highlighted", text: "+++ b/src/demo.ts" },
		{ variant: "highlighted", text: "@@ -1,4 +1,5 @@" },
		{ variant: "default", text: "const keep = 1;" },
		{ variant: "default", text: " const indented = 2;" },
		{ variant: "removed", text: "const oldVal = 1;" },
		{ variant: "added", text: "const newVal = 2;" },
		{ variant: "added", text: "\n" },
	]);

	const copyBtn = dom.container.querySelector('[data-slot="code-block-copy-button"]');
	assert.ok(copyBtn, "DiffBlock should expose copy button");
	await act(async () => {
		copyBtn.click();
	});
	assert.equal(copiedText, rawDiff, "Copy button must preserve original unified diff markers");
});

test("ThreadView completed work group error step removes unconditional text-foreground so TraceTitle inherits text-destructive", async (t) => {
	const dom = setupDom(t);
	const eventsPayload = [
		{
			id: 101,
			conversation_id: "default",
			kind: "worker.progress",
			trust: "untrusted",
			created_at: "2026-12-06T09:10:00Z",
			payload: { thread_id: "thr-s3-err", run_id: "run-err", message: "读取 RightPanel.tsx" },
		},
		{
			id: 102,
			conversation_id: "default",
			kind: "worker.progress",
			trust: "untrusted",
			created_at: "2026-12-06T09:10:02Z",
			payload: { thread_id: "thr-s3-err", run_id: "run-err", message: "Pi tool bash failed: npm test" },
		},
		{
			id: 103,
			conversation_id: "default",
			kind: "result.created",
			trust: "core",
			created_at: "2026-12-06T09:10:05Z",
			payload: { thread_id: "thr-s3-err", run_id: "run-err", summary: "检查完成，存在一步失败。" },
		},
	];
	mockJsonFetch(t, (url) => {
		if (url.includes("/events")) {
			return { events: eventsPayload, last_event_id: 103 };
		}
		if (url.includes("/history")) return { entries: [] };
		if (url.includes("/usage")) return { input_tokens: 100, output_tokens: 50, total_tokens: 150 };
		return {};
	});

	const detail = {
		id: "thr-s3-err",
		folder_id: "fld-1",
		role: "writer",
		goal: "验证异常步骤颜色继承",
		status: "completed",
		state: "idle",
		active: false,
		archived: false,
		pending_approvals: 0,
		created_at: "2026-12-06T09:10:00Z",
		latest_run: null,
		approvals: [],
		runs: [],
		settings: { adapter: "codex_app_server" },
	};

	await dom.render(
		createElement(ThreadView, {
			threadId: "thr-s3-err",
			threadSummary: detail,
			detail,
			folders: [{ id: "fld-1", root_path: "D:\\Lavender-pine" }],
			events: eventsPayload,
			connected: true,
			decisions: {},
			busyApprovalIds: {},
			reconcileFailedApprovalIds: new Set(),
			approvalHints: {},
			approvalReceipts: {},
			approvalStateById: new Map(),
			approvalStateDecided: {},
			suppressedPendingApprovalIds: new Set(),
			cancelledThreadIds: new Set(),
			cancelledTaskIds: new Set(),
			detailError: null,
			onLoadDetail: async () => detail,
			onDecide: async () => {},
			onPromptThread: async () => ({ queued: false, steered: false }),
			onUpdateThreadSettings: async () => detail,
			onCancelThread: async () => ({ cancelled: true }),
			onAskRouter: () => {},
			onAskAboutApproval: () => {},
		}),
	);

	const collapsible = dom.container.querySelector('[data-slot="thread-work-collapsible"]');
	assert.ok(collapsible, "Completed work group with error step should render TraceCollapsible");
	const trigger = collapsible.querySelector('[data-slot="trace-collapsible-trigger"]');
	assert.ok(trigger);
	assert.equal(trigger.textContent.trim(), "已完成 2 步（含异常）");
	assert.equal(trigger.querySelector('[data-slot="trace-line"]')?.getAttribute("data-status"), "error");

	await act(async () => {
		trigger.click();
	});

	const stepLines = Array.from(
		collapsible.querySelectorAll('[data-slot="trace-collapsible-content"] [data-slot="trace-line"]'),
	);
	assert.equal(stepLines.length, 2);

	const normalLine = stepLines[0];
	const errorLine = stepLines[1];
	assert.equal(normalLine.getAttribute("data-status"), null);
	assert.equal(errorLine.getAttribute("data-status"), "error");
	assert.ok(
		errorLine.className.includes("data-[status=error]:text-destructive"),
		"Error TraceLine should carry destructive color rule",
	);

	const errorTitle = errorLine.querySelector('[data-slot="trace-title"]');
	assert.ok(errorTitle);
	assert.equal(errorTitle.textContent.trim(), "执行命令失败 npm test");
	assert.ok(
		!errorTitle.className.split(/\s+/).includes("text-foreground"),
		"Error step TraceTitle must not override TraceLine text-destructive with text-foreground",
	);

	const normalTitle = normalLine.querySelector('[data-slot="trace-title"]');
	assert.ok(normalTitle);
	assert.equal(normalTitle.textContent.trim(), "读取 RightPanel.tsx");
	assert.ok(!normalTitle.className.split(/\s+/).includes("text-foreground"));
});

