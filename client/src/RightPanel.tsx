import { useEffect, useMemo, useState } from "react";
import { Check, Circle, Clock, FileText, Globe, Maximize2, Minimize2, X } from "lucide-react";
import type { Approval, InboxDetail, LavenderEvent, TaskView, WorkspaceFile } from "./api";
import { getWorkspaceFile, workspaceRawUrl } from "./api";
import type { AttentionCard } from "./workspaceModel";
import { elapsedText, errorText, record, taskStatusLabels, text } from "./workspaceModel";
import { ApprovalBody } from "./Attention";
import { artifactExt, artifactKind, artifactName, cardKindLabel, parseDiff } from "./panel";
import type { DiffLine } from "./panel";
import { StreamdownMarkdown } from "./components/StreamdownMarkdown";
import { Printed } from "@/components/printed";
import { Pulse } from "@/components/pulse";
import { desktop } from "./WindowControls";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { Progress } from "@/components/ui/progress";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import {
	CodeBlock,
	CodeBlockActions,
	CodeBlockContent,
	CodeBlockCopyButton,
	CodeBlockLine,
} from "@/components/ai-elements/code-block";

export function DiffBlock({ diff }: { diff: DiffLine[] }) {
	if (diff.length === 0) return null;
	const rawCopy = diff.map(line => line.text).join("\n");
	return (
		<CodeBlock size="sm" aria-label="改动" className="mt-2">
			<CodeBlockActions>
				<CodeBlockCopyButton value={rawCopy} />
			</CodeBlockActions>
			<CodeBlockContent wrap className="max-h-60 select-text">
				{diff.map((line, index) => {
					const displayText =
						(line.type === "add" && line.text.startsWith("+")) ||
						(line.type === "del" && line.text.startsWith("-")) ||
						(line.type === "context" && line.text.startsWith(" "))
							? line.text.slice(1)
							: line.text;
					return (
						<CodeBlockLine
							key={index}
							variant={
								line.type === "add"
									? "added"
									: line.type === "del"
										? "removed"
										: line.type === "hunk"
											? "highlighted"
											: "default"
							}
						>
							{displayText}
						</CodeBlockLine>
					);
				})}
			</CodeBlockContent>
		</CodeBlock>
	);
}

function ArtifactPills({ paths, onOpenArtifact }: { paths: string[]; onOpenArtifact: (path: string) => void }) {
	if (paths.length === 0) return null;
	return (
		<div className="mt-2 flex flex-wrap gap-1.5">
			{paths.map(path => (
				<Button
					key={path}
					type="button"
					variant="outline"
					size="xs"
					onClick={() => onOpenArtifact(path)}
					className="max-w-full"
				>
					<FileText className="size-3 shrink-0" aria-hidden="true" />
					<span className="truncate">{artifactName(path)}</span>
				</Button>
			))}
		</div>
	);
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
		<Button type="button" size="sm" disabled={busy} onClick={() => void decide("approve")}>{busy ? "…" : "同意"}</Button>
		<Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void decide("reject")}>拒绝</Button>
		{error && (
			<Alert variant="destructive" className="mt-1 w-full">
				<AlertDescription className="text-xs">{error}</AlertDescription>
			</Alert>
		)}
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
	return <div className="scroll-fade-y min-h-0 flex-1 overflow-y-auto px-4 pb-4 pt-2">
		<span className="text-xs text-muted-foreground">{cardKindLabel(card.kind)} · {new Date(card.createdAt).toLocaleString("zh-CN")}</span>
		<h3 className="mt-1 break-words text-sm font-medium leading-snug text-foreground">{card.title}</h3>
		<p className="mt-2 whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">{card.body || "这条内容没有更多说明。"}</p>
		{isApproval && card.approval && (
			<>
				<Separator className="my-3" />
				<ApprovalBody approval={card.approval} omitDiff={diff.length > 0} />
			</>
		)}
		<DiffBlock diff={diff} />
		<ArtifactPills paths={card.artifacts ?? []} onOpenArtifact={onOpenArtifact} />
		<div className="mt-3 flex flex-wrap items-center gap-1.5">
			{card.kind === "connection" && <Button type="button" size="sm" onClick={onConnect}>去连接</Button>}
			{isApproval && card.approval && <ApprovalDecision approval={card.approval} onDecide={onDecide} />}
		</div>
	</div>;
}
type ThreadContextContent = { kind: "thread"; threadId: string };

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

