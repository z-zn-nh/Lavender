import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
	buildApprovalState,
	buildAskRouterApprovalDraft,
	collectPendingApprovals,
	computePendingApprovalGap,
	folderDisplayName,
	formatApprovalReceiptSummary,
	formatThreadEventSummary,
	groupThreadsByFolder,
	mergeApprovalRecord,
	resolveApprovalTarget,
	threadMetaLabel,
	threadStatusKind,
	threadSteerCapabilityHint,
} from "../src/v5WorkspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

test("folderDisplayName handles Windows, POSIX, trailing slashes, and roots cleanly", () => {
	assert.equal(folderDisplayName("D:\\Lavender"), "Lavender");
	assert.equal(folderDisplayName("D:\\Lavender\\"), "Lavender");
	assert.equal(folderDisplayName("/Users/alice/projects/app/"), "app");
	assert.equal(folderDisplayName("C:\\"), "C:\\");
	assert.equal(folderDisplayName("D:"), "D:\\");
	assert.equal(folderDisplayName("/"), "/");
	assert.equal(folderDisplayName("   "), "");
});

test("threadStatusKind enforces waiting > running > error > idle precedence", () => {
	assert.equal(threadStatusKind({ active: true, pending_approvals: 1, status: "running" }), "waiting");
	assert.equal(threadStatusKind({ active: false, pending_approvals: 0, status: "waiting_user" }), "waiting");
	assert.equal(threadStatusKind({ active: true, pending_approvals: 0, status: "open" }), "running");
	assert.equal(threadStatusKind({ active: false, pending_approvals: 0, status: "running" }), "running");
	assert.equal(threadStatusKind({ active: false, pending_approvals: 0, status: "failed" }), "error");
	assert.equal(threadStatusKind({ active: false, pending_approvals: 0, status: "completed" }), "idle");
});

test("threadMetaLabel maps adapter and role cleanly", () => {
	assert.equal(threadMetaLabel({ adapter: "pi_rpc", role: "writer" }), "Pi · 写");
	assert.equal(threadMetaLabel({ adapter: "pi_rpc", role: "reviewer" }), "Pi · 审");
	assert.equal(threadMetaLabel({ adapter: "codex", role: "writer" }), "Codex · 写");
	assert.equal(threadMetaLabel({ adapter: "custom-cli", role: "reviewer" }), "custom-cli · 审");
});

test("groupThreadsByFolder sorts threads inside each folder and chooses defaultExpanded", () => {
	const folders = [
		{ id: "f-idle", root_path: "D:\\Docs", created_at: "2026-11-27T08:00:00Z", thread_count: 1 },
		{ id: "f-active", root_path: "D:\\Lavender", created_at: "2026-11-27T09:00:00Z", thread_count: 3 },
	];
	const threads = [
		{
			id: "t-done",
			folder_id: "f-active",
			task_id: "task-done",
			adapter: "pi_rpc",
			role: "writer",
			goal: "已完成旧线程",
			status: "completed",
			generation: 1,
			created_at: "2026-11-27T10:00:00Z",
			active: false,
			pending_approvals: 0,
			latest_run: null,
		},
		{
			id: "t-wait",
			folder_id: "f-active",
			task_id: "task-wait",
			adapter: "pi_rpc",
			role: "writer",
			goal: "等待确认的线程",
			status: "waiting_user",
			generation: 1,
			created_at: "2026-11-27T09:00:00Z",
			active: false,
			pending_approvals: 1,
			latest_run: null,
		},
		{
			id: "t-run",
			folder_id: "f-active",
			task_id: "task-run",
			adapter: "pi_rpc",
			role: "reviewer",
			goal: "运行中的评审",
			status: "running",
			generation: 1,
			created_at: "2026-11-27T11:00:00Z",
			active: true,
			pending_approvals: 0,
			latest_run: null,
		},
		{
			id: "t-docs-done",
			folder_id: "f-idle",
			task_id: "task-docs",
			adapter: "pi_rpc",
			role: "writer",
			goal: "整理笔记",
			status: "completed",
			generation: 1,
			created_at: "2026-11-27T08:30:00Z",
			active: false,
			pending_approvals: 0,
			latest_run: null,
		},
	];

	const groups = groupThreadsByFolder(folders, threads);
	assert.equal(groups.length, 2);
	assert.equal(groups[0].displayName, "Docs");
	assert.equal(groups[0].defaultExpanded, false);
	assert.equal(groups[1].displayName, "Lavender");
	assert.equal(groups[1].defaultExpanded, true);
	assert.deepEqual(groups[1].threads.map((t) => t.id), ["t-wait", "t-run", "t-done"]);

	// When every thread across folders is completed/idle, expand the first non-empty folder.
	const allIdleGroups = groupThreadsByFolder(folders, [
		{ ...threads[3] },
		{ ...threads[0] },
	]);
	assert.equal(allIdleGroups[0].defaultExpanded, true);
	assert.equal(allIdleGroups[1].defaultExpanded, false);
});

