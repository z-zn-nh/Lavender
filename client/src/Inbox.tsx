import { useEffect, useState } from "react";
import type { Approval, InboxActionRequest, InboxDetail } from "./api";
import { getInboxDetail } from "./api";
import type { AttentionCard } from "./workspaceModel";
import { errorText, needsConnection } from "./workspaceModel";
import { ApprovalActions, ApprovalBody, AttentionItem } from "./Attention";
import { Icon } from "./ui";
import { Button } from "./components/ui/button";
import { ScrollArea } from "./components/ui/scroll-area";
import { Separator } from "./components/ui/separator";
import { Textarea } from "./components/ui/textarea";

const statusLabels: Record<string, string> = { open: "准备中", running: "工作中", waiting_user: "等你", completed: "已完成", failed: "卡住", cancelled: "已停止", pending: "准备中", delivered: "已送达", stuck: "等你回复" };
const ghostButton = "h-7 rounded-full px-2.5 text-xs font-normal text-dim hover:text-ink";

function TaskDetail({ detail, onAct, onDecide, onRevise, onConnect }: {
	detail: InboxDetail;
	onAct: (taskId: string, request: InboxActionRequest) => Promise<void>;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onRevise: (approval: Approval) => void;
	onConnect: () => void;
}) {
	const [answer, setAnswer] = useState("");
	const [mode, setMode] = useState<"next_run" | "immediate">("next_run");
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const task = detail.task;
	const lastRun = detail.runs[detail.runs.length - 1];
	const canAnswer = task.status === "waiting_user" && lastRun?.status === "stuck";
	const canRetry = task.status === "waiting_user" && lastRun?.status === "failed";
	const brief = detail.briefs.reduce<InboxDetail["briefs"][number] | null>((latest, item) => !latest || item.version > latest.version ? item : latest, null);
	async function act(request: InboxActionRequest) {
		setBusy(true); setError(null);
		try { await onAct(task.id, request); if (request.action === "answer" || request.action === "feedback") setAnswer(""); }
		catch (exc) { setError(errorText(exc)); }
		finally { setBusy(false); }
	}
	return <>
		<header className="mb-6">
			<span className="text-xs tracking-wide text-dim">{statusLabels[task.status] ?? task.status}</span>
			<h2 className="mt-1.5 break-words text-[19px] font-medium leading-snug text-ink">{task.goal}</h2>
		</header>
		{detail.cards.map(card => <p key={card.id} className="mb-4 whitespace-pre-wrap break-words rounded-md bg-white/[0.04] px-3.5 py-3 text-sm leading-relaxed text-ink">{String(card.payload.question ?? card.payload.reason ?? "任务需要你的处理。")}</p>)}
		{detail.cards.some(card => needsConnection(String(card.payload.question ?? card.payload.reason ?? "")))
			&& <div className="mb-6"><Button size="sm" className="h-7 rounded-full px-3 text-xs" onClick={onConnect}>去连接</Button></div>}
		{detail.approvals.map(approval => <section key={approval.id} className="mb-6">
			<h3 className="mb-2 text-xs font-medium text-dim">等你确认</h3>
			<ApprovalBody approval={approval} />
			<ApprovalActions approval={{ ...approval, task_id: task.id }} onDecide={onDecide} onRevise={onRevise} />
		</section>)}
		<section className="mb-6">
			<h3 className="mb-2 text-xs font-medium text-dim">结果</h3>
			{detail.results.length ? detail.results.slice().reverse().map(result => <div className="pb-3" key={result.id}>
				<p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink">{result.summary}</p>
				{result.artifacts.length > 0 && <div className="flex flex-col gap-0.5 pt-2">
					<span className="text-xs text-dim">相关文件</span>
					{result.artifacts.map((artifact, index) => <span key={index} className="break-all text-xs text-dim">{artifact}</span>)}
				</div>}
			</div>) : <p className="text-xs text-dim">还没有结果，新的进展会送到这里。</p>}
		</section>
		{task.status !== "cancelled" && <section className="mb-6">
			<h3 className="mb-2 text-xs font-medium text-dim">{canAnswer ? "回复 Lavender" : "补充或反馈"}</h3>
			<form onSubmit={event => { event.preventDefault(); if (answer.trim()) void act(canAnswer ? { action: "answer", answer: answer.trim() } : { action: "feedback", text: answer.trim(), mode }); }}>
				<Textarea aria-label="Inbox 回复" value={answer} placeholder={canAnswer ? "告诉我该怎么继续…" : "还有什么需要调整？"} onChange={event => setAnswer(event.currentTarget.value)} disabled={busy}
					className="min-h-[96px] resize-y bg-white/[0.04] text-sm" />
				<div className="mt-2.5 flex flex-wrap items-center justify-between gap-2.5">
					{!canAnswer && <select aria-label="反馈生效时间" value={mode} disabled={busy} onChange={event => setMode(event.currentTarget.value === "immediate" ? "immediate" : "next_run")}
						className="h-7 rounded-full border border-white/[0.08] bg-white/[0.04] px-2.5 text-xs text-dim outline-none">
						<option value="next_run">下次执行时应用</option><option value="immediate">立即调整</option>
					</select>}
					<Button size="sm" type="submit" disabled={busy || !answer.trim()} className="ml-auto h-7 rounded-full px-3 text-xs">{busy ? "发送中…" : "发送回复"}</Button>
				</div>
			</form>
		</section>}
		<div className="flex flex-wrap items-center gap-1">
			{canRetry && <Button size="sm" variant="ghost" className={ghostButton} disabled={busy} onClick={() => void act({ action: "retry" })}>重试任务</Button>}
			{["open", "running", "waiting_user"].includes(task.status) && <Button size="sm" variant="ghost" className={ghostButton} disabled={busy} onClick={() => void act({ action: "cancel" })}>停止任务</Button>}
		</div>
		{error && <p className="mt-2 text-xs text-ink" role="alert">{error}</p>}
		{detail.feedback.length > 0 && <section className="mt-6">
			<h3 className="mb-2 text-xs font-medium text-dim">往来回复</h3>
			{detail.feedback.slice().reverse().map(item => <div className="mb-3.5" key={item.id}>
				<p className="whitespace-pre-wrap break-words text-sm text-ink">{item.text}</p>
				<span className="text-xs text-dim">{item.mode === "immediate" ? "立即调整" : "下次执行时应用"}{item.consumed_by_run_id ? " · 已应用" : ""}</span>
			</div>)}
		</section>}
		<details className="mt-8 text-sm text-dim">
			<summary className="mb-4 cursor-pointer text-xs text-dim">任务详情</summary>
			{brief && <div>
				<h3 className="mb-2 text-xs font-medium text-dim">当前安排</h3>
				<p className="whitespace-pre-wrap break-words text-sm text-ink">{brief.goal}</p>
				<p className="text-xs text-dim">版本 {brief.version}{brief.budget.max_tokens !== null ? ` · ${brief.budget.max_tokens} tokens` : ""}{brief.budget.max_seconds !== null ? ` · ${brief.budget.max_seconds} 秒` : ""}{brief.budget.max_cost_usd !== null ? ` · 预算 $${brief.budget.max_cost_usd}` : ""}</p>
				{brief.verify.length > 0 && <p className="whitespace-pre-wrap break-words text-xs text-dim">{brief.verify.map(command => command.join(" ")).join("\n")}</p>}
			</div>}
			<h3 className="mb-2 mt-4 text-xs font-medium text-dim">执行记录</h3>
			{detail.runs.length ? detail.runs.slice().reverse().map(run => <p className="flex justify-between gap-2.5 py-1 text-sm" key={run.id}>
				<span>{statusLabels[run.status] ?? run.status}{run.retry_count > 0 ? ` · 重试 ${run.retry_count}` : ""}</span>
				<span className="text-xs text-dim">{run.usage.input_tokens + run.usage.output_tokens} tokens</span>
			</p>) : <p className="text-xs text-dim">还没有执行记录。</p>}
		</details>
	</>;
}

