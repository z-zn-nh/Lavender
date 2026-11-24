import type { Approval, Brief, CooldownAction, InboxDetail, LavenderEvent, Run, TaskView } from "./api";

export function persistedApprovalDecision(
	approval: Pick<Approval, "status">,
	sessionDecision: string | null | undefined,
): "approved" | "denied" | null {
	if (sessionDecision === "approved" || sessionDecision === "denied") return sessionDecision;
	return approval.status === "pending" ? null : approval.status;
}

export type TaskSenderRole = "router" | "worker" | "coordinator" | "user";

export interface TaskCollaborationItem {
	id: string;
	sender: TaskSenderRole;
	senderLabel: string;
	createdAt: string;
	sortOrder: number;
	text: string;
	artifacts?: string[];
	approval?: Approval;
	cooldown?: CooldownCard;
	workerIndex?: number;
	workerKey?: string;
	workerActive?: boolean;
}

export interface CooldownCard {
	taskId: string;
	episode: string;
	reason: string;
	resetAt: string;
	configFix: boolean;
	wait: boolean;
	adapters: string[];
	api: boolean;
	budget: number | null;
	closed: boolean;
	approval: CooldownApproval | null;
	decisions: ReadonlyMap<string, "approved" | "denied">;
}

interface CooldownApproval {
	id: string;
	kind: "api" | "switch" | "other_switch" | "original_outsource";
}

export type CooldownSubmission = { runId: string } | { approval: CooldownApproval };

export function cooldownSubmission(action: CooldownAction, result: Record<string, unknown>): CooldownSubmission {
	const approvalId = text(result.approval_id);
	const runId = text(result.run_id);
	if (runId && !approvalId) return { runId };
	if (approvalId && !runId && action !== "cooldown_wait") {
		const kind = result.approval_kind;
		return { approval: { id: approvalId, kind: action === "cooldown_api" ? "api"
			: kind === "original_outsource" || kind === "other_switch" ? kind : "switch" } };
	}
	throw new Error("未收到有效的排队或审批结果。");
}

export function cooldownFeedback(card: CooldownCard, submission: CooldownSubmission | null) {
	if (submission && "runId" in submission) return { queued: true, pending: false, message: "已排队" };
	if (card.closed) return { queued: false, pending: false, message: "" };
	const approval = card.approval ?? submission?.approval;
	const decision = approval && card.decisions.get(approval.id);
	let message = "";
	if (decision === "denied") message = "已拒绝，尚未切换";
	else if (decision === "approved") message = approval?.kind === "original_outsource"
		? "原委托已批准；如需切换，请再次点击" : "已确认，尚未切换";
	else if (approval?.kind === "api") message = "已提交费用审批";
	else if (approval?.kind === "original_outsource") message = "请先处理原委托，尚未切换";
	else if (approval?.kind === "other_switch") message = "请先处理上一张切换确认，尚未切换";
	else if (approval) message = "等待切换确认，尚未切换";
	return { queued: false, pending: Boolean(approval && !decision), message };
}

