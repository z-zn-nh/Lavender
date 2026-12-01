import { useEffect, useMemo, useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import type { Approval, InboxDetail, LavenderEvent, TaskView, WorkspaceFile } from "./api";
import { getWorkspaceFile, workspaceRawUrl } from "./api";
import type { AttentionCard } from "./workspaceModel";
import { elapsedText, errorText, record, taskStatusLabels, text } from "./workspaceModel";
import { ApprovalBody } from "./Attention";
import { artifactExt, artifactKind, artifactName, cardKindLabel, parseDiff } from "./panel";
import type { DiffLine } from "./panel";
import { Markdown } from "./markdown";
import { Icon } from "./ui";
import { desktop } from "./WindowControls";
import { Button } from "./components/ui/button";

function diffClass(line: DiffLine): string {
	switch (line.type) {
		case "add": return "bg-[var(--diff-add-bg)] text-[var(--diff-add-fg)]";
		case "del": return "bg-[var(--diff-del-bg)] text-[var(--diff-del-fg)]";
		case "hunk": return "text-bot/80";
		default: return "text-dim";
	}
}

function DiffBlock({ diff }: { diff: DiffLine[] }) {
	if (diff.length === 0) return null;
	return <pre aria-label="改动" className="mt-2 max-h-[240px] overflow-auto rounded-md border border-border bg-[var(--surface-code)] py-1.5 font-mono text-[11px] leading-5">
		{diff.map((line, index) => <div key={index} className={`whitespace-pre px-2 ${diffClass(line)}`}>{line.text || " "}</div>)}
	</pre>;
}

function ArtifactPills({ paths, onOpenArtifact }: { paths: string[]; onOpenArtifact: (path: string) => void }) {
	if (paths.length === 0) return null;
	return <div className="mt-2 flex flex-wrap gap-1.5">
		{paths.map(path => <button key={path} onClick={() => onOpenArtifact(path)}
			className="flex max-w-full items-center gap-1.5 rounded-full border border-border bg-[var(--surface-subtle)] px-2.5 py-1 text-[11px] text-dim transition-colors hover:border-foreground/20 hover:text-ink">
			<Icon name="file" size={12} /><span className="truncate">{artifactName(path)}</span>
		</button>)}
	</div>;
}

function ApprovalDecision({ approval, onDecide }: {
	approval: Approval;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
}) {
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	async function decide(action: "approve" | "reject") {
		setBusy(true); setError(null);
		try { await onDecide(approval, action); }
		catch (exc) { setError(errorText(exc)); }
		finally { setBusy(false); }
	}
	return <>
		<Button size="sm" disabled={busy} className="h-8 rounded-full px-3.5 text-xs" onClick={() => void decide("approve")}>{busy ? "…" : "同意"}</Button>
		<Button size="sm" variant="ghost" disabled={busy} className="h-8 rounded-full px-3 text-xs font-normal text-dim hover:text-ink" onClick={() => void decide("reject")}>拒绝</Button>
		{error && <span role="alert" className="w-full text-[11px] text-ink">{error}</span>}
	</>;
}

/** Detail view for a task/approval card inside the right panel. */
function MailDetail({ card, onDecide, onConnect, onOpenArtifact }: {
	card: AttentionCard;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onConnect: () => void;
	onOpenArtifact: (path: string) => void;
}) {
	const isApproval = card.kind === "approval" && Boolean(card.approval);
	const diff = isApproval ? parseDiff(String(card.approval?.arguments.diff ?? "")) : [];
	return <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4 pt-2">
		<span className="text-[11px] text-dim">{cardKindLabel(card.kind)} · {new Date(card.createdAt).toLocaleString("zh-CN")}</span>
		<h3 className="mt-1 break-words text-sm font-medium leading-snug text-ink">{card.title}</h3>
		<p className="mt-2 whitespace-pre-wrap break-words text-sm leading-relaxed text-dim">{card.body || "这条内容没有更多说明。"}</p>
		{isApproval && card.approval && <div className="mt-3 border-t border-border pt-3"><ApprovalBody approval={card.approval} /></div>}
		<DiffBlock diff={diff} />
		<ArtifactPills paths={card.artifacts ?? []} onOpenArtifact={onOpenArtifact} />
		<div className="mt-3 flex flex-wrap items-center gap-1.5">
			{card.kind === "connection" && <Button size="sm" className="h-8 rounded-full px-3.5 text-xs" onClick={onConnect}>去连接</Button>}
			{isApproval && card.approval && <ApprovalDecision approval={card.approval} onDecide={onDecide} />}
		</div>
	</div>;
}
type ThreadContextContent = { kind: "thread"; name: string; status: string };

export const THREAD_CONTEXT_DRAWER_QUERY = "(max-width: 900px)";

export function ThreadContextPanel({ content, drawer, headerRightReserve, onClose, onRestoreFocus }: {
	content: ThreadContextContent;
	drawer: boolean;
	headerRightReserve: number;
	onClose: () => void;
	onRestoreFocus: () => void;
}) {
	const closeRef = useRef<HTMLButtonElement>(null);
	const status = content.status === "waiting_user" ? "待确认"
		: content.status === "idle" ? "空闲"
		: Object.prototype.hasOwnProperty.call(taskStatusLabels, content.status) ? taskStatusLabels[content.status] : "状态未知";
	const panel = <Dialog.Content
		className={`right-panel-enter flex min-h-0 min-w-0 flex-col border-l border-border bg-background ${drawer ? "thread-context-drawer" : ""}`}
		aria-describedby={undefined}
		onOpenAutoFocus={event => { event.preventDefault(); closeRef.current?.focus({ preventScroll: true }); }}
		onCloseAutoFocus={event => { event.preventDefault(); onRestoreFocus(); }}
		onInteractOutside={event => { if (!drawer) event.preventDefault(); }}>
		<header className="mt-2 flex h-8 shrink-0 items-center gap-1.5 pl-3" style={{ paddingRight: drawer ? 12 : headerRightReserve }}>
			<Dialog.Title className="min-w-0 flex-1 truncate px-1 text-sm font-medium text-ink">线程状态</Dialog.Title>
			<Dialog.Close ref={closeRef} type="button" aria-label="关闭线程状态"
				className="flex size-8 shrink-0 items-center justify-center rounded-md text-dim transition-colors hover:bg-foreground/[0.07] hover:text-ink">
				<Icon name="close" size={15} />
			</Dialog.Close>
		</header>
		<div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4 pt-2">
			<section className="rounded-[12px] border border-border bg-card/95 p-3">
				<h3 className="break-words text-sm font-medium leading-snug text-ink">{content.name}</h3>
				<div className="mt-3 flex items-center justify-between gap-2 text-xs">
					<span className="text-dim">状态</span><span role="status" className="text-ink">{status}</span>
				</div>
			</section>
		</div>
	</Dialog.Content>;
	return <Dialog.Root open modal={drawer} onOpenChange={open => { if (!open) onClose(); }}>
		{drawer ? <Dialog.Portal><Dialog.Overlay className="thread-context-scrim" />{panel}</Dialog.Portal> : panel}
	</Dialog.Root>;
}


type ExistingPanelContent =
	| { kind: "task"; taskId: string }
	| { kind: "document"; path: string }
	| { kind: "mail"; card: AttentionCard }
	| { kind: "browser" };

export type PanelContent = ExistingPanelContent | ThreadContextContent;

const runStepLabels: Record<string, string> = {
	pending: "等待中", running: "进行中", delivered: "已完成",
	stuck: "卡住", failed: "失败", cancelled: "已停止",
};

/** Step dot per base.css `.c` / `.c.d` / `.spin` — static, no infinite animation. */
function StepDot({ state }: { state: "done" | "cur" | "todo" }) {
	if (state === "done") return <span className="size-3.5 shrink-0 rounded-full border-[1.5px] border-success bg-success" aria-hidden="true" />;
	if (state === "cur") return <span className="size-3 shrink-0 rounded-full border-2 border-foreground/20 border-t-bot" aria-hidden="true" />;
	return <span className="size-3.5 shrink-0 rounded-full border-[1.5px] border-foreground/25" aria-hidden="true" />;
}

function collectTaskSteps(taskId: string, detail: InboxDetail | null | undefined, task: TaskView | null | undefined, liveEvents: LavenderEvent[]): { label: string; state: "done" | "cur" | "todo" }[] {
	const steps: { label: string; state: "done" | "cur" | "todo" }[] = [];
	const latestBrief = detail?.briefs?.length
		? detail.briefs[detail.briefs.length - 1]
		: task?.brief;
	const rawSteps = latestBrief ? record(latestBrief.context).steps : undefined;
	if (Array.isArray(rawSteps)) {
		for (const entry of rawSteps) {
			if (typeof entry === "string" && entry.trim()) {
				steps.push({ label: entry.trim(), state: "todo" });
			} else {
				const obj = record(entry);
				const label = text(obj.goal) || text(obj.title) || text(obj.role) || text(obj.name);
				if (!label) continue;
				const s = text(obj.status);
				const state = s === "done" || s === "delivered" || s === "completed" ? "done"
					: s === "running" || s === "in_progress" ? "cur" : "todo";
				steps.push({ label, state });
			}
		}
	}
	if (steps.length > 0) return steps;

	const seen = new Set<string>();
	const allEvents = [...(detail?.events ?? []), ...liveEvents].sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id);
	const messages: string[] = [];
	for (const ev of allEvents) {
		if (ev.payload.task_id !== taskId) continue;
		if (ev.kind === "worker.progress" || ev.kind === "coordinator.note") {
			const msg = text(ev.payload.message) || text(ev.payload.text) || text(ev.payload.note) || text(ev.payload.summary);
			if (msg && !seen.has(msg)) {
				seen.add(msg);
				messages.push(msg);
			}
		}
	}
	const taskStatus = detail?.task?.status ?? task?.task.status;
	return messages.slice(-6).map((label, idx) => ({
		label,
		state: idx === messages.slice(-6).length - 1 && taskStatus === "running" ? "cur" : "done",
	}));
}