function StepDot({ state }: { state: "done" | "cur" | "todo" }) {
	return (
		<span className="grid size-4 shrink-0 place-items-center" aria-hidden="true">
			{state === "done" ? (
				<Check className="size-3.5 text-foreground" strokeWidth={2} />
			) : state === "cur" ? (
				<Pulse label="进行中" />
			) : (
				<Circle className="size-2.5 text-muted-foreground/50" strokeWidth={2} />
			)}
		</span>
	);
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
	if (!currentTask) {
		return (
			<div role="status" aria-label="正在加载当前 Task 进度…" className="skeleton-wait flex flex-col gap-2 pt-2">
				<Skeleton className="h-20 w-full" />
				<Skeleton className="h-14 w-full" />
			</div>
		);
	}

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
		<Card size="sm" aria-label="运行记录">
			<CardContent className="flex flex-col gap-2.5">
				<div className="flex items-center justify-between gap-2">
					<span className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-foreground">
						<StepDot state={statusDot} />
						<span className="truncate">{statusText}</span>
					</span>
					<span className="shrink-0 text-xs tabular-nums text-muted-foreground">{elapsedText(currentTask.created_at)}</span>
				</div>
				<Progress value={percent} aria-label="任务进度" />
				<div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
					<span className="truncate">{runSummary}</span>
					{latestRun && latestRun.retry_count > 0 && <span className="shrink-0 tabular-nums">重试 {latestRun.retry_count}</span>}
				</div>
			</CardContent>
		</Card>

		{recentSteps.length > 0 && (
			<Card size="sm" aria-label="步骤">
				<CardHeader>
					<CardTitle className="text-xs font-medium text-muted-foreground">关键步骤</CardTitle>
				</CardHeader>
				<CardContent className="flex flex-col gap-2">
					{recentSteps.map((step, index) => (
						<div key={`${step.label}:${index}`} className={`flex items-start gap-1.5 text-xs ${step.state === "cur" ? "text-foreground" : "text-muted-foreground"}`}>
							<StepDot state={step.state} />
							<span className="min-w-0 line-clamp-2 leading-snug">{step.label}</span>
						</div>
					))}
				</CardContent>
			</Card>
		)}

		{pendingApprovals.length > 0 && (
			<Card size="sm" aria-label="待审批">
				<CardHeader>
					<CardTitle className="text-xs font-medium text-destructive">待审批（{pendingApprovals.length}）</CardTitle>
				</CardHeader>
				<CardContent className="flex flex-col gap-3">
					{pendingApprovals.map((approval, idx) => (
						<div key={approval.id} className="flex flex-col gap-2">
							{idx > 0 && <Separator />}
							<ApprovalBody approval={approval} />
							<div className="flex flex-wrap items-center gap-1.5">
								<ApprovalDecision approval={approval} onDecide={onDecide} />
							</div>
						</div>
					))}
				</CardContent>
			</Card>
		)}
	</div>;
}

/**
 * Reserved place for the browser plugin (TASK-23 fix-3). The event entry point
 * is wired in App (`browser.opened` / `browser.closed`), so once the plugin
 * starts emitting, the live view mounts here without another layout change.
 */
function BrowserPanel() {
	return (
		<Empty className="min-h-0 flex-1 px-6">
			<EmptyHeader>
				<EmptyMedia variant="icon">
					<Globe />
				</EmptyMedia>
				<EmptyTitle>浏览器画面会显示在这里</EmptyTitle>
				<EmptyDescription>浏览器插件还没接入，这里先留好位置和事件入口。</EmptyDescription>
			</EmptyHeader>
		</Empty>
	);
}