test("resolveApprovalTarget never routes registered thread approvals to legacy inbox and guards threadsLoaded=false", () => {
	const threads = [
		{
			id: "thr-1",
			folder_id: "f-1",
			task_id: "task-linked-to-thr-1",
			adapter: "pi_rpc",
			role: "writer",
			goal: "修复竞态",
			status: "waiting_user",
			generation: 1,
			created_at: "2026-11-27T09:00:00Z",
			active: false,
			pending_approvals: 1,
			latest_run: null,
		},
	];

	const threadApprovalWithTaskId = {
		id: "apr-1",
		conversation_id: "default",
		task_id: "task-linked-to-thr-1",
		thread_id: "thr-1",
	};
	assert.deepEqual(resolveApprovalTarget(threadApprovalWithTaskId, threads, "thread"), {
		kind: "thread",
		threadId: "thr-1",
		approvalId: "apr-1",
	});
	assert.deepEqual(resolveApprovalTarget(threadApprovalWithTaskId, threads, "chat"), {
		kind: "conversation",
		conversationId: "default",
		approvalId: "apr-1",
	});
	assert.deepEqual(resolveApprovalTarget(threadApprovalWithTaskId, threads, "topbar"), {
		kind: "conversation",
		conversationId: "default",
		approvalId: "apr-1",
	});

	// Matched solely by thread.task_id when thread_id was omitted in an older event payload.
	const approvalByTaskMatch = {
		id: "apr-2",
		conversation_id: "default",
		task_id: "task-linked-to-thr-1",
		thread_id: null,
	};
	assert.deepEqual(resolveApprovalTarget(approvalByTaskMatch, threads, "thread"), {
		kind: "thread",
		threadId: "thr-1",
		approvalId: "apr-2",
	});
	assert.deepEqual(resolveApprovalTarget(approvalByTaskMatch, threads, "topbar"), {
		kind: "conversation",
		conversationId: "default",
		approvalId: "apr-2",
	});

	// When threads have not loaded yet, task_id without thread_id safely falls back to conversation instead of legacy inbox.
	const uncachedApproval = {
		id: "apr-unknown",
		conversation_id: "default",
		task_id: "some-task-id",
		thread_id: null,
	};
	assert.deepEqual(resolveApprovalTarget(uncachedApproval, [], "topbar", false), {
		kind: "conversation",
		conversationId: "default",
		approvalId: "apr-unknown",
	});

	// Genuine non-thread legacy task routes to inbox once threads are loaded.
	assert.deepEqual(resolveApprovalTarget(uncachedApproval, threads, "topbar", true), {
		kind: "inbox",
		taskId: "some-task-id",
		approvalId: "apr-unknown",
	});
});

