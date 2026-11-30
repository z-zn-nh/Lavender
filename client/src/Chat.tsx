import { Component, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ChangeEvent, ClipboardEvent, KeyboardEvent, ReactNode, RefObject } from "react";
import { createPortal } from "react-dom";
import {
	ArrowDown,
	ArrowUp,
	CheckIcon,
	ChevronDownIcon,
	CircleIcon,
	Clock,
	Copy,
	CornerUpLeft,
	ExternalLink,
	ImageIcon,
	Loader2Icon,
	Paperclip,
	Quote,
	X,
	XCircleIcon,
} from "lucide-react";

import type {
	Approval,
	ChatHandleView,
	CooldownAction,
	FolderView,
	HandlePromotionButtonState,
	LavenderEvent,
	ProviderWait,
	TaskView,
	ThreadApprovalView,
	ThreadView,
} from "./api";
import {
	attachmentUrl,
	cancelProviderWait,
	chatHandles,
	getTasks,
	handlePromotionFeedback,
	postInboxAction,
	postMessage,
	promoteHandle,
	resolveHandlePromotionState,
	touchAttachment,
	uploadAttachment,
	workspaceRawUrl,
} from "./api";
import { errorText, providerWaitLabel, record, taskName, text } from "./workspaceModel";
import { cooldownCards, cooldownFeedback, cooldownSubmission } from "./taskDetailModel";
import type { CooldownCard, CooldownSubmission } from "./taskDetailModel";
import { activitiesSince, activityArtifact, activityStatusToStepStatus, formatDuration } from "./activity";
import type { ActivityItem } from "./activity";
import { OutputBlock, toolLucideIcon } from "./activityView";
import { ApprovalBody } from "./Attention";
import ThreadApprovalCard from "./ThreadApprovalCard";
import {
	DEFAULT_ASK_ROUTER_APPROVAL_QUESTION,
	findMatchingThread,
	folderDisplayName,
	formatQuotedApprovalMessage,
	isApprovalThreadCancelled,
	mergeApprovalRecord,
} from "./v5WorkspaceModel";
import type { ApprovalQuoteContext, ApprovalSurface } from "./v5WorkspaceModel";
import {
	ATTACHMENT_TOUCH_INTERVAL_MS,
	canSendComposerPayload,
	extractClipboardFiles,
	isAttachmentUploadRetryable,
	isImageMediaType,
	markDraftAttachmentExpired,
	MAX_ATTACHMENT_BYTES,
	renewDraftAttachmentLeases,
	resolveAttachmentFilename,
	subscribeDraftLeaseRenewal,
	type ChatAttachment,
	type DraftAttachmentItem,
} from "./chatAttachments";
import {
	isBubbleTextPillCandidate,
	measureSingleLineHeight,
	resolveBubbleContentClass,
} from "./chatBubbles";
import {
	applyMentionSelection,
	detectAtMention,
	extractKnownMentionTitles,
	filterMentionTasks,
	filterUnfinishedMentionTasks,
	splitTaskMentions,
	type MentionTaskItem,
} from "./chatMentions";
import { chatDistanceFromBottom, isNearChatBottom, reduceChatAutoFollow } from "./chatScroll";
import { artifactKind, artifactName, parseDiff } from "./panel";
import { Avatar, Icon } from "./ui";
import { Markdown, MENTION_CHIP_CLASS } from "./markdown";
import SoulEditCard from "./SoulEditCard";

import { CardRenderer } from "@/cards/CardRenderer";
import { canSubmitCard, cardFreezeKey, resolveSubmittedCards } from "@/cards/submissionState";
import { getCardQuoteLabel } from "@/cards/summary";
import type { CardSpec, CardSubmission } from "@/cards/types";
import { formatMalformedCardText, isHttpUrl, resolveCardEntry, validateCardSpec } from "@/cards/validator";

import {
	DragDropOverlay,
	DraftAttachmentStrip,
	FileAttachmentCard,
	ImagePreviewDialog,
	ScatteredPhotoStack,
} from "@/components/chat/ChatAttachmentCards";
import { Bubble, BubbleContent } from "@/components/ai-elements/bubble";
import { ChainOfThoughtStep } from "@/components/ai-elements/chain-of-thought";
import {
	Message,
	MessageContent,
	MessageHeader,
} from "@/components/ai-elements/message";
import {
	Source,
	Sources,
	SourcesContent,
	SourcesTrigger,
} from "@/components/ai-elements/sources";
import {
	Trace,
	TraceCollapsible,
	TraceCollapsibleContent,
	TraceCollapsibleTrigger,
	TraceLine,
	TraceTitle,
} from "@/components/ai-elements/trace";
import { Avatar as UiAvatar, AvatarFallback as UiAvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { CardDescription } from "@/components/ui/card";
import {
	ContextMenu,
	ContextMenuContent,
	ContextMenuItem,
	ContextMenuSeparator,
	ContextMenuTrigger,
} from "@/components/ui/context-menu";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { ScrollArea } from "@/components/ui/scroll-area";

export interface DraftRequest {
	key: number;
	text: string;
}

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

interface ActionStepItem {
	id: string;
	label: string;
	detail?: string;
	status: "complete" | "active" | "error";
	tool?: string;
	output?: string;
	shortResult?: string;
	artifact?: string;
}

interface ActionStepRow {
	type: "single";
	step: ActionStepItem;
}

interface HistoricalTrace {
	phase: "running" | "done";
	elapsedSec?: number;
	rows: ActionStepRow[];
}

interface ChatEntry {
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
}

interface ResolvedQuote {
	author: string;
	displayText: string;
	rawText: string;
	targetRole?: "user" | "assistant";
}

interface LocalReplyMeta {
	replyTo?: ReplyTo;
	cardReply?: CardSubmission;
	attachments?: ChatAttachment[];
	displayText?: string;
}

const QUICK_PROMPTS = [
	{ label: "梳理今天待办", text: "帮我梳理一下今天可以优先处理的事项" },
	{ label: "整理内容要点", text: "帮我把下面这段内容提炼成关键要点：\n" },
	{ label: "设置每日提醒", text: "每天早上 9:00 提醒我【查看今日安排】" },
] as const;

export const USER_BUBBLE_SURFACE =
	"max-w-[72%] min-w-0 *:data-[slot=bubble-content]:bg-bubble-user";

export const ASSISTANT_BUBBLE_SURFACE =
	"max-w-[72%] min-w-0 *:data-[slot=bubble-content]:bg-bubble-agent";

async function copyTextToClipboard(value: string): Promise<boolean> {
	if (!value) return false;
	if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
		try {
			await navigator.clipboard.writeText(value);
			return true;
		} catch {
			// Fall back to execCommand below for restricted webviews.
		}
	}
	if (typeof document !== "undefined") {
		try {
			const textarea = document.createElement("textarea");
			textarea.value = value;
			textarea.setAttribute("readonly", "");
			textarea.style.position = "fixed";
			textarea.style.opacity = "0";
			document.body.appendChild(textarea);
			textarea.select();
			const ok = document.execCommand("copy");
			document.body.removeChild(textarea);
			return ok;
		} catch {
			return false;
		}
	}
	return false;
}

function isInteractiveBubbleTarget(target: EventTarget | null): boolean {
	return (
		target instanceof Element
		&& Boolean(target.closest('a, button, input, textarea, select, summary, [role="button"], [data-no-bubble-toggle]'))
	);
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
	const quoteText = text(rec.quote_text) || undefined;
	const rangeRec = record(rec.range);
	const range =
		typeof rangeRec.start === "number" && typeof rangeRec.end === "number"
			? { start: rangeRec.start, end: rangeRec.end }
			: undefined;
	return { message_id: messageId, quote_text: quoteText, range };
}

function parseCardReply(raw: unknown): CardSubmission | undefined {
	const rec = record(raw);
	const cardId = text(rec.card_id);
	const summary = text(rec.summary);
	if (!cardId || !summary) return undefined;
	const values = record(rec.values) as CardSubmission["values"];
	return { card_id: cardId, summary, values };
}

function parseSources(raw: unknown): SourceItem[] | undefined {
	if (!Array.isArray(raw)) return undefined;
	const out: SourceItem[] = [];
	for (const item of raw) {
		const rec = record(item);
		const href = text(rec.href || rec.url);
		if (!href || !isHttpUrl(href)) continue;
		const label = text(rec.label || rec.title) || href;
		out.push({ label, href });
	}
	return out.length > 0 ? out : undefined;
}

function parseForwardedFrom(
	raw: unknown,
	fallbackTimestamp?: string,
): ForwardedTaskMeta | undefined {
	const rec = record(raw);
	const taskId = text(rec.taskId || rec.task_id);
	const name = text(rec.taskName || rec.task_name);
	if (!taskId) return undefined;
	return {
		taskId,
		taskName: name || taskId,
		timestamp: text(rec.timestamp) || fallbackTimestamp,
	};
}

