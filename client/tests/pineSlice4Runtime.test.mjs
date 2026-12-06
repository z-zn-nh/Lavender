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
let Card;
let CardContent;
let SettingsDialog;
let SearchDialog;
let PageView;
let PanelView;
let WorkersDialog;
let CardRenderer;

try {
	const reactMod = await import("react");
	const reactDomClientMod = await import("react-dom/client");
	const cardMod = await import("../src/components/ui/card.tsx");
	const settingsMod = await import("../src/SettingsDialog.tsx");
	const searchMod = await import("../src/SearchDialog.tsx");
	const pageViewMod = await import("../src/PageView.tsx");
	const panelViewMod = await import("../src/PanelView.tsx");
	const workersMod = await import("../src/WorkersDialog.tsx");
	const cardRendererMod = await import("../src/cards/CardRenderer.tsx");
	act = reactMod.act;
	createElement = reactMod.createElement;
	createRoot = reactDomClientMod.createRoot;
	Card = cardMod.Card;
	CardContent = cardMod.CardContent;
	SettingsDialog = settingsMod.default;
	SearchDialog = searchMod.default;
	PageView = pageViewMod.default;
	PanelView = panelViewMod.default;
	WorkersDialog = workersMod.default;
	CardRenderer = cardRendererMod.CardRenderer;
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
	window.HTMLElement.prototype.scrollIntoView = () => {};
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
		["HTMLButtonElement", window.HTMLButtonElement],
		["HTMLFormElement", window.HTMLFormElement],
		["HTMLInputElement", window.HTMLInputElement],
		["HTMLTextAreaElement", window.HTMLTextAreaElement],
		["Node", window.Node],
		["DocumentFragment", window.DocumentFragment],
		["NodeFilter", window.NodeFilter],
		["MutationObserver", window.MutationObserver],
		["Element", window.Element],
		["Event", window.Event],
		["CustomEvent", window.CustomEvent],
		["FocusEvent", window.FocusEvent],
		["MouseEvent", window.MouseEvent],
		["KeyboardEvent", window.KeyboardEvent],
		["PointerEvent", window.MouseEvent],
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
		async flush() {
			await act(async () => {
				await new Promise((resolve) => setTimeout(resolve, 0));
			});
		},
	};
}

function setInputValue(window, input, value) {
	const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
	setter.call(input, value);
	input.dispatchEvent(new window.Event("input", { bubbles: true }));
}

test("Card renders stock Pine card without legacy data-variant attribute", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	await env.render(createElement(Card, { size: "sm" }, createElement(CardContent, null, "Pine card")));
	const card = env.container.querySelector('[data-slot="card"]');
	assert.ok(card, "Card renders with data-slot=card");
	assert.equal(card.getAttribute("data-size"), "sm");
	assert.equal(card.getAttribute("data-variant"), null, "legacy tray data-variant must be retired");
});

