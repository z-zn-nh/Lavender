import { useState } from "react";
import type { Approval } from "./api";
import { approvalPreview, errorText } from "./workspaceModel";
import type { AttentionCard } from "./workspaceModel";
import { Icon } from "./ui";
import { Button } from "./components/ui/button";
import { Separator } from "./components/ui/separator";
import { OverflowFadeContainer } from "./components/overflow-fade/OverflowFadeContainer";
import { desktop } from "./WindowControls";

export function ApprovalBody({ approval }: { approval: Approval }) {
	const preview = approvalPreview(approval);
	return <div className="text-sm">
		{preview.outbound ? <>
			<div className="mb-2 flex flex-col gap-0.5">
				<span className="text-xs text-dim">收件人</span>
				<strong className="break-words text-sm font-normal text-ink">{preview.recipient || "此操作未提供收件人"}</strong>
			</div>
			{preview.subject && <p className="mb-1.5 text-sm font-medium text-ink">{preview.subject}</p>}
			<p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words rounded-md bg-white/[0.04] px-3 py-2 text-xs leading-relaxed text-dim">{preview.draft || preview.description || "此操作未提供草稿预览。"}</p>
		</> : <>
			<span className="text-xs text-dim">{approval.tool_name}</span>
			<p className="mt-1 whitespace-pre-wrap break-words text-sm leading-relaxed text-dim">{preview.description || "请确认是否允许这项操作。"}</p>
		</>}
	</div>;
}

export function ApprovalActions({ approval, onDecide, onRevise }: {
	approval: Approval;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onRevise: (approval: Approval) => void;
}) {
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	async function decide(action: "approve" | "reject", revise = false) {
		setBusy(true); setError(null);
		try { await onDecide(approval, action); if (revise) onRevise(approval); }
		catch (exc) { setError(errorText(exc)); }
		finally { setBusy(false); }
	}
	const outbound = approval.action_tiers.includes("send");
	return <>
		<div className="mt-2 flex flex-wrap items-center gap-1">
			<Button size="sm" disabled={busy} className="h-7 rounded-full px-3 text-xs" onClick={() => void decide("approve")}>{busy ? "处理中…" : outbound ? "发吧" : "允许"}</Button>
			<Button size="sm" variant="ghost" disabled={busy} className="h-7 rounded-full px-2.5 text-xs font-normal text-dim hover:text-ink" onClick={() => void decide("reject", outbound)}>{outbound ? "改一下" : "拒绝"}</Button>
		</div>
		{error && <p className="mt-2 text-xs text-ink" role="alert">{error}</p>}
	</>;
}

/** Collapses a card body into a single grey preview line (never a raw newline). */
export function previewLine(card: AttentionCard): string {
	if (!card.approval) return card.body.replace(/\s+/g, " ").trim();
	const preview = approvalPreview(card.approval);
	return (preview.draft || preview.description || "").replace(/\s+/g, " ").trim();
}

export function AttentionItem({ card, compact = false, onOpen, onDecide, onRevise, onConnect, onRead }: {
	card: AttentionCard;
	compact?: boolean;
	onOpen: (card: AttentionCard) => void;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onRevise: (approval: Approval) => void;
	onConnect: () => void;
	onRead: (card: AttentionCard) => void;
}) {
	const actions = <>
		{card.kind === "connection" && <Button size="sm" className="h-7 rounded-full px-3 text-xs" onClick={onConnect}>去连接</Button>}
		{card.taskId && <Button size="sm" variant={card.kind === "connection" ? "ghost" : "default"}
			className={`h-7 rounded-full px-3 text-xs ${card.kind === "connection" ? "font-normal text-dim hover:text-ink" : ""}`}
			onClick={() => onOpen(card)}>{card.kind === "result" ? "查看结果" : "打开回复"}</Button>}
		{card.kind === "result" && <Button size="sm" variant="ghost" className="h-7 rounded-full px-2.5 text-xs font-normal text-dim hover:text-ink" onClick={() => onRead(card)}>已阅</Button>}
		{!card.taskId && <Button size="sm" variant="ghost" className="h-7 rounded-full px-2.5 text-xs font-normal text-dim hover:text-ink" onClick={() => onRead(card)}>知道了</Button>}
	</>;

	if (compact) {
		const preview = previewLine(card);
		return <article className="min-w-0 py-3">
			<h3 className="truncate text-sm font-medium text-ink" title={card.title}>{card.title}</h3>
			<p className="mt-1 truncate text-xs text-dim">{preview || "打开查看完整内容。"}</p>
			{card.approval
				? <ApprovalActions approval={card.approval} onDecide={onDecide} onRevise={onRevise} />
				: <div className="mt-2 flex flex-wrap items-center gap-1">{actions}</div>}
		</article>;
	}

	return <article className="py-4">
		<h3 className="break-words text-sm font-medium leading-snug text-ink" title={card.title}>{card.title}</h3>
		{card.approval
			? <><div className="mt-2"><ApprovalBody approval={card.approval} /></div><ApprovalActions approval={card.approval} onDecide={onDecide} onRevise={onRevise} /></>
			: <>
				<p className="mt-1.5 line-clamp-2 whitespace-pre-wrap break-words text-xs leading-relaxed text-dim">{card.body || "打开查看完整内容。"}</p>
				<div className="mt-3 flex flex-wrap items-center gap-1">{actions}</div>
			</>}
	</article>;
}

export default function Attention({ cards, loading, ...actions }: {
	cards: AttentionCard[]; loading: boolean;
} & Omit<Parameters<typeof AttentionItem>[0], "card" | "compact">) {
	return <aside className="hidden min-[980px]:flex min-w-0 flex-col overflow-hidden p-3" aria-label="等你处理">
		{/* Same 44px row plus 6px top offset as the sidebar Inbox row, so the two
		    headers share a baseline. The row also keeps the top-right area free
		    for the window controls and doubles as a drag handle. */}
		<div className="flex h-11 shrink-0 items-center gap-2 px-2 pt-1.5" data-tauri-drag-region={desktop || undefined}>
			<h2 className="text-sm font-semibold text-ink">等你处理</h2>
			<span className="text-xs tabular-nums text-dim">{cards.length}</span>
		</div>
		<div className="flex min-h-0 flex-1 flex-col">
			<p className="px-2 text-xs text-dim">需要你时，我会放在这里。</p>
			<OverflowFadeContainer className="mt-2 min-h-0 flex-1 overflow-y-auto" fadeEdges={["bottom"]}>
				{cards.map((card, index) => <div key={card.id}>
					{index > 0 && <Separator className="bg-white/[0.06]" />}
					<AttentionItem card={card} compact {...actions} />
				</div>)}
				{!cards.length && <div className="flex flex-col items-center gap-3 px-3 py-12 text-center">
					<span className="flex size-9 items-center justify-center rounded-full bg-white/[0.04] text-dim"><Icon name="check" size={18} /></span>
					<p className="text-sm text-dim">{loading ? "正在同步…" : "暂时没有待处理的事"}</p>
					<span className="text-xs text-dim/80">{loading ? "稍等一下" : "你可以专心聊聊。"}</span>
				</div>}
			</OverflowFadeContainer>
		</div>
	</aside>;
}
