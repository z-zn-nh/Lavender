import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
	chatHandles,
	handlePromotionFeedback,
	isPromotableHandlePayload,
	resolveHandlePromotionState,
} from "../src/api.ts";
import { buildTaskStream, cooldownCards, cooldownFeedback, cooldownSubmission } from "../src/taskDetailModel.ts";

test("cooldown cards require core trust, deduplicate by episode and close only on trusted decisions", () => {
	const event = (id, kind, trust, payload) => ({ id, kind, trust, payload, created_at: "2030-01-01", conversation_id: "default" });
	const payload = { episode: "epoch", task_id: "task", reason: "403", requires_config_fix: true,
		choices: { wait: false, switch: ["configured"], api: true }, max_cost_usd: 0.25 };
	const records = [event(1, "adapter.cooldown", "untrusted", payload), event(2, "adapter.cooldown", "core", payload),
		event(3, "adapter.cooldown", "core", payload), event(4, "adapter.cooldown_chosen", "untrusted", { episode: "epoch" })];
	const [card] = [...cooldownCards(records).values()];
	assert.equal(cooldownCards(records).size, 1);
	assert.equal(card.closed, false);
	assert.equal(card.wait, false);
	assert.deepEqual(card.adapters, ["configured"]);
	assert.equal(card.budget, 0.25);
	const approval = { id: "approval", created_at: "2030-01-01T00:00:00Z", conversation_id: "default",
		tool_name: "subscription_api_spend", arguments: { task_id: "task", episode: "epoch", brief_id: "brief",
			budget: { max_cost_usd: 0.25 }, description: "Continue once with the pay-as-you-go API." },
		action_tiers: ["spend"], message_ids: [], handle_id: null, task_id: "task", status: "pending" };
	records.push(event(5, "approvals.created", "untrusted", { ...approval, id: "other", task_id: "different-task" }));
	assert.equal(cooldownCards(records).get(2).approval, null);
	records.push(event(6, "approvals.created", "untrusted", approval));
	assert.deepEqual(cooldownCards(records).get(2).approval, { id: "approval", kind: "api" });
	const denied = [...records, event(7, "approval.decided", "user_typed", { ...approval, status: "denied" })];
	assert.equal(cooldownCards(denied).get(2).approval, null);
	assert.equal(cooldownCards(denied).get(2).closed, false);
	records.push(event(7, "approval.decided", "user_typed", { ...approval, status: "approved" }));
	records.push(event(8, "adapter.cooldown_chosen", "user_typed", { episode: "epoch" }));
	assert.equal(cooldownCards(records).get(2).approval, null);
	assert.equal(cooldownCards(records).get(2).closed, true);
});

test("a cooldown switch only shows queued for a Run, not a reused approval", () => {
	const event = (id, kind, trust, payload) => ({ id, kind, trust, payload, created_at: "2030-01-01", conversation_id: "default" });
	const records = [event(1, "adapter.cooldown", "core", { episode: "epoch", task_id: "task", choices: { switch: ["fallback"] } })];
	const card = () => cooldownCards(records).get(1);
	const waiting = cooldownSubmission("cooldown_switch", { approval_id: "original", approval_kind: "original_outsource" });
	assert.deepEqual(cooldownFeedback(card(), waiting), { queued: false, pending: true, message: "请先处理原委托，尚未切换" });
	const queued = cooldownSubmission("cooldown_switch", { run_id: "run" });
	assert.deepEqual(cooldownFeedback(card(), queued), { queued: true, pending: false, message: "已排队" });
	assert.throws(() => cooldownSubmission("cooldown_switch", {}), /未收到/);

	records.push(event(2, "approval.decided", "untrusted", { id: "original", status: "approved" }));
	assert.equal(cooldownFeedback(card(), waiting).pending, true);
	records.push(event(3, "approval.decided", "user_typed", { id: "original", status: "approved" }));
	assert.deepEqual(cooldownFeedback(card(), waiting), { queued: false, pending: false, message: "原委托已批准；如需切换，请再次点击" });
	assert.equal(card().closed, false);
});