test("SettingsDialog renders Pine Switch, SVG swatch dots without inline style, and Empty for persona", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	let savedValue = null;
	t.mock.method(globalThis, "fetch", async (url, init = {}) => {
		if (String(url).endsWith("/settings/event-screening") && init.method === "PATCH") {
			savedValue = JSON.parse(init.body).allow_main_model;
			return Response.json({ allow_main_model: savedValue });
		}
		return Response.json({ allow_main_model: false });
	});

	const changedThemes = [];
	const changedColors = [];
	await env.render(
		createElement(SettingsDialog, {
			page: "settings",
			connected: true,
			theme: "dark",
			colorTheme: "default",
			onChangeTheme: (next) => changedThemes.push(next),
			onChangeColorTheme: (next) => changedColors.push(next),
			onClose: () => {},
		}),
	);
	await env.flush();

	const dialog = env.document.querySelector('[role="dialog"]');
	assert.ok(dialog, "SettingsDialog renders open dialog");
	const colorGroup = dialog.querySelector('[role="radiogroup"][aria-label="配色主题"]');
	assert.ok(colorGroup, "Color theme radiogroup renders");
	assert.equal(colorGroup.querySelectorAll("[style]").length, 0, "ThemeDots must render SVG circles without inline style");
	assert.ok(colorGroup.querySelectorAll("svg circle").length >= 3, "ThemeDots renders SVG circles");

	const lightBtn = [...dialog.querySelectorAll('[aria-label="外观模式"] [data-slot="toggle-group-item"]')]
		.find((el) => el.textContent?.includes("亮色"));
	assert.ok(lightBtn, "Light mode ToggleGroupItem renders");
	await act(async () => {
		lightBtn.click();
	});
	assert.deepEqual(changedThemes, ["light"]);

	const switchEl = dialog.querySelector('[data-slot="switch"][role="switch"]');
	assert.ok(switchEl, "Flash fallback renders Pine Radix Switch");
	assert.equal(switchEl.getAttribute("aria-checked"), "false");
	await act(async () => {
		switchEl.click();
	});
	await env.flush();
	assert.equal(savedValue, true, "Clicking Pine Switch persists allow_main_model=true");
	assert.equal(switchEl.getAttribute("aria-checked"), "true");

	await env.render(
		createElement(SettingsDialog, {
			page: "persona",
			connected: true,
			onClose: () => {},
		}),
	);
	assert.ok(env.document.querySelector('[data-slot="empty"]'), "Persona page renders Pine Empty state");
});

test("SearchDialog filters results via Pine CommandDialog, handles Empty state and on-demand Calendar popover", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	const pickedTasks = [];
	const tasks = [
		{
			task: { id: "t-1", goal: "整理周报草稿", status: "completed", created_at: "2026-05-10T09:00:00Z" },
			archived_at: null,
		},
	];
	await env.render(
		createElement(SearchDialog, {
			open: true,
			collapsed: false,
			onOpenChange: () => {},
			tasks,
			archivedTasks: [],
			automations: [],
			events: [],
			threads: [],
			folders: [],
			onSelectTask: (id) => pickedTasks.push(id),
			onNavigate: () => {},
			onGoChat: () => {},
			onOpenSettings: () => {},
		}),
	);

	const command = env.document.querySelector('[data-slot="command"]');
	assert.ok(command, "SearchDialog uses Pine Command");
	const inputGroup = command.querySelector('[data-slot="input-group"]');
	assert.ok(inputGroup, "CommandInput uses Pine InputGroup");
	const input = command.querySelector('input[data-slot="command-input"]');
	assert.ok(input, "CommandInput mounts input");
	assert.ok(command.querySelector('[data-slot="kbd"]'), "Footer renders Pine Kbd hints");

	await act(async () => {
		setInputValue(env.window, input, "周报");
	});
	const option = command.querySelector('[data-slot="command-item"]');
	assert.ok(option?.textContent?.includes("整理周报草稿"), "Matching task appears in search results");
	assert.ok(option.querySelector("mark"), "Matched query text is highlighted in <mark>");

	await act(async () => {
		option.click();
	});
	assert.deepEqual(pickedTasks, ["t-1"]);

	await act(async () => {
		setInputValue(env.window, input, "绝对不存在的关键词xyz");
	});
	assert.ok(command.querySelector('[data-slot="empty"]'), "No-match query renders Pine Empty");

	// Date calendar is tucked inside a Popover (not always visible)
	assert.equal(env.document.querySelector('[aria-label="日期选择器"]'), null, "Calendar is closed until date filter button is clicked");
	const dateTrigger = command.querySelector('button[aria-label="按日期筛选"]');
	assert.ok(dateTrigger, "Date filter trigger renders");
	await act(async () => {
		dateTrigger.click();
	});
	const datePopover = env.document.querySelector('[aria-label="日期选择器"]');
	assert.ok(datePopover, "Clicking date trigger opens Calendar popover");
	const dayBtn = datePopover.querySelector('button[data-day]');
	assert.ok(dayBtn, "Calendar renders day buttons");
	await act(async () => {
		dayBtn.click();
	});
	assert.ok(command.textContent.includes("日期："), "Selecting a calendar day activates date filter label");
});