export function cooldownCards(events: LavenderEvent[]): Map<number, CooldownCard> {
	const cards = new Map<number, CooldownCard>();
	const seen = new Set<string>();
	const closed = new Set<string>();
	const approvalsByEpisode = new Map<string, CooldownApproval[]>();
	const decisionsByConversation = new Map<string, Map<string, "approved" | "denied">>();
	for (const ev of events) {
		const p = ev.payload;
		// Approval creation is untrusted; user decisions and cooldown state have their own trust checks.
		if (ev.kind === "approvals.created" && ev.trust === "untrusted" && p.status === "pending"
			&& Array.isArray(p.action_tiers) && p.action_tiers.length === 1 && p.action_tiers[0] === "spend") {
			const id = text(p.id), taskId = text(p.task_id), args = record(p.arguments);
			const kind = p.tool_name === "subscription_api_spend" ? "api"
				: p.tool_name === "external_outsource" ? "switch" : null;
			const episode = text(kind === "api" ? args.episode : args.cooldown_episode);
			if (kind && episode && id && taskId) {
				const key = JSON.stringify([ev.conversation_id, taskId, episode]);
				const approvals = approvalsByEpisode.get(key) ?? [];
				approvals.push({ id, kind });
				approvalsByEpisode.set(key, approvals);
			}
		}
		if (ev.kind === "approval.decided" && ev.trust === "user_typed" && text(p.id)
			&& (p.status === "approved" || p.status === "denied")) {
			const decisions = decisionsByConversation.get(ev.conversation_id) ?? new Map();
			decisions.set(text(p.id), p.status);
			decisionsByConversation.set(ev.conversation_id, decisions);
		}
		if ((ev.kind === "subscription.wait" || ev.kind === "subscription.reset" || ev.kind === "subscription.cooldown") && ev.trust === "core") {
			const previous = ev.kind === "subscription.cooldown" ? ev.payload.previous_episode : ev.payload.episode;
			if (typeof previous === "string") closed.add(previous);
		}
		if (ev.kind === "adapter.cooldown_chosen" && ev.trust === "user_typed" && typeof ev.payload.episode === "string") {
			closed.add(ev.payload.episode);
		}
	}
	for (const ev of events) {
		if (ev.kind !== "adapter.cooldown" || ev.trust !== "core") continue;
		const p = ev.payload;
		const episode = text(p.episode), taskId = text(p.task_id);
		if (!episode || !taskId || seen.has(episode)) continue;
		seen.add(episode);
		const available = record(p.choices);
		const decisions = decisionsByConversation.get(ev.conversation_id) ?? new Map();
		const approvals = approvalsByEpisode.get(JSON.stringify([ev.conversation_id, taskId, episode]));
		cards.set(ev.id, { episode, taskId, reason: text(p.reason), resetAt: text(p.reset_at), configFix: p.requires_config_fix === true,
			approval: approvals?.find(({ id }) => !decisions.has(id)) ?? null, decisions,
			wait: available.wait === true, api: available.api === true, closed: closed.has(episode),
			budget: typeof p.max_cost_usd === "number" ? p.max_cost_usd : null,
			adapters: Array.isArray(available.switch) ? available.switch.filter((value): value is string => typeof value === "string") : [],
		});
	}
	return cards;
}