export function DocumentPanel({ path }: { path: string }) {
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
		return <div className="scrollbar-thin min-h-0 flex-1 overflow-auto bg-muted p-4">
			<img src={workspaceRawUrl(path)} alt={artifactName(path)} className="mx-auto max-w-full rounded-md" />
		</div>;
	}
	if (kind === "pdf") {
		return <iframe title={artifactName(path)} src={workspaceRawUrl(path)} className="min-h-0 w-full flex-1 bg-muted" />;
	}
	if (error) {
		return <div className="scrollbar-thin min-h-0 flex-1 overflow-y-auto px-4 pb-4 pt-2">
			<Alert variant="destructive">
				<AlertDescription className="text-xs">{error}</AlertDescription>
			</Alert>
		</div>;
	}
	if (!file) {
		return (
			<div role="status" aria-label="正在打开…" className="skeleton-wait flex min-h-0 flex-1 flex-col gap-2.5 px-4 py-4">
				<Skeleton className="h-4 w-36" />
				<Skeleton className="h-24 w-full" />
				<Skeleton className="h-4 w-48" />
				<span className="sr-only">正在打开…</span>
			</div>
		);
	}
	return <div className="scroll-fade-y scrollbar-thin min-h-0 flex-1 overflow-y-auto px-4 pb-4 pt-2">
		{kind === "markdown"
			? <StreamdownMarkdown text={file.content} />
			: <Printed text={file.content} contentClassName="max-h-none" />}
		{file.truncated && <p className="pt-3 text-xs text-muted-foreground">内容较长，仅显示前一部分。</p>}
	</div>;
}

function PanelTitle({ content }: { content: ExistingPanelContent }) {
	if (content.kind === "task") return <div className="flex min-w-0 flex-1 items-center gap-1.5">
		<Clock className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
		<h2 className="truncate text-sm font-medium text-foreground">任务进度</h2>
	</div>;
	if (content.kind === "browser") return <><Globe className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" /><h2 className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">浏览器</h2></>;
	const title = content.kind === "document" ? artifactName(content.path) : content.card.title;
	const ext = content.kind === "document" ? artifactExt(content.path) : "";
	return <>
		{ext && <Badge variant="secondary" className="shrink-0 font-mono uppercase" aria-hidden="true">{ext}</Badge>}
		<h2 className="min-w-0 flex-1 truncate px-1 text-sm font-medium text-foreground">{title}</h2>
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
	const paddingRightClass =
		paddingRight >= 172
			? "pr-43"
			: paddingRight >= 140
				? "pr-35"
				: paddingRight >= 136
					? "pr-34"
					: paddingRight >= 48
						? "pr-12"
						: "pr-3";
	return <aside data-floating-task={isTask || undefined}
		className={`right-panel-enter flex min-h-0 min-w-0 flex-col ${!isTask ? "border-l border-border bg-background" : ""}`}
		aria-label={title}>
		{!isTask && <header className={`mt-2 flex h-8 shrink-0 items-center gap-1.5 pl-3 ${paddingRightClass}`} data-tauri-drag-region={desktop || undefined}>
			<PanelTitle content={content} />
			{content.kind === "document" && (
				<Button
					type="button"
					variant="ghost"
					size="icon-sm"
					aria-label={maximized ? "还原面板" : "放大幅度"}
					aria-pressed={maximized}
					onClick={onToggleMaximize}
				>
					{maximized ? <Minimize2 className="size-3.5" /> : <Maximize2 className="size-3.5" />}
				</Button>
			)}
			{closable && (
				<Button
					type="button"
					variant="ghost"
					size="icon-sm"
					aria-label="关闭面板"
					onClick={onClose}
				>
					<X className="size-4" />
				</Button>
			)}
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
