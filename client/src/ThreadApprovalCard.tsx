import { useState } from "react";
import type { ReactNode } from "react";
import {
	Check,
	ChevronDown,
	ExternalLink,
	Lock,
	MessageSquareQuote,
	RefreshCw,
	ShieldAlert,
	TriangleAlert,
	X,
} from "lucide-react";
import type { Approval, ThreadApprovalView } from "./api";
import { ApprovalBody } from "./Attention";
import { parseDiff } from "./panel";
import type { DiffLine } from "./panel";
import { errorText } from "./workspaceModel";
import { formatApprovalReceiptSummary, mergeApprovalRecord } from "./v5WorkspaceModel";
import {
	Trace,
	TraceDescription,
	TraceIcon,
	TraceLine,
	TraceTitle,
} from "@/components/ai-elements/trace";
import { DiffView } from "@/components/printed";
import { Alert, AlertAction, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
	Card,
	CardAction,
	CardContent,
	CardDescription,
	CardFooter,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";

export interface ThreadApprovalCardProps {
	approval: Approval | ThreadApprovalView;
	surface: "thread" | "chat";
	compact?: boolean;
	renderDiff?: (diff: DiffLine[]) => ReactNode;
	folderName?: string | null;
	threadGoal?: string | null;
	threadCancelled?: boolean;
	busy?: boolean;
	reconcileFailed?: boolean;
	receipt?: Approval | ThreadApprovalView | null;
	optimisticDecision?: string | null;
	onDecide: (
		approval: Approval,
		action: "approve" | "reject",
		surface: "thread" | "chat",
	) => Promise<void>;
	onRefreshState?: (approval: Approval) => Promise<void> | void;
	onAskRouter?: (
		approval: Approval,
		context: { folderName?: string | null; threadGoal?: string | null },
	) => void;
	onOpenThread?: (threadId: string) => void;
}

const TIER_LABELS: Record<string, string> = {
	spend: "花费预算",
	delete: "删除文件",
	send: "对外发送",
	outbound: "外部通信",
	write_outside_workspace: "工作区外写入",
	push: "推送代码",
	replace_running_binary: "替换运行程序",
	exec: "执行命令",
	write: "写入文件",
	read: "读取文件",
	network: "网络访问",
};

function formatDecisionTime(iso: string | null): string | null {
	if (!iso) return null;
	const parsed = new Date(iso);
	if (Number.isNaN(parsed.getTime())) return iso;
	return parsed.toLocaleTimeString("zh-CN", {
		hour: "2-digit",
		minute: "2-digit",
		second: "2-digit",
	});
}

export default function ThreadApprovalCard({
	approval,
	surface,
	compact = false,
	renderDiff,
	folderName = null,
	threadGoal = null,
	threadCancelled = false,
	busy = false,
	reconcileFailed = false,
	receipt = null,
	optimisticDecision = null,
	onDecide,
	onRefreshState,
	onAskRouter,
	onOpenThread,
}: ThreadApprovalCardProps) {
	const [localError, setLocalError] = useState<string | null>(null);
	const [refreshing, setRefreshing] = useState(false);

	const mergedBase = mergeApprovalRecord(approval as Approval, receipt ?? approval) ?? (approval as Approval);

	const effective: Approval =
		(optimisticDecision === "approved" || optimisticDecision === "denied") &&
		mergedBase.status === "pending"
			? { ...mergedBase, status: optimisticDecision }
			: mergedBase;

	const isTerminal = effective.status === "approved" || effective.status === "denied";
	const sourceLabel =
		folderName && threadGoal
			? `${folderName} · ${threadGoal}`
			: threadGoal ??
				(effective.thread_id ? (surface === "thread" ? "当前线程" : "关联线程") : "主聊天");
	const rawDiff = String(effective.arguments?.diff ?? "");
	const diff = parseDiff(rawDiff);

	async function handleAction(action: "approve" | "reject") {
		if (busy || reconcileFailed || threadCancelled || isTerminal) return;
		setLocalError(null);
		try {
			await onDecide(effective, action, surface);
		} catch (exc) {
			setLocalError(errorText(exc));
		}
	}

	async function handleRefreshState() {
		if (!onRefreshState || refreshing) return;
		setRefreshing(true);
		setLocalError(null);
		try {
			await onRefreshState(effective);
		} catch (exc) {
			setLocalError(errorText(exc));
		} finally {
			setRefreshing(false);
		}
	}

	if (compact) {
		const summary = isTerminal ? formatApprovalReceiptSummary(effective) : null;
		return (
			<Card size="sm" data-approval-id={effective.id} data-approval-surface="right-panel">
				<CardHeader>
					<CardTitle>{summary?.headline ?? (threadCancelled ? "线程审批已失效" : "需要你的确认")}</CardTitle>
					<CardDescription className="font-mono">{effective.tool_name}</CardDescription>
					{!isTerminal && (
						<div className="flex flex-wrap gap-1 pt-1">
							{effective.action_tiers.map((tier) => (
								<Badge key={tier} variant="outline">
									{TIER_LABELS[tier] ?? "需确认操作"}
								</Badge>
							))}
							{effective.user_only && <Badge variant="secondary">仅限本人亲手确认</Badge>}
						</div>
					)}
				</CardHeader>
				{summary ? (
					<CardContent role="status" className="flex flex-col gap-2">
						{summary.continuationText && <CardDescription>{summary.continuationText}</CardDescription>}
						{summary.isProxy && summary.proxyQuote && (
							<Collapsible>
								<CollapsibleTrigger asChild>
									<Button type="button" variant="outline" size="xs">
										查看授权原话
									</Button>
								</CollapsibleTrigger>
								<CollapsibleContent>
									<CardDescription className="mt-1.5 whitespace-pre-wrap">
										{summary.proxyQuote}
									</CardDescription>
								</CollapsibleContent>
							</Collapsible>
						)}
					</CardContent>
				) : (
					<>
						<CardContent className="flex flex-col gap-2">
							<ApprovalBody approval={effective} omitDiff={Boolean(rawDiff.trim())} />
							{renderDiff ? renderDiff(diff) : rawDiff.trim() ? <DiffView title="改动" unified={rawDiff} /> : null}
							{!threadCancelled && reconcileFailed && (
								<Alert variant="destructive">
									<AlertDescription>状态同步失败，请刷新确认</AlertDescription>
									<AlertAction>
										{onRefreshState && <Button
											type="button"
											variant="outline"
											size="xs"
											disabled={refreshing}
											onClick={() => void handleRefreshState()}
										>
											刷新状态
										</Button>}
									</AlertAction>
								</Alert>
							)}
							{localError && (
								<Alert variant="destructive">
									<AlertDescription>{localError}</AlertDescription>
								</Alert>
							)}
						</CardContent>
						{!threadCancelled && (
							<CardFooter className="flex-wrap gap-2">
								<Button
									type="button"
									size="sm"
									disabled={busy || reconcileFailed}
									onClick={() => void handleAction("approve")}
								>
									{busy ? "处理中…" : "批准"}
								</Button>
								<Button
									type="button"
									size="sm"
									variant="outline"
									disabled={busy || reconcileFailed}
									onClick={() => void handleAction("reject")}
								>
									拒绝
								</Button>
								{!effective.user_only && onAskRouter && (
									<Button
										type="button"
										size="sm"
										variant="ghost"
										onClick={() => onAskRouter(effective, { folderName, threadGoal })}
									>
										问 R
									</Button>
								)}
							</CardFooter>
						)}
					</>
				)}
			</Card>
		);
	}

	// Pine single-line receipt once decided.
	if (isTerminal) {
		const summary = formatApprovalReceiptSummary(effective);
		const timeText = formatDecisionTime(summary.decidedAt);
		const approved = effective.status === "approved";
		const headline = [summary.headline, effective.tool_name, summary.continuationText]
			.filter(Boolean)
			.join(" · ");
		const meta = [sourceLabel, timeText].filter(Boolean).join(" · ");

		return (
			<Trace
				data-approval-card="thread-receipt"
				data-approval-id={effective.id}
				data-approval-surface={surface}
				data-state={effective.status}
			>
				<div className="flex flex-wrap items-center gap-2">
					<TraceLine role="status">
						<TraceIcon>{approved ? <Check /> : <X />}</TraceIcon>
						<TraceTitle className="select-text">{headline}</TraceTitle>
						{meta ? <TraceDescription className="select-text">{meta}</TraceDescription> : null}
					</TraceLine>
					{surface === "chat" && effective.thread_id && onOpenThread && (
						<Button
							type="button"
							variant="link"
							size="xs"
							onClick={() => onOpenThread(effective.thread_id!)}
							className="h-auto px-0 text-xs"
						>
							查看线程
						</Button>
					)}
				</div>

				{summary.isProxy && summary.proxyQuote && (
					<div className="pl-6">
						<Collapsible>
							<CollapsibleTrigger asChild>
								<Button type="button" variant="ghost" size="xs" className="text-muted-foreground">
									<span>由 R 代批（点击查看授权原话）</span>
									<ChevronDown data-icon="inline-end" />
								</Button>
							</CollapsibleTrigger>
							<CollapsibleContent>
								<blockquote className="mt-1.5 whitespace-pre-wrap break-words border-l-2 border-border pl-3 text-xs leading-relaxed text-muted-foreground">
									“{summary.proxyQuote}”
								</blockquote>
							</CollapsibleContent>
						</Collapsible>
					</div>
				)}
			</Trace>
		);
	}

	return (
		<Card
			size="sm"
			data-approval-card="thread-action"
			data-approval-id={effective.id}
			data-approval-surface={surface}
		>
			<CardHeader>
				<CardTitle className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
					<TriangleAlert className="size-4 shrink-0 text-warn" aria-hidden="true" />
					<span>{threadCancelled ? "线程审批已失效" : "需要你的确认"}</span>
					<span className="font-mono text-xs font-normal text-muted-foreground">
						{effective.tool_name}
					</span>
				</CardTitle>
				<CardDescription className="truncate">{sourceLabel}</CardDescription>
				<CardAction className="flex flex-wrap items-center gap-1.5">
					{effective.action_tiers.map((tier) => (
						<Badge key={tier} variant="outline">
							<ShieldAlert data-icon="inline-start" />
							<span>{TIER_LABELS[tier] ?? "需确认操作"}</span>
						</Badge>
					))}
					{effective.user_only && (
						<Badge variant="secondary">
							<Lock data-icon="inline-start" />
							<span>仅限本人亲手确认</span>
						</Badge>
					)}
				</CardAction>
			</CardHeader>

			<CardContent className="flex flex-col gap-2.5">
				<ApprovalBody approval={effective} omitDiff={Boolean(rawDiff.trim())} />

				{rawDiff.trim() && <DiffView title="改动" unified={rawDiff} />}

				{!threadCancelled && reconcileFailed && (
					<Alert variant="destructive">
						<AlertDescription>状态同步失败，请刷新确认</AlertDescription>
						{onRefreshState && (
							<AlertAction>
								<Button
									type="button"
									variant="outline"
									size="xs"
									disabled={refreshing}
									onClick={() => void handleRefreshState()}
								>
									<RefreshCw
										data-icon="inline-start"
										className={refreshing ? "animate-spin" : undefined}
									/>
									<span>{refreshing ? "刷新中…" : "刷新状态"}</span>
								</Button>
							</AlertAction>
						)}
					</Alert>
				)}

				{localError && (
					<Alert variant="destructive">
						<AlertDescription>{localError}</AlertDescription>
					</Alert>
				)}
			</CardContent>

			{threadCancelled ? (
				<CardFooter>
					<p role="status" className="text-xs text-muted-foreground">
						线程已取消 · 审批已失效
					</p>
				</CardFooter>
			) : (
				<CardFooter className="flex-wrap gap-2">
					<Button
						type="button"
						size="sm"
						disabled={busy || reconcileFailed}
						onClick={() => void handleAction("approve")}
					>
						<Check data-icon="inline-start" />
						<span>{busy ? "处理中…" : "批准"}</span>
					</Button>
					<Button
						type="button"
						variant="outline"
						size="sm"
						disabled={busy || reconcileFailed}
						onClick={() => void handleAction("reject")}
					>
						<X data-icon="inline-start" />
						<span>拒绝</span>
					</Button>
					{onAskRouter && (
						<Button
							type="button"
							variant="ghost"
							size="sm"
							onClick={() => onAskRouter(effective, { folderName, threadGoal })}
							className="text-muted-foreground hover:text-foreground"
						>
							<MessageSquareQuote data-icon="inline-start" />
							<span>问 R</span>
						</Button>
					)}
					{surface === "chat" && effective.thread_id && onOpenThread && (
						<Button
							type="button"
							variant="ghost"
							size="sm"
							onClick={() => onOpenThread(effective.thread_id!)}
							className="text-muted-foreground hover:text-foreground"
						>
							<ExternalLink data-icon="inline-start" />
							<span>打开线程</span>
						</Button>
					)}
				</CardFooter>
			)}
		</Card>
	);
}
