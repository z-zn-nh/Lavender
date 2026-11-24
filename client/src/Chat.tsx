import { memo, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { Approval, ChatHandleView, CooldownAction, HandlePromotionButtonState, LavenderEvent, ProviderWait } from "./api";
import { chatWallpaperSrc, errorText, providerWaitLabel, record, text } from "./workspaceModel";
import type { ChatBgPreset } from "./workspaceModel";
import {
	cancelProviderWait,
	chatHandles,
	handlePromotionFeedback,
	postInboxAction,
	postMessage,
	promoteHandle,
	resolveHandlePromotionState,
	workspaceRawUrl,
} from "./api";
import { cooldownCards, cooldownFeedback, cooldownSubmission } from "./taskDetailModel";
import type { CooldownCard, CooldownSubmission } from "./taskDetailModel";
import { activitiesSince } from "./activity";
import type { ActivityItem } from "./activity";
import { LiveActivityCard } from "./activityView";
import { ApprovalBody } from "./Attention";
import { artifactKind, artifactName, parseDiff } from "./panel";
import { Avatar, Icon } from "./ui";
import { Button } from "./components/ui/button";
import { Markdown } from "./markdown";
import SoulEditCard from "./SoulEditCard";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "./components/ui/dropdown-menu";

export interface DraftRequest { key: number; text: string }

const QUICK_PROMPTS = [
	{ label: "梳理今天待办", text: "帮我梳理一下今天可以优先处理的事项" },
	{ label: "整理内容要点", text: "帮我把下面这段内容提炼成关键要点：\n" },
	{ label: "设置每日提醒", text: "每天早上 9:00 提醒我【查看今日安排】" },
] as const;

export const userPill = "chat-user-bubble max-w-[75%] min-w-0 whitespace-pre-wrap break-words [overflow-wrap:anywhere] rounded-[18px] bg-primary px-3.5 py-2 text-sm leading-relaxed text-primary-foreground";

interface Entry {
	id: number;
	text: string;
	user: boolean;
	messageIds: string[];
	artifacts: string[];
	cooldown?: CooldownCard;
}

/** One chat entry: a user message, a Lavender reply or a Task result. */
function buildEntries(events: LavenderEvent[]): Entry[] {
	const cooldowns = cooldownCards(events);
	return events.filter(event => event.conversation_id === "default").flatMap((event): Entry[] => {
		const cooldown = cooldowns.get(event.id);
		if (cooldown) return [{ id: event.id, text: "", user: false, messageIds: [], artifacts: [], cooldown }];
		if (event.kind === "message.received") {
			const message = record(event.payload.message);
			const content = text(message.content);
			const id = text(message.id);
			return content ? [{ id: event.id, text: content, user: true, messageIds: id ? [id] : [], artifacts: [] }] : [];
		}
		if (event.kind === "reply.created") {
			const content = text(event.payload.text);
			const ids = Array.isArray(event.payload.message_ids) ? event.payload.message_ids.map(String) : [];
			return content ? [{ id: event.id, text: content, user: false, messageIds: ids, artifacts: [] }] : [];
		}
		if (event.kind === "result.created") {
			const result = record(event.payload.result);
			const summary = text(result.summary);
			const artifacts = Array.isArray(result.artifacts) ? result.artifacts.map(String).filter(Boolean) : [];
			return summary ? [{ id: event.id, text: summary, user: false, messageIds: [], artifacts }] : [];
		}
		return [];
	});
}

/** Task & conversation approvals surfaced inline in chat, plus replay decisions. */
function chatApprovals(events: LavenderEvent[]): { approvals: Approval[]; decided: Record<string, string> } {
	const approvals = new Map<string, Approval>();
	const decided: Record<string, string> = {};
	for (const event of events) {
		if (event.conversation_id !== "default") continue;
		if ((event.kind === "approvals.created" || event.kind === "approval.reassigned")
			&& typeof event.payload.id === "string") {
			const approval = event.payload as unknown as Approval;
			approvals.set(approval.id, approval);
		}
		if (event.kind === "approval.decided" && typeof event.payload.id === "string") {
			decided[event.payload.id] = text(event.payload.status);
		}
		if (event.kind === "approvals.router_approved" && typeof event.payload.approval_id === "string") {
			decided[event.payload.approval_id] = "router_approved";
		}
	}
	return { approvals: [...approvals.values()], decided };
}

export function ActionApprovalCard({ approval, decision, onDecide }: {
	approval: Approval;
	decision: string | null;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
}) {
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const diff = parseDiff(String(approval.arguments.diff ?? ""));

	async function decide(action: "approve" | "reject") {
		setBusy(true); setError(null);
		try { await onDecide(approval, action); }
		catch (exc) { setError(errorText(exc)); }
		finally { setBusy(false); }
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

	return <div className="mt-2 rounded-[10px] border border-border bg-[var(--surface-subtle)] px-3.5 py-2.5" data-approval-card="action">
		<div className="mb-1.5 flex items-center gap-2">
			<h4 className="text-sm font-medium text-ink">需要你的确认</h4>
			{approval.action_tiers.length > 0 && <span className="text-[11px] text-dim">{approval.action_tiers.join(" · ")}</span>}
		</div>
		<ApprovalBody approval={approval} />
		{diff.length > 0 && <pre aria-label="改动" className="mt-2 max-h-[200px] overflow-auto rounded-md border border-border bg-[var(--surface-code)] py-1.5 font-mono text-[11px] leading-5">
			{diff.map((line, index) => <div key={index} className="whitespace-pre px-2 text-dim">{line.text || " "}</div>)}
		</pre>}
		<div className="mt-2.5 flex flex-wrap items-center gap-1.5">
			<Button size="sm" disabled={busy} className="h-7 rounded-full px-3 text-xs" onClick={() => void decide("approve")}>{busy ? "处理中…" : "同意"}</Button>
			<Button size="sm" variant="ghost" disabled={busy} className="h-7 rounded-full px-3 text-xs font-normal text-dim hover:text-ink" onClick={() => void decide("reject")}>拒绝</Button>
		</div>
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
	return <section data-adapter-cooldown className="min-w-0 rounded-lg border border-border bg-secondary px-3 py-2.5">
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
		return <button onClick={() => onOpen(path)} aria-label={`查看图片 ${name}`}
			className="block max-w-[260px] overflow-hidden rounded-[10px] border border-border bg-[var(--surface-media)] transition-opacity hover:opacity-90">
			<img src={workspaceRawUrl(path)} alt={name} className="max-h-[180px] w-full object-cover" />
		</button>;
	}
	return <button onClick={() => onOpen(path)}
		className="flex max-w-full items-center gap-1.5 rounded-full border border-border bg-foreground/[0.04] px-2.5 py-1 text-xs text-dim transition-colors hover:bg-foreground/[0.08] hover:text-ink">
		<Icon name="file" size={12} className="shrink-0" /><span className="truncate">{name}</span>
	</button>;
}

/**
 * The message log rows, isolated behind `memo`. A streaming command re-renders
 * `Chat` on every activity frame (dozens a second), and without this the whole
 * history — every markdown bubble, every attachment — was reconciled each time.
 */
const MessageList = memo(function MessageList({ entries, approvalByEntry, leftovers, decided, decisions, onDecide, onOpenArtifact, optimistic }: {
	entries: Entry[];
	approvalByEntry: Map<number, Approval[]>;
	leftovers: Approval[];
	decided: Record<string, string>;
	decisions: Record<string, string>;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onOpenArtifact: (path: string) => void;
	optimistic: { text: string; after: number } | null;
}) {
	const decisionFor = (approval: Approval): string | null =>
		decisions[approval.id] ?? decided[approval.id] ?? null;

	function renderApproval(approval: Approval) {
		if (approval.tool_name === "propose_soul_edit" && (approval.task_id ?? null) === null) {
			return <SoulEditCard key={approval.id} approval={approval} decision={decisionFor(approval)} onDecide={onDecide} />;
		}
		return <ActionApprovalCard key={approval.id} approval={approval} decision={decisionFor(approval)} onDecide={onDecide} />;
	}

	return <>
		{entries.map(entry => {
			const cards = approvalByEntry.get(entry.id) ?? [];
			return <div key={entry.id}
				className={`appear flex min-w-0 max-w-full gap-2.5 ${entry.user ? "justify-end" : "justify-start"}`}>
				{!entry.user && <span className="mt-0.5 shrink-0"><Avatar state="idle" size={24} /></span>}
				{entry.user
					? <div className={userPill}>{entry.text}</div>
					: <div className="chat-reply-card min-w-0 flex-1 py-0.5 transition-[background-color,border-color,padding] duration-200">
						{entry.cooldown ? <AdapterCooldownCard card={entry.cooldown} /> : <Markdown text={entry.text} />}
						{entry.artifacts.length > 0 && <div className="mt-2 flex flex-wrap gap-1.5">
							{entry.artifacts.map(path => <AttachmentPill key={path} path={path} onOpen={onOpenArtifact} />)}
						</div>}
						{cards.map(renderApproval)}
					</div>}
			</div>;
		})}
		{leftovers.map(approval => <div key={approval.id} className="appear flex gap-2.5 justify-start">
			<span className="mt-0.5 shrink-0"><Avatar state="idle" size={24} /></span>
			<div className="min-w-0 flex-1">{renderApproval(approval)}</div>
		</div>)}
		{optimistic && !entries.some(entry => entry.user && entry.text === optimistic.text && entry.id > optimistic.after)
			&& <div className="appear flex justify-end"><div className={`${userPill} bg-primary/70`}>{optimistic.text}</div></div>}
	</>;
});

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
		<Button type="button" variant="ghost" size="sm" className="h-7 shrink-0 px-2 text-xs"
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
		<Button type="button" variant="ghost" size="sm" className="h-7 shrink-0 px-2 text-xs"
			disabled={feedback.disabled}
			aria-label={`转入后台任务：${handle.label}`}
			onClick={() => void promote()}>{feedback.buttonLabel}</Button>
		{effectiveState === "error" && feedback.statusText && (
			<span role="alert" className="w-full">{feedback.statusText}</span>
		)}
	</li>;
}