test("switch approval replay and rejection or expiry never show a queued Run", () => {
	const event = (id, kind, trust, payload) => ({ id, kind, trust, payload, created_at: "2030-01-01", conversation_id: "default" });
	const records = [event(1, "adapter.cooldown", "core", { episode: "epoch", task_id: "task", choices: { switch: ["fallback"] } })];
	const card = () => cooldownCards(records).get(1);
	const approval = { id: "switch", tool_name: "external_outsource", task_id: "task", status: "pending",
		action_tiers: ["spend"], arguments: { cooldown_episode: "epoch", adapters: ["fallback"] } };
	records.push(event(2, "approvals.created", "untrusted", { ...approval, arguments: { cooldown_episode: "other" } }));
	assert.equal(card().approval, null);
	records.push(event(3, "approvals.created", "untrusted", approval));
	assert.deepEqual(cooldownFeedback(card(), null), { queued: false, pending: true, message: "等待切换确认，尚未切换" });
	const waiting = cooldownSubmission("cooldown_switch", { approval_id: "switch", approval_kind: "switch" });
	records.push(event(4, "approval.decided", "user_typed", { ...approval, status: "denied" }));
	assert.equal(card().closed, false);
	assert.deepEqual(cooldownFeedback(card(), waiting), { queued: false, pending: false, message: "已拒绝，尚未切换" });
	records.push(event(5, "subscription.cooldown", "core", { previous_episode: "epoch" }));
	assert.equal(card().closed, true);
	assert.deepEqual(cooldownFeedback(card(), waiting), { queued: false, pending: false, message: "" });
});

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const css = read("../src/index.css");
const sidebar = read("../src/Sidebar.tsx");
const taskDetail = read("../src/TaskDetail.tsx");
const useWorkspace = read("../src/useWorkspace.ts");

