import { useMemo, useState } from "react";
import type { Approval } from "./api";
import { errorText, text } from "./workspaceModel";
import { parseDiff } from "./panel";
import type { DiffLine } from "./panel";
import { Button } from "./components/ui/button";
import { Avatar, Icon } from "./ui";

const DIFF_MAX_H = 240;

function diffLineClass(line: DiffLine): string {
	switch (line.type) {
		case "add": return "bg-[var(--diff-add-bg)] text-[var(--diff-add-fg)]";
		case "del": return "bg-[var(--diff-del-bg)] text-[var(--diff-del-fg)]";
		case "hunk": return "text-bot/80";
		default: return "text-dim";
	}
}

/**
 * The persona-approval card shown inline in chat (TASK-21b / TASK-23 E).
 *
 * It is deliberately presentation-only: the decision is applied through the same
 * `POST /conversations/{id}/approvals/{aid}/actions` call the Inbox uses, so the
 * two surfaces can never disagree. Once decided the card collapses to a single
 * grey line; the caller re-derives that state from the event replay, so a
 * refresh or reconnect restores the same collapsed card.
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
	const lines = useMemo(() => parseDiff(diff), [diff]);
	const [busy, setBusy] = useState(false);
	const [refreshing, setRefreshing] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [expanded, setExpanded] = useState(false);
	const long = lines.length > 12 || diff.length > 1200;
	const effectiveBusy = busy || externalBusy || refreshing;

	async function decide(action: "approve" | "reject") {
		if (effectiveBusy || reconcileFailed) return;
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

	if (decision === "approved" || decision === "denied") {
		return <p className="mt-2 text-xs text-dim" role="status">
			{decision === "approved" ? "已同意 · 人设会照这个来" : "已拒绝 · 人设保持原样"}
		</p>;
	}

	return <div className="mt-2 rounded-[10px] border border-border bg-[var(--surface-subtle)] px-3.5 py-2.5" data-approval-card="soul">
		<div className="flex items-center gap-2">
			<Avatar state="idle" size={20} className="shrink-0" />
			<h4 className="text-sm font-medium text-ink">修改人设</h4>
		</div>
		<p className="mt-1.5 whitespace-pre-wrap break-words text-xs leading-relaxed text-dim">{reason}</p>
		{lines.length > 0 && <>
			<pre aria-label="人设改动" style={expanded ? undefined : { maxHeight: DIFF_MAX_H }} className="mt-2 overflow-auto rounded-md border border-border bg-[var(--surface-code)] py-1.5 font-mono text-[11px] leading-5">
				{lines.map((line, index) => <div key={index} className={`whitespace-pre px-2 ${diffLineClass(line)}`}>{line.text || " "}</div>)}
			</pre>
			{long && <button type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}
				className="mt-1 flex items-center gap-1 text-[11px] text-dim transition-colors hover:text-ink">
				<Icon name="chevron" size={12} className={expanded ? "rotate-180 transition-transform" : "transition-transform"} />
				{expanded ? "收起改动" : "展开完整改动"}
			</button>}
		</>}
		<div className="mt-2 flex flex-wrap items-center gap-1.5">
			<Button size="sm" disabled={effectiveBusy || reconcileFailed} className="h-7 rounded-full px-3 text-xs" onClick={() => void decide("approve")}>{effectiveBusy ? "处理中…" : "同意"}</Button>
			<Button size="sm" variant="ghost" disabled={effectiveBusy || reconcileFailed} className="h-7 rounded-full px-3 text-xs font-normal text-dim hover:text-ink" onClick={() => void decide("reject")}>拒绝</Button>
			{reconcileFailed && onRefreshState && (
				<Button size="sm" variant="outline" disabled={refreshing} className="h-7 rounded-full px-3 text-xs" onClick={() => void handleRefresh()}>
					{refreshing ? "刷新中…" : "刷新状态"}
				</Button>
			)}
			<span className="text-[11px] text-dim/80">同意后写入人设，并保留上一版备份。</span>
		</div>
		{reconcileFailed && (
			<p className="mt-2 text-xs text-ink" role="alert">状态同步失败，请刷新确认</p>
		)}
		{error && <p className="mt-2 text-xs text-ink" role="alert">{error}</p>}
	</div>;
}
