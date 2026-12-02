import type { Approval, InboxDetail, LavenderEvent, TaskView } from "./api";

export const DEMO_STORAGE_KEY = "lavender.demo";

export const TASK_BALL_COLORS = [
	"#e4e4e7",
	"#d4d4d8",
	"#a1a1aa",
	"#71717a",
	"#52525b",
	"#3f3f46",
] as const;

export function taskBallColor(taskId: string): string {
	const demoMatch = /^demo-task-(\d+)$/.exec(taskId);
	if (demoMatch) {
		const idx = Math.max(0, Number(demoMatch[1]) - 1);
		return TASK_BALL_COLORS[idx % TASK_BALL_COLORS.length];
	}
	let hash = 0;
	for (let i = 0; i < taskId.length; i += 1) {
		hash = ((hash * 31) + taskId.charCodeAt(i)) >>> 0;
	}
	return TASK_BALL_COLORS[hash % TASK_BALL_COLORS.length];
}

export function isTaskDemoEnabled(): boolean {
	if (typeof window === "undefined") return false;
	try {
		const params = new URLSearchParams(window.location.search);
		if (params.get("demo") === "tasks") return true;
	} catch { /* ignore malformed URL */ }
	try {
		return window.localStorage.getItem(DEMO_STORAGE_KEY) === "tasks";
	} catch {
		return false;
	}
}

export function setTaskDemoEnabled(enabled: boolean): void {
	if (typeof window === "undefined") return;
	try {
		if (enabled) window.localStorage.setItem(DEMO_STORAGE_KEY, "tasks");
		else window.localStorage.removeItem(DEMO_STORAGE_KEY);
	} catch { /* ignore storage restrictions */ }
}

