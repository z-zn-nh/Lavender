import { useState } from "react";
import { Check, ChevronDown, RefreshCw, TriangleAlert, X } from "lucide-react";
import type { Approval } from "./api";
import { errorText, text } from "./workspaceModel";
import { Trace, TraceIcon, TraceLine, TraceTitle } from "@/components/ai-elements/trace";
import { DiffView } from "@/components/printed";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";

/**
 * Persona-approval card shown inline in chat.
 * Pending state renders as a compact Pine Card with DiffView; once decided,
 * collapses to a single-line Pine Trace receipt.
 */
export default function SoulEditCard({
	approval,
	decision,
	busy: externalBusy = false,
	reconcileFailed = false,
	onRefreshState,
	onDecide,
}: {
	approval: Approval;
	decision: string | null;
	busy?: boolean;
	reconcileFailed?: boolean;
	onRefreshState?: (approval: Approval) => Promise<void> | void;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
}) {
	const reason = text(approval.arguments.reason) || "没有说明原因";
	const diff = text(approval.arguments.diff);
	const lineCount = diff ? diff.split("\n").length : 0;
	const [busy, setBusy] = useState(false);
	const [refreshing, setRefreshing] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [expanded, setExpanded] = useState(false);
	const long = lineCount > 12 || diff.length > 1200;
	const effectiveBusy = busy || externalBusy || refreshing;

	async function decide(action: "approve" | "reject") {
		if (effectiveBusy || reconcileFailed) return;
		setBusy(true);
		setError(null);
		try {
			await onDecide(approval, action);
		} catch (exc) {
			setError(errorText(exc));
		} finally {
			setBusy(false);
		}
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

	if (decision === "approved" || decision === "denied") {
		const approved = decision === "approved";
		return (
			<Trace data-approval-card="soul-receipt" data-state={decision} className="mt-2">
				<TraceLine role="status">
					<TraceIcon>{approved ? <Check /> : <X />}</TraceIcon>
					<TraceTitle className="select-text">
						{approved ? "已同意 · 人设会照这个来" : "已拒绝 · 人设保持原样"}
					</TraceTitle>
				</TraceLine>
			</Trace>
		);
	}

	return (
		<Card size="sm" className="mt-2" data-approval-card="soul">
			<CardHeader>
				<CardTitle className="flex items-center gap-2 text-sm font-medium">
					<TriangleAlert className="size-4 shrink-0 text-warn" aria-hidden="true" />
					<span>修改人设</span>
				</CardTitle>
				<CardDescription className="whitespace-pre-wrap break-words">{reason}</CardDescription>
			</CardHeader>

			{(diff || reconcileFailed || error) && (
				<CardContent className="flex flex-col gap-2">
					{diff && (
						<div className="flex flex-col gap-1.5">
							<DiffView
								title="人设改动"
								unified={diff}
								contentClassName={expanded ? "max-h-none" : "max-h-60"}
							/>
							{long && (
								<Button
									type="button"
									variant="ghost"
									size="xs"
									aria-expanded={expanded}
									onClick={() => setExpanded((value) => !value)}
									className="self-start text-muted-foreground hover:text-foreground"
								>
									<ChevronDown
										data-icon="inline-start"
										className={expanded ? "rotate-180 transition-transform" : "transition-transform"}
									/>
									<span>{expanded ? "收起改动" : "展开完整改动"}</span>
								</Button>
							)}
						</div>
					)}

					{reconcileFailed && (
						<Alert variant="destructive">
							<AlertDescription>状态同步失败，请刷新确认</AlertDescription>
						</Alert>
					)}

					{error && (
						<Alert variant="destructive">
							<AlertDescription>{error}</AlertDescription>
						</Alert>
					)}
				</CardContent>
			)}

			<CardFooter className="flex-wrap gap-2">
				<Button
					type="button"
					size="sm"
					disabled={effectiveBusy || reconcileFailed}
					onClick={() => void decide("approve")}
				>
					{effectiveBusy ? "处理中…" : "同意"}
				</Button>
				<Button
					type="button"
					size="sm"
					variant="outline"
					disabled={effectiveBusy || reconcileFailed}
					onClick={() => void decide("reject")}
				>
					拒绝
				</Button>
				{reconcileFailed && onRefreshState && (
					<Button
						type="button"
						size="sm"
						variant="outline"
						disabled={refreshing}
						onClick={() => void handleRefresh()}
					>
						<RefreshCw data-icon="inline-start" className={refreshing ? "animate-spin" : undefined} />
						<span>{refreshing ? "刷新中…" : "刷新状态"}</span>
					</Button>
				)}
			</CardFooter>
		</Card>
	);
}