function collectPendingApprovals(taskId: string, detail: InboxDetail | null | undefined, liveEvents: LavenderEvent[], decisions: Record<string, string>): Approval[] {
	const byId = new Map<string, Approval>();
	const decided = new Set<string>(Object.keys(decisions));
	for (const app of detail?.approvals ?? []) {
		byId.set(app.id, { ...app, task_id: taskId });
	}
	for (const ev of [...(detail?.events ?? []), ...liveEvents]) {
		const evTaskId = text(ev.payload.task_id) || text(record(ev.payload.approval).task_id);
		if (evTaskId !== taskId) continue;
		if (ev.kind === "approvals.created" || ev.kind === "approval.reassigned") {
			const raw = typeof ev.payload.id === "string" ? ev.payload : record(ev.payload.approval);
			if (typeof raw.id === "string" && typeof raw.tool_name === "string") {
				byId.set(raw.id, { ...(raw as unknown as Approval), task_id: taskId });
			}
		}
		if (ev.kind === "approval.decided" && typeof ev.payload.id === "string") {
			decided.add(ev.payload.id);
		}
	}
	return [...byId.values()].filter(app => app.status === "pending" && !decided.has(app.id));
}

/**
 * Single-Task progress panel (TASK-36 / UI card polish): shown exclusively on
 * the Task detail route as clean, lightweight status/step/approval cards.
 */
