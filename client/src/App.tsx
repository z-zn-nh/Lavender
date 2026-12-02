import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, PointerEvent as ReactPointerEvent } from "react";
import Chat from "./Chat";
import type { DraftRequest } from "./Chat";
import PageView from "./PageView";
import PanelView from "./PanelView";
import Sidebar, { SIDEBAR_DEFAULT_WIDTH, SIDEBAR_MAX_WIDTH, SIDEBAR_MIN_WIDTH } from "./Sidebar";
import type { NavTarget, SettingsPage } from "./Sidebar";
import SettingsDialog from "./SettingsDialog";
import WorkersDialog from "./WorkersDialog";
import { Moon, PanelRight, Sun } from "lucide-react";
import { listen } from "@tauri-apps/api/event";
import { invoke } from "@tauri-apps/api/core";
import RightPanel from "./RightPanel";
import type { PanelContent } from "./RightPanel";
import ThreadContextPanel, { THREAD_CONTEXT_DRAWER_QUERY } from "./ThreadContextPanel";
import { projectThreadContext } from "./threadContextModel";
import { useThreadContextEvents } from "./useThreadContextEvents";
import SearchDialog from "./SearchDialog";
import TaskDetail from "./TaskDetail";
import ThreadView from "./ThreadView";
import UsageGuardNotices from "./UsageGuardNotices";
import { activeUsagePauses } from "./usageGuardModel";
import WindowControls, { desktop } from "./WindowControls";
import { Avatar, Icon } from "./ui";
import type { Approval, ThreadApprovalView } from "./api";
import { buildApprovalQuoteContext } from "./v5WorkspaceModel";
import type { ApprovalQuoteContext } from "./v5WorkspaceModel";
import {
	SIDEBAR_WIDTH_KEY,
	applyColorTheme,
	clampSidebarWidth,
	readColorTheme,
	readSidebarWidth,
	readTheme,
	stateLabels,
} from "./workspaceModel";
import type { BotState, ThemeMode } from "./workspaceModel";
import { DEFAULT_COLOR_THEME_ID, themeSupportsMode } from "./lotionThemes";
import type { ColorThemeId } from "./lotionThemes";
import { useWorkspace } from "./useWorkspace";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

type SidebarView = "chat" | NavTarget | "task" | "thread" | "panel";
export type AppRoute =
	| { kind: "chat" }
	| { kind: NavTarget }
	| { kind: "task"; taskId: string }
	| { kind: "thread"; threadId: string }
	| { kind: "panel"; panelId: string };
const PAGE_TITLES: Record<NavTarget, string> = {
	library: "空间与历史",
	connectors: "连接器",
	plugins: "插件",
};