export function createDemoFixture(): {
	tasks: TaskView[];
	events: LavenderEvent[];
	details: InboxDetail[];
} {
	const now = Date.now();
	const iso = (offsetMs: number) => new Date(now - offsetMs).toISOString();
	const specs: { id: string; goal: string; status: "running" | "waiting_user"; runStatus: "running" | "pending"; ageMs: number }[] = [
		{ id: "demo-task-1", goal: "整理本周项目周报", status: "running", runStatus: "running", ageMs: 180_000 },
		{ id: "demo-task-2", goal: "抓取 Hacker News 今日热门", status: "running", runStatus: "running", ageMs: 140_000 },
		{ id: "demo-task-3", goal: "分析客户反馈邮件分类", status: "running", runStatus: "running", ageMs: 110_000 },
		{ id: "demo-task-4", goal: "运行导出脚本与单元测试", status: "running", runStatus: "running", ageMs: 75_000 },
		{ id: "demo-task-5", goal: "核对周末出行车次清单", status: "running", runStatus: "running", ageMs: 42_000 },
		{ id: "demo-task-6", goal: "发送版本更新团队通知", status: "waiting_user", runStatus: "pending", ageMs: 25_000 },
	];

	const tasks: TaskView[] = specs.map((spec, index) => ({
		task: {
			id: spec.id,
			created_at: iso(spec.ageMs),
			conversation_id: "default",
			goal: spec.goal,
			kind: "multi_step",
			status: spec.status,
			one_shot: true,
		},
		brief: null,
		schedule: null,
		runs: [{
			id: `demo-run-${index + 1}`,
			created_at: iso(spec.ageMs - 2_000),
			task_id: spec.id,
			brief_id: `demo-brief-${index + 1}`,
			status: spec.runStatus,
			lease_until: null,
			usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0, cost_usd: 0 },
			snapshot_ref: null,
			retry_count: 0,
		}],
		results: [],
	}));

	const approval: Approval = {
		id: "demo-approval-1",
		created_at: iso(20_000),
		conversation_id: "default",
		tool_name: "send_email",
		arguments: {
			to: "team@lavender.local",
			subject: "Lavender v1.4 更新同步",
			body: "大家好，今天已完成前端布局与审批体验升级，请查收变更说明。",
		},
		action_tiers: ["send"],
		message_ids: ["demo-msg-1"],
		handle_id: null,
		task_id: "demo-task-6",
		status: "pending",
	};

	const events: LavenderEvent[] = [
		{
			id: -102,
			conversation_id: "default",
			kind: "message.received",
			trust: "user_typed",
			payload: { message: { id: "demo-msg-1", content: "（演示模式）把今天的版本更新邮件发给团队吧，我先确认一下内容。" } },
			created_at: iso(30_000),
		},
		{
			id: -101,
			conversation_id: "default",
			kind: "reply.created",
			trust: "core",
			payload: { text: "任务已经准备好发送邮件，这一步需要你亲自确认收件人和正文后再发出。", message_ids: ["demo-msg-1"] },
			created_at: iso(22_000),
		},
		{
			id: -100,
			conversation_id: "default",
			kind: "approvals.created",
			trust: "untrusted",
			payload: approval as unknown as Record<string, unknown>,
			created_at: iso(20_000),
		},
	];

	const progressScripts: Record<string, string[]> = {
		"demo-task-1": [
			"正在汇总本周各模块提交记录与已完成里程碑。",
			"已整理主要产出与下周风险项，正在补充格式化小结。",
		],
		"demo-task-2": [
			"已抓取今日热门条目并过滤重复链接，共保留 20 篇高赞讨论。",
			"正在提炼中文摘要与技术关键词分类。",
		],
		"demo-task-3": [
			"已完成 42 封客户邮件的情绪与主题聚类（Bug / 需求 / 账单）。",
			"正在核对高优先级跟进清单并生成汇报草稿。",
		],
		"demo-task-4": [
			"第 1 轮导出脚本校验已完成，发现 1 处编码格式差异并修正。",
			"第 2 轮回归单元测试正在执行中（36/42 已通过）。",
		],
		"demo-task-5": [
			"已查询周五晚间与周六早班高铁余票及换乘耗时。",
			"正在对比直达与中转方案生成出行建议。",
		],
		"demo-task-6": [
			"已生成版本更新邮件正文与收件人名单，发出前需要你最终确认。",
		],
	};

	const coordinatorNotes: Record<string, string> = {
		"demo-task-2": "检测到上游榜单接口触发限流，已记录重试间隔并保持当前抓取范围。",
		"demo-task-3": "新增客户标签优先级规则，优先标注企业版工单。",
	};

	const details: InboxDetail[] = specs.map((spec, index) => {
		const isWaiting = spec.id === "demo-task-6";
		const run = tasks[index].runs[0];
		const runs = spec.id === "demo-task-4"
			? [
				{
					...run,
					id: "demo-run-4-prev",
					created_at: iso(spec.ageMs - 1_000),
					status: "delivered" as const,
				},
				{ ...run, retry_count: 1 },
			]
			: [run];
		const briefId = `demo-brief-${index + 1}`;
		const progressMessages = progressScripts[spec.id] ?? ["正在执行任务步骤。"];
		const taskEvents: LavenderEvent[] = [];
		let eventSeq = -200 - index * 20;

		taskEvents.push({
			id: eventSeq++,
			conversation_id: "default",
			kind: "worker.progress",
			trust: "untrusted",
			payload: {
				task_id: spec.id,
				run_id: runs[0].id,
				message: progressMessages[0],
			},
			created_at: iso(spec.ageMs - 5_000),
		});

		if (coordinatorNotes[spec.id]) {
			taskEvents.push({
				id: eventSeq++,
				conversation_id: "default",
				kind: "coordinator.note",
				trust: "untrusted",
				payload: {
					task_id: spec.id,
					text: coordinatorNotes[spec.id],
					brief_version: 1,
				},
				created_at: iso(spec.ageMs - 9_000),
			});
		}

		if (progressMessages[1]) {
			taskEvents.push({
				id: eventSeq++,
				conversation_id: "default",
				kind: "worker.progress",
				trust: "untrusted",
				payload: {
					task_id: spec.id,
					run_id: runs[runs.length - 1].id,
					message: progressMessages[1],
				},
				created_at: iso(spec.ageMs - 12_000),
			});
		}

		if (isWaiting) {
			taskEvents.push({
				id: eventSeq++,
				conversation_id: "default",
				kind: "approvals.created",
				trust: "untrusted",
				payload: approval as unknown as Record<string, unknown>,
				created_at: approval.created_at,
			});
		} else {
			const pastApproval: Approval = {
				id: `demo-approval-past-${index + 1}`,
				created_at: iso(spec.ageMs - 14_000),
				conversation_id: "default",
				tool_name: "write_outside_workspace",
				arguments: { path: `reports/${spec.id}.md`, summary: `导出「${spec.goal}」中间结果` },
				action_tiers: ["write_outside_workspace"],
				message_ids: [],
				handle_id: null,
				task_id: spec.id,
				status: "approved",
			};
			taskEvents.push({
				id: eventSeq++,
				conversation_id: "default",
				kind: "approvals.created",
				trust: "untrusted",
				payload: pastApproval as unknown as Record<string, unknown>,
				created_at: pastApproval.created_at,
			});
			taskEvents.push({
				id: eventSeq++,
				conversation_id: "default",
				kind: "approval.decided",
				trust: "user_typed",
				payload: { id: pastApproval.id, task_id: spec.id, status: "approved" },
				created_at: iso(spec.ageMs - 15_000),
			});
		}

		return {
			task: tasks[index].task,
			briefs: [{
				id: briefId,
				created_at: tasks[index].task.created_at,
				task_id: spec.id,
				version: 1,
				goal: spec.goal,
				verify: [],
				permissions: { tools: [], read_paths: [], write_paths: [], actions: [] },
				budget: { max_tokens: null, max_cost_usd: null, max_seconds: null },
				context: { instructions: `请执行「${spec.goal}」，关键步骤及时汇报进度。` },
				created_by: "core",
				reason: "initial delegation",
				parent_version: null,
			}],
			schedule: null,
			events: taskEvents,
			runs,
			results: [],
			feedback: [],
			cards: [],
			side_effects: [],
			approvals: isWaiting ? [approval] : [],
		};
	});

	return { tasks, events, details };
}