function parseHistoricalTrace(raw: unknown): HistoricalTrace | undefined {
	const rec = record(raw);
	const sourceList: unknown[] = Array.isArray(rec.steps)
		? rec.steps
		: Array.isArray(rec.rows)
			? rec.rows
			: [];
	if (sourceList.length === 0) return undefined;
	const rows: ActionStepRow[] = [];
	for (let i = 0; i < sourceList.length; i++) {
		const item = record(sourceList[i]);
		const stepRec = item.step ? record(item.step) : item;
		const label = text(stepRec.label || stepRec.summary);
		if (!label) continue;
		const rawStatus = text(stepRec.status);
		const status: ActionStepItem["status"] =
			rawStatus === "active" || rawStatus === "running"
				? "active"
				: rawStatus === "error" || rawStatus === "failed"
					? "error"
					: "complete";
		rows.push({
			type: "single",
			step: {
				id: text(stepRec.id) || `step-${i}`,
				label,
				detail: text(stepRec.detail) || undefined,
				status,
				tool: text(stepRec.tool) || undefined,
				output: text(stepRec.output) || undefined,
				shortResult: text(stepRec.shortResult || stepRec.short_result) || undefined,
				artifact: text(stepRec.artifact) || undefined,
			},
		});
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
	const out: string[] = [];
	for (const item of raw) {
		if (typeof item === "string" && item) out.push(item);
		else if (typeof item === "number" || typeof item === "boolean") out.push(String(item));
	}
	return out;
}

function getCardLabelFromRaw(rawCard: unknown): string {
	try {
		const validated = validateCardSpec(rawCard);
		if (validated.ok) return getCardQuoteLabel(validated.spec);
	} catch {
		// Fall through to safe malformed card label.
	}
	return formatMalformedCardText(rawCard);
}

function parseMessageAttachments(raw: unknown): ChatAttachment[] | undefined {
	if (!Array.isArray(raw) || raw.length === 0) return undefined;
	const out: ChatAttachment[] = [];
	for (const item of raw) {
		const rec = record(item);
		const id = text(rec.id);
		const filename = text(rec.filename);
		if (!id || !filename) continue;
		const mediaType = text(rec.mime || rec.mediaType) || "application/octet-stream";
		const size = typeof rec.size === "number" && Number.isFinite(rec.size) ? rec.size : 0;
		const rawUrl = text(rec.url) || undefined;
		out.push({
			id,
			filename,
			mediaType,
			size,
			url: attachmentUrl(id, rawUrl),
			sha256: text(rec.sha256) || undefined,
			createdAt: text(rec.created_at || rec.createdAt) || undefined,
		});
	}
	return out.length > 0 ? out : undefined;
}

function getAttachmentQuoteLabel(attachments?: readonly ChatAttachment[]): string | undefined {
	if (!attachments || attachments.length === 0) return undefined;
	if (attachments.length === 1) return attachments[0]?.filename || "附件";
	return `${attachments.length} 个附件`;
}

/** Parse real Lavender events on the default conversation into structured chat entries. */
function buildEntries(
	events: LavenderEvent[],
	taskNameMap: Map<string, string>,
	localMeta: Record<string, LocalReplyMeta>,
): ChatEntry[] {
	const cooldowns = cooldownCards(events);
	const out: ChatEntry[] = [];

	for (const event of events) {
		if (event.conversation_id !== "default") continue;
		const ts = formatShortTime(event.created_at);

		const cooldown = cooldowns.get(event.id);
		if (cooldown) {
			out.push({
				id: `evt-${event.id}`,
				eventId: event.id,
				role: "assistant",
				timestamp: ts,
				messageIds: [],
				artifacts: [],
				cooldown,
			});
			continue;
		}

		if (event.kind === "message.received") {
			const message = record(event.payload.message);
			const content = text(message.content);
			const msgId = text(message.id);
			const entryId = msgId || `evt-${event.id}`;
			const meta = (msgId && localMeta[msgId]) || localMeta[entryId];
			const serverAttachments = parseMessageAttachments(message.attachments);
			const attachments = serverAttachments ?? meta?.attachments;
			if (!content && (!attachments || attachments.length === 0)) continue;
			const replyTo = parseReplyTo(message.reply_to ?? event.payload.reply_to) ?? meta?.replyTo;
			const cardReply = parseCardReply(message.card_reply ?? event.payload.card_reply) ?? meta?.cardReply;
			const displayText = meta && "displayText" in meta ? meta.displayText : content;

			out.push({
				id: entryId,
				eventId: event.id,
				role: "user",
				text: displayText || undefined,
				timestamp: ts,
				messageIds: msgId ? [msgId] : [],
				artifacts: [],
				attachments,
				replyTo,
				cardReply,
			});
			continue;
		}

		if (event.kind === "reply.created") {
			const content = text(event.payload.text);
			const ids = safeStringList(event.payload.message_ids);
			const rawCard = event.payload.card ?? event.payload.spec;
			const hasRawCard = rawCard !== undefined && rawCard !== null;
			const sources = parseSources(event.payload.sources);
			const replyTo = parseReplyTo(event.payload.reply_to);
			const forwardedFrom = parseForwardedFrom(event.payload.forwarded_from, ts);
			const trace = parseHistoricalTrace(event.payload.action_checklist ?? event.payload.trace);

			const hasTextLevelMeta = Boolean(
				content || sources || replyTo || (!hasRawCard && (forwardedFrom || trace)),
			);
			if (hasTextLevelMeta) {
				out.push({
					id: `evt-${event.id}`,
					eventId: event.id,
					role: "assistant",
					text: content || undefined,
					timestamp: ts,
					messageIds: ids,
					artifacts: [],
					replyTo,
					forwardedFrom,
					sources,
					trace,
				});
			}

			if (hasRawCard) {
				const resolved = resolveCardEntry(rawCard);
				out.push({
					id: hasTextLevelMeta ? `evt-${event.id}-card` : `evt-${event.id}`,
					eventId: event.id,
					role: "assistant",
					timestamp: hasTextLevelMeta ? undefined : ts,
					messageIds: hasTextLevelMeta ? [] : ids,
					artifacts: [],
					...resolved,
					forwardedFrom,
					trace: hasTextLevelMeta ? undefined : trace,
				});
			}
			continue;
		}

		if (event.kind === "card.inserted") {
			const rawCard = event.payload.card ?? event.payload.spec;
			if (rawCard === undefined || rawCard === null) continue;
			const taskId = text(event.payload.task_id);
			const forwardedFrom =
				parseForwardedFrom(event.payload.forwarded_from, ts) ??
				(taskId
					? {
							taskId,
							taskName: taskNameMap.get(taskId) ?? (text(event.payload.task_name) || taskId),
							timestamp: ts,
						}
					: undefined);
			const resolved = resolveCardEntry(rawCard);
			out.push({
				id: `evt-${event.id}`,
				eventId: event.id,
				role: "assistant",
				timestamp: ts,
				messageIds: [],
				artifacts: [],
				...resolved,
				forwardedFrom,
			});
			continue;
		}

		if (event.kind === "result.created") {
			const result = record(event.payload.result);
			const summary = text(result.summary);
			const artifacts = safeStringList(result.artifacts);
			const rawCard = result.card ?? event.payload.card;
			const taskId = text(event.payload.task_id) || text(result.task_id);
			const forwardedFrom: ForwardedTaskMeta | undefined = taskId
				? {
						taskId,
						taskName: taskNameMap.get(taskId) ?? (text(event.payload.task_name) || taskId),
						timestamp: ts,
					}
				: undefined;

			let cardRendered = false;
			if (rawCard !== undefined && rawCard !== null) {
				const resolved = resolveCardEntry(rawCard);
				cardRendered = resolved.card !== undefined;
				out.push({
					id: `evt-${event.id}-card`,
					eventId: event.id,
					role: "assistant",
					timestamp: ts,
					messageIds: [],
					artifacts: summary ? [] : artifacts,
					...resolved,
					forwardedFrom,
				});
			}

			if (summary || (artifacts.length > 0 && !cardRendered && rawCard == null)) {
				out.push({
					id: `evt-${event.id}`,
					eventId: event.id,
					role: "assistant",
					text: summary,
					timestamp: ts,
					messageIds: [],
					artifacts,
					forwardedFrom,
				});
			}
		}
	}

	return out;
}

class CardErrorBoundary extends Component<
	{ fallbackText: string; children: ReactNode },
	{ hasError: boolean }
> {
	state = { hasError: false };

	static getDerivedStateFromError() {
		return { hasError: true };
	}

	override componentDidUpdate(prevProps: { fallbackText: string; children: ReactNode }) {
		if (prevProps.children !== this.props.children && this.state.hasError) {
			this.setState({ hasError: false });
		}
	}

	override render() {
		if (this.state.hasError) {
			return (
				<Bubble variant="secondary" align="start" className="max-w-[72%]">
					<BubbleContent>
						<span className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
							{this.props.fallbackText}
						</span>
					</BubbleContent>
				</Bubble>
			);
		}
		return this.props.children;
	}
}

/** Task & conversation approvals surfaced inline in chat, plus replay decisions. */
function chatApprovals(events: LavenderEvent[]): { approvals: Approval[]; decided: Record<string, string> } {
	const approvals = new Map<string, Approval>();
	const decided: Record<string, string> = {};
	for (const event of events) {
		if (event.conversation_id !== "default") continue;
		const payload = event.payload;
		if (
			(event.kind === "approvals.created"
				|| event.kind === "approval.reassigned"
				|| event.kind === "approval.decided")
			&& (typeof payload.id === "string" || typeof payload.approval_id === "string")
		) {
			const approvalId = typeof payload.id === "string" ? payload.id : String(payload.approval_id);
			const merged = mergeApprovalRecord(approvals.get(approvalId), payload);
			if (merged) {
				approvals.set(merged.id, merged);
				if (merged.status === "approved" || merged.status === "denied") {
					decided[merged.id] = merged.status;
				}
			} else if (event.kind === "approval.decided") {
				const st = text(payload.status);
				if (st) decided[approvalId] = st;
			}
		}
		if (event.kind === "approvals.router_approved" && typeof payload.approval_id === "string") {
			if (!decided[payload.approval_id]) {
				decided[payload.approval_id] = "router_approved";
			}
		}
	}
	return { approvals: [...approvals.values()], decided };
}

function enrichChatApprovals(
	base: { approvals: Approval[]; decided: Record<string, string> },
	threads: readonly ThreadView[],
	approvalReceipts: Record<string, Approval | ThreadApprovalView>,
	approvalStateById?: ReadonlyMap<string, Approval>,
	approvalStateDecided?: Record<string, string>,
	suppressedPendingApprovalIds?: ReadonlySet<string>,
): { approvals: Approval[]; decided: Record<string, string> } {
	const decided: Record<string, string> = { ...base.decided };
	if (approvalStateDecided) {
		for (const [id, status] of Object.entries(approvalStateDecided)) {
			if (status === "approved" || status === "denied" || (!decided[id] && status === "router_approved")) {
				decided[id] = status;
			}
		}
	}
	const approvals: Approval[] = [];
	for (const item of base.approvals) {
		const fromState = approvalStateById?.get(item.id);
		const withState = fromState ? mergeApprovalRecord(item, fromState) ?? item : item;
		const matched = findMatchingThread(withState, threads);
		const receipt = approvalReceipts[item.id];
		const merged = mergeApprovalRecord(withState, receipt ?? withState, matched) ?? withState;
		if (merged.status === "approved" || merged.status === "denied") {
			decided[merged.id] = merged.status;
		}
		const effectiveStatus = decided[merged.id] ?? merged.status;
		if (effectiveStatus === "pending" && suppressedPendingApprovalIds?.has(merged.id)) {
			continue;
		}
		approvals.push(merged);
	}
	return { approvals, decided };
}

function ActionStepItemView({
	step,
	onOpenArtifact,
}: {
	step: ActionStepItem;
	onOpenArtifact?: (path: string) => void;
}) {
	const [expanded, setExpanded] = useState(false);
	const isActive = step.status === "active";
	const isError = step.status === "error";
	const StepIcon = step.tool
		? toolLucideIcon(step.tool)
		: isActive
			? Loader2Icon
			: isError
				? XCircleIcon
				: CheckIcon;
	const hasExpandableOutput = Boolean(
		step.tool === "run_command" || step.output || step.shortResult,
	);
	const outputItem: ActivityItem = {
		id: step.id,
		tool: step.tool ?? "",
		summary: step.label,
		messageIds: [],
		status: isActive ? "running" : isError ? "failed" : "ok",
		startedAt: 0,
		durationMs: null,
		shortResult: step.shortResult ?? "",
		chunks: [],
		output: step.output ?? "",
	};

	const labelContent = (
		<div className="flex min-w-0 items-center justify-between gap-2">
			{hasExpandableOutput ? (
				<button
					type="button"
					aria-expanded={expanded}
					onClick={() => setExpanded(prev => !prev)}
					className="flex min-w-0 flex-1 items-center gap-1.5 text-left hover:text-foreground"
				>
					<span className="truncate">{step.label}</span>
				</button>
			) : (
				<span className="min-w-0 flex-1 truncate">{step.label}</span>
			)}
			<span className="shrink-0 text-xs" aria-label={isActive ? "进行中" : isError ? "失败" : "已完成"}>
				{isActive ? (
					<Loader2Icon className="size-3.5 animate-spin text-muted-foreground" />
				) : isError ? (
					<span className="text-destructive">✕</span>
				) : (
					<span className="text-muted-foreground">✓</span>
				)}
			</span>
		</div>
	);

	return (
		<ChainOfThoughtStep
			icon={StepIcon}
			status={step.status}
			label={labelContent}
			description={step.detail}
			className={isActive && !step.tool ? "[&>div:first-child>svg]:animate-spin" : undefined}
		>
			{expanded && hasExpandableOutput && <OutputBlock item={outputItem} />}
			{step.artifact && onOpenArtifact && (
				<div className="pt-0.5">
					<AttachmentPill path={step.artifact} onOpen={onOpenArtifact} />
				</div>
			)}
		</ChainOfThoughtStep>
	);
}

function ActionChecklist({
	phase,
	initialElapsedSec = 0,
	rows,
	defaultOpenOverride,
	artifacts,
	onOpenArtifact,
}: {
	phase: "running" | "done";
	initialElapsedSec?: number;
	rows: ActionStepRow[];
	defaultOpenOverride?: boolean;
	artifacts?: string[];
	onOpenArtifact?: (path: string) => void;
}) {
	const hasActiveStep = useMemo(
		() => rows.some(row => row.step.status === "active"),
		[rows],
	);
	const allStepsDone = useMemo(
		() => phase === "done" || (rows.length > 0 && !hasActiveStep && phase !== "running"),
		[phase, rows, hasActiveStep],
	);
	const failedCount = useMemo(
		() => rows.filter(row => row.step.status === "error").length,
		[rows],
	);
	const latestActive = useMemo(
		() => [...rows].reverse().find(row => row.step.status === "active")?.step ?? null,
		[rows],
	);
	const stepCount = rows.length;

	const [open, setOpen] = useState<boolean>(() =>
		defaultOpenOverride !== undefined ? defaultOpenOverride : !allStepsDone && stepCount > 0,
	);
	const [elapsedSec, setElapsedSec] = useState<number>(initialElapsedSec);
	const userExpandedRef = useRef<boolean>(defaultOpenOverride === true);
	const prevDoneRef = useRef<boolean>(allStepsDone);

	const scrollRootRef = useRef<HTMLDivElement | null>(null);
	const autoFollowRef = useRef<boolean>(true);
	const [autoFollow, setAutoFollow] = useState<boolean>(true);
	const [fadeState, setFadeState] = useState<{ top: boolean; bottom: boolean }>({
		top: false,
		bottom: false,
	});

	useEffect(() => {
		if (allStepsDone) return;
		const timer = window.setInterval(() => {
			setElapsedSec(prev => prev + 1);
		}, 1000);
		return () => window.clearInterval(timer);
	}, [allStepsDone]);

	useEffect(() => {
		const wasDone = prevDoneRef.current;
		prevDoneRef.current = allStepsDone;

		if (wasDone && !allStepsDone) {
			userExpandedRef.current = false;
			autoFollowRef.current = true;
			setAutoFollow(true);
			setElapsedSec(0);
			if (stepCount > 0) setOpen(true);
		} else if (!wasDone && allStepsDone && !userExpandedRef.current) {
			setOpen(false);
		}
	}, [allStepsDone, stepCount]);

	const getViewport = useCallback((): HTMLElement | null => {
		return (
			scrollRootRef.current?.querySelector<HTMLElement>('[data-slot="scroll-area-viewport"]') ?? null
		);
	}, []);

	const syncScrollState = useCallback(() => {
		const vp = getViewport();
		if (!vp) return;
		const maxScroll = Math.max(0, vp.scrollHeight - vp.clientHeight);
		const distBottom = maxScroll - vp.scrollTop;
		const top = vp.scrollTop > 4;
		const bottom = distBottom > 4;
		setFadeState(prev => (prev.top === top && prev.bottom === bottom ? prev : { top, bottom }));

		const atBottom = distBottom <= 16;
		if (atBottom && !autoFollowRef.current) {
			autoFollowRef.current = true;
			setAutoFollow(true);
		} else if (!atBottom && autoFollowRef.current) {
			autoFollowRef.current = false;
			setAutoFollow(false);
		}
	}, [getViewport]);

	useEffect(() => {
		if (!open) return;
		const vp = getViewport();
		if (!vp) return;

		const onScroll = () => syncScrollState();
		vp.addEventListener("scroll", onScroll, { passive: true });

		const ro = new ResizeObserver(() => {
			if (autoFollowRef.current && !allStepsDone) {
				vp.scrollTop = vp.scrollHeight;
			}
			syncScrollState();
		});
		ro.observe(vp);
		if (vp.firstElementChild) ro.observe(vp.firstElementChild);

		const raf = window.requestAnimationFrame(() => {
			if (autoFollowRef.current) vp.scrollTop = vp.scrollHeight;
			syncScrollState();
		});

		return () => {
			window.cancelAnimationFrame(raf);
			vp.removeEventListener("scroll", onScroll);
			ro.disconnect();
		};
	}, [open, allStepsDone, getViewport, syncScrollState]);

	useEffect(() => {
		if (!open || allStepsDone || !autoFollowRef.current) return;
		const vp = getViewport();
		if (!vp) return;
		vp.scrollTop = vp.scrollHeight;
		syncScrollState();
	}, [open, allStepsDone, rows, getViewport, syncScrollState]);

	const jumpToLatest = useCallback(() => {
		const vp = getViewport();
		if (!vp) return;
		autoFollowRef.current = true;
		setAutoFollow(true);
		vp.scrollTo({ top: vp.scrollHeight, behavior: "smooth" });
	}, [getViewport]);

	const handleOpenChange = useCallback((nextOpen: boolean) => {
		if (nextOpen) userExpandedRef.current = true;
		setOpen(nextOpen);
	}, []);

	if (stepCount === 0) {
		if (allStepsDone) return null;
		return (
			<Trace>
				<TraceLine status="running">
					<TraceTitle>思考中 · {elapsedSec} 秒</TraceTitle>
				</TraceLine>
			</Trace>
		);
	}

	const triggerLabel = allStepsDone
		? failedCount > 0
			? `用时 ${elapsedSec} 秒 · ${stepCount} 步（${failedCount} 步失败）`
			: `用时 ${elapsedSec} 秒 · ${stepCount} 步`
		: latestActive?.label
			? `正在${latestActive.label}… · ${elapsedSec} 秒`
			: `工作中 · ${elapsedSec} 秒`;

	const maskImage =
		fadeState.top && fadeState.bottom
			? "linear-gradient(to bottom, transparent 0%, black 26px, black calc(100% - 26px), transparent 100%)"
			: fadeState.top
				? "linear-gradient(to bottom, transparent 0%, black 26px, black 100%)"
				: fadeState.bottom
					? "linear-gradient(to bottom, black 0%, black calc(100% - 26px), transparent 100%)"
					: undefined;

	return (
		<div className="flex flex-col gap-1.5">
			<Trace>
				<TraceCollapsible open={open} onOpenChange={handleOpenChange}>
					<TraceCollapsibleTrigger>
						<TraceLine status={!allStepsDone ? "running" : failedCount > 0 ? "error" : undefined}>
							<TraceTitle>{triggerLabel}</TraceTitle>
						</TraceLine>
					</TraceCollapsibleTrigger>
					<TraceCollapsibleContent>
						<div ref={scrollRootRef} className="relative">
							<ScrollArea
								className="w-full [&_[data-slot=scroll-area-viewport]]:max-h-[240px]"
								style={maskImage ? { maskImage, WebkitMaskImage: maskImage } : undefined}
							>
								<div className="flex flex-col gap-2 py-1 pr-3">
									{rows.map(row => (
										<ActionStepItemView
											key={row.step.id}
											step={row.step}
											onOpenArtifact={onOpenArtifact}
										/>
									))}
								</div>
							</ScrollArea>

							{!autoFollow && fadeState.bottom && (
								<div className="pointer-events-none absolute inset-x-0 bottom-1 z-10 flex justify-end pr-3">
									<Button
										type="button"
										size="xs"
										variant="secondary"
										onClick={jumpToLatest}
										className="pointer-events-auto"
									>
										<ArrowDown />
										<span>回到最新</span>
									</Button>
								</div>
							)}
						</div>
					</TraceCollapsibleContent>
				</TraceCollapsible>
			</Trace>
			{artifacts && artifacts.length > 0 && onOpenArtifact && (
				<div className="flex flex-wrap gap-1.5 pl-1">
					{artifacts.map(path => (
						<AttachmentPill key={path} path={path} onOpen={onOpenArtifact} />
					))}
				</div>
			)}
		</div>
	);
}

function HarkQuoteClone({
	quote,
	align,
	onClick,
}: {
	quote: ResolvedQuote;
	align: "start" | "end";
	onClick?: () => void;
}) {
	const textRef = useRef<HTMLSpanElement | null>(null);
	const [isClamped, setIsClamped] = useState(false);

	useLayoutEffect(() => {
		const el = textRef.current;
		if (!el) return;
		const check = () => {
			setIsClamped(el.scrollHeight > el.clientHeight + 2);
		};
		check();
		if (typeof ResizeObserver === "undefined") return;
		const ro = new ResizeObserver(check);
		ro.observe(el);
		return () => ro.disconnect();
	}, [quote.displayText]);

	const bubbleBg =
		quote.targetRole === "user"
			? "bg-bubble-user text-foreground"
			: "bg-bubble-agent text-foreground";

	return (
		<button
			type="button"
			data-slot="hark-quote-clone"
			onClick={onClick}
			onPointerUp={event => event.stopPropagation()}
			aria-label={`引用 ${quote.author} 的消息：${quote.rawText}`}
			className={`w-fit max-w-[72%] cursor-pointer rounded-[24px] px-4 py-2.5 text-left text-sm leading-[1.5] opacity-50 transition-opacity duration-150 hover:opacity-75 focus-visible:opacity-85 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${bubbleBg} ${
				align === "end" ? "self-end" : "self-start"
			}`}
		>
			<span
				ref={textRef}
				className="block max-h-[6lh] overflow-hidden break-words [overflow-wrap:anywhere]"
				style={
					isClamped
						? {
								maskImage: "linear-gradient(to bottom, black 0%, black 66%, transparent 100%)",
								WebkitMaskImage: "linear-gradient(to bottom, black 0%, black 66%, transparent 100%)",
							}
						: undefined
				}
			>
				{quote.displayText}
			</span>
		</button>
	);
}

function HarkQuoteHook({ align }: { align: "start" | "end" }) {
	return (
		<svg
			data-slot="hark-quote-hook"
			width="22"
			height="15"
			viewBox="0 0 22 15"
			fill="none"
			aria-hidden="true"
			className={`my-0.5 shrink-0 text-foreground/45 ${
				align === "end" ? "mr-6 self-end" : "ml-6 self-start"
			}`}
		>
			<path
				d={align === "end" ? "M2 2C12 2 17.5 5.5 17.5 13.5" : "M20 2C10 2 4.5 5.5 4.5 13.5"}
				stroke="currentColor"
				strokeWidth={2}
				strokeLinecap="round"
			/>
		</svg>
	);
}

function getSelectionOffsetInElement(
	container: HTMLElement,
	range: Range,
): { start: number; end: number } | undefined {
	try {
		const pre = document.createRange();
		pre.selectNodeContents(container);
		pre.setEnd(range.startContainer, range.startOffset);
		const start = pre.toString().length;
		const selectedLength = range.toString().length;
		return { start, end: start + selectedLength };
	} catch {
		return undefined;
	}
}

function MentionHighlightedText({
	text,
	mentionTitles,
}: {
	text: string;
	mentionTitles: readonly string[];
}) {
	const segments = splitTaskMentions(text, mentionTitles);
	return (
		<span className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
			{segments.map((seg, idx) =>
				seg.isMention ? (
					<span key={idx} data-slot="task-mention-chip" className={MENTION_CHIP_CLASS}>
						{seg.text}
					</span>
				) : (
					seg.text
				),
			)}
		</span>
	);
}

function SentAttachmentsBlock({
	images,
	files,
	onOpenImagePreview,
	previewImages,
}: {
	images: readonly ChatAttachment[];
	files: readonly ChatAttachment[];
	onOpenImagePreview: (images: ChatAttachment[], index: number) => void;
	previewImages?: readonly ChatAttachment[];
}) {
	if (images.length === 0 && files.length === 0) return null;
	const gallery = [...(previewImages ?? images)];

	return (
		<div className="flex flex-col gap-2">
			{images.length > 0 && (
				<div className={images.length === 1 ? "" : "flex flex-wrap gap-2"}>
					{images.map((img, idx) => (
						<button
							key={img.id}
							type="button"
							onClick={() => onOpenImagePreview(gallery, idx)}
							aria-label={`预览图片 ${img.filename}`}
							className={`group relative block overflow-hidden rounded-xl bg-background/40 outline-none focus-visible:ring-2 focus-visible:ring-ring ${
								images.length === 1 ? "max-w-[260px]" : "size-[112px]"
							}`}
						>
							<img
								src={img.url}
								alt={img.filename}
								className={
									images.length === 1
										? "max-h-[240px] w-full object-cover transition-transform duration-150 group-hover:scale-[1.02]"
										: "size-full object-cover transition-transform duration-150 group-hover:scale-[1.02]"
								}
							/>
						</button>
					))}
				</div>
			)}

			{files.length > 0 && (
				<div className="flex flex-wrap gap-1.5">
					{files.map(file => (
						<FileAttachmentCard
							key={file.id}
							filename={file.filename}
							mediaType={file.mediaType}
							size={file.size}
							mode="message"
						/>
					))}
				</div>
			)}
		</div>
	);
}

function useSingleLineBubblePill({
	enabled,
	text,
	contentRef,
}: {
	enabled: boolean;
	text?: string;
	contentRef: RefObject<HTMLDivElement | null>;
}): boolean {
	const [isSingleLine, setIsSingleLine] = useState(false);

	useLayoutEffect(() => {
		if (!enabled) {
			setIsSingleLine(prev => (prev ? false : prev));
			return;
		}
		const root = contentRef.current;
		if (!root || typeof window === "undefined") {
			setIsSingleLine(false);
			return;
		}

		const measure = () => {
			const target = (root.querySelector("p") as HTMLElement | null) ?? root;
			const style = window.getComputedStyle(target);
			const parsedLine = Number.parseFloat(style.lineHeight);
			const fontSize = Number.parseFloat(style.fontSize) || 14;
			const lineHeight = Number.isFinite(parsedLine) && parsedLine > 0 ? parsedLine : fontSize * 1.65;
			const height = target.getBoundingClientRect().height;
			const next = measureSingleLineHeight(height, lineHeight);
			setIsSingleLine(prev => (prev === next ? prev : next));
		};

		measure();
		if (typeof ResizeObserver === "undefined") return;
		const ro = new ResizeObserver(measure);
		ro.observe(root);
		return () => ro.disconnect();
	}, [enabled, text, contentRef]);

	return enabled && isSingleLine;
}

function MessageContextMenuContent({
	entry,
	copyableText,
	canQuote,
	contextSelection,
	showTimestamp,
	onQuoteWhole,
	onQuoteSelection,
	onToggleTimestamp,
	onSelectTask,
}: {
	entry: ChatEntry;
	copyableText: string;
	canQuote: boolean;
	contextSelection: ReplyTo | null;
	showTimestamp: boolean;
	onQuoteWhole: (entry: ChatEntry) => void;
	onQuoteSelection: (reply: ReplyTo) => void;
	onToggleTimestamp: (id: string) => void;
	onSelectTask?: (taskId: string) => void;
}) {
	return (
		<ContextMenuContent className="w-44">
			{contextSelection?.quote_text && (
				<>
					<ContextMenuItem onSelect={() => void copyTextToClipboard(contextSelection.quote_text!)}>
						<Copy />
						<span>复制选中文本</span>
					</ContextMenuItem>
					<ContextMenuItem onSelect={() => onQuoteSelection(contextSelection)}>
						<Quote />
						<span>引用选中文本</span>
					</ContextMenuItem>
					<ContextMenuSeparator />
				</>
			)}
			<ContextMenuItem
				disabled={!copyableText}
				onSelect={() => {
					if (copyableText) void copyTextToClipboard(copyableText);
				}}
			>
				<Copy />
				<span>{contextSelection?.quote_text ? "复制整条消息" : "复制内容"}</span>
			</ContextMenuItem>
			<ContextMenuItem disabled={!canQuote} onSelect={() => onQuoteWhole(entry)}>
				<CornerUpLeft />
				<span>引用回复</span>
			</ContextMenuItem>
			{entry.timestamp && (
				<ContextMenuItem onSelect={() => onToggleTimestamp(entry.id)}>
					<Clock />
					<span>{showTimestamp ? "隐藏时间" : "显示时间"}</span>
				</ContextMenuItem>
			)}
			{entry.forwardedFrom?.taskId && onSelectTask && (
				<>
					<ContextMenuSeparator />
					<ContextMenuItem onSelect={() => onSelectTask(entry.forwardedFrom!.taskId)}>
						<ExternalLink />
						<span>查看来源任务</span>
					</ContextMenuItem>
				</>
			)}
		</ContextMenuContent>
	);
}

function ChatBubbleRow({
	entry,
	resolvedQuote,
	highlighted,
	showTimestamp,
	topSlot,
	bottomSlot,
	renderedBody,
	registerRef,
	onQuoteWhole,
	onQuoteSelection,
	onToggleTimestamp,
	onDismissSelectionPopup,
	onJumpToMessage,
	onBubbleMouseUp,
	onOpenImagePreview,
	onSelectTask,
}: {
	entry: ChatEntry;
	resolvedQuote?: ResolvedQuote;
	highlighted: boolean;
	showTimestamp: boolean;
	topSlot?: ReactNode;
	bottomSlot?: ReactNode;
	renderedBody?: ReactNode;
	registerRef: (id: string, node: HTMLDivElement | null) => void;
	onQuoteWhole: (entry: ChatEntry) => void;
	onQuoteSelection: (reply: ReplyTo) => void;
	onToggleTimestamp: (id: string) => void;
	onDismissSelectionPopup: () => void;
	onJumpToMessage: (targetId: string) => void;
	onBubbleMouseUp: (entry: ChatEntry, bubbleEl: HTMLElement | null) => void;
	onOpenImagePreview: (images: ChatAttachment[], index: number) => void;
	onSelectTask?: (taskId: string) => void;
}) {
	const isUser = entry.role === "user";
	const align = isUser ? "end" : "start";
	const hasQuote = Boolean(entry.replyTo && resolvedQuote);
	const imageAttachments = useMemo(
		() => (entry.attachments ?? []).filter(item => isImageMediaType(item.mediaType, item.filename)),
		[entry.attachments],
	);
	const otherAttachments = useMemo(
		() => (entry.attachments ?? []).filter(item => !isImageMediaType(item.mediaType, item.filename)),
		[entry.attachments],
	);
	const hasScatteredPhotos = imageAttachments.length >= 2;
	const singleImages = imageAttachments.length === 1 ? imageAttachments : [];
	const hasBubbleAttachments = singleImages.length > 0 || otherAttachments.length > 0;
	const hasBody = Boolean(renderedBody ?? entry.text);
	const hasBubbleContent = hasBubbleAttachments || hasBody;
	const bubbleBodyRef = useRef<HTMLDivElement | null>(null);
	const pointerDownRef = useRef<{ x: number; y: number } | null>(null);
	const [contextSelection, setContextSelection] = useState<ReplyTo | null>(null);

	const isMarkdownBody = !isUser && !entry.plainTextOnly;
	const pillCandidate = useMemo(
		() =>
			isBubbleTextPillCandidate({
				text: entry.text,
				hasAttachments: hasBubbleAttachments,
				isMarkdown: isMarkdownBody,
			}),
		[entry.text, hasBubbleAttachments, isMarkdownBody],
	);
	const isSingleLinePill = useSingleLineBubblePill({
		enabled: pillCandidate && hasBody,
		text: entry.text,
		contentRef: bubbleBodyRef,
	});

	const copyableText =
		entry.text ??
		(entry.validatedCard
			? getCardQuoteLabel(entry.validatedCard)
			: entry.card !== undefined
				? getCardLabelFromRaw(entry.card)
				: entry.attachments?.map(item => item.filename).join(", ") ?? "");
	const canQuote = Boolean(copyableText || getAttachmentQuoteLabel(entry.attachments));

	function captureContextSelection() {
		onDismissSelectionPopup();
		const bubbleEl = bubbleBodyRef.current;
		if (!bubbleEl || typeof window === "undefined") {
			setContextSelection(null);
			return;
		}
		const sel = window.getSelection();
		if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
			setContextSelection(null);
			return;
		}
		const range = sel.getRangeAt(0);
		const selectedText = sel.toString().trim();
		if (!selectedText || !bubbleEl.contains(range.commonAncestorContainer)) {
			setContextSelection(null);
			return;
		}
		setContextSelection({
			message_id: entry.id,
			quote_text: selectedText,
			range: getSelectionOffsetInElement(bubbleEl, range),
		});
	}

	return (
		<div
			ref={node => registerRef(entry.id, node)}
			data-message-id={entry.id}
			data-card-reply-id={entry.cardReply?.card_id}
			data-timestamp-visible={showTimestamp ? "true" : "false"}
			className={highlighted ? "scroll-mt-24 rounded-xl ring-2 ring-ring" : "scroll-mt-24"}
		>
			<Message align={align}>
				<MessageContent className={topSlot ? "gap-2.5" : "gap-1.5"}>
					{entry.timestamp && showTimestamp && (
						<MessageHeader className={isUser ? "appear justify-end text-[11px]" : "appear text-[11px]"}>
							{entry.timestamp}
						</MessageHeader>
					)}

					{topSlot}

					<div className="flex w-full flex-col">
						{hasQuote && resolvedQuote && (
							<div data-slot="hark-quote-group" className="flex w-full flex-col">
								<HarkQuoteClone
									quote={resolvedQuote}
									align={align}
									onClick={() => onJumpToMessage(entry.replyTo!.message_id)}
								/>
								<HarkQuoteHook align={align} />
							</div>
						)}

						{hasScatteredPhotos && (
							<div
								className={`flex w-full items-center ${
									isUser ? "justify-end" : "justify-start"
								} ${hasBubbleContent ? "mb-1.5" : ""}`}
							>
								<ContextMenu>
									<ContextMenuTrigger asChild>
										<div
											className="max-w-full"
											onContextMenu={() => {
												onDismissSelectionPopup();
												setContextSelection(null);
											}}
										>
											<ScatteredPhotoStack
												images={imageAttachments}
												onOpenImagePreview={onOpenImagePreview}
											/>
										</div>
									</ContextMenuTrigger>

									<MessageContextMenuContent
										entry={entry}
										copyableText={copyableText}
										canQuote={canQuote}
										contextSelection={null}
										showTimestamp={showTimestamp}
										onQuoteWhole={onQuoteWhole}
										onQuoteSelection={onQuoteSelection}
										onToggleTimestamp={onToggleTimestamp}
										onSelectTask={onSelectTask}
									/>
								</ContextMenu>
							</div>
						)}

						{hasBubbleContent && (
							<div
								className={`flex w-full items-center ${
									isUser ? "justify-end" : "justify-start"
								}`}
							>
								<ContextMenu>
									<ContextMenuTrigger asChild>
										<Bubble
											variant={isUser ? "muted" : "secondary"}
											align={align}
											className={isUser ? USER_BUBBLE_SURFACE : ASSISTANT_BUBBLE_SURFACE}
											onContextMenu={captureContextSelection}
											onPointerDown={event => {
												if (event.button === 0) {
													pointerDownRef.current = { x: event.clientX, y: event.clientY };
												} else {
													pointerDownRef.current = null;
												}
											}}
											onClick={event => {
												const down = pointerDownRef.current;
												pointerDownRef.current = null;
												if (!entry.timestamp) return;
												if (isInteractiveBubbleTarget(event.target)) return;
												if (down && Math.hypot(event.clientX - down.x, event.clientY - down.y) > 5) return;
												const selText = typeof window !== "undefined" ? window.getSelection()?.toString().trim() : "";
												if (selText) return;
												onToggleTimestamp(entry.id);
											}}
										>
											<BubbleContent
												data-single-line={isSingleLinePill ? "true" : "false"}
												className={resolveBubbleContentClass(isSingleLinePill)}
											>
												{hasBubbleAttachments && (
													<div className={hasBody ? "mb-2" : undefined}>
														<SentAttachmentsBlock
															images={singleImages}
															files={otherAttachments}
															previewImages={imageAttachments}
															onOpenImagePreview={onOpenImagePreview}
														/>
													</div>
												)}
												{hasBody && (
													<div ref={bubbleBodyRef} onPointerUp={e => onBubbleMouseUp(entry, e.currentTarget)}>
														{renderedBody ?? entry.text}
													</div>
												)}
											</BubbleContent>
										</Bubble>
									</ContextMenuTrigger>

									<MessageContextMenuContent
										entry={entry}
										copyableText={copyableText}
										canQuote={canQuote}
										contextSelection={contextSelection}
										showTimestamp={showTimestamp}
										onQuoteWhole={onQuoteWhole}
										onQuoteSelection={onQuoteSelection}
										onToggleTimestamp={onToggleTimestamp}
										onSelectTask={onSelectTask}
									/>
								</ContextMenu>
							</div>
						)}
					</div>

					{bottomSlot}
				</MessageContent>
			</Message>
		</div>
	);
}