test("mergeApprovalRecord and buildApprovalState enforce terminal-state precedence and filter cancelled threads", () => {
	const decidedRecord = {
		id: "apr-terminal",
		conversation_id: "default",
		task_id: "task-1",
		thread_id: "thr-1",
		tool_name: "run_command",
		action_tiers: ["outbound"],
		arguments: { command: "git push origin main" },
		message_ids: [],
		handle_id: null,
		status: "approved",
		user_only: true,
		decided_by: "router_on_behalf",
		authorizing_message_id: "msg-42",
		authorizing_quote: "允许你帮我执行这一次推送",
		consumed_at: "2026-11-28T10:02:00Z",
		proposal_id: "prop-7",
		created_at: "2026-11-28T10:00:00Z",
		decided_at: "2026-11-28T10:01:00Z",
		resume_run_id: "run-9",
	};

	const staleReplay = {
		id: "apr-terminal",
		conversation_id: "default",
		task_id: "task-1",
		thread_id: "thr-1",
		tool_name: "run_command",
		action_tiers: ["outbound"],
		arguments: { command: "git push origin main" },
		status: "pending",
		created_at: "2026-11-28T10:00:00Z",
	};

	const merged = mergeApprovalRecord(decidedRecord, staleReplay);
	assert.ok(merged);
	assert.equal(merged.status, "approved");
	assert.equal(merged.decided_by, "router_on_behalf");
	assert.equal(merged.authorizing_message_id, "msg-42");
	assert.equal(merged.authorizing_quote, "允许你帮我执行这一次推送");
	assert.equal(merged.consumed_at, "2026-11-28T10:02:00Z");
	assert.equal(merged.proposal_id, "prop-7");
	assert.equal(merged.resume_run_id, "run-9");
	assert.equal(merged.user_only, true);

	// Replaying an earlier approvals.created after approval.decided (or receipt) never resurrects pending.
	const cancelledThread = {
		id: "thr-cancelled",
		folder_id: "f-1",
		task_id: "task-cancelled",
		adapter: "pi_rpc",
		role: "writer",
		goal: "已取消的线程",
		status: "cancelled",
		generation: 1,
		created_at: "2026-11-28T08:00:00Z",
		active: false,
		pending_approvals: 0,
		latest_run: null,
	};
	const events = [
		{
			id: 1,
			conversation_id: "default",
			kind: "approval.decided",
			trust: "core",
			created_at: "2026-11-28T10:01:00Z",
			payload: decidedRecord,
		},
		{
			id: 2,
			conversation_id: "default",
			kind: "approvals.created",
			trust: "core",
			created_at: "2026-11-28T10:00:00Z",
			payload: staleReplay,
		},
		{
			id: 3,
			conversation_id: "default",
			kind: "approvals.created",
			trust: "core",
			created_at: "2026-11-28T10:05:00Z",
			payload: {
				id: "apr-cancelled-thread",
				conversation_id: "default",
				task_id: "task-cancelled",
				thread_id: "thr-cancelled",
				tool_name: "write_file",
				action_tiers: ["write_outside_workspace"],
				arguments: { path: "x.txt" },
				status: "pending",
				created_at: "2026-11-28T10:05:00Z",
			},
		},
	];
	const state = buildApprovalState({
		events,
		threads: [cancelledThread],
	});
	assert.equal(state.decided["apr-terminal"], "approved");
	assert.equal(state.byId.get("apr-terminal")?.status, "approved");
	assert.equal(state.pending.length, 0);
});

test("collectPendingApprovals deduplicates, filters decided/cancelled, and enriches thread metadata", () => {
	const folders = [
		{ id: "f-1", root_path: "D:\\Lavender", created_at: "2026-11-27T08:00:00Z", thread_count: 1 },
	];
	const threads = [
		{
			id: "thr-1",
			folder_id: "f-1",
			task_id: "task-1",
			adapter: "pi_rpc",
			role: "writer",
			goal: "更新配置",
			status: "waiting_user",
			generation: 1,
			created_at: "2026-11-27T09:00:00Z",
			active: false,
			pending_approvals: 1,
			latest_run: null,
		},
	];
	const threadDetails = [
		{
			...threads[0],
			root_path: "D:\\Lavender",
			has_session: true,
			capabilities: null,
			approvals: [
				{
					id: "apr-thr",
					conversation_id: "default",
					task_id: "task-1",
					thread_id: "thr-1",
					folder_id: "f-1",
					role: "writer",
					generation: 1,
					tool_name: "workspace_delivery",
					action_tiers: ["write_outside_workspace"],
					arguments: { path: "README.md" },
					status: "pending",
					user_only: true,
					decided_by: null,
					created_at: "2026-11-27T10:00:00Z",
					decided_at: null,
					resume_run_id: null,
				},
			],
		},
	];
	const events = [
		{
			id: 10,
			conversation_id: "default",
			kind: "approvals.created",
			trust: "core",
			created_at: "2026-11-27T10:01:00Z",
			payload: {
				id: "apr-chat",
				conversation_id: "default",
				tool_name: "send_email",
				action_tiers: ["send"],
				arguments: { to: "team@example.com" },
				message_ids: [],
				handle_id: null,
				task_id: null,
				status: "pending",
				created_at: "2026-11-27T10:01:00Z",
			},
		},
		// Duplicate apr-thr event should be deduplicated cleanly
		{
			id: 11,
			conversation_id: "default",
			kind: "approvals.created",
			trust: "core",
			created_at: "2026-11-27T10:00:00Z",
			payload: {
				id: "apr-thr",
				conversation_id: "default",
				task_id: "task-1",
				thread_id: "thr-1",
				tool_name: "workspace_delivery",
				action_tiers: ["write_outside_workspace"],
				arguments: { path: "README.md" },
				status: "pending",
				created_at: "2026-11-27T10:00:00Z",
			},
		},
	];

	const items = collectPendingApprovals(events, threads, [], {}, folders, threadDetails);
	assert.equal(items.length, 2);
	assert.equal(items[0].approval.id, "apr-chat");
	assert.equal(items[0].sourceKind, "chat");
	assert.equal(items[1].approval.id, "apr-thr");
	assert.equal(items[1].sourceKind, "thread");
	assert.equal(items[1].folderName, "Lavender");
	assert.equal(items[1].threadGoal, "更新配置");

	// Optimistic decision immediately excludes decided approval
	const afterDecision = collectPendingApprovals(events, threads, [], { "apr-thr": "approved" }, folders, threadDetails);
	assert.deepEqual(afterDecision.map((i) => i.approval.id), ["apr-chat"]);
});

