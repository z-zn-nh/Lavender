import { useRef, useState } from "react";
import type { Approval } from "./api";
import Chat from "./Chat";
import type { DraftRequest } from "./Chat";
import Inbox from "./Inbox";
import Attention from "./Attention";
import Sidebar from "./Sidebar";
import type { SettingsPage } from "./Sidebar";
import SettingsDialog from "./SettingsDialog";
import WindowControls, { desktop } from "./WindowControls";
import { Avatar, Icon } from "./ui";
import { approvalPreview, errorText, stateLabels } from "./workspaceModel";
import type { AttentionCard, BotState } from "./workspaceModel";
import { useWorkspace } from "./useWorkspace";
import { Tooltip, TooltipContent, TooltipTrigger } from "./components/ui/tooltip";

// Chat-top veil. Opaque black across the whole `--chat-header-h` band, so no
// message bubble can ever show through behind the avatar, the name or the
// status line, then a short fade to transparent over the `--chat-fade-h` tail
// below it, where messages scrolling up dissolve into the black. The message
// list's top padding is `--chat-content-top` (header + tail), so at scrollTop 0
// the first message starts exactly where the veil has finished fading out.
const chatVeil = "linear-gradient(to bottom, #000 0px, #000 var(--chat-header-h), rgba(0, 0, 0, 0) var(--chat-content-top))";