export function ActionApprovalCard({
	approval,
	decision,
	busy: externalBusy = false,
	cancelled = false,
	reconcileFailed = false,
	onRefreshState,
	onDecide,
}: {
	approval: Approval;
	decision: string | null;
	busy?: boolean;
	cancelled?: boolean;
	reconcileFailed?: boolean;
	onRefreshState?: (approval: Approval) => Promise<void> | void;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
}) {
	const [busy, setBusy] = useState(false);
	const [refreshing, setRefreshing] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const diff = parseDiff(String(approval.arguments.diff ?? ""));
	const effectiveBusy = busy || externalBusy || refreshing;

	async function decide(action: "approve" | "reject") {
		if (effectiveBusy || cancelled || reconcileFailed) return;
		setBusy(true); setError(null);
		try { await onDecide(approval, action); }
		catch (exc) { setError(errorText(exc)); }
		finally { setBusy(false); }
	}

	async function handleRefresh() {
		if (!onRefreshState || refreshing) return;
		setRefreshing(true);
		setError(null);
		try {
			await onRefreshState(approval);
		} catch (exc) {
			setError(errorText(exc));
		} finally {
			setRefreshing(false);
		}
	}

	if (decision === "approved" || decision === "denied" || decision === "router_approved") {
		const cooldownSwitch = approval.tool_name === "external_outsource" && Boolean(text(approval.arguments.cooldown_episode));
		const delivery = approval.tool_name === "workspace_delivery";
		return <p className="mt-2 text-xs text-dim" role="status">
			{decision === "router_approved" ? "已由 Lavender 代为确认"
				: decision === "approved" ? (cooldownSwitch || delivery ? "已同意" : "已同意 · 继续执行")
					: delivery ? "已拒绝 · 未落盘" : "已拒绝 · 已取消这一步"}
		</p>;
	}

	if (cancelled) {
		return <p className="mt-2 text-xs text-dim" role="status">已取消 · 审批已失效</p>;
	}

	return <div className="mt-2 rounded-xl border border-border bg-card px-4 py-3 text-card-foreground" data-approval-card="action">
		<div className="mb-1.5 flex items-center gap-2">
			<Avatar state="idle" size={20} className="shrink-0" />
			<h4 className="text-sm font-medium text-ink">需要你的确认</h4>
			{approval.action_tiers.length > 0 && <span className="text-[11px] text-dim">{approval.action_tiers.join(" · ")}</span>}
		</div>
		<ApprovalBody approval={approval} />
		{diff.length > 0 && <pre aria-label="改动" className="mt-2 max-h-[200px] overflow-auto rounded-md border border-border bg-[var(--surface-code)] py-1.5 font-mono text-[11px] leading-5">
			{diff.map((line, index) => <div key={index} className="whitespace-pre px-2 text-dim">{line.text || " "}</div>)}
		</pre>}
		<div className="mt-2.5 flex flex-wrap items-center gap-1.5">
			<Button size="sm" disabled={effectiveBusy || reconcileFailed} onClick={() => void decide("approve")}>{effectiveBusy ? "处理中…" : "同意"}</Button>
			<Button size="sm" variant="ghost" disabled={effectiveBusy || reconcileFailed} onClick={() => void decide("reject")}>拒绝</Button>
			{reconcileFailed && onRefreshState && (
				<Button size="sm" variant="outline" disabled={refreshing} onClick={() => void handleRefresh()}>
					{refreshing ? "刷新中…" : "刷新状态"}
				</Button>
			)}
		</div>
		{reconcileFailed && (
			<p className="mt-2 text-xs text-ink" role="alert">状态同步失败，请刷新确认</p>
		)}
		{error && <p className="mt-2 text-xs text-ink" role="alert">{error}</p>}
	</div>;
}