function TaskProgressPanel({ taskId, task, detail, liveEvents, decisions, onDecide }: {
	taskId: string;
	task?: TaskView | null;
	detail?: InboxDetail | null;
	liveEvents: LavenderEvent[];
	decisions: Record<string, string>;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
}) {
	const currentTask = detail?.task ?? (task?.task.id === taskId ? task.task : null);
	if (!currentTask) return <p className="pt-6 text-center text-xs text-dim">正在加载当前 Task 进度…</p>;

	const rawRuns = detail?.runs?.length ? detail.runs : (task?.task.id === taskId ? task.runs : []);
	const runsAsc = [...rawRuns].sort((a, b) => a.created_at.localeCompare(b.created_at));
	const doneRuns = runsAsc.filter(run => run.status === "delivered").length;
	const steps = collectTaskSteps(taskId, detail, task, liveEvents);
	const recentSteps = steps.slice(-4);
	const doneSteps = steps.filter(step => step.state === "done").length;
	const curSteps = steps.filter(step => step.state === "cur").length;
	const latestRun = runsAsc[runsAsc.length - 1] ?? null;
	const percent = currentTask.status === "completed" ? 100
		: steps.length > 0
			? Math.min(96, Math.max(currentTask.status === "running" ? 12 : 0, Math.round(((doneSteps + curSteps * 0.5) / steps.length) * 100)))
			: runsAsc.length > 0
				? Math.max(latestRun?.status === "running" ? 18 : 0, Math.round((doneRuns / runsAsc.length) * 100))
				: 0;
	const statusText = taskStatusLabels[currentTask.status] ?? currentTask.status;
	const statusDot = currentTask.status === "completed" ? "done"
		: currentTask.status === "running" ? "cur" : "todo";
	const runSummary = latestRun
		? `第 ${runsAsc.length} 次 · ${runStepLabels[latestRun.status] ?? latestRun.status}`
		: "尚未启动";
	const pendingApprovals = collectPendingApprovals(taskId, detail, liveEvents, decisions);

	return <div className="pointer-events-auto flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto pt-0.5" data-task-progress={currentTask.id}>
		<article aria-label="运行记录" className="rounded-[12px] border border-border bg-card/95 p-3 shadow-[var(--popover-shadow)] backdrop-blur-md">
			<div className="flex items-center justify-between gap-2">
				<span className="flex min-w-0 items-center gap-2 text-xs font-medium text-ink">
					<StepDot state={statusDot} />
					<span className="truncate">{statusText}</span>
				</span>
				<span className="shrink-0 text-[11px] text-dim">{elapsedText(currentTask.created_at)}</span>
			</div>
			<div className="mt-2.5 h-1.5 rounded-full bg-foreground/[0.08]" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
				<div className="h-full rounded-full bg-gradient-to-r from-lav to-bot transition-[width] duration-300" style={{ width: `${percent}%` }} />
			</div>
			<div className="mt-2 flex items-center justify-between gap-2 text-[11.5px] text-dim">
				<span className="truncate">{runSummary}</span>
				{latestRun && latestRun.retry_count > 0 && <span className="shrink-0">重试 {latestRun.retry_count}</span>}
			</div>
		</article>

		{recentSteps.length > 0 && <article aria-label="步骤" className="rounded-[12px] border border-border bg-card/95 p-3 shadow-[var(--popover-shadow)] backdrop-blur-md">
			<h3 className="mb-2 text-[11px] font-medium text-dim">关键步骤</h3>
			<div className="flex flex-col gap-2">
				{recentSteps.map((step, index) => <div key={`${step.label}:${index}`} className={`flex items-start gap-2 text-xs ${step.state === "cur" ? "text-ink" : "text-dim"}`}>
					<span className="pt-0.5"><StepDot state={step.state} /></span>
					<span className="min-w-0 line-clamp-2 leading-snug">{step.label}</span>
				</div>)}
			</div>
		</article>}

		{pendingApprovals.length > 0 && <article aria-label="待审批" className="rounded-[12px] border border-border bg-card/95 p-3 shadow-[var(--popover-shadow)] backdrop-blur-md">
			<h3 className="mb-2 text-[11px] font-medium text-warning">待审批（{pendingApprovals.length}）</h3>
			<div className="flex flex-col gap-2.5">
				{pendingApprovals.map(approval => <div key={approval.id} className="rounded-[8px] border border-border bg-[var(--surface-subtle)] px-2.5 py-2">
					<ApprovalBody approval={approval} />
					<div className="mt-2 flex flex-wrap items-center gap-1.5">
						<ApprovalDecision approval={approval} onDecide={onDecide} />
					</div>
				</div>)}
			</div>
		</article>}
	</div>;
}

