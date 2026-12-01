import { attachmentUrl } from "./api.ts";
import type { LavenderEvent } from "./api.ts";
import { record, text } from "./workspaceModel.ts";
import { cooldownCards } from "./taskDetailModel.ts";
import type { CooldownCard } from "./taskDetailModel.ts";
import type { ChatAttachment } from "./chatAttachments.ts";
import type { CardSpec, CardSubmission } from "./cards/types.ts";
import { isHttpUrl, resolveCardEntry } from "./cards/validator.ts";

export interface ReplyTo {
	message_id: string;
	quote_text?: string;
	range?: { start: number; end: number };
}

export interface ForwardedTaskMeta {
	taskId: string;
	taskName: string;
	timestamp?: string;
}

export interface SourceItem {
	label: string;
	href: string;
}

export interface ActionStepItem {
	id: string;
	label: string;
	detail?: string;
	status: "complete" | "active" | "error";
	tool?: string;
	output?: string;
	shortResult?: string;
	artifact?: string;
}

export interface ActionStepRow {
	type: "single";
	step: ActionStepItem;
}

interface HistoricalTrace {
	phase: "running" | "done";
	elapsedSec?: number;
	rows: ActionStepRow[];
}

export interface ChatEntry {
	id: string;
	eventId: number;
	role: "user" | "assistant";
	text?: string;
	plainTextOnly?: boolean;
	timestamp?: string;
	messageIds: string[];
	artifacts: string[];
	attachments?: ChatAttachment[];
	cooldown?: CooldownCard;
	card?: unknown;
	validatedCard?: CardSpec;
	forwardedFrom?: ForwardedTaskMeta;
	replyTo?: ReplyTo;
	cardReply?: CardSubmission;
	sources?: SourceItem[];
	trace?: HistoricalTrace;
	threadIds?: string[];
}

export interface LocalReplyMeta {
	replyTo?: ReplyTo;
	cardReply?: CardSubmission;
	attachments?: ChatAttachment[];
	displayText?: string;
}