export default function Chat({
	events,
	activities,
	providerWaits,
	thinking,
	draftRequest,
	decisions,
	chatBg = "clear",
	wallpaperSrc = chatWallpaperSrc("lavender"),
	onDecide,
	onOpenArtifact,
	onSending,
	onEvent,
	onDraftConsumed,
}: {
	events: LavenderEvent[];
	activities: ActivityItem[];
	providerWaits: ProviderWait[];
	thinking: boolean;
	draftRequest: DraftRequest | null;
	decisions: Record<string, string>;
	chatBg?: ChatBgPreset;
	wallpaperSrc?: string;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onOpenArtifact: (path: string) => void;
	onSending: (sending: boolean) => void;
	onEvent: (event: LavenderEvent) => void;
	onDraftConsumed?: () => void;
}) {
	const entries = useMemo(() => buildEntries(events), [events]);
	const chatApprovalState = useMemo(() => chatApprovals(events), [events]);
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
			if (entry.user) continue;
			for (const approval of chatApprovalState.approvals) {
				if (assigned.has(approval.id)) continue;
				if (approval.message_ids.some(id => entry.messageIds.includes(id))) {
					assigned.add(approval.id);
					byEntry.set(entry.id, [...(byEntry.get(entry.id) ?? []), approval]);
				}
			}
		}
		return {
			approvalByEntry: byEntry,
			leftovers: chatApprovalState.approvals.filter(approval => !assigned.has(approval.id)),
		};
	}, [entries, chatApprovalState]);

	const [draft, setDraft] = useState("");
	const [sending, setSending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [optimistic, setOptimistic] = useState<{ text: string; after: number } | null>(null);
	const logRef = useRef<HTMLDivElement>(null);
	const inputRef = useRef<HTMLTextAreaElement>(null);
	const nearBottom = useRef(true);
	const sendLock = useRef(false);
	const appliedDraftKey = useRef<number | null>(null);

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
		const template = draftRequest.text;
		applyDraftTemplate(template);
		onDraftConsumed?.();
	}, [draftRequest, onDraftConsumed]);

	useEffect(() => {
		const log = logRef.current;
		if (log && nearBottom.current) log.scrollTop = log.scrollHeight;
	}, [entries.length, thinking, optimistic, leftovers.length, activities]);

	useEffect(() => {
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
	}, [draft]);

	async function send() {
		const content = draft.trim();
		if (!content || sendLock.current) return;
		sendLock.current = true;
		setSending(true); onSending(true); setError(null);
		setOptimistic({ text: content, after: events[events.length - 1]?.id ?? 0 });
		setDraft(""); nearBottom.current = true;
		try {
			const response = await postMessage(content);
			onEvent({ id: response.event_id, conversation_id: "default", kind: "message.received",
				payload: { message: response.message }, trust: "user_typed", created_at: response.message.created_at });
		} catch (exc) {
			setError(`发送失败：${errorText(exc)}`); setDraft(content);
		} finally {
			setOptimistic(null); setSending(false); onSending(false); sendLock.current = false;
			requestAnimationFrame(() => inputRef.current?.focus());
		}
	}

	function handleKey(event: KeyboardEvent<HTMLTextAreaElement>) {
		if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
			event.preventDefault(); void send();
		}
	}

	const latestUserAt = events.reduce((latest, event) =>
		event.conversation_id === "default" && event.kind === "message.received"
			? Math.max(latest, Date.parse(event.created_at)) : latest, 0);
	const turnBoundary = events.reduce((latest, event) =>
		event.conversation_id === "default" && event.kind === "reply.created"
			&& Date.parse(event.created_at) <= latestUserAt
			? Math.max(latest, Date.parse(event.created_at)) : latest, 0);
	const currentTurnActivities = activitiesSince(activities, turnBoundary);
	const busy = thinking || sending;
	const canSend = !sending && draft.trim() !== "";
	const scenic = chatBg !== "none";

	return <div className="relative z-0 min-w-0 flex min-h-0 flex-1 flex-col">
		<div className="chat-log min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden"
			ref={logRef} role="log" aria-label="与 Lavender 的连续对话" aria-live="polite"
			onScroll={() => { const log = logRef.current; if (log) nearBottom.current = log.scrollHeight - log.scrollTop - log.clientHeight < 100; }}>
			<div className="chat-column flex min-h-full flex-col pt-[var(--chat-content-top)]">
				{entries.length === 0 && !optimistic && !busy
					? <div className="flex flex-1 flex-col items-center justify-center pb-12 text-center">
						<div className={`flex w-full max-w-[440px] flex-col items-center ${scenic ? "rounded-2xl border border-foreground/[0.12] bg-background/52 px-6 py-6 backdrop-blur-md shadow-[var(--popover-shadow)]" : ""}`}>
							{!scenic && <div className="relative mb-5 h-[148px] w-full max-w-[360px] overflow-hidden rounded-2xl border border-border bg-[var(--surface-media)] shadow-[var(--popover-shadow)]">
								<img src={wallpaperSrc} alt="Lavender 暮色插画" className="h-full w-full object-cover object-center" />
								<div aria-hidden="true" className="pointer-events-none absolute inset-0 bg-gradient-to-t from-background/70 via-transparent to-transparent" />
							</div>}
							<span className="text-[11px] font-medium tracking-[0.06em] text-dim/90">留一点空间，给想做的事</span>
							<h1 className="mt-2.5 text-[22px] font-medium tracking-[-0.02em] text-ink">今天，想一起做点什么？</h1>
							<p className="mt-2 text-sm leading-relaxed text-dim">一个问题，或一件想交给我的事。<br />从这里开始就好。</p>
							<div className="mt-5 flex flex-wrap items-center justify-center gap-2">
								{QUICK_PROMPTS.map(item => <button key={item.label} type="button"
									onClick={() => applyDraftTemplate(item.text)}
									className="rounded-full border border-foreground/[0.12] bg-foreground/[0.04] px-3 py-1.5 text-xs text-ink/85 transition-colors duration-150 hover:border-ring/40 hover:bg-foreground/[0.08] hover:text-ink">
									{item.label}
								</button>)}
							</div>
						</div>
					</div>
					: <div className="mt-auto flex flex-col gap-5 pb-6">
						<MessageList entries={entries} approvalByEntry={approvalByEntry} leftovers={leftovers}
							decided={chatApprovalState.decided} decisions={decisions} onDecide={onDecide}
							onOpenArtifact={onOpenArtifact} optimistic={optimistic} />
						<LiveActivityCard items={currentTurnActivities} thinking={busy} onOpenArtifact={onOpenArtifact} />
					</div>}
			</div>
		</div>

		<div className="shrink-0 min-w-0 pb-5 pt-2">
			<div className="chat-column">
				{visibleHandles.length > 0 && <section className="mb-2 rounded-md border border-border bg-background px-3 py-2"
					aria-label="轻后台操作">
					<h3 className="text-xs font-medium text-ink">正在执行的轻后台操作</h3>
					<ul className="mt-1 max-h-32 overflow-y-auto">
						{visibleHandles.map(handle => (
							<HandlePromotionRow
								key={handle.id}
								handle={handle}
								onInteracted={id => setInteractedHandles(prev => (prev[id] ? prev : { ...prev, [id]: true }))}
							/>
						))}
					</ul>
				</section>}
				{providerWaits.length > 0 && <section className="mb-2 rounded-md border border-border bg-background px-3 py-2"
					aria-label="供应商排队">
					<h3 className="text-xs font-medium text-ink">供应商排队中</h3>
					<ul className="mt-1 max-h-32 overflow-y-auto">
						{providerWaits.map(wait => <ProviderWaitRow key={wait.id} wait={wait} />)}
					</ul>
				</section>}
				{error && <div className="mb-2 rounded-md border border-border bg-foreground/[0.04] px-3 py-2 text-xs text-ink" role="alert">{error}</div>}
				{/* TASK-31: single-line full-radius pill composer without execution mode
				    and without button hover tooltips. */}
				<form className="composer flex min-h-[46px] items-end gap-1.5"
					onSubmit={event => { event.preventDefault(); void send(); }}>
					<DropdownMenu>
						<DropdownMenuTrigger asChild>
							<button type="button" aria-label="更多操作"
								className="flex size-8 shrink-0 items-center justify-center rounded-full text-dim transition-colors duration-150 hover:bg-foreground/[0.07] hover:text-ink">
								<Icon name="plus" size={16} />
							</button>
						</DropdownMenuTrigger>
						<DropdownMenuContent side="top" align="start" sideOffset={8} className="w-48 border-border">
							<DropdownMenuItem disabled>
								<Icon name="clip" size={14} />
								<span>添加附件（即将开放）</span>
							</DropdownMenuItem>
						</DropdownMenuContent>
					</DropdownMenu>
					<textarea ref={inputRef} value={draft} aria-label="消息" rows={1} disabled={sending}
						placeholder="和 Lavender 说说…"
						className="min-h-[32px] max-h-[200px] flex-1 resize-none overflow-hidden bg-transparent py-1 text-sm leading-6 text-ink outline-none placeholder:text-dim disabled:opacity-60"
						onChange={event => setDraft(event.currentTarget.value)} onKeyDown={handleKey} />
					<button type="submit" disabled={!canSend} aria-label="发送消息"
						className={`flex size-8 shrink-0 items-center justify-center rounded-full transition-all duration-200 ease-out ${canSend ? "scale-100 bg-primary text-primary-foreground hover:bg-primary/85" : "scale-95 bg-foreground/[0.07] text-dim opacity-70"}`}>
						<Icon name="send" size={15} />
					</button>
				</form>
			</div>
		</div>
	</div>;
}