export default function Inbox({ cards, taskId, cardId, revision, onSelect, onBack, onAct, ...actions }: {
	cards: AttentionCard[]; taskId: string | null; cardId: string | null; revision: number;
	onSelect: (card: AttentionCard) => void; onBack: () => void;
	onAct: (taskId: string, request: InboxActionRequest) => Promise<void>;
} & Omit<Parameters<typeof AttentionItem>[0], "card" | "onOpen">) {
	const [detail, setDetail] = useState<InboxDetail | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [reload, setReload] = useState(0);
	const [filter, setFilter] = useState<"all" | "unread">("all");
	useEffect(() => {
		let cancelled = false;
		setError(null);
		setDetail(current => current?.task.id === taskId ? current : null);
		if (taskId) getInboxDetail(taskId).then(value => { if (!cancelled) setDetail(value); }, exc => { if (!cancelled) setError(errorText(exc)); });
		return () => { cancelled = true; };
	}, [taskId, revision, reload]);
	const active = cards.find(card => card.id === cardId);
	const visible = cards.filter(card => filter === "all" || !card.read);
	const unreadCount = cards.filter(card => !card.read).length;
	const hasSelection = Boolean(taskId || active);
	async function act(id: string, request: InboxActionRequest) { await onAct(id, request); setReload(value => value + 1); }
	async function decide(approval: Approval, action: "approve" | "reject") { await actions.onDecide(approval, action); setReload(value => value + 1); }
	return <div className="grid h-full grid-cols-1 min-[760px]:grid-cols-[288px_minmax(0,1fr)]">
		<div className={`min-h-0 flex-col border-r border-white/[0.06] px-3 pt-12 pb-4 min-[760px]:flex ${hasSelection ? "hidden" : "flex"}`}>
			<div className="flex items-center gap-2 px-2">
				<h1 className="text-[17px] font-medium tracking-[-0.02em] text-ink">Inbox</h1>
				<span className="text-xs tabular-nums text-dim">{unreadCount}</span>
			</div>
			<p className="mb-3 mt-1 px-2 text-xs text-dim">只留下需要你看的事。</p>
			<div className="mb-2 flex gap-1 px-1" aria-label="筛选">
				<button aria-pressed={filter === "all"} onClick={() => setFilter("all")}
					className={`h-6 rounded-full px-2.5 text-xs transition-colors ${filter === "all" ? "bg-white/[0.08] text-ink" : "text-dim hover:text-ink"}`}>全部</button>
				<button aria-pressed={filter === "unread"} onClick={() => setFilter("unread")}
					className={`h-6 rounded-full px-2.5 text-xs transition-colors ${filter === "unread" ? "bg-white/[0.08] text-ink" : "text-dim hover:text-ink"}`}>待处理</button>
			</div>
			<ScrollArea className="min-h-0 flex-1">
				<div className="pr-1">
					{visible.map((card, index) => <div key={card.id}>
						{index > 0 && <Separator className="bg-white/[0.05]" />}
						<button className={`flex w-full flex-col gap-1 rounded-md px-2 py-2.5 text-left transition-colors hover:bg-white/[0.04] ${card.id === cardId ? "bg-white/[0.04]" : ""}`} onClick={() => onSelect(card)}>
							<span className="flex w-full items-center justify-between text-xs text-dim">
								<span>{card.kind === "result" ? "结果" : card.kind === "approval" ? "审批" : "等你处理"}</span>
								{!card.read && <i className="size-1.5 rounded-full bg-bot" aria-label="待处理" />}
							</span>
							<strong className="max-w-full truncate text-sm font-medium text-ink">{card.title}</strong>
							<span className="line-clamp-2 break-words text-xs leading-relaxed text-dim">{card.body}</span>
							<time className="text-xs text-dim/80">{new Date(card.createdAt).toLocaleDateString("zh-CN", { month: "short", day: "numeric" })}</time>
						</button>
					</div>)}
					{!visible.length && <div className="flex flex-col items-center gap-2 px-2 py-14 text-center text-dim">
						<Icon name="inbox" size={26} />
						<p className="text-xs text-dim">这里暂时很安静</p>
						<span className="text-xs text-dim/80">审批、需要回复的任务和结果<br />都会送到这里。</span>
					</div>}
				</div>
			</ScrollArea>
		</div>
		<div className={`min-h-0 overflow-y-auto bg-white/[0.015] px-6 pb-12 pt-14 min-[760px]:block ${hasSelection ? "block" : "hidden"}`}>
			<button className="mb-6 inline-flex items-center gap-1.5 rounded-full text-xs text-dim transition-colors hover:text-ink" onClick={onBack}>
				<Icon name="back" size={14} />返回
			</button>
			{error ? <div className="flex items-center gap-3 text-xs text-ink" role="alert">{error}
				<Button size="sm" variant="ghost" className={ghostButton} onClick={() => setReload(value => value + 1)}>重试</Button>
			</div>
				: taskId ? detail?.task.id === taskId ? <TaskDetail key={taskId} detail={detail} onAct={act} onDecide={decide} onRevise={actions.onRevise} onConnect={actions.onConnect} /> : <p className="text-xs text-dim">正在打开…</p>
					: active ? <AttentionItem card={active} onOpen={onSelect} {...actions} onDecide={decide} />
						: <div className="flex flex-col items-center justify-center gap-3 pt-24 text-dim">
							<Icon name="inbox" size={30} />
							<p className="text-sm text-dim">选一封，慢慢看。</p>
						</div>}
		</div>
	</div>;
}