function formatShortTime(iso?: string): string | undefined {
	if (!iso) return undefined;
	const date = new Date(iso);
	if (Number.isNaN(date.getTime())) return undefined;
	return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

function parseReplyTo(raw: unknown): ReplyTo | undefined {
	const rec = record(raw);
	const messageId = text(rec.message_id);
	if (!messageId) return undefined;
	const range = record(rec.range);
	return {
		message_id: messageId,
		quote_text: text(rec.quote_text) || undefined,
		range: typeof range.start === "number" && typeof range.end === "number"
			? { start: range.start, end: range.end } : undefined,
	};
}

function parseCardReply(raw: unknown): CardSubmission | undefined {
	const rec = record(raw);
	const cardId = text(rec.card_id);
	const summary = text(rec.summary);
	if (!cardId || !summary) return undefined;
	return { card_id: cardId, summary, values: record(rec.values) as CardSubmission["values"] };
}

function parseSources(raw: unknown): SourceItem[] | undefined {
	if (!Array.isArray(raw)) return undefined;
	const out: SourceItem[] = [];
	for (const item of raw) {
		const rec = record(item);
		const href = text(rec.href || rec.url);
		if (!href || !isHttpUrl(href)) continue;
		out.push({ label: text(rec.label || rec.title) || href, href });
	}
	return out.length > 0 ? out : undefined;
}

function parseForwardedFrom(raw: unknown, fallbackTimestamp?: string): ForwardedTaskMeta | undefined {
	const rec = record(raw);
	const taskId = text(rec.taskId || rec.task_id);
	if (!taskId) return undefined;
	return {
		taskId,
		taskName: text(rec.taskName || rec.task_name) || taskId,
		timestamp: text(rec.timestamp) || fallbackTimestamp,
	};
}

function parseHistoricalTrace(raw: unknown): HistoricalTrace | undefined {
	const rec = record(raw);
	const items: unknown[] = Array.isArray(rec.steps) ? rec.steps : Array.isArray(rec.rows) ? rec.rows : [];
	const rows: ActionStepRow[] = [];
	for (const [i, value] of items.entries()) {
		const item = record(value);
		const step = item.step ? record(item.step) : item;
		const label = text(step.label || step.summary);
		if (!label) continue;
		const status = text(step.status);
		rows.push({ type: "single", step: {
			id: text(step.id) || `step-${i}`,
			label,
			detail: text(step.detail) || undefined,
			status: status === "active" || status === "running" ? "active"
				: status === "error" || status === "failed" ? "error" : "complete",
			tool: text(step.tool) || undefined,
			output: text(step.output) || undefined,
			shortResult: text(step.shortResult || step.short_result) || undefined,
			artifact: text(step.artifact) || undefined,
		} });
	}
	if (rows.length === 0) return undefined;
	return {
		phase: rec.phase === "running" ? "running" : "done",
		elapsedSec: typeof rec.elapsedSec === "number" ? rec.elapsedSec : typeof rec.elapsed_sec === "number" ? rec.elapsed_sec : undefined,
		rows,
	};
}

function safeStringList(raw: unknown): string[] {
	if (!Array.isArray(raw)) return [];
	return raw.flatMap(item => typeof item === "string" && item ? [item]
		: typeof item === "number" || typeof item === "boolean" ? [String(item)] : []);
}

function parseMessageAttachments(raw: unknown): ChatAttachment[] | undefined {
	if (!Array.isArray(raw) || raw.length === 0) return undefined;
	const out: ChatAttachment[] = [];
	for (const item of raw) {
		const rec = record(item);
		const id = text(rec.id);
		const filename = text(rec.filename);
		if (!id || !filename) continue;
		out.push({
			id,
			filename,
			mediaType: text(rec.mime || rec.mediaType) || "application/octet-stream",
			size: typeof rec.size === "number" && Number.isFinite(rec.size) ? rec.size : 0,
			url: attachmentUrl(id, text(rec.url) || undefined),
			sha256: text(rec.sha256) || undefined,
			createdAt: text(rec.created_at || rec.createdAt) || undefined,
		});
	}
	return out.length > 0 ? out : undefined;
}

/** Legacy rendering still consumes these entries, with its existing keys and order. */
export function buildEntries(
	events: LavenderEvent[],
	taskNameMap: ReadonlyMap<string, string>,
	localMeta: Readonly<Record<string, LocalReplyMeta>>,
	conversationId = "default",
): ChatEntry[] {
	const cooldowns = cooldownCards(events);
	const out: ChatEntry[] = [];
	for (const event of events) {
		if (event.conversation_id !== conversationId) continue;
		const payload = event.payload;
		const ts = formatShortTime(event.created_at);
		const base: ChatEntry = { id: `evt-${event.id}`, eventId: event.id, role: "assistant",
			timestamp: ts, messageIds: [], artifacts: [] };
		const cooldown = cooldowns.get(event.id);
		if (cooldown) {
			out.push({ ...base, cooldown });
			continue;
		}
		if (event.kind === "message.received") {
			const message = record(payload.message);
			const content = text(message.content);
			const msgId = text(message.id);
			const entryId = msgId || base.id;
			const meta = localMeta[entryId];
			const attachments = parseMessageAttachments(message.attachments) ?? meta?.attachments;
			if (!content && (!attachments || attachments.length === 0)) continue;
			const displayText = meta && "displayText" in meta ? meta.displayText : content;
			out.push({ ...base, id: entryId, role: "user", text: displayText || undefined,
				messageIds: msgId ? [msgId] : [], attachments,
				replyTo: parseReplyTo(message.reply_to ?? payload.reply_to) ?? meta?.replyTo,
				cardReply: parseCardReply(message.card_reply ?? payload.card_reply) ?? meta?.cardReply });
			continue;
		}
		if (event.kind === "reply.created") {
			const content = text(payload.text);
			const ids = safeStringList(payload.message_ids);
			const rawCard = payload.card ?? payload.spec;
			const hasRawCard = rawCard !== undefined && rawCard !== null;
			const sources = parseSources(payload.sources);
			const replyTo = parseReplyTo(payload.reply_to);
			const forwardedFrom = parseForwardedFrom(payload.forwarded_from, ts);
			const trace = parseHistoricalTrace(payload.action_checklist ?? payload.trace);
			const hasTextLevelMeta = Boolean(content || sources || replyTo || (!hasRawCard && (forwardedFrom || trace)));
			if (hasTextLevelMeta) {
				out.push({ ...base, text: content || undefined, messageIds: ids, sources, replyTo, forwardedFrom, trace });
			}
			if (hasRawCard) {
				const resolved = resolveCardEntry(rawCard);
				out.push({ ...base, id: hasTextLevelMeta ? `${base.id}-card` : base.id,
					timestamp: hasTextLevelMeta ? undefined : ts, messageIds: hasTextLevelMeta ? [] : ids,
					...resolved, forwardedFrom, trace: hasTextLevelMeta ? undefined : trace });
			}
			continue;
		}
		if (event.kind === "card.inserted") {
			const rawCard = payload.card ?? payload.spec;
			if (rawCard === undefined || rawCard === null) continue;
			const taskId = text(payload.task_id);
			const forwardedFrom = parseForwardedFrom(payload.forwarded_from, ts) ?? (taskId ? {
				taskId, taskName: taskNameMap.get(taskId) ?? (text(payload.task_name) || taskId), timestamp: ts,
			} : undefined);
			out.push({ ...base, ...resolveCardEntry(rawCard), forwardedFrom });
			continue;
		}
		if (event.kind === "result.created") {
			const result = record(payload.result);
			const summary = text(result.summary);
			const artifacts = safeStringList(result.artifacts);
			const rawCard = result.card ?? payload.card;
			const taskId = text(payload.task_id) || text(result.task_id);
			const forwardedFrom = taskId ? {
				taskId, taskName: taskNameMap.get(taskId) ?? (text(payload.task_name) || taskId), timestamp: ts,
			} : undefined;
			if (rawCard !== undefined && rawCard !== null) {
				out.push({ ...base, id: `${base.id}-card`, artifacts: summary ? [] : artifacts,
					...resolveCardEntry(rawCard), forwardedFrom });
			}
			if (summary || (artifacts.length > 0 && rawCard == null)) {
				out.push({ ...base, text: summary, artifacts, forwardedFrom });
			}
		}
	}
	return out;
}

interface BlockAnchor {
	key: string;
	entryId: string;
	eventId: number;
	role: ChatEntry["role"];
	timestamp?: string;
	forwardedFrom?: ForwardedTaskMeta;
	messageIds: readonly string[];
}

export type ChatBlock = BlockAnchor & (
	| { kind: "text"; text: string; plainTextOnly?: boolean; replyTo?: ReplyTo; cardReply?: CardSubmission; sources?: SourceItem[] }
	| { kind: "attachments"; attachments: readonly ChatAttachment[]; artifacts: readonly string[] }
	| { kind: "card"; card: CardSpec }
	| { kind: "cooldown"; card: CooldownCard }
	| { kind: "approval"; approvalId: string }
	| { kind: "tool-summary"; phase: "running" | "done"; elapsedSec?: number; steps: readonly Pick<ActionStepItem, "id" | "label" | "status" | "shortResult">[] }
	| { kind: "thread-notice"; threadId: string; sourceEventId: number }
);

interface ProjectionOptions {
	conversationId?: string;
	taskNameMap?: ReadonlyMap<string, string>;
	localMeta?: Readonly<Record<string, LocalReplyMeta>>;
	threadTaskIds?: ReadonlySet<string>;
}

/** Project the visible Ledger surface. Approval blocks reference the shared approval store by ID. */
export function projectChatBlocks(events: readonly LavenderEvent[], options: ProjectionOptions = {}): ChatBlock[] {
	const { conversationId = "default", taskNameMap = new Map(), localMeta = {} } = options;
	const byId = new Map<number, LavenderEvent>();
	for (const event of events) {
		if (event.conversation_id === conversationId && !byId.has(event.id)) byId.set(event.id, event);
	}
	const ordered = [...byId.values()].sort((a, b) => a.id - b.id);
	const threadTasks = new Set(options.threadTaskIds);
	for (const event of ordered) {
		if (event.kind === "threads.created" || event.kind === "thread.turn_summary") {
			const taskId = text(event.payload.task_id);
			if (taskId) threadTasks.add(taskId);
		}
	}
	const visible = ordered.filter(({ kind, payload }) => {
		if (kind !== "result.created" && kind !== "card.inserted") return true;
		const taskId = text(payload.task_id) || text(record(payload.result).task_id)
			|| parseForwardedFrom(payload.forwarded_from)?.taskId;
		return !payload.thread_id && !(taskId && threadTasks.has(taskId));
	});
	const entries = new Map<number, ChatEntry[]>();
	for (const entry of buildEntries(visible, taskNameMap, localMeta, conversationId)) {
		const group = entries.get(entry.eventId);
		if (group) group.push(entry);
		else entries.set(entry.eventId, [entry]);
	}

	const blocks: ChatBlock[] = [];
	const approvals = new Set<string>();
	for (const event of visible) {
		const group = entries.get(event.id) ?? [];
		for (const entry of group) {
			const anchor = { entryId: entry.id, eventId: entry.eventId, role: entry.role, messageIds: entry.messageIds,
				timestamp: entry.timestamp, forwardedFrom: entry.forwardedFrom };
			if (entry.trace) {
				blocks.push({ ...anchor, key: `${entry.id}:tool-summary:0`, kind: "tool-summary",
					phase: entry.trace.phase, elapsedSec: entry.trace.elapsedSec,
					steps: entry.trace.rows.map(({ step: { id, label, status, shortResult } }) => ({ id, label, status, shortResult })) });
			}
			if (entry.text || entry.replyTo || entry.cardReply || entry.sources) {
				blocks.push({ ...anchor, key: `${entry.id}:text:0`, kind: "text", text: entry.text ?? "",
					plainTextOnly: entry.plainTextOnly, replyTo: entry.replyTo, cardReply: entry.cardReply, sources: entry.sources });
			}
			if (entry.validatedCard) blocks.push({ ...anchor, key: `${entry.id}:card:0`, kind: "card", card: entry.validatedCard });
			if (entry.cooldown) blocks.push({ ...anchor, key: `${entry.id}:cooldown:0`, kind: "cooldown", card: entry.cooldown });
			if (entry.attachments?.length || entry.artifacts.length) {
				blocks.push({ ...anchor, key: `${entry.id}:attachments:0`, kind: "attachments",
					attachments: entry.attachments ?? [], artifacts: entry.artifacts });
			}
		}
		if (event.kind === "approvals.created") {
			const approvalId = text(event.payload.id) || text(event.payload.approval_id);
			if (approvalId && !approvals.has(approvalId)) {
				approvals.add(approvalId);
				blocks.push({ key: `approval:${approvalId}:0`, entryId: `evt-${event.id}`, eventId: event.id,
					role: "assistant", messageIds: safeStringList(event.payload.message_ids), kind: "approval", approvalId });
			}
		}
		const first = group[0];
		if (event.kind === "reply.created" && first && Array.isArray(event.payload.source_event_ids)) {
			for (const sourceId of new Set(event.payload.source_event_ids)) {
				const source = typeof sourceId === "number" && sourceId < event.id ? byId.get(sourceId) : undefined;
				const threadId = text(source?.payload.thread_id);
				if (source?.kind !== "thread.turn_summary" || !threadId) continue;
				blocks.push({ key: `${first.id}:thread-notice:${source.id}`, entryId: first.id,
					eventId: event.id, role: first.role, messageIds: first.messageIds, kind: "thread-notice",
					threadId, sourceEventId: source.id });
			}
		}
	}
	return blocks;
}

/** Materialize the typed projection for the existing interactive chat components. */
export function entriesFromBlocks(blocks: readonly ChatBlock[]): ChatEntry[] {
	const entries = new Map<string, ChatEntry>();
	for (const block of blocks) {
		if (block.kind === "approval") continue;
		let entry = entries.get(block.entryId);
		if (!entry) {
			entry = {
				id: block.entryId, eventId: block.eventId, role: block.role, timestamp: block.timestamp,
				messageIds: [...block.messageIds], artifacts: [], forwardedFrom: block.forwardedFrom,
			};
			entries.set(block.entryId, entry);
		}
		switch (block.kind) {
			case "thread-notice":
				entry.threadIds ??= [];
				if (!entry.threadIds.includes(block.threadId)) entry.threadIds.push(block.threadId);
				break;
			case "text":
				entry.text = block.text || undefined;
				entry.plainTextOnly = block.plainTextOnly;
				entry.replyTo = block.replyTo;
				entry.cardReply = block.cardReply;
				entry.sources = block.sources;
				break;
			case "attachments":
				entry.attachments = [...(entry.attachments ?? []), ...block.attachments];
				entry.artifacts = [...entry.artifacts, ...block.artifacts];
				break;
			case "card":
				entry.card = block.card;
				entry.validatedCard = block.card;
				break;
			case "cooldown":
				entry.cooldown = block.card;
				break;
			case "tool-summary":
				entry.trace = { phase: block.phase, elapsedSec: block.elapsedSec,
					rows: block.steps.map(step => ({ type: "single", step })) };
				break;
		}
	}
	return [...entries.values()].sort((a, b) => a.eventId - b.eventId || a.id.localeCompare(b.id));
}