function record(value: unknown): Record<string, unknown> {
	return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function text(value: unknown): string {
	return typeof value === "string" ? value : "";
}

const RUN_LABEL = (index: number) => `Worker #${index}`;

function findWorkerIndex(
	runId: string | null | undefined,
	createdAt: string,
	runsAsc: Run[],
): { index: number; run: Run | null } {
	if (runsAsc.length === 0) return { index: 1, run: null };
	if (runId) {
		const idx = runsAsc.findIndex(r => r.id === runId);
		if (idx >= 0) return { index: idx + 1, run: runsAsc[idx] };
	}
	let matchIdx = 0;
	for (let i = 0; i < runsAsc.length; i++) {
		if (runsAsc[i].created_at <= createdAt) matchIdx = i;
	}
	return { index: matchIdx + 1, run: runsAsc[matchIdx] };
}

function workerKey(taskId: string, run: Run | null, index: number): string {
	return run ? `${taskId}:${run.id}` : `${taskId}:worker:${index}`;
}

function briefBody(brief: Brief): string {
	const instructions = text(record(brief.context).instructions).trim();
	const cleanReason = brief.reason?.replace(/^coordinator:\s*/i, "").trim() ?? "";
	if (brief.reason?.startsWith("coordinator:")) {
		return cleanReason ? `调整任务规划（v${brief.version}）：${brief.goal}\n\n${cleanReason}` : `调整任务规划（v${brief.version}）：${brief.goal}`;
	}
	const parts = [`v${brief.version} 派单：${brief.goal}`];
	if (instructions) parts.push(instructions);
	else if (cleanReason && cleanReason !== "initial delegation") parts.push(cleanReason);
	return parts.join("\n\n");
}

function extractApprovalFromEvent(event: LavenderEvent): Approval | null {
	const p = event.payload;
	const candidate = typeof p.id === "string" ? p : record(p.approval);
	if (typeof candidate.id !== "string" || typeof candidate.tool_name !== "string") return null;
	return candidate as unknown as Approval;
}

export function buildTaskStream(
	detail: InboxDetail | null,
	taskView: TaskView | null,
	liveEvents: LavenderEvent[],
	taskId: string,
): TaskCollaborationItem[] {
	const task = detail?.task ?? taskView?.task;
	if (!task) return [];

	const rawRuns = detail?.runs?.length ? detail.runs : (taskView?.runs ?? []);
	const runsAsc = [...rawRuns].sort((a, b) => a.created_at.localeCompare(b.created_at));
	const runIds = new Set(runsAsc.map(r => r.id));

	const briefList = detail?.briefs?.length
		? [...detail.briefs].sort((a, b) => a.version - b.version || a.created_at.localeCompare(b.created_at))
		: (taskView?.brief ? [taskView.brief] : []);

	const eventMap = new Map<number, LavenderEvent>();
	for (const ev of [...(detail?.events ?? []), ...(detail?.cards ?? [])]) eventMap.set(ev.id, ev);
	for (const ev of liveEvents) {
		const p = ev.payload;
		const evTaskId = text(p.task_id) || text(record(p.result).task_id) || text(record(p.approval).task_id);
		const evRunId = text(p.run_id);
		if (evTaskId === taskId || (evRunId && runIds.has(evRunId))) {
			eventMap.set(ev.id, ev);
		}
	}
	const mergedEvents = [...eventMap.values()].sort(
		(a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id,
	);

	const items: TaskCollaborationItem[] = [];
	let seq = 0;

	for (const brief of briefList) {
		const isCoordinator = brief.reason?.startsWith("coordinator:") ?? false;
		items.push({
			id: `brief:${brief.id}`,
			sender: isCoordinator ? "coordinator" : "router",
			senderLabel: isCoordinator ? "Coordinator" : "Router",
			createdAt: brief.created_at,
			sortOrder: seq++,
			text: briefBody(brief),
		});
	}

	const cooldowns = cooldownCards(mergedEvents);
	const runsWithContent = new Set<string>();
	const approvalRecords = new Map<string, Approval>();
	for (const app of detail?.approvals ?? []) {
		approvalRecords.set(app.id, { ...app, task_id: taskId });
	}
	for (const ev of mergedEvents) {
		const p = ev.payload;
		const cooldown = cooldowns.get(ev.id);
		if (cooldown) {
			items.push({ id: `cooldown:${cooldown.episode}`, sender: "router", senderLabel: "Router",
				createdAt: ev.created_at, sortOrder: seq++, text: "", cooldown });
			continue;
		}
		if (ev.kind === "approvals.created") {
			const parsed = extractApprovalFromEvent(ev);
			if (parsed) approvalRecords.set(parsed.id, { ...parsed, task_id: parsed.task_id ?? taskId });
		}
		if (ev.kind === "approval.decided" || ev.kind === "approval.reassigned") {
			const pId = text(p.id) || text(p.approval_id);
			if (pId) {
				const existing = approvalRecords.get(pId);
				const nextStatus = text(p.status) as Approval["status"];
				if (existing && nextStatus) approvalRecords.set(pId, { ...existing, status: nextStatus });
			}
		}

		if (ev.kind === "worker.progress") {
			const msg = text(p.message) || text(p.summary);
			if (!msg) continue;
			const evRunId = text(p.run_id);
			if (evRunId) runsWithContent.add(evRunId);
			const { index, run } = findWorkerIndex(evRunId, ev.created_at, runsAsc);
			items.push({
				id: `event:${ev.id}`,
				sender: "worker",
				senderLabel: RUN_LABEL(index),
				createdAt: ev.created_at,
				sortOrder: seq++,
				text: msg,
				workerIndex: index,
				workerKey: workerKey(taskId, run, index),
				workerActive: run?.status === "running",
			});
			continue;
		}

		if (ev.kind === "workspace.delivery_finished" && ev.trust === "core") {
			const summary = text(p.summary);
			if (summary) items.push({ id: `event:${ev.id}`, sender: "router", senderLabel: "Router",
				createdAt: ev.created_at, sortOrder: seq++, text: summary });
			continue;
		}

		if (ev.kind === "coordinator.note" || ev.kind === "coordinator.notice") {
			const msg = text(p.text) || text(p.note) || text(p.message) || text(p.summary) || text(p.reason);
			if (!msg) continue;
			items.push({
				id: `event:${ev.id}`,
				sender: "coordinator",
				senderLabel: "Coordinator",
				createdAt: ev.created_at,
				sortOrder: seq++,
				text: msg,
			});
			continue;
		}

		if (ev.kind === "card.inserted") {
			const cardKind = text(p.kind);
			if (!["task_stuck", "task_paused", "task_failed"].includes(cardKind)) continue;
			const msg = text(p.question) || text(p.reason) || text(p.error) || text(p.summary)
				|| (cardKind === "task_stuck" ? "需要你补充信息才能继续。" : cardKind === "task_failed" ? "任务执行失败。" : "任务已暂停。");
			const evRunId = text(p.run_id);
			if (evRunId) runsWithContent.add(evRunId);
			const { index, run } = findWorkerIndex(evRunId, ev.created_at, runsAsc);
			items.push({
				id: `event:${ev.id}`,
				sender: "worker",
				senderLabel: RUN_LABEL(index),
				createdAt: ev.created_at,
				sortOrder: seq++,
				text: msg,
				workerIndex: index,
				workerKey: workerKey(taskId, run, index),
				workerActive: false,
			});
			continue;
		}

		if (ev.kind === "task.answer") {
			const ans = text(p.answer);
			if (!ans) continue;
			items.push({
				id: `event:${ev.id}`,
				sender: "user",
				senderLabel: "你",
				createdAt: ev.created_at,
				sortOrder: seq++,
				text: ans,
			});
		}
	}

	const results = detail?.results?.length ? detail.results : (taskView?.results ?? []);
	for (const res of results) {
		if (res.run_id) runsWithContent.add(res.run_id);
		const { index, run } = findWorkerIndex(res.run_id, res.created_at, runsAsc);
		items.push({
			id: `result:${res.id}`,
			sender: "worker",
			senderLabel: RUN_LABEL(index),
			createdAt: res.created_at,
			sortOrder: seq++,
			text: res.summary || "已完成本阶段产出。",
			artifacts: res.artifacts,
			workerIndex: index,
			workerKey: workerKey(taskId, run, index),
			workerActive: false,
		});
	}

	for (const fb of detail?.feedback ?? []) {
		items.push({
			id: `feedback:${fb.id}`,
			sender: "user",
			senderLabel: "你",
			createdAt: fb.created_at,
			sortOrder: seq++,
			text: fb.text,
		});
	}

	for (const app of approvalRecords.values()) {
		if (app.task_id && app.task_id !== taskId) continue;
		const argRunId = text(record(app.arguments).run_id);
		if (argRunId) runsWithContent.add(argRunId);
		const { index, run } = findWorkerIndex(argRunId || null, app.created_at, runsAsc);
		items.push({
			id: `approval:${app.id}`,
			sender: "worker",
			senderLabel: RUN_LABEL(index),
			createdAt: app.created_at,
			sortOrder: seq++,
			text: "",
			approval: app,
			workerIndex: index,
			workerKey: workerKey(taskId, run, index),
			workerActive: run?.status === "running",
		});
	}

	for (let i = 0; i < runsAsc.length; i++) {
		const run = runsAsc[i];
		if (runsWithContent.has(run.id)) continue;
		const index = i + 1;
		const statusHint = run.status === "pending"
			? "已接单，准备开始执行。"
			: run.status === "running"
				? "正在执行当前步骤…"
				: run.status === "cancelled"
					? "本轮执行已取消。"
					: "已完成本轮执行。";
		items.push({
			id: `run:${run.id}`,
			sender: "worker",
			senderLabel: RUN_LABEL(index),
			createdAt: run.created_at,
			sortOrder: seq++,
			text: statusHint,
			workerIndex: index,
			workerKey: workerKey(taskId, run, index),
			workerActive: run.status === "running",
		});
	}

	return items.sort((a, b) => a.createdAt.localeCompare(b.createdAt) || a.sortOrder - b.sortOrder);
}