export default function App() {
	const data = useWorkspace();
	const [view, setView] = useState<"chat" | "inbox">("chat");
	const [collapsed, setCollapsed] = useState(() => window.matchMedia("(max-width: 760px)").matches);
	const [settings, setSettings] = useState<SettingsPage | null>(null);
	const [taskId, setTaskId] = useState<string | null>(null);
	const [cardId, setCardId] = useState<string | null>(null);
	const [sending, setSending] = useState(false);
	const [draftRequest, setDraftRequest] = useState<DraftRequest | null>(null);
	const [background, setBackground] = useState<string | null>(null);
	const [stopping, setStopping] = useState(false);
	const [actionError, setActionError] = useState<string | null>(null);
	const expandRef = useRef<HTMLButtonElement>(null);
	const running = data.tasks.find(item => !["cancelled", "completed", "waiting_user", "failed"].includes(item.task.status)
		&& (item.task.status === "running" || item.runs.some(run => run.status === "running" || run.status === "pending")));
	const thinking = sending || data.conversation.thinking;
	const state: BotState = thinking ? "thinking" : data.conversation.failed || data.pending.some(card => ["attention", "connection", "error"].includes(card.kind)) ? "stuck"
		: running || data.conversation.working ? "working" : data.pending.length || data.conversation.waiting ? "waiting" : "idle";
	const schedules = data.tasks.filter(item => item.schedule !== null && !item.task.one_shot && item.task.status !== "cancelled");
	const unreadTasks = new Set(data.pending.filter(card => card.kind === "result" && card.taskId).map(card => card.taskId!));

	function openCard(card: AttentionCard) {
		setTaskId(card.taskId); setCardId(card.id); setView("inbox"); data.markRead(card);
		if (window.innerWidth <= 760) setCollapsed(true);
	}
	function openTask(id: string) {
		setTaskId(id); setCardId(null); setView("inbox");
		data.cards.filter(card => card.taskId === id && card.kind === "result").forEach(data.markRead);
		if (window.innerWidth <= 760) setCollapsed(true);
	}
	function revise(approval: Approval) {
		const preview = approvalPreview(approval);
		setDraftRequest({ key: Date.now(), text: `请修改刚才的${preview.outbound ? "发送草稿" : "操作"}${preview.recipient ? `（收件人：${preview.recipient}）` : ""}：\n${preview.draft}\n\n修改要求：` });
		setView("chat");
	}
	async function stop() {
		if (!running || stopping) return;
		setStopping(true); setActionError(null);
		try { await data.act(running.task.id, { action: "cancel" }); }
		catch (exc) { setActionError(errorText(exc)); }
		finally { setStopping(false); }
	}
	const actions = { onOpen: openCard, onDecide: data.decide, onRevise: revise,
		onConnect: () => setSettings("connectors"), onRead: data.markRead };

	return <div className={`app ${collapsed ? "sidebar-collapsed" : "sidebar-expanded"}`}>
		<WindowControls />
		<Sidebar collapsed={collapsed} state={state} count={data.pending.length} view={view} schedules={schedules} unreadTasks={unreadTasks}
			activeTaskId={view === "inbox" ? taskId : null}
			onCollapse={() => { setCollapsed(true); requestAnimationFrame(() => expandRef.current?.focus()); }}
			onChat={() => { setView("chat"); if (window.innerWidth <= 760) setCollapsed(true); }}
			onInbox={() => { setView("inbox"); setTaskId(null); setCardId(null); if (window.innerWidth <= 760) setCollapsed(true); }}
			onTask={openTask} onSettings={setSettings} />
		{!collapsed && <button className="sidebar-scrim" aria-label="收起侧边栏" onClick={() => setCollapsed(true)} />}
		<main className="relative col-start-2 min-h-0 min-w-0">
			{desktop && view === "inbox" && <div className="absolute left-0 right-[140px] top-0 z-10 h-9" data-tauri-drag-region aria-hidden="true" />}
			{collapsed && <div className="absolute left-3 top-3 z-40">
				<Tooltip>
					<TooltipTrigger asChild>
						<button ref={expandRef} aria-label="展开侧边栏" aria-controls="sidebar" aria-expanded={false}
							className="flex size-8 items-center justify-center rounded-md text-dim transition-colors hover:bg-white/[0.06] hover:text-ink"
							onClick={() => { setCollapsed(false); requestAnimationFrame(() => document.querySelector<HTMLButtonElement>("#sidebar button")?.focus()); }}>
							<Icon name="expand" size={16} />
						</button>
					</TooltipTrigger>
					<TooltipContent side="bottom">展开侧边栏</TooltipContent>
				</Tooltip>
			</div>}
			<div className="grid h-full grid-cols-[minmax(0,1fr)] min-[980px]:grid-cols-[minmax(0,1fr)_300px]" hidden={view !== "chat"}>
				<section className="conversation relative isolate flex min-h-0 min-w-0 flex-col" aria-label="聊天">
					{/* The veil is its own stacking layer, and the chat column is `isolate`d so
					    the stacking order can never escape it: Chat's message layer is pinned to
					    z-0, the veil sits at z-40 and the header content at z-50, so the veil is
					    always painted above every bubble. It spans the whole chat column: the
					    window controls live in a higher layer of the app shell (z-30 inside
					    `.app`, above this isolated column), so the veil no longer has to dodge
					    them and a bubble can never peek out beside them. The outer layer carries
					    the opaque black gradient, the inner layer adds the backdrop blur masked
					    with the same ramp (progressive blur) so the black is not double faded. It
					    never captures pointer events, so scrolling over the header keeps
					    working. */}
					<div aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 z-40 h-[var(--chat-content-top)]"
						style={{ background: chatVeil }}>
						<div className="absolute inset-0" style={{
							backdropFilter: "blur(12px)", WebkitBackdropFilter: "blur(12px)",
							maskImage: chatVeil, WebkitMaskImage: chatVeil,
						}} />
					</div>
					{/* Window drag strip, kept below the header backdrop. */}
					<div aria-hidden="true" className="absolute inset-x-0 top-0 z-20 h-8" data-tauri-drag-region={desktop || undefined} />
					<header className="pointer-events-none absolute inset-x-0 top-0 z-50 flex h-[var(--chat-header-h)] flex-col items-center pt-3">
						<Avatar state={state} size={72} />
						<span className="mt-1 text-sm font-semibold leading-tight tracking-[-0.01em] text-ink">Lavender</span>
						<div className="pointer-events-auto mt-0.5 flex flex-wrap items-center justify-center gap-2 leading-tight">
							<span className="text-xs text-dim" role="status">{stateLabels[state]}</span>
							{running && <span className="flex items-center gap-2 text-xs text-dim">
								{background !== running.task.id
									? <button className="text-dim transition-colors hover:text-ink" onClick={() => setBackground(running.task.id)}>转后台</button>
									: <span>后台继续中</span>}
								<span aria-hidden="true">·</span>
								<button className="text-dim transition-colors hover:text-ink" disabled={stopping} onClick={() => void stop()}>{stopping ? "停止中…" : "停止"}</button>
							</span>}
						</div>
					</header>
					{((running && background !== running.task.id) || data.error || !data.connected || actionError) && <div className="pointer-events-none absolute inset-x-0 top-24 z-40 flex flex-col items-center gap-1 px-6">
						{running && background !== running.task.id && <span className="pointer-events-auto flex max-w-full items-center gap-2 rounded-full bg-white/[0.06] px-3 py-1 text-xs text-dim">
							<span className="breathe size-1 shrink-0 rounded-full bg-dim" /><span className="truncate">{running.task.goal}</span>
						</span>}
						{(data.error || !data.connected) && <span className="pointer-events-auto flex items-center gap-3 rounded-full bg-white/[0.06] px-3 py-1 text-xs text-dim" role="status">
							<span>{data.error ? "暂时无法同步，请检查服务连接。" : data.loading ? "正在连接…" : "连接已断开，正在重连…"}</span>
							{data.error && <button className="text-dim underline underline-offset-2 hover:text-ink" onClick={() => void data.refresh()}>重试</button>}
						</span>}
						{actionError && <span role="alert" className="pointer-events-auto max-w-full truncate rounded-full bg-white/[0.06] px-3 py-1 text-xs text-ink">{actionError}</span>}
					</div>}
					<Chat events={data.events} activities={data.activities} thinking={thinking} draftRequest={draftRequest} onSending={setSending} onEvent={data.ingest} />
					<button className="absolute right-4 top-12 z-50 inline-flex items-center gap-1.5 rounded-full bg-white/[0.04] px-2.5 py-1.5 text-xs text-dim transition-colors hover:text-ink min-[980px]:hidden"
						onClick={() => { setView("inbox"); setTaskId(null); setCardId(null); }}>
						<Icon name="inbox" size={14} />等你处理<span className="tabular-nums">{data.pending.length}</span>
					</button>
				</section>
				<Attention cards={data.pending} loading={data.loading} {...actions} />
			</div>
			{view === "inbox" && <Inbox cards={data.cards} taskId={taskId} cardId={cardId} revision={data.events.length}
				onSelect={openCard} onBack={() => { if (taskId || cardId) { setTaskId(null); setCardId(null); } else setView("chat"); }}
				onAct={data.act} onDecide={data.decide} onRevise={revise} onConnect={actions.onConnect} onRead={data.markRead} />}
		</main>
		{settings && <SettingsDialog page={settings} connected={data.connected} onClose={() => setSettings(null)} />}
	</div>;
}