export function AdapterCooldownCard({ card }: { card: CooldownCard }) {
	const [adapter, setAdapter] = useState(card.adapters[0] ?? "");
	const [busy, setBusy] = useState(false);
	const [submission, setSubmission] = useState<CooldownSubmission | null>(null);
	const [error, setError] = useState<string | null>(null);
	async function choose(action: CooldownAction) {
		setBusy(true);
		setError(null);
		try {
			const { result } = await postInboxAction(card.taskId, { action, episode: card.episode,
				...(action === "cooldown_switch" ? { adapter } : {}) });
			setSubmission(cooldownSubmission(action, result));
		} catch (err) {
			setError(errorText(err));
		} finally {
			setBusy(false);
		}
	}
	const feedback = cooldownFeedback(card, submission);
	const disabled = busy || card.closed || feedback.pending || feedback.queued;
	return <section data-adapter-cooldown className="min-w-0 rounded-xl border border-border bg-card px-4 py-3 text-card-foreground">
		<p className="text-sm font-medium">订阅已暂停{card.reason ? ` · ${card.reason}` : ""}</p>
		{card.configFix ? <p className="text-xs text-dim">请先修正订阅配置</p> : card.resetAt &&
			<p className="text-xs text-dim">重置时间：{new Date(card.resetAt).toLocaleString()}</p>}
		<div className="mt-2 flex flex-wrap items-center gap-2">
			<Button size="sm" variant="outline" disabled={disabled || !card.wait} onClick={() => void choose("cooldown_wait")}>等待重置</Button>
			{card.adapters.length > 1 && <select aria-label="外部适配器" value={adapter} disabled={disabled}
				onChange={event => setAdapter(event.target.value)} className="min-w-0 max-w-full rounded-md border border-border bg-background px-2 py-1 text-xs">
				{card.adapters.map(value => <option key={value} value={value}>{value}</option>)}
			</select>}
			<Button size="sm" variant="outline" disabled={disabled || !adapter} onClick={() => void choose("cooldown_switch")}>切换适配器</Button>
			<Button size="sm" variant="outline" disabled={disabled || !card.api} onClick={() => void choose("cooldown_api")}>改用按量 API{card.api && card.budget !== null ? ` ($${card.budget})` : ""}</Button>
		</div>
		{feedback.message && <p role="status" className="mt-1 text-xs text-dim">{feedback.message}</p>}
		{error && <p role="alert" className="mt-1 break-words text-xs text-dim">{error}</p>}
	</section>;
}

export function AttachmentPill({ path, onOpen }: { path: string; onOpen: (path: string) => void }) {
	const name = artifactName(path);
	if (artifactKind(path) === "image") {
		return <button type="button" onClick={() => onOpen(path)} aria-label={`查看图片 ${name}`}
			className="block max-w-[260px] overflow-hidden rounded-xl border border-border bg-[var(--surface-media)] transition-opacity hover:opacity-90">
			<img src={workspaceRawUrl(path)} alt={name} className="max-h-[180px] w-full object-cover" />
		</button>;
	}
	return <Button type="button" variant="outline" size="xs" onClick={() => onOpen(path)} className="max-w-full">
		<Icon name="file" size={12} className="shrink-0" /><span className="truncate">{name}</span>
	</Button>;
}

function ProviderWaitRow({ wait }: { wait: ProviderWait }) {
	const [state, setState] = useState<"idle" | "busy" | "cancelled" | "gone" | "error">("idle");
	const label = providerWaitLabel(wait);
	async function cancel() {
		setState("busy");
		try {
			const { cancelled } = await cancelProviderWait(wait.id);
			setState(cancelled ? "cancelled" : "gone");
		} catch {
			setState("error");
		}
	}
	return <li className="flex flex-wrap items-center justify-between gap-x-2 py-0.5 text-xs text-dim">
		<span className="min-w-0 break-all" role="status">{label}
			{state === "cancelled" && " · 已取消等待"}{state === "gone" && " · 已不在队列"}</span>
		<Button type="button" variant="ghost" size="xs"
			disabled={state === "busy" || state === "cancelled" || state === "gone"}
			aria-label={`取消等待：${label}`} onClick={() => void cancel()}>取消等待</Button>
		{state === "error" && <span role="alert" className="w-full">未能取消等待，请重试。</span>}
	</li>;
}

export function HandlePromotionRow({
	handle,
	onInteracted,
}: {
	handle: ChatHandleView;
	onInteracted?: (handleId: string) => void;
}) {
	const [state, setState] = useState<HandlePromotionButtonState>(
		handle.status === "promoted" ? "promoted" : handle.status === "completed" ? "completed" : "idle",
	);
	const [taskId, setTaskId] = useState<string | null>(handle.taskId);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	const effectiveState = resolveHandlePromotionState(state, null, handle.status);
	const effectiveTaskId = handle.taskId ?? taskId;
	const feedback = handlePromotionFeedback(effectiveState, effectiveTaskId, errorMsg);

	async function promote() {
		if (feedback.disabled) return;
		onInteracted?.(handle.id);
		setState("busy");
		setErrorMsg(null);
		try {
			const response = await promoteHandle(handle.id, "default");
			if (response.task_id) {
				setTaskId(response.task_id);
			}
			setState(resolveHandlePromotionState("idle", response, handle.status));
		} catch (exc) {
			setErrorMsg(errorText(exc));
			setState("error");
		}
	}

	return <li data-handle-promotion={handle.id} data-promotion-state={effectiveState}
		className="flex flex-wrap items-center justify-between gap-x-2 py-0.5 text-xs text-dim">
		<span className="min-w-0 break-all" role="status">
			{handle.label}
			{effectiveState !== "error" && feedback.statusText && ` · ${feedback.statusText}`}
		</span>
		<Button type="button" variant="ghost" size="xs"
			disabled={feedback.disabled}
			aria-label={`转入后台任务：${handle.label}`}
			onClick={() => void promote()}>{feedback.buttonLabel}</Button>
		{effectiveState === "error" && feedback.statusText && (
			<span role="alert" className="w-full">{feedback.statusText}</span>
		)}
	</li>;
}

type RenderSegment =
	| { kind: "single"; entry: ChatEntry }
	| {
			kind: "forwarded";
			meta: ForwardedTaskMeta;
			items: ChatEntry[];
			replies: ChatEntry[];
		};

const EMPTY_ID_SET: ReadonlySet<string> = new Set();

const MessageList = memo(function MessageList({
	entries,
	approvalByEntry,
	leftovers,
	decided,
	decisions,
	folders = [],
	threads = [],
	cancelledThreadIds = EMPTY_ID_SET,
	cancelledTaskIds = EMPTY_ID_SET,
	reconcileFailedApprovalIds = EMPTY_ID_SET,
	busyApprovalIds = {},
	approvalReceipts = {},
	submittedCards,
	highlightedId,
	visibleTimestamps,
	mentionTitles,
	optimistic,
	registerRef,
	resolveQuote,
	onQuoteWhole,
	onQuoteSelection,
	onToggleTimestamp,
	onDismissSelectionPopup,
	onJumpToMessage,
	onBubbleMouseUp,
	onOpenImagePreview,
	onCardSubmit,
	onSelectTask,
	onOpenThread,
	onAskAboutApproval,
	onRefreshApprovalState,
	onDecide,
	onOpenArtifact,
}: {
	entries: ChatEntry[];
	approvalByEntry: Map<number, Approval[]>;
	leftovers: Approval[];
	decided: Record<string, string>;
	decisions: Record<string, string>;
	folders?: FolderView[];
	threads?: ThreadView[];
	cancelledThreadIds?: ReadonlySet<string>;
	cancelledTaskIds?: ReadonlySet<string>;
	reconcileFailedApprovalIds?: ReadonlySet<string>;
	busyApprovalIds?: Record<string, boolean>;
	approvalReceipts?: Record<string, Approval | ThreadApprovalView>;
	submittedCards: Record<string, CardSubmission>;
	highlightedId: string | null;
	visibleTimestamps: Record<string, boolean>;
	mentionTitles: readonly string[];
	optimistic: { text: string; after: number; replyTo?: ReplyTo; attachments?: ChatAttachment[] } | null;
	registerRef: (id: string, node: HTMLDivElement | null) => void;
	resolveQuote: (reply?: ReplyTo) => ResolvedQuote | undefined;
	onQuoteWhole: (entry: ChatEntry) => void;
	onQuoteSelection: (reply: ReplyTo) => void;
	onToggleTimestamp: (id: string) => void;
	onDismissSelectionPopup: () => void;
	onJumpToMessage: (targetId: string) => void;
	onBubbleMouseUp: (entry: ChatEntry, bubbleEl: HTMLElement | null) => void;
	onOpenImagePreview: (images: ChatAttachment[], index: number) => void;
	onCardSubmit: (entry: ChatEntry, submission: CardSubmission) => Promise<boolean>;
	onSelectTask?: (taskId: string) => void;
	onOpenThread?: (threadId: string) => void;
	onAskAboutApproval?: (
		approval: Approval,
		context: { folderName?: string | null; threadGoal?: string | null },
	) => void;
	onRefreshApprovalState?: (approval: Approval) => Promise<void> | void;
	onDecide: (approval: Approval, action: "approve" | "reject", options?: { surface?: ApprovalSurface }) => Promise<void>;
	onOpenArtifact: (path: string) => void;
}) {
	const decisionFor = (approval: Approval): string | null =>
		decisions[approval.id] ?? decided[approval.id] ?? null;

	function renderApproval(approval: Approval) {
		const matchedThread = findMatchingThread(approval, threads);
		const threadCancelled = isApprovalThreadCancelled(
			approval,
			cancelledThreadIds,
			cancelledTaskIds,
			threads,
		);
		if (approval.thread_id || matchedThread) {
			const folderId = approval.folder_id ?? matchedThread?.folder_id ?? null;
			const folder = folderId ? folders.find(item => item.id === folderId) : undefined;
			const folderName = folder ? (folderDisplayName(folder.root_path) || folder.root_path) : null;
			const threadGoal = matchedThread?.goal ?? null;
			return (
				<ThreadApprovalCard
					key={approval.id}
					approval={approval}
					surface="chat"
					folderName={folderName}
					threadGoal={threadGoal}
					threadCancelled={threadCancelled}
					busy={Boolean(busyApprovalIds[approval.id])}
					reconcileFailed={Boolean(reconcileFailedApprovalIds.has(approval.id))}
					receipt={approvalReceipts[approval.id] ?? null}
					optimisticDecision={decisionFor(approval)}
					onDecide={(apr, act, surface) => onDecide(apr, act, { surface })}
					onRefreshState={onRefreshApprovalState}
					onAskRouter={onAskAboutApproval}
					onOpenThread={onOpenThread}
				/>
			);
		}
		if (approval.tool_name === "propose_soul_edit" && (approval.task_id ?? null) === null) {
			return (
				<SoulEditCard
					key={approval.id}
					approval={approval}
					decision={decisionFor(approval)}
					busy={Boolean(busyApprovalIds[approval.id])}
					reconcileFailed={Boolean(reconcileFailedApprovalIds.has(approval.id))}
					onRefreshState={onRefreshApprovalState}
					onDecide={onDecide}
				/>
			);
		}
		return (
			<ActionApprovalCard
				key={approval.id}
				approval={approval}
				decision={decisionFor(approval)}
				busy={Boolean(busyApprovalIds[approval.id])}
				cancelled={threadCancelled}
				reconcileFailed={Boolean(reconcileFailedApprovalIds.has(approval.id))}
				onRefreshState={onRefreshApprovalState}
				onDecide={onDecide}
			/>
		);
	}

	const segments = useMemo<RenderSegment[]>(() => {
		const out: RenderSegment[] = [];
		let i = 0;
		while (i < entries.length) {
			const entry = entries[i];
			if (entry.forwardedFrom) {
				const meta = entry.forwardedFrom;
				const items: ChatEntry[] = [entry];
				let j = i + 1;
				while (
					j < entries.length &&
					entries[j].forwardedFrom?.taskId === meta.taskId
				) {
					items.push(entries[j]);
					j++;
				}
				const itemIds = new Set(items.map(item => item.id));
				const replies: ChatEntry[] = [];
				while (
					j < entries.length &&
					entries[j].role === "user" &&
					entries[j].replyTo &&
					itemIds.has(entries[j].replyTo!.message_id)
				) {
					replies.push(entries[j]);
					j++;
				}
				out.push({ kind: "forwarded", meta, items, replies });
				i = j;
			} else {
				out.push({ kind: "single", entry });
				i++;
			}
		}
		return out;
	}, [entries]);

	const renderCardEntry = (entry: ChatEntry) => {
		const freezeKey = cardFreezeKey(entry.id, entry.validatedCard?.id);
		const cardSubmission = submittedCards[freezeKey] ?? null;
		const approvals = approvalByEntry.get(entry.eventId) ?? [];
		return (
			<div
				key={entry.id}
				ref={node => registerRef(entry.id, node)}
				data-message-id={entry.id}
				className="scroll-mt-24 flex flex-col gap-2"
			>
				{entry.trace && (
					<ActionChecklist
						phase={entry.trace.phase}
						initialElapsedSec={entry.trace.elapsedSec}
						rows={entry.trace.rows}
						onOpenArtifact={onOpenArtifact}
					/>
				)}
				<CardErrorBoundary fallbackText={formatMalformedCardText(entry.card)}>
					<CardRenderer
						spec={entry.card}
						submitted={cardSubmission}
						highlighted={highlightedId === entry.id}
						onSubmit={sub => onCardSubmit(entry, sub)}
					/>
				</CardErrorBoundary>
				{entry.artifacts.length > 0 && (
					<div className="flex flex-wrap gap-1.5 pl-1">
						{entry.artifacts.map(path => (
							<AttachmentPill key={path} path={path} onOpen={onOpenArtifact} />
						))}
					</div>
				)}
				{approvals.map(renderApproval)}
			</div>
		);
	};

	const renderSingleEntry = (entry: ChatEntry) => {
		if (entry.cooldown) {
			return (
				<div key={entry.id} ref={node => registerRef(entry.id, node)} className="scroll-mt-24">
					<AdapterCooldownCard card={entry.cooldown} />
				</div>
			);
		}
		if (entry.card !== undefined) {
			return renderCardEntry(entry);
		}

		const approvals = approvalByEntry.get(entry.eventId) ?? [];
		const hasSources = Boolean(entry.sources && entry.sources.length > 0);
		const hasBottom = entry.artifacts.length > 0 || approvals.length > 0 || hasSources;

		return (
			<ChatBubbleRow
				key={entry.id}
				entry={entry}
				resolvedQuote={resolveQuote(entry.replyTo)}
				highlighted={highlightedId === entry.id}
				showTimestamp={Boolean(visibleTimestamps[entry.id])}
				registerRef={registerRef}
				onQuoteWhole={onQuoteWhole}
				onQuoteSelection={onQuoteSelection}
				onToggleTimestamp={onToggleTimestamp}
				onDismissSelectionPopup={onDismissSelectionPopup}
				onJumpToMessage={onJumpToMessage}
				onBubbleMouseUp={onBubbleMouseUp}
				onOpenImagePreview={onOpenImagePreview}
				onSelectTask={onSelectTask}
				topSlot={
					entry.trace ? (
						<ActionChecklist
							phase={entry.trace.phase}
							initialElapsedSec={entry.trace.elapsedSec}
							rows={entry.trace.rows}
							onOpenArtifact={onOpenArtifact}
						/>
					) : undefined
				}
				renderedBody={
					entry.text
						? entry.role === "assistant" && !entry.plainTextOnly
							? <Markdown text={entry.text} mentionTitles={mentionTitles} />
							: <MentionHighlightedText text={entry.text} mentionTitles={mentionTitles} />
						: undefined
				}
				bottomSlot={
					hasBottom ? (
						<div className="flex flex-col gap-2 pl-1">
							{entry.artifacts.length > 0 && (
								<div className="flex flex-wrap gap-1.5">
									{entry.artifacts.map(path => (
										<AttachmentPill key={path} path={path} onOpen={onOpenArtifact} />
									))}
								</div>
							)}
							{approvals.map(renderApproval)}
							{hasSources && entry.sources && (
								<Sources className="mb-0 text-muted-foreground">
									<SourcesTrigger count={entry.sources.length}>
										<span>已引用 {entry.sources.length} 条来源</span>
										<ChevronDownIcon className="size-3.5" />
									</SourcesTrigger>
									<SourcesContent>
										{entry.sources.map(src => (
											<Source key={src.href} href={src.href} title={src.label} />
										))}
									</SourcesContent>
								</Sources>
							)}
						</div>
					) : undefined
				}
			/>
		);
	};

	const showOptimistic =
		optimistic &&
		!entries.some(entry => entry.role === "user" && (entry.text ?? "") === optimistic.text && entry.eventId > optimistic.after);
	const optimisticQuote = showOptimistic && optimistic?.replyTo ? resolveQuote(optimistic.replyTo) : undefined;
	const optimisticImages = showOptimistic && optimistic?.attachments
		? optimistic.attachments.filter(item => isImageMediaType(item.mediaType, item.filename))
		: [];
	const optimisticOtherFiles = showOptimistic && optimistic?.attachments
		? optimistic.attachments.filter(item => !isImageMediaType(item.mediaType, item.filename))
		: [];
	const optimisticHasScattered = optimisticImages.length >= 2;
	const optimisticSingleImages = optimisticImages.length === 1 ? optimisticImages : [];
	const optimisticHasBubbleAttachments = optimisticSingleImages.length > 0 || optimisticOtherFiles.length > 0;
	const optimisticHasBubbleContent = optimisticHasBubbleAttachments || Boolean(optimistic?.text);
	const optimisticBodyRef = useRef<HTMLDivElement | null>(null);
	const optimisticPillCandidate = isBubbleTextPillCandidate({
		text: showOptimistic ? optimistic?.text : undefined,
		hasAttachments: optimisticHasBubbleAttachments,
		isMarkdown: false,
	});
	const optimisticSingleLinePill = useSingleLineBubblePill({
		enabled: Boolean(showOptimistic && optimistic?.text && optimisticPillCandidate),
		text: optimistic?.text,
		contentRef: optimisticBodyRef,
	});

	return (
		<>
			{segments.map(seg => {
				if (seg.kind === "forwarded") {
					return (
						<div
							key={seg.items[0].id}
							data-slot="forwarded-task-group"
							className="flex flex-col gap-5"
						>
							<div className="flex flex-col gap-2.5">
								<div className="flex items-center gap-2">
									<Button
										type="button"
										variant="ghost"
										size="sm"
										className="h-auto px-1 py-0.5"
										onClick={() => onSelectTask?.(seg.meta.taskId)}
									>
										<UiAvatar size="sm">
											<UiAvatarFallback>T</UiAvatarFallback>
										</UiAvatar>
										<span>转发自 Task · {seg.meta.taskName}</span>
										{seg.meta.timestamp && (
											<CardDescription>{seg.meta.timestamp}</CardDescription>
										)}
									</Button>
								</div>

								<div className="flex flex-col gap-3">
									{seg.items.map(item => renderSingleEntry(item))}
								</div>
							</div>

							{seg.replies.map(replyEntry => renderSingleEntry(replyEntry))}
						</div>
					);
				}

				return renderSingleEntry(seg.entry);
			})}

			{leftovers.map(approval => (
				<div key={approval.id} className="appear min-w-0">
					{renderApproval(approval)}
				</div>
			))}

			{showOptimistic && optimistic && (
				<div className="opacity-80" data-optimistic-message="true">
					<Message align="end">
						<MessageContent className="gap-1.5">
							<div className="flex w-full flex-col">
								{optimistic.replyTo && optimisticQuote && (
									<div data-slot="hark-quote-group" className="flex w-full flex-col">
										<HarkQuoteClone
											quote={optimisticQuote}
											align="end"
											onClick={() => onJumpToMessage(optimistic.replyTo!.message_id)}
										/>
										<HarkQuoteHook align="end" />
									</div>
								)}
								{optimisticHasScattered && (
									<div
										className={`flex w-full items-center justify-end gap-1.5 ${
											optimisticHasBubbleContent ? "mb-1.5" : ""
										}`}
									>
										<ScatteredPhotoStack
											images={optimisticImages}
											onOpenImagePreview={onOpenImagePreview}
										/>
									</div>
								)}
								{optimisticHasBubbleContent && (
									<div className="flex w-full items-center justify-end gap-1.5">
										<Bubble variant="muted" align="end" className={USER_BUBBLE_SURFACE}>
											<BubbleContent
												data-single-line={optimisticSingleLinePill ? "true" : "false"}
												className={resolveBubbleContentClass(optimisticSingleLinePill)}
											>
												{optimisticHasBubbleAttachments && (
													<div className={optimistic.text ? "mb-2" : undefined}>
														<SentAttachmentsBlock
															images={optimisticSingleImages}
															files={optimisticOtherFiles}
															previewImages={optimisticImages}
															onOpenImagePreview={onOpenImagePreview}
														/>
													</div>
												)}
												{optimistic.text && (
													<div ref={optimisticBodyRef}>
														<MentionHighlightedText text={optimistic.text} mentionTitles={mentionTitles} />
													</div>
												)}
											</BubbleContent>
										</Bubble>
									</div>
								)}
							</div>
						</MessageContent>
					</Message>
				</div>
			)}
		</>
	);
});