test("computePendingApprovalGap exposes unresolved thread pending counts accurately", () => {
	const threads = [
		{
			id: "thr-syncing",
			folder_id: "f-1",
			task_id: "task-s",
			adapter: "pi_rpc",
			role: "writer",
			goal: "同步中的线程",
			status: "waiting_user",
			generation: 1,
			created_at: "2026-11-28T09:00:00Z",
			active: false,
			pending_approvals: 2,
			latest_run: null,
		},
		{
			id: "thr-failed",
			folder_id: "f-1",
			task_id: "task-f",
			adapter: "pi_rpc",
			role: "writer",
			goal: "拉取失败的线程",
			status: "waiting_user",
			generation: 1,
			created_at: "2026-11-28T09:05:00Z",
			active: false,
			pending_approvals: 1,
			latest_run: null,
		},
	];
	const resolvedPending = [
		{
			approval: { id: "apr-chat" },
			threadId: null,
			folderId: null,
			folderName: null,
			threadGoal: null,
			taskId: null,
			sourceKind: "chat",
		},
	];

	const gap = computePendingApprovalGap(
		threads,
		{},
		resolvedPending,
		new Set(["thr-failed"]),
		null,
	);
	assert.equal(gap.resolvedCount, 1);
	assert.equal(gap.unresolvedCount, 3);
	assert.equal(gap.totalCount, 4);
	assert.equal(gap.hasError, true);
	assert.deepEqual(
		gap.unresolvedThreads.map((item) => [item.thread.id, item.missingCount, item.reason]),
		[
			["thr-syncing", 2, "syncing"],
			["thr-failed", 1, "error"],
		],
	);
});

test("formatApprovalReceiptSummary honors resume_run_id and router_on_behalf contracts", () => {
	const resumed = formatApprovalReceiptSummary({
		status: "approved",
		decided_by: "user",
		authorizing_quote: null,
		resume_run_id: "run-123",
		decided_at: "2026-11-28T12:00:00Z",
	});
	assert.equal(resumed.headline, "已由你批准");
	assert.equal(resumed.continuationText, "已排队续跑");
	assert.equal(resumed.isProxy, false);

	const noResume = formatApprovalReceiptSummary({
		status: "approved",
		decided_by: "router_on_behalf",
		authorizing_quote: "允许 R 代我确认这步操作",
		resume_run_id: null,
		decided_at: "2026-11-28T12:05:00Z",
	});
	assert.equal(noResume.headline, "由 R 代批 · 已批准");
	assert.equal(noResume.continuationText, "已记录回执（未自动续跑）");
	assert.equal(noResume.isProxy, true);
	assert.equal(noResume.proxyQuote, "允许 R 代我确认这步操作");

	const denied = formatApprovalReceiptSummary({
		status: "denied",
		decided_by: "user",
		authorizing_quote: null,
		resume_run_id: null,
		decided_at: null,
	});
	assert.equal(denied.headline, "已由你拒绝");
	assert.equal(denied.continuationText, "已记录回执（未自动续跑）");
});