export default function App() {
	const data = useWorkspace();
	const [collapsed, setCollapsed] = useState(() => window.matchMedia("(max-width: 760px)").matches);
	const [mailCardId, setMailCardId] = useState<string | null>(null);
	const [settings, setSettings] = useState<SettingsPage | null>(null);
	const [workersOpen, setWorkersOpen] = useState(false);
	const [searchOpen, setSearchOpen] = useState(false);
	const [draftRequest, setDraftRequest] = useState<DraftRequest | null>(null);
	const [approvalQuote, setApprovalQuote] = useState<ApprovalQuoteContext | null>(null);
	const [docPath, setDocPath] = useState<string | null>(null);
	const [panelMaximized, setPanelMaximized] = useState(false);
	const [browserClosed, setBrowserClosed] = useState(false);
	const [sending, setSending] = useState(false);
	const [view, setView] = useState<SidebarView>("chat");
	const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
	const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
	const [threadContextId, setThreadContextId] = useState<string | null>(null);
	const [narrowThreadContext, setNarrowThreadContext] = useState(() => window.matchMedia(THREAD_CONTEXT_DRAWER_QUERY).matches);
	const threadContextOpener = useRef<HTMLButtonElement | null>(null);
	const threadContextReturnFocus = useRef<HTMLButtonElement | null>(null);
	const [selectedPanelId, setSelectedPanelId] = useState<string | null>(null);
	const [sidebarWidth, setSidebarWidth] = useState<number>(() =>
		readSidebarWidth(undefined, SIDEBAR_MIN_WIDTH, SIDEBAR_MAX_WIDTH, SIDEBAR_DEFAULT_WIDTH));
	const [resizingSidebar, setResizingSidebar] = useState(false);
	const [actionError, setActionError] = useState<string | null>(null);
	const [coreFailure, setCoreFailure] = useState<string | null>(null);
	const [coreInfo, setCoreInfo] = useState<string | null>(null);
	const [colorTheme, setColorTheme] = useState<ColorThemeId>(() => readColorTheme());
	const [theme, setTheme] = useState<ThemeMode>(() => {
		const initialMode = readTheme();
		const initialColor = readColorTheme();
		return applyColorTheme(initialColor, initialMode, false).theme;
	});

	const handleThemeChange = useCallback((next: ThemeMode) => {
		const resolved = applyColorTheme(colorTheme, next, true);
		setTheme(resolved.theme);
		setColorTheme(resolved.colorTheme);
	}, [colorTheme]);

	const handleColorThemeChange = useCallback((nextColorTheme: ColorThemeId) => {
		const resolved = applyColorTheme(nextColorTheme, theme, true);
		setColorTheme(resolved.colorTheme);
		setTheme(resolved.theme);
	}, [theme]);

	useEffect(() => {
		const query = window.matchMedia(THREAD_CONTEXT_DRAWER_QUERY);
		const sync = () => setNarrowThreadContext(query.matches);
		query.addEventListener("change", sync);
		sync();
		return () => query.removeEventListener("change", sync);
	}, []);

	const avatarRef = useRef<HTMLDivElement>(null);
	const prevAvatarRect = useRef<DOMRect | null>(null);

	const persistSidebarWidth = useCallback((nextWidth: number) => {
		const clamped = clampSidebarWidth(nextWidth, SIDEBAR_MIN_WIDTH, SIDEBAR_MAX_WIDTH, SIDEBAR_DEFAULT_WIDTH);
		setSidebarWidth(clamped);
		try {
			localStorage.setItem(SIDEBAR_WIDTH_KEY, String(clamped));
		} catch {
			// Ignore storage quota errors in restricted webviews.
		}
	}, []);

	const handleSidebarResizeStart = useCallback((event: ReactPointerEvent<HTMLElement>) => {
		if (collapsed || event.button !== 0) return;
		event.preventDefault();
		const startX = event.clientX;
		const startWidth = sidebarWidth;
		let latestWidth = startWidth;
		setResizingSidebar(true);

		const onMove = (moveEvent: PointerEvent) => {
			latestWidth = clampSidebarWidth(startWidth + (moveEvent.clientX - startX), SIDEBAR_MIN_WIDTH, SIDEBAR_MAX_WIDTH, SIDEBAR_DEFAULT_WIDTH);
			setSidebarWidth(latestWidth);
		};
		const onFinish = () => {
			window.removeEventListener("pointermove", onMove);
			window.removeEventListener("pointerup", onFinish);
			window.removeEventListener("pointercancel", onFinish);
			setResizingSidebar(false);
			persistSidebarWidth(latestWidth);
		};
		window.addEventListener("pointermove", onMove);
		window.addEventListener("pointerup", onFinish);
		window.addEventListener("pointercancel", onFinish);
	}, [collapsed, persistSidebarWidth, sidebarWidth]);

	const handleSidebarResizeReset = useCallback(() => {
		persistSidebarWidth(SIDEBAR_DEFAULT_WIDTH);
	}, [persistSidebarWidth]);

	const switchView = useCallback((next: SidebarView) => {
		if (next === view) return;
		setThreadContextId(null);
		threadContextOpener.current = null;
		threadContextReturnFocus.current = null;
		prevAvatarRect.current = avatarRef.current?.getBoundingClientRect() ?? null;
		setView(next);
	}, [view]);

	// FLIP transition for the single persistent Router avatar moving between
	// chat-top center and main top-right corner (250ms ease-out).
	useLayoutEffect(() => {
		const el = avatarRef.current;
		const prev = prevAvatarRect.current;
		prevAvatarRect.current = null;
		if (!el || !prev) return;
		if (typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
		const next = el.getBoundingClientRect();
		const dx = (prev.left + prev.width / 2) - (next.left + next.width / 2);
		const dy = (prev.top + prev.height / 2) - (next.top + next.height / 2);
		const scale = prev.width / Math.max(1, next.width);
		el.style.transition = "none";
		el.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${scale})`;
		void el.offsetWidth;
		el.style.transition = "transform 250ms cubic-bezier(0.16, 1, 0.3, 1)";
		el.style.transform = "translate3d(0, 0, 0) scale(1)";
		const timer = window.setTimeout(() => {
			if (!avatarRef.current) return;
			avatarRef.current.style.transition = "";
			avatarRef.current.style.transform = "";
		}, 270);
		return () => window.clearTimeout(timer);
	}, [view]);

	useEffect(() => {
		if (!desktop) return;
		let alive = true;
		let unlistenFailure: (() => void) | undefined;
		let unlistenInfo: (() => void) | undefined;
		let unlistenRecovered: (() => void) | undefined;
		let receivedFailureUpdate = false;
		const listeners = [
			listen<string>("lavender-core-failure", event => {
				receivedFailureUpdate = true;
				setCoreFailure(event.payload);
			}).then(fn => { if (alive) unlistenFailure = fn; else fn(); }).catch(() => {}),
			listen("lavender-core-recovered", () => {
				receivedFailureUpdate = true;
				setCoreFailure(null);
				setCoreInfo(null);
			}).then(fn => { if (alive) unlistenRecovered = fn; else fn(); }).catch(() => {}),
		];
		void listen<string>("lavender-core-info", event => setCoreInfo(event.payload))
			.then(fn => { if (alive) unlistenInfo = fn; else fn(); }).catch(() => {});
		void Promise.all(listeners).then(() => {
			if (alive) return invoke<string | null>("core_failure_status");
		}).then(message => {
			if (alive && !receivedFailureUpdate && message) setCoreFailure(message);
		}).catch(() => {});
		return () => { alive = false; unlistenFailure?.(); unlistenInfo?.(); unlistenRecovered?.(); };
	}, []);
	useEffect(() => {
		const onKeyDown = (event: KeyboardEvent) => {
			if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
				event.preventDefault();
				setSearchOpen(value => !value);
			} else if ((event.ctrlKey || event.metaKey) && event.key === "0") {
				event.preventDefault();
				switchView("chat");
			}
		};
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, [switchView]);

	const running = data.tasks.find(item => !["cancelled", "completed", "waiting_user", "failed"].includes(item.task.status)
		&& (item.task.status === "running" || item.runs.some(run => run.status === "running" || run.status === "pending")));
	const thinking = sending || data.conversation.thinking;
	const state: BotState = thinking ? "thinking" : data.conversation.failed || data.pending.some(card => ["attention", "connection", "error"].includes(card.kind)) ? "stuck"
		: running || data.conversation.working ? "working" : data.pending.length || data.conversation.waiting ? "waiting" : "idle";
	const { count: approvalCount, waiting: approvalDot } = data.approvalAttention;

	const browserActive = useMemo(() => {
		let active = false;
		for (const event of data.events) {
			if (event.conversation_id !== "default") continue;
			if (event.kind === "browser.closed") active = false;
			else if (event.kind.startsWith("browser.")) active = true;
		}
		return active;
	}, [data.events]);
	const browserWasActive = useRef(false);
	useEffect(() => {
		if (browserActive && !browserWasActive.current) setBrowserClosed(false);
		browserWasActive.current = browserActive;
	}, [browserActive]);

	const selectedTaskView = useMemo(
		() => (selectedTaskId ? data.tasks.find(item => item.task.id === selectedTaskId) ?? null : null),
		[data.tasks, selectedTaskId],
	);
	const selectedTaskDetail = useMemo(
		() => (selectedTaskId ? data.details.find(item => item.task.id === selectedTaskId) ?? null : null),
		[data.details, selectedTaskId],
	);
	const selectedTask = selectedTaskDetail?.task ?? selectedTaskView?.task ?? null;
	const selectedThreadSummary = useMemo(
		() => (selectedThreadId ? data.threads.find(item => item.id === selectedThreadId) ?? null : null),
		[data.threads, selectedThreadId],
	);
	const selectedThreadDetail = selectedThreadId ? data.threadDetails[selectedThreadId] ?? null : null;
	const selectedPanel = useMemo(
		() => (selectedPanelId ? data.panels.find(item => item.id === selectedPanelId) ?? null : null),
		[data.panels, selectedPanelId],
	);
	const usagePauses = useMemo(() => activeUsagePauses(data.events), [data.events]);
	const route: AppRoute = view === "task" && selectedTaskId
		? { kind: "task", taskId: selectedTaskId }
		: view === "thread" && selectedThreadId
			? { kind: "thread", threadId: selectedThreadId }
			: view === "panel" && selectedPanelId
				? { kind: "panel", panelId: selectedPanelId }
				: { kind: view === "task" || view === "thread" || view === "panel" ? "chat" : view };

	const mailCard = mailCardId ? data.cards.find(card => card.id === mailCardId) ?? null : null;
	const threadContextEvents = useThreadContextEvents(threadContextId, data.events[data.events.length - 1]?.id ?? 0, data.connected);
	const selectedContextThread = threadContextId
		? data.threads.find(thread => thread.id === threadContextId) ?? data.threadDetails[threadContextId]
		: null;
	const selectedContextDetail = threadContextId ? data.threadDetails[threadContextId] : null;
	const contextApprovalLinks = useMemo(() => [...data.approvalState.byId.values(), ...(selectedContextDetail?.approvals ?? [])]
		.flatMap(approval => typeof approval.thread_id === "string" && typeof approval.task_id === "string"
			? [{ id: approval.id, thread_id: approval.thread_id, task_id: approval.task_id }] : []),
	[data.approvalState.byId, selectedContextDetail]);
	const threadContext = useMemo(() => threadContextId ? projectThreadContext({
		threadId: threadContextId,
		snapshots: selectedContextThread ? [{ version: 1, thread: selectedContextThread }] : [],
		events: threadContextEvents.events,
		approvals: contextApprovalLinks,
		cancelled: data.cancelledThreadIds.has(threadContextId),
	}) : null, [threadContextId, selectedContextThread, threadContextEvents.events, contextApprovalLinks, data.cancelledThreadIds]);
	const threadApprovals = useMemo(() => {
		if (!threadContext) return [];
		const byId = new Map<string, Approval | ThreadApprovalView>();
		const ids = new Set(threadContext.approvalIds);
		for (const approval of selectedContextDetail?.approvals ?? []) if (ids.has(approval.id)) byId.set(approval.id, approval);
		for (const approval of data.approvalState.byId.values()) if (ids.has(approval.id)) byId.set(approval.id, approval);
		return [...byId.values()];
	}, [threadContext, data.approvalState.byId, selectedContextDetail]);
	const panelContent: PanelContent | null = threadContextId ? { kind: "thread", threadId: threadContextId }
		: docPath ? { kind: "document", path: docPath }
			: mailCard ? { kind: "mail", card: mailCard }
				: browserActive && !browserClosed ? { kind: "browser" }
					: route.kind === "task" ? { kind: "task", taskId: route.taskId } : null;

	const openThreadContext = useCallback((threadId: string, opener: HTMLButtonElement) => {
		threadContextReturnFocus.current = null;
		threadContextOpener.current = opener;
		setPanelMaximized(false);
		setThreadContextId(threadId);
		void data.loadThreadDetail(threadId);
	}, [data.loadThreadDetail]);
	function closeThreadContext() {
		threadContextReturnFocus.current = threadContextOpener.current;
		threadContextOpener.current = null;
		setThreadContextId(null);
	}
	const restoreThreadContextFocus = useCallback(() => {
		const opener = threadContextReturnFocus.current;
		threadContextReturnFocus.current = null;
		if (opener?.isConnected) opener.focus({ preventScroll: true });
	}, []);

	function openTask(taskId: string) {
		setSelectedTaskId(taskId);
		switchView("task");
		void data.loadTaskDetail(taskId);
	}
	function openThread(threadId: string) {
		setThreadContextId(null);
		threadContextOpener.current = null;
		threadContextReturnFocus.current = null;
		setSelectedThreadId(threadId);
		switchView("thread");
		void data.loadThreadDetail(threadId);
	}
	function openPanel(panelId: string) {
		setSelectedPanelId(panelId);
		switchView("panel");
	}
	const openArtifact = useCallback((path: string) => {
		setThreadContextId(null);
		threadContextOpener.current = null;
		threadContextReturnFocus.current = null;
		setDocPath(path);
		setPanelMaximized(false);
	}, []);
	function closePanel() { setDocPath(null); setMailCardId(null); setBrowserClosed(true); setPanelMaximized(false); }

	function startPrompt(template: string) {
		setDraftRequest({ key: Date.now(), text: template });
		switchView("chat");
	}

	function handleAskAboutApproval(
		approval: Approval,
		context: { folderName?: string | null; threadGoal?: string | null },
	) {
		setApprovalQuote(buildApprovalQuoteContext(approval, context));
		switchView("chat");
	}

	// Center x of the chat column within <main> so the single Router avatar
	// tracks the chat column cleanly even when a split RightPanel is open.
	// Single-Task progress floats cleanly on the right without splitting the grid.
	const threadContextDrawer = panelContent?.kind === "thread" && narrowThreadContext;
	const splitRightPanel = Boolean(panelContent && panelContent.kind !== "task" && !threadContextDrawer);
	const chatCenterLeft = splitRightPanel
		? panelMaximized
			? "calc(19.2308% - 22px)"
			: "calc((100% - 320px) / 2 - 22px)"
		: "calc(50% - 22px)";
	const cornerRight = desktop ? "calc(12px + 8rem)" : "12px";
	const avatarStyle: CSSProperties = view === "chat"
		? { left: chatCenterLeft, top: 14, width: 44, height: 44 }
		: { left: `calc(100% - ${cornerRight} - 28px)`, top: 10, width: 28, height: 28 };
	const rightPanelHeaderReserve = (desktop ? 136 : 12) + (view !== "chat" ? 36 : 0);
	const topBarRightReserve = splitRightPanel
		? (panelMaximized ? "calc(61.5% + 12px)" : "332px")
		: `${rightPanelHeaderReserve}px`;
	const showChatConnectionStatus = !data.coreUnresponsive && (data.error || !data.connected);
	const hasNonChatBanner = view !== "chat" && Boolean(data.coreUnresponsive || showChatConnectionStatus || actionError);

	return <div
		className={`app ${collapsed ? "sidebar-collapsed" : "sidebar-expanded"} ${resizingSidebar ? "sidebar-resizing" : ""} ${searchOpen ? "search-open" : ""}`}
		style={{ "--left-w": `${sidebarWidth}px` } as CSSProperties}>
		{/* Persistent collapse/expand button (TASK-31 / TASK-32 / TASK-35): stays
		    mounted at left-3 top-2 above sidebar & docked search rail. */}
		<Button type="button" variant="ghost" size="icon-sm" onClick={() => setCollapsed(value => !value)}
			aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"} aria-expanded={!collapsed}
			className="sidebar-toggle absolute left-3 top-2 z-[65]"
			hidden={!collapsed}>
			<Icon name={collapsed ? "expand" : "collapse"} size={16} />
		</Button>
		<WindowControls />
		{(coreFailure || coreInfo) && (
			<div className="fixed left-1/2 top-12 z-[100] max-h-[50vh] w-max max-w-[calc(100%-2rem)] -translate-x-1/2 overflow-auto">
				<Alert variant={coreFailure ? "destructive" : "default"} role={coreFailure ? "alert" : "status"}>
					<AlertDescription>
						<div className="flex flex-col items-start gap-2">
							{coreFailure && <div className="whitespace-pre-wrap break-all">{coreFailure}</div>}
							{coreInfo && <div className="break-all">{coreInfo}</div>}
							<Button type="button" variant="ghost" size="xs" onClick={() => { setCoreFailure(null); setCoreInfo(null); }}>关闭</Button>
						</div>
					</AlertDescription>
				</Alert>
			</div>
		)}
		<Sidebar view={view} collapsed={collapsed}
			onToggleCollapsed={setCollapsed}
			width={sidebarWidth} resizing={resizingSidebar}
			folders={data.folders} threads={data.threads}
			panels={data.panels} pendingApprovals={data.pendingApprovals}
			pendingApprovalTotal={data.pendingApprovalGap.totalCount}
			resourceErrors={data.resourceErrors}
			onRetryResource={() => void data.refresh()}
			workersCount={data.activeWorkerCount}
			selectedThreadId={selectedThreadId} selectedPanelId={selectedPanelId}
			tasks={data.tasks} archivedTasks={data.archivedTasks}
			pendingCards={data.pending}
			selectedTaskId={selectedTaskId}
			searchOpen={searchOpen} onOpenSearchChange={setSearchOpen}
			onGoChat={() => switchView("chat")}
			onNavigate={switchView} onSelectTask={openTask}
			onSelectThread={openThread} onSelectPanel={openPanel}
			onOpenSearch={() => setSearchOpen(true)}
			onOpenSettings={setSettings}
			onOpenWorkers={() => setWorkersOpen(true)}
			onRegisterFolder={data.registerFolder}
			onRemoveFolder={data.removeFolder}
			onCreateThread={data.createThread}
			onResizeStart={handleSidebarResizeStart} onResizeReset={handleSidebarResizeReset} />

		{/* Persistent bottom-left Settings badge: stays mounted in place across sidebar
		    expand/collapse so it never flickers; collapsed mode shows only Settings at bottom-left. */}
		<Button type="button" variant="outline" size="icon-sm" onClick={() => setSettings("settings")} aria-label="设置"
			className="sidebar-settings-toggle absolute bottom-2 left-3 z-50"
			hidden={!collapsed}>
			<Icon name="settings" size={16} />
		</Button>

		<main className="relative col-start-2 row-start-1 min-h-0 min-w-0 overflow-x-clip">
			{/* Single unified top bar row (TASK-34 / TASK-35): z-[60] beats chat headers/veils;
			    when collapsed, pl-12 clears the persistent left-3 collapse toggle (or
			    clears the open left search rail cleanly). Only the middle flex-1 spacer drags. */}
			<div className={`pointer-events-none absolute inset-x-0 top-0 z-[60] flex h-10 items-center gap-2 pt-2 pr-[var(--titlebar-right-reserve)] transition-[padding] duration-200 ease-out ${collapsed ? "pl-12" : "pl-3"}`}
				style={{ "--titlebar-right-reserve": topBarRightReserve } as CSSProperties}>
				<div className="pointer-events-auto flex min-w-0 shrink items-center gap-1.5">
					{collapsed && <Button type="button" variant="ghost" size="icon-sm" aria-label="搜索" onClick={() => setSearchOpen(true)}
						className="sidebar-top-search mr-1.5 text-muted-foreground hover:text-foreground">
						<Icon name="search" size={16} />
					</Button>}
					{view === "task" && selectedTask && <div key={`task-title:${selectedTask.id}`}
						className="task-title-enter flex min-w-0 max-w-[360px] shrink items-center gap-2">
						<Button type="button" variant="ghost" size="xs" onClick={() => switchView("chat")}
							className="text-muted-foreground hover:text-foreground">
							Lavender
						</Button>
						<span aria-hidden="true" className="shrink-0 text-xs text-muted-foreground/60">/</span>
						<Avatar state={selectedTask.status === "running" && !usagePauses.has(selectedTask.id) ? "working" : "idle"} size={16} />
						<h1 className="pageview-title truncate text-base font-semibold leading-none text-foreground">{selectedTask.goal}</h1>
						{usagePauses.has(selectedTask.id) && <span className="shrink-0 text-xs text-destructive">用量暂停</span>}
					</div>}
					{view === "thread" && <div className="task-title-enter flex min-w-0 shrink items-center gap-1.5">
						<Button type="button" variant="ghost" size="xs" onClick={() => switchView("chat")}
							className="text-muted-foreground hover:text-foreground">
							Lavender
						</Button>
						<Button ref={threadContextOpener} type="button" variant="ghost" size="icon-sm" aria-label="查看线程状态" onClick={event => openThreadContext(selectedThreadId!, event.currentTarget)}
							className="text-muted-foreground hover:text-foreground">
							<PanelRight className="size-4" aria-hidden="true" />
						</Button>
					</div>}
					{view === "panel" && <div className="task-title-enter flex min-w-0 max-w-[360px] shrink items-center gap-1.5">
						<Button type="button" variant="ghost" size="xs" onClick={() => switchView("chat")}
							className="text-muted-foreground hover:text-foreground">
							Lavender
						</Button>
						<span aria-hidden="true" className="shrink-0 text-xs text-muted-foreground/60">/</span>
						<span className="shrink-0 text-sm text-muted-foreground">产出</span>
						<span aria-hidden="true" className="shrink-0 text-xs text-muted-foreground/60">/</span>
						<h1 className="pageview-title truncate text-base font-semibold leading-none text-foreground">
							{selectedPanel ? `RSS · ${selectedPanel.id}` : selectedPanelId ?? "面板"}
						</h1>
					</div>}
					{view !== "chat" && view !== "task" && view !== "thread" && view !== "panel" && <div className="flex min-w-0 shrink items-center gap-1.5">
						<Button type="button" variant="ghost" size="xs" onClick={() => switchView("chat")}
							className="text-muted-foreground hover:text-foreground">
							Lavender
						</Button>
						<span aria-hidden="true" className="shrink-0 text-xs text-muted-foreground/60">/</span>
						<h1 className="pageview-title shrink-0 text-base font-semibold leading-none text-foreground">
							{PAGE_TITLES[view]}
						</h1>
					</div>}
				</div>
				<div className="pointer-events-auto h-full min-w-3 flex-1" data-tauri-drag-region={desktop || undefined} aria-hidden="true" />
				<div className="pointer-events-auto flex shrink-0 items-center gap-1.5">
					{view === "chat" && (() => {
						const nextMode: ThemeMode = theme === "dark" ? "light" : "dark";
						const canToggleVariant = themeSupportsMode(colorTheme, nextMode);
						const isDefaultColor = colorTheme === DEFAULT_COLOR_THEME_ID;
						const lightLabel = isDefaultColor ? "纯白" : "亮色";
						const darkLabel = isDefaultColor ? "纯黑" : "暗色";
						return (
							<Button
								type="button"
								variant="ghost"
								size="sm"
								disabled={!canToggleVariant}
								onClick={() => handleThemeChange(theme === "dark" ? "light" : "dark")}
								aria-label={!canToggleVariant ? `当前配色仅支持${theme === "dark" ? "暗色" : "亮色"}` : theme === "dark" ? `切换到${lightLabel}主题` : `切换到${darkLabel}主题`}
							>
								{theme === "dark" ? (
									<>
										<Sun />
										<span className="hidden sm:inline">{lightLabel}</span>
									</>
								) : (
									<>
										<Moon />
										<span className="hidden sm:inline">{darkLabel}</span>
									</>
								)}
							</Button>
						);
					})()}
				</div>
			</div>

			{/* Single persistent Router avatar (TASK-31 / TASK-32): glides smoothly
			    via FLIP between chat-top center (44px, >=14px halo clearance from
			    window top) and top-right aligned cleanly with window controls. */}
			<div ref={avatarRef} style={avatarStyle}
				className={`router-avatar-slot absolute z-50 flex items-center justify-center ${view === "chat" ? "pointer-events-none" : "pointer-events-auto"}`}>
				{view === "chat"
					? <Avatar state={state} size={44} badge={approvalCount} />
					: <Button type="button" variant="ghost" size="icon-sm" className="router-avatar"
						aria-label={approvalCount ? `回到聊天，${approvalCount} 项逾期待审批` : approvalDot ? "回到聊天，有待审批" : "回到聊天"}
						onClick={() => switchView("chat")}>
						<Avatar state={approvalDot ? "waiting" : state} size={26} badge={approvalCount} dot={approvalDot} />
					</Button>}
			</div>

			{view === "chat" && showChatConnectionStatus && (
				<div
					className={`pointer-events-none absolute inset-x-0 z-[68] flex justify-center px-4 ${
						data.coreUnresponsive ? "top-[calc(var(--chat-header-h)+2rem)]" : "top-[var(--chat-header-h)]"
					}`}
				>
					<Alert role="status" className="pointer-events-auto w-auto max-w-full">
						<AlertDescription className="text-xs">
							<div className="flex items-center gap-3">
								<span>{data.error ? "暂时无法同步，请检查服务连接。" : data.loading ? "正在连接…" : "连接已断开，正在重连…"}</span>
								{data.error && <Button type="button" variant="link" size="xs" onClick={() => void data.refresh()}>重试</Button>}
							</div>
						</AlertDescription>
					</Alert>
				</div>
			)}

			{view === "chat" && actionError && (
				<div
					className={`pointer-events-none absolute inset-x-0 z-[70] flex justify-center px-4 ${
						data.coreUnresponsive || showChatConnectionStatus ? "top-[calc(var(--chat-header-h)+2.25rem)]" : "top-[calc(var(--chat-header-h)+0.25rem)]"
					}`}
				>
					<Alert variant="destructive" className="pointer-events-auto w-auto max-w-full">
						<AlertDescription className="text-xs">
							<div className="flex items-center gap-2">
								<span className="min-w-0 truncate">{actionError}</span>
								<Button type="button" variant="link" size="xs" onClick={() => setActionError(null)}>关闭</Button>
							</div>
						</AlertDescription>
					</Alert>
				</div>
			)}

			<div className="flex h-full min-h-0 min-w-0 flex-col">
			{hasNonChatBanner && (
				<div
					data-slot="non-chat-banners"
					className="shrink-0 flex flex-col items-center gap-1.5 border-b border-border/60 bg-background px-4 pb-2 pt-[calc(var(--titlebar-h)+6px)]"
				>
					{data.coreUnresponsive && (
						<div aria-hidden="true" className="h-7 shrink-0" />
					)}
					{showChatConnectionStatus && (
						<Alert role="status" className="w-auto max-w-full">
							<AlertDescription className="text-xs">
								<div className="flex items-center gap-3">
									<span>{data.error ? "暂时无法同步，请检查服务连接。" : data.loading ? "正在连接…" : "连接已断开，正在重连…"}</span>
									{data.error && <Button type="button" variant="link" size="xs" onClick={() => void data.refresh()}>重试</Button>}
								</div>
							</AlertDescription>
						</Alert>
					)}
					{actionError && (
						<Alert variant="destructive" className="w-auto max-w-full">
							<AlertDescription className="text-xs">
								<div className="flex items-center gap-2">
									<span className="min-w-0 truncate">{actionError}</span>
									<Button type="button" variant="link" size="xs" onClick={() => setActionError(null)}>关闭</Button>
								</div>
							</AlertDescription>
						</Alert>
					)}
				</div>
			)}

			<div className={`grid min-h-0 flex-1 min-w-0 ${splitRightPanel ? panelMaximized ? "grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]" : "grid-cols-[minmax(0,1fr)_320px]" : "grid-cols-[minmax(0,1fr)]"}`}>
				{(view === "library" || view === "connectors") && <PageView key={view} kind={view} tasks={data.tasks}
					archivedTasks={data.archivedTasks} automations={data.automations}
					hasTopBanner={hasNonChatBanner}
					onTask={openTask} />}
				{view === "panel" && selectedPanelId && (
					<PanelView
						panelId={selectedPanelId}
						cachedPanel={selectedPanel}
						listError={data.resourceErrors.panels}
						hasTopBanner={hasNonChatBanner}
						onRetryList={() => void data.refresh()}
						onAskRouter={startPrompt}
					/>
				)}
				{view === "thread" && selectedThreadId && (
					<ThreadView
						key={selectedThreadId}
						threadId={selectedThreadId}
						threadSummary={selectedThreadSummary}
						detail={selectedThreadDetail}
						folders={data.folders}
						events={data.events}
						connected={data.connected}
						decisions={data.decisions}
						busyApprovalIds={data.busyApprovalIds}
						reconcileFailedApprovalIds={data.reconcileFailedApprovalIds}
						approvalHints={data.approvalHints}
						approvalReceipts={data.approvalReceipts}
						approvalStateById={data.approvalState.byId}
						approvalStateDecided={data.approvalState.decided}
						suppressedPendingApprovalIds={data.approvalState.suppressedPendingIds}
						cancelledThreadIds={data.cancelledThreadIds}
						cancelledTaskIds={data.cancelledTaskIds}
						hasTopBanner={hasNonChatBanner}
						detailError={
							data.failedThreadDetailIds.has(selectedThreadId)
								? (data.resourceErrors.threads ?? {
									message: "线程详情同步失败，请点击重试。",
									status: null,
									restrictedLocal: false,
								})
								: null
						}
						onLoadDetail={data.loadThreadDetail}
						onDecide={data.decide}
						onRefreshApprovalState={data.reconcileApproval}
						onPromptThread={data.promptThread}
						onCancelThread={data.cancelThread}
						onAskRouter={startPrompt}
						onAskAboutApproval={handleAskAboutApproval}
					/>
				)}
				{view === "plugins" && <section className={`view-enter flex min-h-0 min-w-0 flex-col overflow-y-auto px-6 pb-8 ${hasNonChatBanner ? "pt-4" : "pt-[calc(var(--titlebar-h)+16px)]"}`}>
					<div className="mx-auto flex w-full max-w-[760px] flex-1 flex-col items-center justify-center gap-1 py-8 text-center">
						<p className="text-sm font-semibold text-foreground">插件</p>
						<p className="text-xs text-muted-foreground">插件功能暂未接入后端，后续将在此统一管理可用扩展。</p>
					</div>
				</section>}
				{view === "task" && selectedTaskId && <div className="relative flex min-h-0 min-w-0 flex-col">
					{!hasNonChatBanner && <div aria-hidden="true" className="titlebar-veil pointer-events-none absolute inset-x-0 top-0 z-30 h-[calc(var(--titlebar-h)+16px)]" />}
					<TaskDetail taskId={selectedTaskId} detail={selectedTaskDetail} taskView={selectedTaskView}
						liveEvents={data.events} decisions={data.decisions}
						onDecide={data.decide} onOpenArtifact={openArtifact}
						onSendInstruction={data.sendTaskInstruction} />
				</div>}
				<section
					className="conversation view-enter bg-background relative isolate flex min-h-0 min-w-0 flex-col"
					hidden={view !== "chat"}
					aria-hidden={view !== "chat" || undefined}
					aria-label="聊天"
				>
					<div data-chat-veil="" aria-hidden="true" className="chat-veil pointer-events-none absolute inset-x-0 top-0 z-40 h-[var(--chat-content-top)]" />
					<header className="pointer-events-none absolute inset-x-0 top-0 z-50 flex h-[var(--chat-header-h)] flex-col items-center pt-[14px]">
						{/* Spacer reserving exact vertical height for the floating persistent Router avatar. */}
						<div className="h-[44px] w-[44px] shrink-0" aria-hidden="true" />
						<Badge variant="outline" className="chat-status-capsule pointer-events-auto mt-1.5 max-w-[min(460px,calc(100%-32px))] gap-2 bg-card">
							{state !== "idle" && <span className="breathe size-1.5 shrink-0 rounded-full bg-status-running" aria-hidden="true" />}
							<span className="font-semibold text-foreground">Lavender</span>
							<span className="text-muted-foreground" aria-hidden="true">·</span>
							<span className="text-muted-foreground" role="status">{stateLabels[state]}</span>
						</Badge>
					</header>
					<Chat
						visible={view === "chat"}
						events={data.events}
						activities={data.activities}
						providerWaits={data.providerWaits}
						tasks={data.tasks}
						folders={data.folders}
						threads={data.threads}
						thinking={thinking}
						draftRequest={draftRequest}
						approvalQuote={approvalQuote}
						decisions={data.decisions}
						busyApprovalIds={data.busyApprovalIds}
						reconcileFailedApprovalIds={data.reconcileFailedApprovalIds}
						approvalReceipts={data.approvalReceipts}
						approvalStateById={data.approvalState.byId}
						approvalStateDecided={data.approvalState.decided}
						suppressedPendingApprovalIds={data.approvalState.suppressedPendingIds}
						cancelledThreadIds={data.cancelledThreadIds}
						cancelledTaskIds={data.cancelledTaskIds}
						onDecide={data.decide}
						onRefreshApprovalState={data.reconcileApproval}
						onDraftConsumed={() => setDraftRequest(null)}
						onApprovalQuoteChange={setApprovalQuote}
						onSelectTask={openTask}
						onOpenThread={openThread}
						onOpenThreadContext={openThreadContext}
						onAskAboutApproval={handleAskAboutApproval}
						onOpenArtifact={openArtifact}
						onSending={setSending}
						onEvent={data.ingest}
					/>
				</section>
				{panelContent?.kind === "thread" && threadContextId ? <ThreadContextPanel
					context={threadContext} drawer={threadContextDrawer} approvals={threadApprovals}
					receipts={data.approvalReceipts} decisions={data.decisions} busy={data.busyApprovalIds}
					reconcileFailed={data.reconcileFailedApprovalIds} loading={threadContextEvents.loading}
					loadFailed={threadContextEvents.failed || data.failedThreadDetailIds.has(threadContextId)}
					hasMore={threadContextEvents.hasMore} onMore={threadContextEvents.refresh} onRetry={() => { void data.loadThreadDetail(threadContextId); threadContextEvents.refresh(); }}
					onDecide={(approval, action, surface) => data.decide(approval, action, { surface })}
					onRefresh={data.reconcileApproval} onAskRouter={handleAskAboutApproval}
					onOpenWorkers={() => setWorkersOpen(true)} onClose={closeThreadContext} onRestoreFocus={restoreThreadContextFocus} />
					: panelContent && panelContent.kind !== "thread" && <RightPanel content={panelContent} task={selectedTaskView} detail={selectedTaskDetail}
					liveEvents={data.events} decisions={data.decisions}
					headerRightReserve={rightPanelHeaderReserve}
					onDecide={data.decide} onConnect={() => switchView("connectors")} onOpenArtifact={openArtifact}
					maximized={panelMaximized} onToggleMaximize={() => setPanelMaximized(value => !value)}
					onClose={closePanel} />}
			</div>
			</div>
		</main>
		{data.coreUnresponsive && <div className={`pointer-events-none absolute inset-x-0 z-[80] col-start-2 row-start-1 flex justify-center px-3 ${view === "chat" ? "top-[var(--chat-header-h)]" : "top-[var(--titlebar-h)]"}`}>
			<Alert role="status" className="w-auto">
				<AlertDescription className="text-xs">核心无响应，请重启</AlertDescription>
			</Alert>
		</div>}
		{settings && <SettingsDialog page={settings} connected={data.connected} theme={theme} onChangeTheme={handleThemeChange} colorTheme={colorTheme} onChangeColorTheme={handleColorThemeChange} onClose={() => setSettings(null)} />}
		<WorkersDialog open={workersOpen} onOpenChange={setWorkersOpen}
			workers={data.workers} activeCount={data.activeWorkerCount}
			loading={data.loading} loadError={data.resourceErrors.workers} onRetry={async () => { await data.refresh(); }}
			onPauseWorker={data.pauseWorker} onResumeWorker={data.resumeWorker} />
		<UsageGuardNotices pauses={usagePauses} events={data.events} />
		<SearchDialog open={searchOpen} collapsed={collapsed} onOpenChange={setSearchOpen}
			folders={data.folders} threads={data.threads}
			tasks={data.tasks} archivedTasks={data.archivedTasks}
			events={data.events}
			onSelectThread={openThread}
			onSelectTask={openTask} onNavigate={switchView}
			onGoChat={() => switchView("chat")} onOpenSettings={setSettings} />
	</div>;
}