/**
 * Reserved place for the browser plugin (TASK-23 fix-3). The event entry point
 * is wired in App (`browser.opened` / `browser.closed`), so once the plugin
 * starts emitting, the live view mounts here without another layout change.
 */
function BrowserPanel() {
	return <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 px-6 text-center text-dim">
		<Icon name="globe" size={26} />
		<p className="text-xs text-dim">浏览器画面会显示在这里</p>
		<span className="text-[11px] leading-relaxed text-dim/80">浏览器插件还没接入，这里先留好位置和事件入口。</span>
	</div>;
}

function DocumentPanel({ path }: { path: string }) {
	const [file, setFile] = useState<WorkspaceFile | null>(null);
	const [error, setError] = useState<string | null>(null);
	const kind = useMemo(() => artifactKind(path), [path]);

	useEffect(() => {
		if (kind === "image" || kind === "pdf") { setFile(null); setError(null); return; }
		let cancelled = false;
		setFile(null); setError(null);
		getWorkspaceFile(path).then(value => { if (!cancelled) setFile(value); },
			exc => { if (!cancelled) setError(errorText(exc)); });
		return () => { cancelled = true; };
	}, [path, kind]);

	if (kind === "image") {
		return <div className="min-h-0 flex-1 overflow-auto bg-[var(--surface-media)] p-4">
			<img src={workspaceRawUrl(path)} alt={artifactName(path)} className="mx-auto max-w-full rounded-md" />
		</div>;
	}
	if (kind === "pdf") {
		return <iframe title={artifactName(path)} src={workspaceRawUrl(path)} className="min-h-0 w-full flex-1 bg-[var(--surface-media)]" />;
	}
	if (error) {
		return <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4">
			<p className="pt-4 text-xs text-ink" role="alert">{error}</p>
		</div>;
	}
	if (!file) return <p className="pt-6 text-center text-xs text-dim">正在打开…</p>;
	return <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4 pt-2">
		{kind === "markdown"
			? <Markdown text={file.content} />
			: <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-6 text-ink/90">{file.content}</pre>}
		{file.truncated && <p className="pt-3 text-[11px] text-dim">内容较长，仅显示前一部分。</p>}
	</div>;
}

function PanelTitle({ content }: { content: ExistingPanelContent }) {
	if (content.kind === "task") return <div className="flex min-w-0 flex-1 items-center gap-1.5">
		<Icon name="clock" size={14} className="shrink-0 text-dim" />
		<h2 className="truncate text-[13px] font-medium text-ink">任务进度</h2>
	</div>;
	if (content.kind === "browser") return <><Icon name="globe" size={14} className="shrink-0 text-dim" /><h2 className="min-w-0 flex-1 truncate text-sm font-medium text-ink">浏览器</h2></>;
	const title = content.kind === "document" ? artifactName(content.path) : content.card.title;
	const ext = content.kind === "document" ? artifactExt(content.path) : "";
	return <>
		{ext && <span className="grid h-6 w-5 shrink-0 place-items-center rounded-[5px] bg-lav/15 text-[8px] font-bold uppercase text-bot" aria-hidden="true">{ext}</span>}
		<h2 className="min-w-0 flex-1 truncate px-1 text-sm font-medium text-ink">{title}</h2>
	</>;
}

/**
 * Contextual right panel (TASK-36): mounted for single-Task progress ONLY on
 * the Task detail route, or for an open document, mail card, or browser view.
 * Multi-task lists are never rendered here.
 */
export default function RightPanel({ content, task, detail, liveEvents = [], decisions = {}, headerRightReserve, onDecide, onConnect, onOpenArtifact, maximized, onToggleMaximize, onClose }: {
	content: ExistingPanelContent;
	task?: TaskView | null;
	detail?: InboxDetail | null;
	liveEvents?: LavenderEvent[];
	decisions?: Record<string, string>;
	headerRightReserve?: number;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onConnect: () => void;
	onOpenArtifact: (path: string) => void;
	maximized: boolean;
	onToggleMaximize: () => void;
	onClose: () => void;
}) {
	const isTask = content.kind === "task";
	const title = isTask ? "任务进度" : content.kind === "browser" ? "浏览器"
		: content.kind === "document" ? artifactName(content.path) : content.card.title;
	const closable = !isTask;
	const paddingRight = headerRightReserve ?? (desktop ? 140 : 12);
	return <aside data-floating-task={isTask || undefined}
		className={`right-panel-enter flex min-h-0 min-w-0 flex-col ${!isTask ? "border-l border-border bg-background/95" : ""}`}
		aria-label={title}>
		{!isTask && <header className="mt-2 flex h-8 shrink-0 items-center gap-1.5 pl-3" style={{ paddingRight }} data-tauri-drag-region={desktop || undefined}>
			<PanelTitle content={content} />
			{content.kind === "document" && <button type="button" aria-label={maximized ? "还原面板" : "放大幅度"} aria-pressed={maximized} onClick={onToggleMaximize}
				className="flex size-8 shrink-0 items-center justify-center rounded-md text-dim transition-colors hover:bg-foreground/[0.07] hover:text-ink">
				<Icon name={maximized ? "minimize" : "maximize"} size={14} />
			</button>}
			{closable && <button type="button" aria-label="关闭面板" onClick={onClose}
				className="flex size-8 shrink-0 items-center justify-center rounded-md text-dim transition-colors hover:bg-foreground/[0.07] hover:text-ink">
				<Icon name="close" size={15} />
			</button>}
		</header>}
		{content.kind === "task"
			? <TaskProgressPanel taskId={content.taskId} task={task} detail={detail} liveEvents={liveEvents} decisions={decisions} onDecide={onDecide} />
			: content.kind === "document"
				? <DocumentPanel path={content.path} />
				: content.kind === "browser"
					? <BrowserPanel />
					: <MailDetail card={content.card} onDecide={onDecide} onConnect={onConnect} onOpenArtifact={onOpenArtifact} />}
	</aside>;
}