test("PageView renders Library ItemGroup rows, Empty tab, and Automation Pine Checkbox + Alert", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	const clickedTasks = [];
	const tasks = [
		{
			task: { id: "task-1", goal: "完成 Pine Slice 4 视觉收尾", status: "completed", created_at: "2026-05-12T10:00:00Z" },
			archived_at: "2026-05-12T12:00:00Z",
		},
	];
	await env.render(
		createElement(PageView, {
			kind: "library",
			tasks,
			archivedTasks: [],
			automations: [],
			onTask: (id) => clickedTasks.push(id),
		}),
	);

	assert.ok(env.container.querySelector('[data-slot="item-group"]'), "Library renders Pine ItemGroup");
	const row = env.container.querySelector('button[data-slot="item"]');
	assert.ok(row?.textContent?.includes("完成 Pine Slice 4 视觉收尾"));
	await act(async () => {
		row.click();
	});
	assert.deepEqual(clickedTasks, ["task-1"]);

	const fileTab = [...env.container.querySelectorAll('[data-slot="toggle-group-item"]')]
		.find((el) => el.textContent?.trim() === "文件");
	assert.ok(fileTab);
	await act(async () => {
		fileTab.click();
	});
	assert.ok(env.container.querySelector('[data-slot="empty"]')?.textContent?.includes("文件即将接入"));

	const deterministicCalls = [];
	await env.render(
		createElement(PageView, {
			kind: "automation",
			tasks: [],
			archivedTasks: [],
			automations: [
				{
					id: "auto-1",
					name: "关键邮件提醒",
					enabled: true,
					trigger_kind: "event",
					action_kind: "router_work",
					trigger: { source: "mail", include: ["发布"], deterministic: false },
					action: {},
					source_status: "blocked",
					blocked_reason: "缺少用户设定",
				},
			],
			onTask: () => {},
			onDeterministicRule: async (item, checked) => {
				deterministicCalls.push([item.id, checked]);
			},
		}),
	);
	assert.ok(env.container.querySelector('[data-slot="checkbox"]'), "Automation row uses Pine Checkbox");
	assert.ok(env.container.querySelector('[data-slot="alert"]')?.textContent?.includes("缺少用户设定"), "Blocked automation renders Pine Alert");
	assert.equal(deterministicCalls.length, 0);
});

test("PanelView and WorkersDialog render Pine Card, Skeleton, AlertAction, and Empty states", { concurrency: false }, async (t) => {
	const env = setupDom(t);
	t.mock.method(globalThis, "fetch", async () => Response.json({ detail: "boom" }, { status: 500 }));

	await env.render(
		createElement(PanelView, {
			panelId: "rss-demo",
			cachedPanel: null,
			onAskRouter: () => {},
		}),
	);
	await env.flush();

	assert.ok(env.container.querySelector('[data-slot="card"]'), "PanelView renders Pine Card header");
	assert.ok(env.container.querySelector('[data-slot="alert-action"]'), "PanelView error alert renders AlertAction retry");
	assert.ok(env.container.querySelector('[data-slot="empty"]'), "PanelView empty error state renders Pine Empty");

	await env.render(
		createElement(WorkersDialog, {
			open: true,
			onOpenChange: () => {},
			workers: [],
			activeCount: 0,
			loading: false,
			loadError: null,
			onRetry: async () => {},
			onPauseWorker: async () => ({}),
			onResumeWorker: async () => ({}),
		}),
	);
	const workersDialog = env.document.querySelector('[role="dialog"]');
	assert.ok(workersDialog?.querySelector('[data-slot="empty"]')?.textContent?.includes("暂无后台 Worker"));
	assert.ok(workersDialog?.querySelector('[data-slot="dialog-footer"]'), "WorkersDialog places close action in DialogFooter");
});