const EMPTY_CHAT_APPROVAL_MAP: ReadonlyMap<string, Approval> = new Map();
const EMPTY_CHAT_DECISIONS: Record<string, string> = {};

export default function Chat({
	events,
	activities,
	providerWaits,
	tasks = [],
	folders = [],
	threads = [],
	visible = true,
	thinking,
	draftRequest,
	approvalQuote = null,
	decisions,
	cancelledThreadIds = EMPTY_ID_SET,
	cancelledTaskIds = EMPTY_ID_SET,
	reconcileFailedApprovalIds = EMPTY_ID_SET,
	busyApprovalIds = {},
	approvalReceipts = {},
	approvalStateById = EMPTY_CHAT_APPROVAL_MAP,
	approvalStateDecided = EMPTY_CHAT_DECISIONS,
	suppressedPendingApprovalIds = EMPTY_ID_SET,
	onDecide,
	onRefreshApprovalState,
	onSelectTask,
	onOpenThread,
	onAskAboutApproval,
	onApprovalQuoteChange,
	onOpenArtifact,
	onSending,
	onEvent,
	onDraftConsumed,
}: {
	events: LavenderEvent[];
	activities: ActivityItem[];
	providerWaits: ProviderWait[];
	tasks?: TaskView[];
	folders?: FolderView[];
	threads?: ThreadView[];
	visible?: boolean;
	thinking: boolean;
	draftRequest: DraftRequest | null;
	approvalQuote?: ApprovalQuoteContext | null;
	decisions: Record<string, string>;
	cancelledThreadIds?: ReadonlySet<string>;
	cancelledTaskIds?: ReadonlySet<string>;
	reconcileFailedApprovalIds?: ReadonlySet<string>;
	busyApprovalIds?: Record<string, boolean>;
	approvalReceipts?: Record<string, Approval | ThreadApprovalView>;
	approvalStateById?: ReadonlyMap<string, Approval>;
	approvalStateDecided?: Record<string, string>;
	suppressedPendingApprovalIds?: ReadonlySet<string>;
	onDecide: (approval: Approval, action: "approve" | "reject", options?: { surface?: ApprovalSurface }) => Promise<void>;
	onRefreshApprovalState?: (approval: Approval) => Promise<void> | void;
	onSelectTask?: (taskId: string) => void;
	onOpenThread?: (threadId: string) => void;
	onAskAboutApproval?: (
		approval: Approval,
		context: { folderName?: string | null; threadGoal?: string | null },
	) => void;
	onApprovalQuoteChange?: (next: ApprovalQuoteContext | null) => void;
	onOpenArtifact: (path: string) => void;
	onSending: (sending: boolean) => void;
	onEvent: (event: LavenderEvent) => void;
	onDraftConsumed?: () => void;
}) {
	const taskNameMap = useMemo(() => {
		const map = new Map<string, string>();
		for (const item of tasks) {
			map.set(item.task.id, taskName(item.task.goal));
		}
		for (const event of events) {
			if ((event.kind === "tasks.created" || event.kind === "task.updated") && typeof event.payload.id === "string") {
				const goal = text(event.payload.goal);
				if (goal) map.set(event.payload.id, taskName(goal));
			}
		}
		return map;
	}, [tasks, events]);

	const [localReplyMeta, setLocalReplyMeta] = useState<Record<string, LocalReplyMeta>>({});
	const [localSubmittedCards, setLocalSubmittedCards] = useState<Record<string, CardSubmission>>({});
	const [pendingReply, setPendingReply] = useState<ReplyTo | null>(null);
	const [highlightedId, setHighlightedId] = useState<string | null>(null);
	const [visibleTimestamps, setVisibleTimestamps] = useState<Record<string, boolean>>({});
	const [selectionPopup, setSelectionPopup] = useState<{
		x: number;
		y: number;
		reply: ReplyTo;
	} | null>(null);

	const entries = useMemo(
		() => buildEntries(events, taskNameMap, localReplyMeta),
		[events, taskNameMap, localReplyMeta],
	);

	const submittedCards = useMemo(
		() => resolveSubmittedCards(localSubmittedCards, entries),
		[entries, localSubmittedCards],
	);

	const entryMap = useMemo(() => {
		const map = new Map<string, ChatEntry>();
		for (const entry of entries) map.set(entry.id, entry);
		return map;
	}, [entries]);

	const chatApprovalState = useMemo(
		() =>
			enrichChatApprovals(
				chatApprovals(events),
				threads,
				approvalReceipts,
				approvalStateById,
				approvalStateDecided,
				suppressedPendingApprovalIds,
			),
		[approvalReceipts, approvalStateById, approvalStateDecided, events, suppressedPendingApprovalIds, threads],
	);
	const promotableHandles = useMemo(() => chatHandles(events), [events]);
	const [interactedHandles, setInteractedHandles] = useState<Record<string, boolean>>({});
	const visibleHandles = useMemo(
		() => promotableHandles.filter(
			item => item.status === "queued" || item.status === "running"
				|| Boolean(interactedHandles[item.id]),
		),
		[promotableHandles, interactedHandles],
	);

	const { approvalByEntry, leftovers } = useMemo(() => {
		const byEntry = new Map<number, Approval[]>();
		const assigned = new Set<string>();
		for (const entry of entries) {
			if (entry.role === "user") continue;
			for (const approval of chatApprovalState.approvals) {
				if (assigned.has(approval.id)) continue;
				if (approval.message_ids.some(id => entry.messageIds.includes(id))) {
					assigned.add(approval.id);
					byEntry.set(entry.eventId, [...(byEntry.get(entry.eventId) ?? []), approval]);
				}
			}
		}
		return {
			approvalByEntry: byEntry,
			leftovers: chatApprovalState.approvals.filter(approval => !assigned.has(approval.id)),
		};
	}, [entries, chatApprovalState]);

	const [draft, setDraft] = useState("");
	const [isMultiline, setIsMultiline] = useState(false);
	const [sending, setSending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [sendBlockedHint, setSendBlockedHint] = useState<string | null>(null);
	const [draftAttachments, setDraftAttachments] = useState<DraftAttachmentItem[]>([]);
	const [isDraggingOver, setIsDraggingOver] = useState(false);
	const [previewGallery, setPreviewGallery] = useState<{ images: ChatAttachment[]; index: number } | null>(null);
	const [liveTasks, setLiveTasks] = useState<TaskView[] | null>(null);
	const [caretPos, setCaretPos] = useState<number | null>(null);
	const [dismissedMentionAt, setDismissedMentionAt] = useState<number | null>(null);
	const [activeMentionIndex, setActiveMentionIndex] = useState(0);
	const [optimistic, setOptimistic] = useState<{
		text: string;
		after: number;
		replyTo?: ReplyTo;
		attachments?: ChatAttachment[];
	} | null>(null);
	const [showScrollToBottom, setShowScrollToBottom] = useState(false);
	const [hasUnreadBelow, setHasUnreadBelow] = useState(false);
	const logRef = useRef<HTMLDivElement>(null);
	const contentColumnRef = useRef<HTMLDivElement>(null);
	const composerFormRef = useRef<HTMLFormElement>(null);
	const inputRef = useRef<HTMLTextAreaElement>(null);
	const fileInputRef = useRef<HTMLInputElement>(null);
	const imageInputRef = useRef<HTMLInputElement>(null);
	const mentionOptionRefs = useRef<Array<HTMLButtonElement | null>>([]);
	const tasksFetchSeqRef = useRef(0);
	const visibleRef = useRef(visible);
	visibleRef.current = visible;
	const prevVisibleRef = useRef(visible);
	const savedScrollTopRef = useRef<number | null>(null);
	const nearBottom = useRef(true);
	const programmaticScrollRef = useRef(false);
	const smoothScrollingRef = useRef(false);
	const smoothTimerRef = useRef<number | null>(null);
	const programmaticRafRef = useRef<number | null>(null);
	const pendingSendScrollRef = useRef(false);
	const mountedScrollRef = useRef(false);
	const sendLock = useRef(false);
	const isComposingRef = useRef(false);
	const dragDepthRef = useRef(0);
	const submittingCardsRef = useRef<Set<string>>(new Set());
	const appliedDraftKey = useRef<number | null>(null);
	const appliedApprovalQuoteKey = useRef<number | null>(null);
	const messageNodesRef = useRef<Map<string, HTMLDivElement>>(new Map());
	const highlightTimerRef = useRef<number | null>(null);
	const draftAttachmentsRef = useRef<DraftAttachmentItem[]>(draftAttachments);
	draftAttachmentsRef.current = draftAttachments;
	const uploadsRef = useRef<Map<string, AbortController>>(new Map());
	const blockedHintTimerRef = useRef<number | null>(null);

	useEffect(() => {
		setLiveTasks(null);
	}, [tasks]);

	const effectiveTasks = liveTasks ?? tasks;
	const availableMentionTasks = useMemo(
		() => filterUnfinishedMentionTasks(effectiveTasks),
		[effectiveTasks],
	);
	const knownMentionTitles = useMemo(
		() => extractKnownMentionTitles(effectiveTasks),
		[effectiveTasks],
	);
	const activeMention = useMemo(
		() => detectAtMention(draft, caretPos, availableMentionTasks),
		[draft, caretPos, availableMentionTasks],
	);
	const mentionOpen = Boolean(activeMention && activeMention.atIndex !== dismissedMentionAt);
	const filteredMentionTasks = useMemo(
		() => (activeMention ? filterMentionTasks(availableMentionTasks, activeMention.query) : availableMentionTasks),
		[activeMention, availableMentionTasks],
	);

	useEffect(() => {
		if (!mentionOpen) return;
		const seq = ++tasksFetchSeqRef.current;
		void getTasks(false)
			.then(res => {
				if (tasksFetchSeqRef.current === seq && Array.isArray(res?.tasks)) {
					setLiveTasks(res.tasks);
				}
			})
			.catch(() => {
				// Keep fallback tasks prop if network refresh fails.
			});
	}, [mentionOpen, activeMention?.atIndex]);

	useEffect(() => {
		setActiveMentionIndex(0);
	}, [activeMention?.query, activeMention?.atIndex, availableMentionTasks.length]);

	useEffect(() => {
		if (!mentionOpen || filteredMentionTasks.length === 0) return;
		const clamped = Math.min(activeMentionIndex, Math.max(0, filteredMentionTasks.length - 1));
		mentionOptionRefs.current[clamped]?.scrollIntoView({ block: "nearest" });
	}, [mentionOpen, activeMentionIndex, filteredMentionTasks.length]);

	const lastEntry = entries[entries.length - 1];
	const tailSignature = lastEntry
		? `${entries.length}:${lastEntry.id}:${lastEntry.text?.length ?? 0}:${lastEntry.card !== undefined ? 1 : 0}:${lastEntry.artifacts?.length ?? 0}:${lastEntry.sources?.length ?? 0}`
		: `${entries.length}`;
	const prevTailSignatureRef = useRef(tailSignature);

	const uploadAttachmentFile = useCallback((id: string, file: File, filename: string) => {
		const existingController = uploadsRef.current.get(id);
		if (existingController) {
			try {
				existingController.abort();
			} catch {
				// Ignore abort errors.
			}
			uploadsRef.current.delete(id);
		}

		if (file.size > MAX_ATTACHMENT_BYTES) {
			setDraftAttachments(prev =>
				prev.map(item =>
					item.id === id
						? {
								...item,
								status: "error",
								progress: 0,
								errorMessage: "超过 25 MB 限制",
							}
						: item,
				),
			);
			return;
		}

		const controller = new AbortController();
		uploadsRef.current.set(id, controller);

		void uploadAttachment(file, {
			conversationId: "default",
			filename,
			signal: controller.signal,
			onProgress: pct => {
				setDraftAttachments(prev =>
					prev.map(item => (item.id === id && item.status === "uploading" ? { ...item, progress: pct } : item)),
				);
			},
		})
			.then(uploaded => {
				if (uploadsRef.current.get(id) === controller) {
					uploadsRef.current.delete(id);
				}
				setDraftAttachments(prev =>
					prev.map(item => {
						if (item.id !== id) return item;
						return {
							...item,
							serverId: uploaded.id,
							filename: uploaded.filename || item.filename,
							mediaType: uploaded.mime || item.mediaType,
							size: uploaded.size,
							sha256: uploaded.sha256,
							createdAt: uploaded.created_at,
							status: "done",
							progress: 100,
							errorMessage: undefined,
							retryable: undefined,
						};
					}),
				);
			})
			.catch(exc => {
				if (uploadsRef.current.get(id) === controller) {
					uploadsRef.current.delete(id);
				}
				if (exc instanceof DOMException && exc.name === "AbortError") {
					return;
				}
				const retryable = isAttachmentUploadRetryable(exc);
				setDraftAttachments(prev =>
					prev.map(item =>
						item.id === id
							? {
									...item,
									status: "error",
									progress: 0,
									errorMessage: errorText(exc) || "上传失败",
									retryable,
								}
							: item,
					),
				);
			});
	}, []);

	const addAttachmentFiles = useCallback(
		(incoming: File[] | FileList) => {
			const list = Array.from(incoming);
			if (list.length === 0) return;
			setSendBlockedHint(null);
			const created: Array<{ item: DraftAttachmentItem; file: File }> = list.map((file, idx) => {
				const id =
					typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
						? crypto.randomUUID()
						: `att-${Date.now()}-${idx}-${Math.random().toString(36).slice(2, 8)}`;
				const filename = resolveAttachmentFilename(file, idx);
				const blobUrl = URL.createObjectURL(file);
				return {
					file,
					item: {
						id,
						filename,
						mediaType: file.type || "application/octet-stream",
						size: file.size,
						url: blobUrl,
						isBlobUrl: true,
						status: "uploading",
						progress: 5,
						file,
					},
				};
			});

			setDraftAttachments(prev => [...prev, ...created.map(entry => entry.item)]);
			for (const entry of created) {
				uploadAttachmentFile(entry.item.id, entry.file, entry.item.filename);
			}
		},
		[uploadAttachmentFile],
	);

	const removeDraftAttachment = useCallback((id: string) => {
		const controller = uploadsRef.current.get(id);
		if (controller) {
			try {
				controller.abort();
			} catch {
				// Ignore abort errors.
			}
			uploadsRef.current.delete(id);
		}
		setSendBlockedHint(null);
		setDraftAttachments(prev => {
			const target = prev.find(item => item.id === id);
			if (target?.isBlobUrl && target.url.startsWith("blob:")) {
				URL.revokeObjectURL(target.url);
			}
			return prev.filter(item => item.id !== id);
		});
	}, []);

	const retryDraftAttachment = useCallback(
		(id: string) => {
			const target = draftAttachmentsRef.current.find(item => item.id === id);
			if (!target?.file || target.retryable === false) return;
			setSendBlockedHint(null);
			setDraftAttachments(prev =>
				prev.map(item =>
					item.id === id
						? { ...item, status: "uploading", progress: 5, errorMessage: undefined, retryable: undefined }
						: item,
				),
			);
			uploadAttachmentFile(id, target.file, target.filename);
		},
		[uploadAttachmentFile],
	);

	const clearDraftAttachments = useCallback((revokeBlobs = true) => {
		for (const controller of uploadsRef.current.values()) {
			try {
				controller.abort();
			} catch {
				// Ignore abort errors.
			}
		}
		uploadsRef.current.clear();
		setSendBlockedHint(null);
		setDraftAttachments(prev => {
			if (revokeBlobs) {
				for (const item of prev) {
					if (item.isBlobUrl && item.url.startsWith("blob:")) {
						URL.revokeObjectURL(item.url);
					}
				}
			}
			return [];
		});
	}, []);

	const handleOpenImagePreview = useCallback((images: ChatAttachment[], index: number) => {
		if (images.length === 0) return;
		setPreviewGallery({ images, index });
	}, []);

	const handlePreviewDraftImage = useCallback((target: DraftAttachmentItem) => {
		const doneImages = draftAttachmentsRef.current
			.filter(item => item.status === "done" && isImageMediaType(item.mediaType, item.filename))
			.map(({ id, filename, mediaType, size, url }) => ({ id, filename, mediaType, size, url }));
		const idx = doneImages.findIndex(item => item.id === target.id);
		if (idx >= 0) {
			setPreviewGallery({ images: doneImages, index: idx });
		}
	}, []);

	const hasUploadedDraftAttachments = draftAttachments.some(
		item => item.status === "done" && Boolean(item.serverId),
	);

	useEffect(() => {
		if (!hasUploadedDraftAttachments) return;
		const inFlightServerIds = new Set<string>();
		const renew = () => {
			void renewDraftAttachmentLeases({
				items: draftAttachmentsRef.current,
				touch: touchAttachment,
				inFlightServerIds,
				onExpired: (targetId, serverId) => {
					setDraftAttachments(prev => markDraftAttachmentExpired(prev, targetId, serverId));
				},
			});
		};
		return subscribeDraftLeaseRenewal(renew, ATTACHMENT_TOUCH_INTERVAL_MS);
	}, [hasUploadedDraftAttachments]);

	useEffect(() => {
		return () => {
			for (const controller of uploadsRef.current.values()) {
				try {
					controller.abort();
				} catch {
					// Ignore abort errors.
				}
			}
			uploadsRef.current.clear();
			for (const item of draftAttachmentsRef.current) {
				if (item.isBlobUrl && item.url.startsWith("blob:")) {
					URL.revokeObjectURL(item.url);
				}
			}
			if (blockedHintTimerRef.current !== null) {
				window.clearTimeout(blockedHintTimerRef.current);
			}
		};
	}, []);

	useEffect(() => {
		if (!visible) {
			dragDepthRef.current = 0;
			setIsDraggingOver(false);
			return;
		}
		if (typeof document === "undefined") return;
		const hasFiles = (event: DragEvent) => Boolean(event.dataTransfer?.types?.includes("Files"));

		const onDragEnter = (event: DragEvent) => {
			if (!hasFiles(event)) return;
			event.preventDefault();
			dragDepthRef.current += 1;
			if (dragDepthRef.current === 1) {
				setIsDraggingOver(true);
			}
		};

		const onDragOver = (event: DragEvent) => {
			if (!hasFiles(event)) return;
			event.preventDefault();
			if (event.dataTransfer) {
				event.dataTransfer.dropEffect = "copy";
			}
		};

		const onDragLeave = (event: DragEvent) => {
			if (!hasFiles(event) && dragDepthRef.current === 0) return;
			dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
			if (dragDepthRef.current === 0) {
				setIsDraggingOver(false);
			}
		};

		const onDrop = (event: DragEvent) => {
			if (!hasFiles(event)) return;
			event.preventDefault();
			dragDepthRef.current = 0;
			setIsDraggingOver(false);
			if (event.dataTransfer?.files && event.dataTransfer.files.length > 0) {
				addAttachmentFiles(event.dataTransfer.files);
			}
		};

		document.addEventListener("dragenter", onDragEnter);
		document.addEventListener("dragover", onDragOver);
		document.addEventListener("dragleave", onDragLeave);
		document.addEventListener("drop", onDrop);
		return () => {
			document.removeEventListener("dragenter", onDragEnter);
			document.removeEventListener("dragover", onDragOver);
			document.removeEventListener("dragleave", onDragLeave);
			document.removeEventListener("drop", onDrop);
			dragDepthRef.current = 0;
		};
	}, [addAttachmentFiles, visible]);

	useEffect(() => {
		if (!visible || typeof document === "undefined") return;
		const onDocumentPaste = (event: globalThis.ClipboardEvent) => {
			const active = document.activeElement;
			if (active && composerFormRef.current?.contains(active)) return;
			if (
				active instanceof HTMLInputElement
				|| active instanceof HTMLTextAreaElement
				|| (active instanceof HTMLElement && active.isContentEditable)
			) {
				return;
			}
			const pasted = extractClipboardFiles(event.clipboardData);
			if (pasted.length > 0) {
				event.preventDefault();
				addAttachmentFiles(pasted);
			}
		};
		document.addEventListener("paste", onDocumentPaste);
		return () => document.removeEventListener("paste", onDocumentPaste);
	}, [addAttachmentFiles, visible]);

	const clearSmoothScroll = useCallback(() => {
		smoothScrollingRef.current = false;
		if (smoothTimerRef.current !== null) {
			window.clearTimeout(smoothTimerRef.current);
			smoothTimerRef.current = null;
		}
	}, []);

	const settleSmoothScroll = useCallback(() => {
		if (!smoothScrollingRef.current) return;
		clearSmoothScroll();
		const currentLog = logRef.current;
		if (!currentLog || !visibleRef.current || currentLog.clientHeight <= 0 || currentLog.scrollHeight <= 0) return;
		const next = reduceChatAutoFollow(
			{ autoFollow: nearBottom.current, showScrollToBottom: !nearBottom.current },
			currentLog,
			"scroll",
		);
		nearBottom.current = next.autoFollow;
		savedScrollTopRef.current = currentLog.scrollTop;
		setShowScrollToBottom(next.showScrollToBottom);
		if (next.autoFollow) {
			setHasUnreadBelow(false);
		}
	}, [clearSmoothScroll]);

	const snapLogToBottom = useCallback((behavior: ScrollBehavior = "auto") => {
		const log = logRef.current;
		if (!log || !visibleRef.current || log.clientHeight <= 0 || log.scrollHeight <= 0) return;
		nearBottom.current = true;
		setShowScrollToBottom(false);
		setHasUnreadBelow(false);
		if (programmaticRafRef.current !== null) {
			window.cancelAnimationFrame(programmaticRafRef.current);
			programmaticRafRef.current = null;
		}
		clearSmoothScroll();
		if (behavior === "smooth") {
			smoothScrollingRef.current = true;
			log.scrollTo({ top: log.scrollHeight, behavior: "smooth" });
			smoothTimerRef.current = window.setTimeout(() => {
				settleSmoothScroll();
			}, 700);
			return;
		}
		programmaticScrollRef.current = true;
		log.scrollTop = log.scrollHeight;
		savedScrollTopRef.current = log.scrollTop;
		programmaticRafRef.current = window.requestAnimationFrame(() => {
			programmaticScrollRef.current = false;
			programmaticRafRef.current = null;
			const currentLog = logRef.current;
			if (currentLog && visibleRef.current && currentLog.clientHeight > 0 && nearBottom.current) {
				currentLog.scrollTop = currentLog.scrollHeight;
				savedScrollTopRef.current = currentLog.scrollTop;
			}
		});
	}, [clearSmoothScroll, settleSmoothScroll]);

	function applyDraftTemplate(template: string) {
		setDraft(template);
		requestAnimationFrame(() => {
			const el = inputRef.current;
			if (!el) return;
			el.focus();
			const open = template.indexOf("【");
			const close = open === -1 ? -1 : template.indexOf("】", open);
			if (open !== -1 && close > open) {
				el.setSelectionRange(open + 1, close);
			}
		});
	}

	useEffect(() => {
		if (!draftRequest || draftRequest.key === appliedDraftKey.current) return;
		appliedDraftKey.current = draftRequest.key;
		applyDraftTemplate(draftRequest.text);
		onDraftConsumed?.();
	}, [draftRequest, onDraftConsumed]);

	useEffect(() => {
		if (!approvalQuote || !visible) return;
		if (approvalQuote.key === appliedApprovalQuoteKey.current) return;
		appliedApprovalQuoteKey.current = approvalQuote.key;
		requestAnimationFrame(() => {
			inputRef.current?.focus({ preventScroll: true });
		});
	}, [approvalQuote, visible]);

	useLayoutEffect(() => {
		const wasVisible = prevVisibleRef.current;
		prevVisibleRef.current = visible;
		const log = logRef.current;
		if (!visible || wasVisible || !log) return;
		if (log.clientHeight <= 0 || log.scrollHeight <= 0) return;
		if (nearBottom.current) {
			snapLogToBottom("auto");
			return;
		}
		if (savedScrollTopRef.current !== null) {
			const targetTop = savedScrollTopRef.current;
			if (programmaticRafRef.current !== null) {
				window.cancelAnimationFrame(programmaticRafRef.current);
				programmaticRafRef.current = null;
			}
			programmaticScrollRef.current = true;
			log.scrollTop = targetTop;
			programmaticRafRef.current = window.requestAnimationFrame(() => {
				programmaticScrollRef.current = false;
				programmaticRafRef.current = null;
				const currentLog = logRef.current;
				if (currentLog && visibleRef.current && !nearBottom.current) {
					currentLog.scrollTop = targetTop;
				}
			});
		}
	}, [visible, snapLogToBottom]);

	useLayoutEffect(() => {
		const log = logRef.current;
		const signatureChanged = prevTailSignatureRef.current !== tailSignature;
		prevTailSignatureRef.current = tailSignature;
		if (!log) return;
		if (!visibleRef.current || log.clientHeight <= 0 || log.scrollHeight <= 0) {
			if (signatureChanged && !nearBottom.current) {
				setHasUnreadBelow(true);
			}
			return;
		}

		if (!mountedScrollRef.current) {
			mountedScrollRef.current = true;
			pendingSendScrollRef.current = false;
			snapLogToBottom("auto");
			return;
		}

		if (pendingSendScrollRef.current) {
			pendingSendScrollRef.current = false;
			snapLogToBottom("auto");
			return;
		}

		if (nearBottom.current) {
			snapLogToBottom("auto");
			return;
		}

		const near = isNearChatBottom(log);
		const next = reduceChatAutoFollow({ autoFollow: near, showScrollToBottom: !near }, log, "content");
		nearBottom.current = next.autoFollow;
		setShowScrollToBottom(next.showScrollToBottom);
		if (next.autoFollow) {
			setHasUnreadBelow(false);
		} else if (signatureChanged && next.showScrollToBottom) {
			setHasUnreadBelow(true);
		}
	}, [tailSignature, thinking, optimistic, leftovers.length, activities.length, snapLogToBottom]);

	useEffect(() => {
		const log = logRef.current;
		if (!log) return;
		const onScrollEnd = () => {
			settleSmoothScroll();
		};
		log.addEventListener("scrollend", onScrollEnd);
		return () => {
			log.removeEventListener("scrollend", onScrollEnd);
		};
	}, [settleSmoothScroll]);

	useEffect(() => {
		const log = logRef.current;
		const content = contentColumnRef.current;
		if (!log || typeof ResizeObserver === "undefined") return;

		const handleResize = () => {
			const currentLog = logRef.current;
			if (!currentLog) return;
			if (!visibleRef.current || currentLog.clientHeight <= 0 || currentLog.scrollHeight <= 0) return;
			if (smoothScrollingRef.current) return;
			if (nearBottom.current) {
				snapLogToBottom("auto");
				return;
			}
			const near = isNearChatBottom(currentLog);
			const next = reduceChatAutoFollow({ autoFollow: near, showScrollToBottom: !near }, currentLog, "resize");
			nearBottom.current = next.autoFollow;
			setShowScrollToBottom(next.showScrollToBottom);
			if (next.autoFollow) {
				setHasUnreadBelow(false);
			}
		};

		const ro = new ResizeObserver(handleResize);
		ro.observe(log);
		if (content) ro.observe(content);
		return () => ro.disconnect();
	}, [snapLogToBottom]);

	useEffect(() => {
		return () => {
			clearSmoothScroll();
			if (programmaticRafRef.current !== null) {
				window.cancelAnimationFrame(programmaticRafRef.current);
			}
		};
	}, [clearSmoothScroll]);

	const syncComposerTextarea = useCallback(() => {
		const input = inputRef.current;
		if (!input) return;
		const minHeight = 32;
		const maxHeight = 200;
		const prev = input.style.height || `${minHeight}px`;
		input.style.transition = "none";
		input.style.height = "auto";
		const scroll = input.scrollHeight;
		const next = Math.min(Math.max(scroll, minHeight), maxHeight);
		input.style.height = prev;
		void input.offsetHeight;
		input.style.transition = "";
		input.style.height = `${next}px`;
		input.style.overflowY = scroll > maxHeight ? "auto" : "hidden";
		const nextMultiline = draft.includes("\n") || scroll > 38;
		setIsMultiline(prevMultiline => (prevMultiline === nextMultiline ? prevMultiline : nextMultiline));
	}, [draft]);

	useLayoutEffect(() => {
		syncComposerTextarea();
	}, [syncComposerTextarea]);

	useEffect(() => {
		const input = inputRef.current;
		if (!input || typeof ResizeObserver === "undefined") return;
		const ro = new ResizeObserver(() => syncComposerTextarea());
		ro.observe(input);
		return () => ro.disconnect();
	}, [syncComposerTextarea]);

	useEffect(() => {
		const onSelectionChange = () => {
			const sel = window.getSelection();
			if (!sel || sel.isCollapsed || !sel.toString().trim()) {
				setSelectionPopup(null);
			}
		};
		const onResize = () => setSelectionPopup(null);
		document.addEventListener("selectionchange", onSelectionChange);
		window.addEventListener("resize", onResize);
		return () => {
			document.removeEventListener("selectionchange", onSelectionChange);
			window.removeEventListener("resize", onResize);
		};
	}, []);

	useEffect(() => {
		return () => {
			if (highlightTimerRef.current !== null) {
				window.clearTimeout(highlightTimerRef.current);
			}
		};
	}, []);

	const registerMessageRef = useCallback((id: string, node: HTMLDivElement | null) => {
		if (node) {
			messageNodesRef.current.set(id, node);
		} else {
			messageNodesRef.current.delete(id);
		}
	}, []);

	const resolveQuote = useCallback(
		(reply?: ReplyTo): ResolvedQuote | undefined => {
			if (!reply) return undefined;
			const target = entryMap.get(reply.message_id);
			const fallbackCardText = target?.validatedCard
				? getCardQuoteLabel(target.validatedCard)
				: target?.card !== undefined
					? getCardLabelFromRaw(target.card)
					: undefined;
			const fallbackAttachmentText = getAttachmentQuoteLabel(target?.attachments);
			const rawText = (reply.quote_text ?? target?.text ?? fallbackCardText ?? fallbackAttachmentText)?.trim();
			if (!rawText) return undefined;
			const author = target?.forwardedFrom
				? `Task · ${target.forwardedFrom.taskName}`
				: target?.role === "user"
					? "你"
					: "Lavender";
			const displayText =
				reply.range && !rawText.startsWith("“") ? `“${rawText}` : rawText;
			return { author, displayText, rawText, targetRole: target?.role };
		},
		[entryMap],
	);

	const handleQuoteWhole = useCallback((entry: ChatEntry) => {
		setSelectionPopup(null);
		const quoteText =
			entry.text ??
			(entry.validatedCard
				? getCardQuoteLabel(entry.validatedCard)
				: entry.card !== undefined
					? getCardLabelFromRaw(entry.card)
					: getAttachmentQuoteLabel(entry.attachments));
		if (!quoteText) return;
		setPendingReply({
			message_id: entry.id,
			quote_text: quoteText,
		});
		inputRef.current?.focus();
	}, []);

	const handleBubbleMouseUp = useCallback((entry: ChatEntry, bubbleEl: HTMLElement | null) => {
		if (!bubbleEl) return;
		const sel = window.getSelection();
		if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
			setSelectionPopup(null);
			return;
		}
		const range = sel.getRangeAt(0);
		if (!bubbleEl.contains(range.commonAncestorContainer)) {
			setSelectionPopup(null);
			return;
		}
		const selectedText = sel.toString().trim();
		if (!selectedText) {
			setSelectionPopup(null);
			return;
		}
		const rect = range.getBoundingClientRect();
		if (rect.width === 0 && rect.height === 0) return;

		const offsetRange = getSelectionOffsetInElement(bubbleEl, range);
		setSelectionPopup({
			x: Math.min(Math.max(rect.left + rect.width / 2, 64), window.innerWidth - 64),
			y: Math.max(rect.top - 10, 56),
			reply: {
				message_id: entry.id,
				quote_text: selectedText,
				range: offsetRange,
			},
		});
	}, []);

	const handleToggleTimestamp = useCallback((id: string) => {
		setVisibleTimestamps(prev => ({ ...prev, [id]: !prev[id] }));
	}, []);

	const handleDismissSelectionPopup = useCallback(() => {
		setSelectionPopup(null);
	}, []);

	const handleQuoteSelection = useCallback((reply: ReplyTo) => {
		setPendingReply(reply);
		setSelectionPopup(null);
		window.getSelection()?.removeAllRanges();
		inputRef.current?.focus();
	}, []);

	const handleConfirmSelectionQuote = useCallback(() => {
		if (!selectionPopup) return;
		handleQuoteSelection(selectionPopup.reply);
	}, [handleQuoteSelection, selectionPopup]);

	const handleJumpToMessage = useCallback((targetId: string) => {
		const node = messageNodesRef.current.get(targetId);
		if (!node) return;
		node.scrollIntoView({ behavior: "smooth", block: "center" });
		setHighlightedId(targetId);
		if (highlightTimerRef.current !== null) {
			window.clearTimeout(highlightTimerRef.current);
		}
		highlightTimerRef.current = window.setTimeout(() => {
			setHighlightedId(null);
			highlightTimerRef.current = null;
		}, 1400);
	}, []);

	const sendText = useCallback(
		async (content: string, meta?: LocalReplyMeta, restoreDraftOnError = true) => {
			const trimmed = content.trim();
			const attachmentIds = meta?.attachments
				?.map(item => item.id)
				.filter(id => id.length > 0);
			const hasAttachments = Boolean(attachmentIds && attachmentIds.length > 0);
			if ((!trimmed && !hasAttachments) || sendLock.current) return false;
			const displayText =
				meta?.displayText !== undefined
					? meta.displayText
					: trimmed;
			sendLock.current = true;
			setSending(true);
			onSending(true);
			setError(null);
			pendingSendScrollRef.current = true;
			nearBottom.current = true;
			setShowScrollToBottom(false);
			setHasUnreadBelow(false);
			setOptimistic({
				text: displayText,
				after: events[events.length - 1]?.id ?? 0,
				replyTo: meta?.replyTo,
				attachments: meta?.attachments,
			});
			try {
				const response = await postMessage(
					trimmed,
					attachmentIds && attachmentIds.length > 0 ? attachmentIds : undefined,
				);
				const returnedId = response.message.id || `evt-${response.event_id}`;
				if (
					meta?.replyTo
					|| meta?.cardReply
					|| (meta?.attachments && meta.attachments.length > 0)
					|| meta?.displayText !== undefined
				) {
					setLocalReplyMeta(prev => ({ ...prev, [returnedId]: meta }));
				}
				onEvent({
					id: response.event_id,
					conversation_id: "default",
					kind: "message.received",
					payload: { message: response.message },
					trust: "user_typed",
					created_at: response.message.created_at,
				});
				return true;
			} catch (exc) {
				setError(`发送失败：${errorText(exc)}`);
				if (restoreDraftOnError && trimmed) setDraft(trimmed);
				return false;
			} finally {
				setOptimistic(null);
				setSending(false);
				onSending(false);
				sendLock.current = false;
				requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }));
			}
		},
		[events, onEvent, onSending],
	);

	const showBlockedSendHint = useCallback((hint: string) => {
		setSendBlockedHint(hint);
		if (blockedHintTimerRef.current !== null) {
			window.clearTimeout(blockedHintTimerRef.current);
		}
		blockedHintTimerRef.current = window.setTimeout(() => {
			setSendBlockedHint(null);
			blockedHintTimerRef.current = null;
		}, 3200);
	}, []);

	const syncCaretFromTextarea = useCallback((el: HTMLTextAreaElement | null) => {
		if (!el) return;
		if (el.selectionStart === el.selectionEnd) {
			setCaretPos(el.selectionStart);
		} else {
			setCaretPos(null);
		}
	}, []);

	const handleSelectMentionTask = useCallback(
		(task: MentionTaskItem) => {
			if (!activeMention) return;
			const { nextValue, nextCursor } = applyMentionSelection(draft, activeMention, task.title);
			setDraft(nextValue);
			setDismissedMentionAt(null);
			setCaretPos(nextCursor);

			window.requestAnimationFrame(() => {
				const el = inputRef.current;
				if (!el) return;
				el.focus();
				el.setSelectionRange(nextCursor, nextCursor);
			});
		},
		[activeMention, draft],
	);

	async function send() {
		const check = canSendComposerPayload({
			text: draft.trim() ? draft : (approvalQuote ? DEFAULT_ASK_ROUTER_APPROVAL_QUESTION : draft),
			attachments: draftAttachments,
			sending: sending || sendLock.current,
		});
		if (!check.canSend) {
			if (check.hint && (check.reason === "uploading" || check.reason === "error")) {
				showBlockedSendHint(check.hint);
			}
			return;
		}
		const prevDraft = draft;
		const prevReply = pendingReply;
		const prevApprovalQuote = approvalQuote;
		const prevAttachments = draftAttachments;
		const doneAttachments: ChatAttachment[] = prevAttachments.map(
			({ id, serverId, filename, mediaType, size, url, sha256, createdAt }) => ({
				id: serverId ?? id,
				filename,
				mediaType,
				size,
				url,
				sha256,
				createdAt,
			}),
		);
		const trimmed = prevDraft.trim();
		const outgoingText = prevApprovalQuote
			? formatQuotedApprovalMessage(prevApprovalQuote, prevDraft)
			: trimmed;
		const replyMeta: LocalReplyMeta | undefined =
			prevReply || doneAttachments.length > 0
				? {
						replyTo: prevReply ?? undefined,
						attachments: doneAttachments.length > 0 ? doneAttachments : undefined,
						displayText: doneAttachments.length > 0 ? outgoingText : undefined,
					}
				: undefined;

		setDraft("");
		setCaretPos(null);
		setDismissedMentionAt(null);
		setPendingReply(null);
		if (prevApprovalQuote) {
			onApprovalQuoteChange?.(null);
		}
		clearDraftAttachments(false);

		const ok = await sendText(outgoingText, replyMeta, false);
		if (!ok) {
			setDraft(prevDraft);
			if (prevReply) {
				setPendingReply(prevReply);
			}
			if (prevApprovalQuote) {
				onApprovalQuoteChange?.(prevApprovalQuote);
			}
			if (prevAttachments.length > 0) {
				setDraftAttachments(prevAttachments);
			}
		}
	}

	const handleCardSubmit = useCallback(
		async (cardEntry: ChatEntry, submission: CardSubmission): Promise<boolean> => {
			const cardId = cardEntry.validatedCard?.id ?? submission.card_id;
			const freezeKey = cardFreezeKey(cardEntry.id, cardId);
			if (
				!canSubmitCard({
					freezeKey,
					submittedCards,
					inFlightKeys: submittingCardsRef.current,
					sendLocked: sendLock.current,
				})
			) {
				if (
					sendLock.current &&
					!submittedCards[freezeKey] &&
					!submittingCardsRef.current.has(freezeKey)
				) {
					setError("上一条消息正在发送，请稍后重试。");
				}
				return false;
			}

			const quoteText = cardEntry.validatedCard
				? getCardQuoteLabel(cardEntry.validatedCard)
				: cardEntry.card !== undefined
					? getCardLabelFromRaw(cardEntry.card)
					: submission.card_id;

			submittingCardsRef.current.add(freezeKey);
			try {
				// 协议暂只支持纯文本 POST /messages：发送成功后再定格并按纯文本降级发送。
				const ok = await sendText(
					submission.summary,
					{
						replyTo: { message_id: cardEntry.id, quote_text: quoteText },
						cardReply: submission,
					},
					false,
				);
				if (ok) {
					setLocalSubmittedCards(prev => ({
						...prev,
						[freezeKey]: submission,
					}));
				}
				return ok;
			} finally {
				submittingCardsRef.current.delete(freezeKey);
			}
		},
		[sendText, submittedCards],
	);

	function handleKey(event: KeyboardEvent<HTMLTextAreaElement>) {
		if (isComposingRef.current || event.nativeEvent.isComposing || event.keyCode === 229) {
			return;
		}
		if (mentionOpen) {
			if (event.key === "ArrowDown") {
				event.preventDefault();
				if (filteredMentionTasks.length > 0) {
					setActiveMentionIndex(prev => (prev + 1) % filteredMentionTasks.length);
				}
				return;
			}
			if (event.key === "ArrowUp") {
				event.preventDefault();
				if (filteredMentionTasks.length > 0) {
					setActiveMentionIndex(prev => (prev - 1 + filteredMentionTasks.length) % filteredMentionTasks.length);
				}
				return;
			}
			if (event.key === "Enter" && !event.shiftKey && filteredMentionTasks.length > 0) {
				event.preventDefault();
				const chosen =
					filteredMentionTasks[Math.min(activeMentionIndex, filteredMentionTasks.length - 1)];
				if (chosen) handleSelectMentionTask(chosen);
				return;
			}
			if (event.key === "Escape") {
				event.preventDefault();
				event.stopPropagation();
				if (activeMention) {
					setDismissedMentionAt(activeMention.atIndex);
				}
				return;
			}
		}
		if (event.key === "Backspace" && draft === "" && draftAttachments.length > 0) {
			event.preventDefault();
			const last = draftAttachments[draftAttachments.length - 1];
			if (last) {
				removeDraftAttachment(last.id);
			}
			return;
		}
		if (event.key === "Enter" && !event.shiftKey) {
			event.preventDefault();
			void send();
		}
	}

	function handleTextareaPaste(event: ClipboardEvent<HTMLTextAreaElement>) {
		const pasted = extractClipboardFiles(event.clipboardData);
		if (pasted.length > 0) {
			event.preventDefault();
			addAttachmentFiles(pasted);
		}
	}

	function handleFileInputChange(event: ChangeEvent<HTMLInputElement>) {
		const files = event.currentTarget.files;
		if (files && files.length > 0) {
			addAttachmentFiles(files);
		}
		event.currentTarget.value = "";
	}

	const latestUserAt = events.reduce((latest, event) =>
		event.conversation_id === "default" && event.kind === "message.received"
			? Math.max(latest, Date.parse(event.created_at)) : latest, 0);
	const turnBoundary = events.reduce((latest, event) =>
		event.conversation_id === "default" && event.kind === "reply.created"
			&& Date.parse(event.created_at) <= latestUserAt
			? Math.max(latest, Date.parse(event.created_at)) : latest, 0);
	const currentTurnActivities = activitiesSince(activities, turnBoundary);
	const liveTraceRows = useMemo<ActionStepRow[]>(
		() =>
			currentTurnActivities.map(item => ({
				type: "single",
				step: {
					id: item.id,
					label: item.summary || item.tool || "执行步骤",
					detail: item.shortResult || formatDuration(item.durationMs) || undefined,
					status: activityStatusToStepStatus(item.status),
					tool: item.tool,
					output: item.output,
					shortResult: item.shortResult,
					artifact: activityArtifact(item) ?? undefined,
				},
			})),
		[currentTurnActivities],
	);
	const liveActivityArtifacts = useMemo(() => {
		const files: string[] = [];
		for (const item of currentTurnActivities) {
			const file = activityArtifact(item);
			if (file && !files.includes(file)) files.push(file);
		}
		return files;
	}, [currentTurnActivities]);
	const liveTraceElapsedSec = useMemo(() => {
		if (currentTurnActivities.length === 0) return 0;
		const totalMs = currentTurnActivities.reduce((sum, item) => sum + (item.durationMs ?? 0), 0);
		if (totalMs > 0) return Math.max(1, Math.round(totalMs / 1000));
		const earliest = Math.min(...currentTurnActivities.map(item => item.startedAt));
		return Math.max(0, Math.round((Date.now() - earliest) / 1000));
	}, [currentTurnActivities]);

	const busy = thinking || sending;
	const hasLiveRunning = busy || currentTurnActivities.some(item => item.status === "running");
	const composerSendCheck = canSendComposerPayload({
		text: draft.trim() ? draft : (approvalQuote ? DEFAULT_ASK_ROUTER_APPROVAL_QUESTION : draft),
		attachments: draftAttachments,
		sending,
	});
	const canSend = composerSendCheck.canSend;
	const attachmentStatusHint =
		composerSendCheck.reason === "error" || composerSendCheck.reason === "uploading"
			? composerSendCheck.hint
			: sendBlockedHint;
	const attachmentStatusIsError = composerSendCheck.reason === "error";
	const pendingQuote = resolveQuote(pendingReply ?? undefined);

	return (
		<div className="relative z-0 min-w-0 flex min-h-0 flex-1 flex-col">
			{selectionPopup &&
				typeof document !== "undefined" &&
				createPortal(
					<div
						className="fixed z-50 -translate-x-1/2 -translate-y-full"
						style={{ left: selectionPopup.x, top: selectionPopup.y }}
					>
						<Button
							type="button"
							variant="secondary"
							size="xs"
							onMouseDown={e => e.preventDefault()}
							onClick={handleConfirmSelectionQuote}
						>
							<Quote />
							<span>引用这段</span>
						</Button>
					</div>,
					document.body,
				)}

			<div
				className="chat-log min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden"
				ref={logRef}
				role="log"
				aria-label="与 Lavender 的连续对话"
				aria-live="polite"
				onWheel={() => {
					pendingSendScrollRef.current = false;
					clearSmoothScroll();
				}}
				onTouchStart={() => {
					pendingSendScrollRef.current = false;
					clearSmoothScroll();
				}}
				onPointerDown={() => {
					pendingSendScrollRef.current = false;
					clearSmoothScroll();
				}}
				onKeyDown={event => {
					if (
						event.key === "ArrowUp" ||
						event.key === "ArrowDown" ||
						event.key === "PageUp" ||
						event.key === "PageDown" ||
						event.key === "Home" ||
						event.key === "End" ||
						event.key === " "
					) {
						pendingSendScrollRef.current = false;
						clearSmoothScroll();
					}
				}}
				onScroll={() => {
					setSelectionPopup(null);
					const log = logRef.current;
					if (!log) return;
					if (!visibleRef.current || log.clientHeight <= 0 || log.scrollHeight <= 0) {
						return;
					}
					if (programmaticScrollRef.current) {
						return;
					}
					savedScrollTopRef.current = log.scrollTop;
					if (smoothScrollingRef.current) {
						if (chatDistanceFromBottom(log) <= 24) {
							clearSmoothScroll();
							nearBottom.current = true;
							setShowScrollToBottom(false);
							setHasUnreadBelow(false);
						}
						return;
					}
					const next = reduceChatAutoFollow({ autoFollow: nearBottom.current, showScrollToBottom: true }, log, "scroll");
					nearBottom.current = next.autoFollow;
					setShowScrollToBottom(next.showScrollToBottom);
					if (next.autoFollow) {
						setHasUnreadBelow(false);
					}
				}}
			>
				<div ref={contentColumnRef} className="chat-column flex min-h-full flex-col pt-[var(--chat-content-top)]">
					{entries.length === 0 && leftovers.length === 0 && !optimistic && !busy ? (
						<div className="flex flex-1 flex-col items-center justify-center pb-12 text-center">
							<div className="flex w-full max-w-[440px] flex-col items-center px-6 py-6">
								<span className="text-xs text-muted-foreground">留一点空间，给想做的事</span>
								<h1 className="mt-2.5 text-[22px] font-medium tracking-tight text-foreground">
									今天，想一起做点什么？
								</h1>
								<p className="mt-2 text-sm leading-relaxed text-muted-foreground">
									一个问题，或一件想交给我的事。
									<br />
									从这里开始就好。
								</p>
								<div className="mt-5 flex flex-wrap items-center justify-center gap-2">
									{QUICK_PROMPTS.map(item => (
										<Button
											key={item.label}
											type="button"
											variant="secondary"
											size="sm"
											onClick={() => applyDraftTemplate(item.text)}
										>
											{item.label}
										</Button>
									))}
								</div>
							</div>
						</div>
					) : (
						<div className="mt-auto flex flex-col gap-5 pb-6">
							<MessageList
								entries={entries}
								approvalByEntry={approvalByEntry}
								leftovers={leftovers}
								decided={chatApprovalState.decided}
								decisions={decisions}
								folders={folders}
								threads={threads}
								cancelledThreadIds={cancelledThreadIds}
								cancelledTaskIds={cancelledTaskIds}
								reconcileFailedApprovalIds={reconcileFailedApprovalIds}
								busyApprovalIds={busyApprovalIds}
								approvalReceipts={approvalReceipts}
								submittedCards={submittedCards}
								highlightedId={highlightedId}
								visibleTimestamps={visibleTimestamps}
								optimistic={optimistic}
								mentionTitles={knownMentionTitles}
								registerRef={registerMessageRef}
								resolveQuote={resolveQuote}
								onQuoteWhole={handleQuoteWhole}
								onQuoteSelection={handleQuoteSelection}
								onToggleTimestamp={handleToggleTimestamp}
								onDismissSelectionPopup={handleDismissSelectionPopup}
								onJumpToMessage={handleJumpToMessage}
								onBubbleMouseUp={handleBubbleMouseUp}
								onOpenImagePreview={handleOpenImagePreview}
								onCardSubmit={handleCardSubmit}
								onSelectTask={onSelectTask}
								onOpenThread={onOpenThread}
								onAskAboutApproval={onAskAboutApproval}
								onRefreshApprovalState={onRefreshApprovalState}
								onDecide={onDecide}
								onOpenArtifact={onOpenArtifact}
							/>
							{(hasLiveRunning || liveTraceRows.length > 0) && (
								<ActionChecklist
									phase={hasLiveRunning ? "running" : "done"}
									initialElapsedSec={liveTraceElapsedSec}
									rows={liveTraceRows}
									artifacts={liveActivityArtifacts}
									onOpenArtifact={onOpenArtifact}
								/>
							)}
						</div>
					)}
				</div>
			</div>

			<div className="relative min-w-0 shrink-0 pb-5 pt-2">
				{showScrollToBottom && (
					<div className="pointer-events-none absolute inset-x-0 -top-11 z-30 flex justify-center">
						<Button
							type="button"
							variant="secondary"
							size="sm"
							aria-label="回到底部"
							onClick={() => snapLogToBottom("smooth")}
							className="pointer-events-auto h-8 rounded-full border border-[var(--capsule-border)] bg-[var(--capsule-bg)] px-3.5 text-xs font-medium text-foreground shadow-[var(--capsule-shadow)] backdrop-blur-md transition-all hover:bg-accent"
						>
							<ArrowDown className="size-3.5" aria-hidden="true" />
							<span>{hasUnreadBelow ? "有新消息 · 回到底部" : "回到底部"}</span>
						</Button>
					</div>
				)}
				<div className="chat-column flex flex-col gap-2">
					{visibleHandles.length > 0 && (
						<section className="rounded-xl border border-border bg-card px-3 py-2" aria-label="轻后台操作">
							<h3 className="text-xs font-medium text-foreground">正在执行的轻后台操作</h3>
							<ul className="mt-1 max-h-32 overflow-y-auto">
								{visibleHandles.map(handle => (
									<HandlePromotionRow
										key={handle.id}
										handle={handle}
										onInteracted={id => setInteractedHandles(prev => (prev[id] ? prev : { ...prev, [id]: true }))}
									/>
								))}
							</ul>
						</section>
					)}

					{providerWaits.length > 0 && (
						<section className="rounded-xl border border-border bg-card px-3 py-2" aria-label="供应商排队">
							<h3 className="text-xs font-medium text-foreground">供应商排队中</h3>
							<ul className="mt-1 max-h-32 overflow-y-auto">
								{providerWaits.map(wait => <ProviderWaitRow key={wait.id} wait={wait} />)}
							</ul>
						</section>
					)}

					{error && (
						<div className="rounded-xl border border-border bg-secondary px-3 py-2 text-xs text-foreground" role="alert">
							{error}
						</div>
					)}

					{approvalQuote && (
						<div
							data-slot="approval-quote-preview"
							className="flex w-full min-w-0 items-start gap-2 rounded-2xl border border-[color-mix(in_srgb,var(--status-attention)_35%,var(--border))] bg-secondary/75 px-3.5 py-2 backdrop-blur-xl"
						>
							<div className="flex min-w-0 flex-1 flex-col gap-0.5 text-left">
								<div className="flex flex-wrap items-center gap-1.5 text-[11px] font-medium text-muted-foreground">
									<span>引用待确认审批 · {approvalQuote.sourceLabel}</span>
									<span className="rounded bg-background/70 px-1.5 py-0.5 font-mono text-[10.5px] text-foreground">
										{approvalQuote.approval.tool_name}
									</span>
									{approvalQuote.approval.user_only && (
										<span className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-foreground">
											仅限本人确认
										</span>
									)}
								</div>
								<span className="line-clamp-2 text-xs leading-snug text-foreground/85">
									{approvalQuote.toolSummary}
								</span>
							</div>
							<Button
								type="button"
								variant="ghost"
								size="icon-xs"
								onClick={() => onApprovalQuoteChange?.(null)}
								aria-label="取消引用审批"
							>
								<X />
							</Button>
						</div>
					)}

					{pendingReply && pendingQuote && (
						<div
							data-slot="quote-preview-bar"
							className="flex w-full min-w-0 items-center gap-2 rounded-2xl border border-border/60 bg-secondary/75 px-3.5 py-2 opacity-80 backdrop-blur-xl transition-opacity hover:opacity-95"
						>
							<button
								type="button"
								onClick={() => handleJumpToMessage(pendingReply.message_id)}
								aria-label={`定位原消息：${pendingQuote.rawText}`}
								className="flex min-w-0 flex-1 cursor-pointer flex-col gap-0.5 text-left outline-none"
							>
								<span className="text-[11px] font-medium text-muted-foreground">
									回复 {pendingQuote.author}
								</span>
								<span className="line-clamp-2 text-xs leading-snug text-foreground/85">
									{pendingQuote.displayText}
								</span>
							</button>
							<Button
								type="button"
								variant="ghost"
								size="icon-xs"
								onClick={() => setPendingReply(null)}
								aria-label="关闭引用预览"
							>
								<X />
							</Button>
						</div>
					)}

					<DraftAttachmentStrip
						attachments={draftAttachments}
						onPreviewImage={handlePreviewDraftImage}
						onRetry={retryDraftAttachment}
						onRemove={removeDraftAttachment}
					/>

					{attachmentStatusHint && (
						<div
							data-slot="composer-attachment-hint"
							role="status"
							className={`px-2 text-xs ${attachmentStatusIsError ? "text-destructive" : "text-muted-foreground"}`}
						>
							{attachmentStatusHint}
						</div>
					)}

					<Popover
						open={mentionOpen}
						onOpenChange={nextOpen => {
							if (!nextOpen && activeMention) {
								setDismissedMentionAt(activeMention.atIndex);
							}
						}}
					>
						<PopoverAnchor asChild>
							<div className="w-full min-w-0">
								<form
									ref={composerFormRef}
									data-multiline={isMultiline ? "true" : "false"}
									className={`composer flex min-h-[48px] gap-1.5 ${isMultiline ? "items-end" : "items-center"}`}
									onSubmit={event => {
										event.preventDefault();
										void send();
									}}
								>
									<DropdownMenu>
										<DropdownMenuTrigger asChild>
											<Button
												type="button"
												variant="ghost"
												size="icon-sm"
												aria-label="添加附件"
												className="shrink-0 rounded-full"
											>
												<Icon name="plus" size={16} />
											</Button>
										</DropdownMenuTrigger>
										<DropdownMenuContent side="top" align="start" sideOffset={8} className="w-48 border-border">
											<DropdownMenuItem onSelect={() => imageInputRef.current?.click()}>
												<ImageIcon className="size-4" aria-hidden="true" />
												<span>上传图片</span>
											</DropdownMenuItem>
											<DropdownMenuItem onSelect={() => fileInputRef.current?.click()}>
												<Paperclip className="size-4" aria-hidden="true" />
												<span>上传文件</span>
											</DropdownMenuItem>
										</DropdownMenuContent>
									</DropdownMenu>

									<textarea
										ref={inputRef}
										value={draft}
										aria-label="消息"
										rows={1}
										disabled={sending}
										placeholder="给 Lavender 发消息，输入 @ 提及任务，支持拖放或 Ctrl+V 粘贴…"
										className="min-h-[32px] max-h-[200px] flex-1 resize-none overflow-hidden bg-transparent py-1 text-sm leading-6 text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-60"
										onChange={event => {
											const nextVal = event.currentTarget.value;
											const nextCaret =
												event.currentTarget.selectionStart === event.currentTarget.selectionEnd
													? event.currentTarget.selectionStart
													: null;
											setDraft(nextVal);
											setCaretPos(nextCaret);
											const nextMatch = detectAtMention(nextVal, nextCaret, availableMentionTasks);
											if (!nextMatch || nextMatch.atIndex !== dismissedMentionAt) {
												setDismissedMentionAt(null);
											}
										}}
										onClick={event => syncCaretFromTextarea(event.currentTarget)}
										onSelect={event => syncCaretFromTextarea(event.currentTarget)}
										onKeyUp={event => {
											if (
												event.key === "ArrowLeft" ||
												event.key === "ArrowRight" ||
												event.key === "Home" ||
												event.key === "End"
											) {
												syncCaretFromTextarea(event.currentTarget);
											}
										}}
										onCompositionStart={() => {
											isComposingRef.current = true;
										}}
										onCompositionEnd={event => {
											isComposingRef.current = false;
											syncCaretFromTextarea(event.currentTarget);
										}}
										onPaste={handleTextareaPaste}
										onKeyDown={handleKey}
									/>

									<Button
										type="submit"
										size="icon-sm"
										disabled={!canSend}
										aria-label="发送消息"
										className="shrink-0 rounded-full"
									>
										<ArrowUp />
									</Button>

									<input
										ref={imageInputRef}
										type="file"
										accept="image/*"
										multiple
										className="hidden"
										aria-label="上传图片"
										onChange={handleFileInputChange}
									/>
									<input
										ref={fileInputRef}
										type="file"
										multiple
										className="hidden"
										aria-label="上传文件"
										onChange={handleFileInputChange}
									/>
								</form>
							</div>
						</PopoverAnchor>

						<PopoverContent
							side="top"
							align="start"
							sideOffset={8}
							onOpenAutoFocus={event => event.preventDefault()}
							onCloseAutoFocus={event => event.preventDefault()}
							className="w-72 max-w-[var(--radix-popover-content-available-width,100%)] rounded-xl border border-border bg-popover/95 p-1.5 text-popover-foreground shadow-lg backdrop-blur-xl"
						>
							<div className="flex items-center justify-between px-2 py-1 text-[11px] font-medium text-muted-foreground">
								<span className="flex items-center gap-1">
									<span className="font-mono">@</span>
									<span>提及任务</span>
								</span>
								{activeMention?.query ? (
									<span className="max-w-[140px] truncate text-foreground/75">
										@{activeMention.query}
									</span>
								) : (
									<span>↑↓ 选择 · Enter 插入</span>
								)}
							</div>

							{availableMentionTasks.length === 0 ? (
								<div className="flex flex-col items-center justify-center gap-1 px-3 py-5 text-center text-xs text-muted-foreground">
									<CircleIcon className="size-4 opacity-45" aria-hidden="true" />
									<span>暂无任务</span>
								</div>
							) : filteredMentionTasks.length === 0 ? (
								<div className="flex flex-col items-center justify-center gap-1 px-3 py-5 text-center text-xs text-muted-foreground">
									<CircleIcon className="size-4 opacity-45" aria-hidden="true" />
									<span>没有匹配的任务</span>
								</div>
							) : (
								<div
									role="listbox"
									aria-label="任务列表"
									className="flex max-h-52 flex-col gap-0.5 overflow-y-auto"
								>
									{filteredMentionTasks.map((task, idx) => {
										const isSelected =
											idx === Math.min(activeMentionIndex, filteredMentionTasks.length - 1);
										return (
											<button
												key={task.id}
												ref={el => {
													mentionOptionRefs.current[idx] = el;
												}}
												type="button"
												role="option"
												aria-selected={isSelected}
												onMouseDown={event => event.preventDefault()}
												onMouseEnter={() => setActiveMentionIndex(idx)}
												onClick={() => handleSelectMentionTask(task)}
												className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-sm transition-colors outline-none ${
													isSelected
														? "bg-accent text-accent-foreground"
														: "text-popover-foreground hover:bg-accent/60"
												}`}
											>
												<span className="flex min-w-0 items-center gap-2">
													<CircleIcon
														className="size-2.5 shrink-0 fill-current text-muted-foreground/70"
														aria-hidden="true"
													/>
													<span className="truncate font-medium">{task.title}</span>
												</span>
												<span className="shrink-0 text-[11px] text-muted-foreground">
													{task.meta}
												</span>
											</button>
										);
									})}
								</div>
							)}
						</PopoverContent>
					</Popover>
				</div>
			</div>

			<DragDropOverlay active={isDraggingOver} />

			<ImagePreviewDialog
				gallery={previewGallery}
				onClose={() => setPreviewGallery(null)}
				onSelectIndex={nextIndex =>
					setPreviewGallery(prev => (prev ? { ...prev, index: nextIndex } : null))
				}
			/>
		</div>
	);
}