test("threadSteerCapabilityHint exposes queue_only vs realtime prompts cleanly", () => {
	const busyQueueOnly = threadSteerCapabilityHint({
		status: "running",
		active: true,
		latest_run: { id: "r1", status: "running", created_at: "2026-11-28T10:00:00Z" },
		capabilities: {
			supports_steer: "queue_only",
			supports_cancel: true,
			supports_session_resume: true,
			supports_approval: true,
			supports_read_only_role: true,
		},
	});
	assert.equal(busyQueueOnly.queueOnly, true);
	assert.equal(busyQueueOnly.busy, true);
	assert.equal(busyQueueOnly.submitLabel, "排队下一轮");
	assert.match(busyQueueOnly.hintText ?? "", /排队/);

	const idleQueueOnly = threadSteerCapabilityHint({
		status: "completed",
		active: false,
		latest_run: null,
		capabilities: {
			supports_steer: "queue_only",
			supports_cancel: true,
			supports_session_resume: true,
			supports_approval: true,
			supports_read_only_role: true,
		},
	});
	assert.equal(idleQueueOnly.submitLabel, "发送给线程");

	const realtimeBusy = threadSteerCapabilityHint({
		status: "running",
		active: true,
		latest_run: null,
		capabilities: {
			supports_steer: "realtime",
			supports_cancel: true,
			supports_session_resume: true,
			supports_approval: true,
			supports_read_only_role: true,
		},
	});
	assert.equal(realtimeBusy.queueOnly, false);
	assert.equal(realtimeBusy.submitLabel, "发送插话");
});

test("buildAskRouterApprovalDraft and formatThreadEventSummary produce structured V5-4c outputs", () => {
	const draft = buildAskRouterApprovalDraft(
		{
			id: "apr-9",
			tool_name: "run_command",
			action_tiers: ["push"],
			arguments: { command: "git push origin feat/ui-polish" },
			thread_id: "thr-9",
			user_only: true,
		},
		{ folderName: "Lavender", threadGoal: "推送 UI 分支" },
	);
	assert.match(draft, /apr-9/);
	assert.match(draft, /Lavender · 推送 UI 分支/);
	assert.match(draft, /run_command/);
	assert.match(draft, /仅本人确认/);

	const evSummary = formatThreadEventSummary({
		id: 55,
		conversation_id: "default",
		kind: "pi.turn_completed",
		trust: "core",
		created_at: "2026-11-28T11:00:00Z",
		payload: { text: "已完成类型检查与构建" },
	});
	assert.equal(evSummary.title, "Pi 完成轮次");
	assert.equal(evSummary.detail, "已完成类型检查与构建");
	assert.equal(evSummary.tone, "success");
});

test("V5-4b & V5-4c UI components expose required contracts, sticky header, receipts, and error states", () => {
	const api = read("../src/api.ts");
	const app = read("../src/App.tsx");
	const chat = read("../src/Chat.tsx");
	const sidebar = read("../src/Sidebar.tsx");
	const workers = read("../src/WorkersDialog.tsx");
	const panelView = read("../src/PanelView.tsx");
	const search = read("../src/SearchDialog.tsx");
	const threadView = read("../src/ThreadView.tsx");
	const approvalCard = read("../src/ThreadApprovalCard.tsx");

	assert.match(api, /export type ApprovalActionTier =/);
	assert.match(api, /postConversationApproval[\s\S]*Promise<Approval \| ThreadApprovalView>/);

	assert.match(app, /event\.key === "0"/);
	assert.match(app, /待确认 \(\{data\.pendingApprovalGap\.totalCount\}\)/);
	assert.match(app, /<ThreadView\b/);
	assert.match(app, /<WorkersDialog\b/);
	assert.match(app, /<PanelView\b/);
	assert.doesNotMatch(app, /当前处于 V5-4b 基础线程入口/);

	assert.match(threadView, /sticky top-0 z-20/);
	assert.match(threadView, /<ThreadApprovalCard\b/);
	assert.match(threadView, /steerHint\.submitLabel/);
	assert.match(threadView, /取消线程/);

	assert.match(approvalCard, /由 R 代批（点击查看授权原话）/);
	assert.match(approvalCard, /仅限本人亲手确认/);
	assert.match(approvalCard, /<span>问 R<\/span>/);

	assert.match(chat, /<ThreadApprovalCard\b/);
	assert.match(chat, /mergeApprovalRecord/);

	assert.match(sidebar, /export const SIDEBAR_DEFAULT_WIDTH = 256;/);
	assert.match(sidebar, /role="tablist"[\s\S]*?<span>线程<\/span>[\s\S]*?<span>产出<\/span>/);
	assert.match(sidebar, /后台 · \{workersCount\}/);
	assert.match(sidebar, /foldersOrThreadsError/);
	assert.match(sidebar, /panelsError/);
	assert.doesNotMatch(sidebar, /All projects|No project/);
	assert.match(workers, /暂停|恢复/);
	assert.match(workers, /loadError/);
	assert.match(panelView, /让 R 整理此面板/);
	assert.match(panelView, /fetchSeqRef/);
	assert.match(search, /group:\s*"线程"/);
});