test("CardRenderer selectable item and multi_select Item asChild > Button allow long text wrapping without whitespace-nowrap", async (t) => {
	const env = setupDom(t);
	const longItemTitle = "超长单选方案标题：在窄卡片中必须自动换行，不得因 Button 的 whitespace-nowrap 被横向裁切";
	const longMultiLabel = "超长多选条目文本：包含较长中文说明以确保 Item asChild 合并 Button 后依然可以自然换行";

	await env.render(
		createElement(CardRenderer, {
			spec: {
				id: "card-wrap-runtime",
				title: "长文本选项换行验证",
				body: {
					layout: "stack",
					children: [
						{
							type: "item_row",
							field: "plan",
							value: "plan-a",
							title: longItemTitle,
							subtitle: "副标题说明同样需要正常换行而不被裁切",
						},
						{
							type: "multi_select",
							field: "extras",
							label: "多选配置",
							options: [{ value: "opt-1", label: longMultiLabel }],
						},
					],
				},
			},
		}),
	);

	const itemButtons = Array.from(env.container.querySelectorAll('button[data-slot="item"]'));
	assert.equal(itemButtons.length, 2, "Both selectable item and multi_select option should render button[data-slot=item]");

	for (const btn of itemButtons) {
		const classes = btn.className.split(/\s+/);
		assert.ok(classes.includes("whitespace-normal"), "Merged Item+Button must carry whitespace-normal");
		assert.ok(!classes.includes("whitespace-nowrap"), "twMerge must strip Button whitespace-nowrap in favor of whitespace-normal");
		const content = btn.querySelector('[data-slot="item-content"]');
		assert.ok(content?.className.split(/\s+/).includes("min-w-0"), "ItemContent must carry min-w-0 to allow flex wrapping");
		const title = btn.querySelector('[data-slot="item-title"]');
		assert.ok(title?.className.split(/\s+/).includes("line-clamp-none"), "ItemTitle must override line-clamp-1 for multi-line wrap");
	}

	assert.ok(itemButtons[0].textContent.includes(longItemTitle));
	assert.ok(itemButtons[1].textContent.includes(longMultiLabel));

	// Clicking multi_select option toggles active state cleanly
	await act(async () => {
		itemButtons[1].click();
	});
	assert.equal(itemButtons[1].getAttribute("data-variant"), "muted");
});

test("PageView connectors RSS binding form uses Radix ui/select with 1px focus ring and zero native select tags", async (t) => {
	const env = setupDom(t);
	const origFetch = globalThis.fetch;
	globalThis.fetch = async () => ({
		ok: true,
		status: 200,
		json: async () => ({ bindings: [], watches: [], folders: [], environment: [], status: { configured: false, enabled: false } }),
	});
	t.after(() => {
		globalThis.fetch = origFetch;
	});

	await env.render(
		createElement(PageView, {
			kind: "connectors",
			tasks: [
				{
					task: {
						id: "task-rss-1",
						goal: "整理每日 RSS 摘要",
						kind: "single_step",
						status: "open",
						created_at: "2026-12-06T09:00:00Z",
						archived_at: null,
						parent_task_id: null,
					},
					brief: { id: "br-1", task_id: "task-rss-1", version: 1, goal: "整理每日 RSS 摘要", created_at: "2026-12-06T09:00:00Z" },
					dossier_stage: "active",
					archived_at: null,
				},
			],
			archivedTasks: [],
			automations: [],
			onTask: () => {},
		}),
	);

	assert.equal(env.container.querySelectorAll("select").length, 0, "PageView connectors must not render native <select>");
	const triggers = Array.from(env.container.querySelectorAll('[data-slot="select-trigger"]'));
	assert.equal(triggers.length, 2, "RSS binding form should render 2 Radix Select triggers (匹配范围 & 目标卷宗)");
	assert.equal(triggers[0].getAttribute("aria-label"), "匹配范围");
	assert.equal(triggers[1].getAttribute("aria-label"), "目标卷宗");
	for (const trigger of triggers) {
		assert.ok(trigger.className.includes("focus-visible:ring-1"), "SelectTrigger should use 1px focus-visible ring");
		assert.ok(!trigger.className.includes("focus-visible:ring-3"), "SelectTrigger must not use legacy ring-3");
	}
});

