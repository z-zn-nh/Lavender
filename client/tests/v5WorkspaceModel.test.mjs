import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
	collectPendingApprovals,
	folderDisplayName,
	groupThreadsByFolder,
	resolveApprovalTarget,
	threadMetaLabel,
	threadStatusKind,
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

test("resolveApprovalTarget never routes registered thread approvals to legacy inbox", () => {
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

	// Even when task_id is populated on a registered thread approval, it must NEVER hit inbox.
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

	// Genuine non-thread legacy task still routes to inbox.
	const legacyTaskApproval = {
		id: "apr-legacy",
		conversation_id: "default",
		task_id: "legacy-task-99",
		thread_id: null,
	};
	assert.deepEqual(resolveApprovalTarget(legacyTaskApproval, threads, "topbar"), {
		kind: "inbox",
		taskId: "legacy-task-99",
		approvalId: "apr-legacy",
	});

	// Pure main chat approval routes to conversation.
	const chatApproval = {
		id: "apr-chat",
		conversation_id: "default",
		task_id: null,
		thread_id: null,
	};
	assert.deepEqual(resolveApprovalTarget(chatApproval, threads, "chat"), {
		kind: "conversation",
		conversationId: "default",
		approvalId: "apr-chat",
	});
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
					action_tiers: ["write"],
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
				action_tiers: ["write"],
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

test("V5-4b UI components expose persistent topbar approvals, Ctrl+0, WorkersDialog, PanelView, and v5 Sidebar", () => {
	const app = read("../src/App.tsx");
	const sidebar = read("../src/Sidebar.tsx");
	const workers = read("../src/WorkersDialog.tsx");
	const panelView = read("../src/PanelView.tsx");
	const search = read("../src/SearchDialog.tsx");

	assert.match(app, /event\.key === "0"/);
	assert.match(app, /待确认 \(\{data\.pendingApprovals\.length\}\)/);
	assert.match(app, /<WorkersDialog\b/);
	assert.match(app, /<PanelView\b/);
	assert.match(sidebar, /export const SIDEBAR_DEFAULT_WIDTH = 256;/);
	assert.match(sidebar, /role="tablist"[\s\S]*?<span>线程<\/span>[\s\S]*?<span>产出<\/span>/);
	assert.match(sidebar, /后台 · \{workersCount\}/);
	assert.doesNotMatch(sidebar, /All projects|No project/);
	assert.match(workers, /暂停|恢复/);
	assert.match(panelView, /让 R 整理此面板/);
	assert.match(search, /group:\s*"线程"/);
});