test("fix39 sidebar keeps top nav (without automation) + Connectors footer + Settings + Threads menu Workers", () => {
	assert.match(sidebar, /onNavigate\("plugins"\)/);
	assert.match(sidebar, /onNavigate\("library"\)/);
	assert.doesNotMatch(sidebar, /onNavigate\("automation"\)/);
	assert.match(sidebar, /onNavigate\("connectors"\)/);
	assert.match(sidebar, /onOpenWorkers\(\)/);
	assert.match(sidebar, /<SidebarFooter[^>]*>[\s\S]*?onOpenSettings\?\.\("settings"\)[\s\S]*?<span>设置<\/span>[\s\S]*?onNavigate\("connectors"\)[\s\S]*?<span className="sr-only">连接器<\/span>[\s\S]*?<\/SidebarFooter>/);
	assert.match(app, /aria-label="设置"\s+className="sidebar-settings-toggle absolute bottom-2 left-3 z-50/);
});

const workspaceModel = read("../src/workspaceModel.ts");

test("sidebar shows fix39 Threads section with V5 folders while top-bar TaskBallMenu is removed", () => {
	assert.match(sidebar, /aria-label="Threads"/);
	assert.match(sidebar, /<span>All projects<\/span>[\s\S]*?<span>No project<\/span>/);
	assert.doesNotMatch(app, /topBallsVisible|TaskBallMenu/);
});

test("Chat composer raises bottom margin to 20px above bottom window edge (TASK-33 #3)", () => {
	assert.match(chat, /<div className="(?=[^\"]*\bshrink-0\b)(?=[^\"]*\bmin-w-0\b)(?=[^\"]*\bpb-5\b)(?=[^\"]*\bpt-2\b)[^"]*">/);
});

test("sidebar width is draggable within 220-320px, resets to 256px on double click and persists in localStorage (TASK-33 #4 / V5-4b)", () => {
	assert.match(sidebar, /export const SIDEBAR_DEFAULT_WIDTH = 256;/);
	assert.match(sidebar, /export const SIDEBAR_MIN_WIDTH = 220;/);
	assert.match(sidebar, /export const SIDEBAR_MAX_WIDTH = 320;/);
	assert.match(sidebar, /role="separator"[\s\S]*?cursor-col-resize/);
	assert.match(sidebar, /onDoubleClick=\{onResizeReset\}/);

	assert.match(workspaceModel, /export const SIDEBAR_WIDTH_KEY = "lavender\.sidebarWidth";/);
	assert.match(workspaceModel, /Math\.min\(max, Math\.max\(min, Math\.round\(value\)\)\)/);
	assert.match(app, /clampSidebarWidth\([\s\S]*?SIDEBAR_MIN_WIDTH, SIDEBAR_MAX_WIDTH, SIDEBAR_DEFAULT_WIDTH/);
	assert.match(app, /resizingSidebar \? "sidebar-resizing" : ""/);
	assert.match(app, /style=\{\{ "--left-w": `\$\{sidebarWidth\}px` \} as CSSProperties\}/);
	assert.match(css, /\.app\.sidebar-resizing,[\s\S]*?transition:\s*none\s*!important;[\s\S]*?cursor:\s*col-resize;/);
});

test("TaskDetail renders top bar Task title without TaskBall, defaults single-Task RightPanel open and wires real instructions", () => {
	assert.match(app, /view === "task" && selectedTask[\s\S]*?task-title-enter[\s\S]*?<h1 className="pageview-title/);
	assert.doesNotMatch(app, /<TaskBall\b/);
	assert.match(app, /:\s*route\.kind === "task" \? \{ kind: "task", taskId: route\.taskId \} : null;/);
	assert.match(app, /<RightPanel content=\{panelContent\} task=\{selectedTaskView\} detail=\{selectedTaskDetail\}/);
	assert.match(app, /onSendInstruction=\{data\.sendTaskInstruction\}/);

	assert.doesNotMatch(taskDetail, /TooltipProvider|TooltipContent|<Tooltip\b|title=/, "TaskDetail keeps no hover tooltips");
	assert.match(taskDetail, /disabled=\{sending \|\| cancelled\}/);
	assert.match(taskDetail, /任务已取消，无法追加指令/);

	assert.match(useWorkspace, /action:\s*"answer"/);
	assert.match(useWorkspace, /action:\s*"feedback",\s*text,\s*mode:\s*"immediate"/);
	assert.match(useWorkspace, /getInboxDetail\(taskId\)/);
	assert.doesNotMatch(useWorkspace, /setDemoCancelled/, "demo state was completely removed");
});

test("runtime buildTaskStream orders Router, Coordinator, multiple Workers, inline Approval and User turns chronologically", () => {
	const baseBrief = {
		id: "brief-1",
		created_at: "2026-01-02T00:00:30.000Z",
		task_id: "task-real-1",
		version: 1,
		goal: "汇总季度数据并生成图表",
		verify: [],
		permissions: { tools: [], read_paths: [], write_paths: [], actions: [] },
		budget: { max_tokens: null, max_cost_usd: null, max_seconds: null },
		context: {},
		created_by: "core",
		reason: "initial brief",
		parent_version: null,
	};
	const realDetail = {
		task: {
			id: "task-real-1",
			created_at: "2026-01-02T00:00:00.000Z",
			conversation_id: "default",
			goal: "汇总季度数据并生成图表",
			kind: "multi_step",
			status: "running",
			one_shot: false,
		},
		briefs: [
			baseBrief,
			{
				...baseBrief,
				id: "brief-2",
				version: 2,
				created_at: "2026-01-02T00:02:00.000Z",
				reason: "coordinator: expanded dataset scope",
				parent_version: 1,
			},
		],
		runs: [
			{
				id: "run-1",
				created_at: "2026-01-02T00:01:00.000Z",
				task_id: "task-real-1",
				brief_id: "brief-1",
				status: "delivered",
				lease_until: null,
				usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0, cost_usd: 0 },
				snapshot_ref: null,
				retry_count: 0,
			},
			{
				id: "run-2",
				created_at: "2026-01-02T00:02:30.000Z",
				task_id: "task-real-1",
				brief_id: "brief-2",
				status: "running",
				lease_until: null,
				usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0, cost_usd: 0 },
				snapshot_ref: null,
				retry_count: 0,
			},
		],
		results: [{
			id: "res-1",
			created_at: "2026-01-02T00:03:00.000Z",
			task_id: "task-real-1",
			run_id: "run-1",
			summary: "已完成季度报表汇总",
			artifacts: ["reports/q1.md"],
		}],
		feedback: [{
			id: "fb-1",
			created_at: "2026-01-02T00:04:00.000Z",
			task_id: "task-real-1",
			text: "补充环比变化柱状图",
			trust: "user_typed",
			mode: "immediate",
			consumed_by_run_id: null,
			goal: null,
			verify: null,
			budget: null,
		}],
		approvals: [{
			id: "apr-real-1",
			created_at: "2026-01-02T00:02:45.000Z",
			conversation_id: "default",
			tool_name: "shell",
			arguments: { command: "rm -rf tmp" },
			action_tiers: ["delete"],
			message_ids: [],
			handle_id: "run-2",
			task_id: "task-real-1",
			status: "pending",
		}],
		schedule: null,
		events: [{
			id: 9001,
			conversation_id: "default",
			kind: "task.answer",
			trust: "user_typed",
			payload: { task_id: "task-real-1", answer: "收件人保留产品和市场团队" },
			created_at: "2026-01-02T00:05:00.000Z",
		}],
	};
	const realStream = buildTaskStream(realDetail, null, [], "task-real-1");
	assert.ok(realStream.some(item => item.sender === "router" && item.senderLabel === "Router"));
	assert.ok(realStream.some(item => item.sender === "coordinator" && item.senderLabel === "Coordinator" && item.text.includes("expanded dataset scope")));
	assert.ok(realStream.some(item => item.sender === "worker" && item.senderLabel === "Worker #1" && item.artifacts?.includes("reports/q1.md")));
	assert.ok(realStream.some(item => item.sender === "worker" && item.senderLabel === "Worker #2"));
	assert.ok(realStream.some(item => item.approval?.id === "apr-real-1"));
	assert.ok(realStream.some(item => item.sender === "user" && item.text === "补充环比变化柱状图"));
	assert.ok(realStream.some(item => item.sender === "user" && item.text === "收件人保留产品和市场团队"));
});

test("W5w hides promotion in a conversation with only an unmarked run_command", () => {
	const running = {
		id: 1,
		kind: "handle.running",
		trust: "core",
		payload: {
			id: "h-unmarked",
			tool_name: "run_command",
			arguments: { argv: ["pytest", "-q"] },
			message_ids: ["m-1"],
			resource_keys: ["workspace"],
		},
		created_at: "2030-01-01T00:00:00Z",
		conversation_id: "only-unmarked",
	};
	assert.equal(isPromotableHandlePayload(running.payload), true);
	assert.deepEqual(chatHandles([running], "only-unmarked"), []);
	for (const trust of ["model", "untrusted"]) {
		const forged = {
			...running,
			id: 2,
			kind: "handle.promotable",
			trust,
			payload: {
				handle_id: "h-unmarked",
				tool_name: "run_command",
				promotable: true,
				promotable_kind: "workspace_command",
			},
		};
		assert.deepEqual(chatHandles([running, forged], "only-unmarked"), []);
	}
});

test("W5w handle promotion enforces single whitelisted handle type, core trusted marker, argv labels and button states", () => {
	assert.equal(
		isPromotableHandlePayload({
			id: "h-1",
			tool_name: "run_command",
			arguments: { argv: ["python", "stats.py", "--all"] },
			message_ids: ["m-1"],
			resource_keys: ["workspace"],
		}),
		true,
	);
	assert.equal(
		isPromotableHandlePayload({
			id: "h-custom",
			tool_name: "custom_slow_tool",
			arguments: { foo: "bar" },
			message_ids: ["m-1"],
			resource_keys: ["workspace"],
		}),
		false,
	);
	assert.equal(
		isPromotableHandlePayload({
			id: "h-no-msg",
			tool_name: "run_command",
			arguments: { argv: ["python", "stats.py"] },
			message_ids: [],
			resource_keys: ["workspace"],
		}),
		false,
	);
	assert.equal(
		isPromotableHandlePayload({
			id: "h-ext",
			tool_name: "send_mail",
			arguments: {},
			message_ids: ["m-1"],
			resource_keys: ["account:mail"],
		}),
		false,
	);
	assert.equal(
		isPromotableHandlePayload({
			id: "h-stop",
			tool_name: "give_feedback",
			arguments: { task_id: "t-1", _pi_stop_run_id: "r-1" },
			message_ids: ["m-1"],
			resource_keys: ["task:t-1"],
		}),
		false,
	);

	const event = (id, kind, trust, payload) => ({
		id,
		kind,
		trust,
		payload,
		created_at: "2030-01-01T00:00:00Z",
		conversation_id: "default",
	});

	const events = [
		event(1, "handle.queued", "untrusted", {
			id: "h-ok",
			tool_name: "run_command",
			arguments: { argv: ["pytest", "-q"] },
			message_ids: ["m-1"],
			resource_keys: ["workspace"],
		}),
		event(2, "handle.promotable", "core", {
			handle_id: "h-ok",
			tool_name: "run_command",
			promotable: true,
			promotable_kind: "workspace_command",
		}),
		// Non-whitelisted custom slow tool and forged untrusted promotable event must not appear.
		event(3, "handle.queued", "untrusted", {
			id: "h-custom",
			tool_name: "custom_slow_tool",
			arguments: { argv: ["python", "custom.py"] },
			message_ids: ["m-1"],
			resource_keys: ["workspace"],
		}),
		event(4, "handle.promotable", "untrusted", {
			handle_id: "h-custom",
			tool_name: "custom_slow_tool",
			promotable: true,
			promotable_kind: "workspace_command",
		}),
		event(5, "handle.running", "core", {
			id: "h-ok",
			tool_name: "run_command",
			arguments: { argv: ["pytest", "-q"] },
			message_ids: ["m-1"],
			resource_keys: ["workspace"],
		}),
		// Untrusted handle.promoted must be ignored.
		event(6, "handle.promoted", "untrusted", {
			handle_id: "h-ok",
			task_id: "forged-task",
		}),
	];

	let list = chatHandles(events);
	assert.equal(list.length, 1);
	assert.equal(list[0].id, "h-ok");
	assert.equal(list[0].label, "run_command · pytest -q");
	assert.equal(list[0].status, "running");
	assert.equal(list[0].taskId, null);

	// Button result state transitions: idle -> busy -> promoted / completed / error
	assert.deepEqual(handlePromotionFeedback("idle"), {
		disabled: false,
		buttonLabel: "转入后台任务",
		statusText: null,
	});
	assert.deepEqual(handlePromotionFeedback("busy"), {
		disabled: true,
		buttonLabel: "升档中…",
		statusText: "正在停止当前操作并交接…",
	});
	assert.equal(
		resolveHandlePromotionState("idle", { promoted: true, status: "promoted", task_id: "task-99" }, "running"),
		"promoted",
	);
	assert.deepEqual(handlePromotionFeedback("promoted", "task-99"), {
		disabled: true,
		buttonLabel: "已转入后台",
		statusText: "已转入后台任务 · task-99",
	});
	assert.equal(
		resolveHandlePromotionState("idle", { promoted: false, status: "completed", task_id: null }, "completed"),
		"completed",
	);
	assert.deepEqual(handlePromotionFeedback("completed"), {
		disabled: true,
		buttonLabel: "已完成",
		statusText: "当前操作已完成，无需升档",
	});
	assert.deepEqual(handlePromotionFeedback("error", null, "外部执行未确认"), {
		disabled: false,
		buttonLabel: "转入后台任务",
		statusText: "未能升档：外部执行未确认",
	});

	// Trusted handle.promoted event settles handle state to promoted.
	events.push(
		event(7, "handle.promoted", "core", {
			handle_id: "h-ok",
			task_id: "task-99",
			handoff_path: ".lavender/handles/h-ok/handoff.json",
		}),
	);
	list = chatHandles(events);
	assert.equal(list[0].status, "promoted");
	assert.equal(list[0].taskId, "task-99");
	assert.equal(list[0].handoffPath, ".lavender/handles/h-ok/handoff.json");

	assert.match(chat, /export function HandlePromotionRow/);
	assert.match(chat, /promoteHandle\(handle\.id,\s*"default"\)/);
	assert.match(chat, /data-handle-promotion=\{handle\.id\}/);
	assert.match(chat, /data-promotion-state=\{effectiveState\}/);
});
