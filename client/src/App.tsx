import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, PointerEvent as ReactPointerEvent } from "react";
import Chat from "./Chat";
import type { DraftRequest } from "./Chat";
import AsciiBackdrop from "./AsciiBackdrop";
import PageView from "./PageView";
import Sidebar, { SIDEBAR_DEFAULT_WIDTH, SIDEBAR_MAX_WIDTH, SIDEBAR_MIN_WIDTH } from "./Sidebar";
import type { NavTarget, SettingsPage } from "./Sidebar";
import SettingsDialog from "./SettingsDialog";
import InboxDialog from "./InboxDialog";
import { Inbox, Moon, Sun } from "lucide-react";
import { listen } from "@tauri-apps/api/event";
import { invoke } from "@tauri-apps/api/core";
import RightPanel from "./RightPanel";
import type { PanelContent } from "./RightPanel";
import SearchDialog from "./SearchDialog";
import TaskBallMenu from "./TaskBallMenu";
import TaskDetail from "./TaskDetail";
import UsageGuardNotices from "./UsageGuardNotices";
import { activeUsagePauses } from "./usageGuardModel";
import WindowControls, { desktop } from "./WindowControls";
import { Avatar, Icon, TaskBall } from "./ui";
import { patchAutomation, reanchorAutomation } from "./api";
import type { AutomationItem } from "./api";
import { taskBallColor } from "./demoTasks";
import { AUTOMATION_PROMPT_TEMPLATE } from "./promptTemplates";
import {
	SIDEBAR_WIDTH_KEY,
	CHAT_BG_OPTIONS,
	CHAT_WALLPAPERS,
	applyChatBg,
	applyChatWallpaper,
	applyColorTheme,
	chatWallpaperSrc,
	clampSidebarWidth,
	errorText,
	readChatBg,
	readChatWallpaper,
	readColorTheme,
	readSidebarWidth,
	readTheme,
	stateLabels,
} from "./workspaceModel";
import type { BotState, ChatBgPreset, ChatWallpaperId, ThemeMode } from "./workspaceModel";
import { DEFAULT_COLOR_THEME_ID, themeSupportsMode } from "./lotionThemes";
import type { ColorThemeId } from "./lotionThemes";
import { useWorkspace } from "./useWorkspace";
import { PhotoBackground } from "@/components/photo-background";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuLabel,
	DropdownMenuRadioGroup,
	DropdownMenuRadioItem,
	DropdownMenuSeparator,
	DropdownMenuTrigger,
} from "./components/ui/dropdown-menu";

function ChatBackdrop({ preset, theme, src }: { preset: ChatBgPreset; theme: ThemeMode; src: string }) {
	if (preset === "none") return null;
	if (preset === "photo") return <PhotoBackground visible={theme === "dark"} />;
	if (preset === "ascii") return <AsciiBackdrop src={src} theme={theme} />;
	const isLight = theme === "light";

	const imgClass = preset === "grain"
		? "h-full w-full scale-105 object-cover object-center blur-[3px] brightness-[0.62] contrast-[1.18] saturate-[1.22]"
		: preset === "frosted"
			? `h-full w-full scale-110 object-cover object-center blur-[18px] ${isLight ? "brightness-[1.06] saturate-[1.10]" : "brightness-[0.78] saturate-[1.24]"}`
			: preset === "vignette"
				? "h-full w-full object-cover object-bottom brightness-[0.64] contrast-[1.12]"
				: "h-full w-full object-cover object-center";

	const scrimStyle: CSSProperties = isLight
		? preset === "vignette"
			? { background: "radial-gradient(ellipse 75% 68% at 50% 48%, color-mix(in srgb, var(--background) 54%, transparent) 0%, color-mix(in srgb, var(--background) 88%, transparent) 88%)" }
			: preset === "frosted"
				? { background: "linear-gradient(to bottom, color-mix(in srgb, var(--background) 48%, transparent) 0%, color-mix(in srgb, var(--background) 62%, transparent) 100%)" }
				: { background: "linear-gradient(to bottom, color-mix(in srgb, var(--background) 58%, transparent) 0%, color-mix(in srgb, var(--background) 70%, transparent) 52%, color-mix(in srgb, var(--background) 82%, transparent) 100%)" }
		: preset === "vignette"
			? { background: "radial-gradient(ellipse 78% 70% at 50% 52%, color-mix(in srgb, var(--background) 18%, transparent) 0%, color-mix(in srgb, var(--background) 72%, transparent) 68%, color-mix(in srgb, var(--background) 92%, transparent) 100%)" }
			: preset === "grain"
				? { background: "linear-gradient(135deg, color-mix(in srgb, var(--background) 46%, transparent) 0%, color-mix(in srgb, var(--background) 52%, transparent) 55%, color-mix(in srgb, var(--background) 64%, transparent) 100%)" }
				: preset === "frosted"
					? { background: "linear-gradient(to bottom, color-mix(in srgb, var(--background) 26%, transparent) 0%, color-mix(in srgb, var(--background) 44%, transparent) 65%, color-mix(in srgb, var(--background) 62%, transparent) 100%)" }
					: { background: "linear-gradient(to bottom, color-mix(in srgb, var(--background) 34%, transparent) 0%, color-mix(in srgb, var(--background) 42%, transparent) 55%, color-mix(in srgb, var(--background) 68%, transparent) 100%)" };

	return <div aria-hidden="true" className="chat-backdrop pointer-events-none absolute inset-0 -z-10 overflow-hidden select-none">
		<img src={src} alt="" className={imgClass} decoding="async" />
		<div className="absolute inset-0" style={scrimStyle} />
		{preset === "grain" && <div className="chat-grain-overlay absolute inset-0" />}
	</div>;
}

// Chat-top veil. Opaque window background across `--chat-header-h`,
// then fades to transparent over `--chat-fade-h`.
const chatVeil = "linear-gradient(to bottom, var(--veil-solid) 0px, var(--veil-solid) var(--chat-header-h), var(--veil-transparent) var(--chat-content-top))";

const ACTIVE = new Set(["open", "running", "waiting_user"]);
type SidebarView = "chat" | NavTarget | "task";
export type AppRoute =
	| { kind: "chat" }
	| { kind: NavTarget }
	| { kind: "task"; taskId: string };
const PAGE_TITLES: Record<NavTarget, string> = {
	library: "Library",
	automation: "自动化",
	connectors: "连接器",
};

export default function App() {
	const data = useWorkspace();
	const [collapsed, setCollapsed] = useState(() => window.matchMedia("(max-width: 760px)").matches);
	const [mailCardId, setMailCardId] = useState<string | null>(null);
	const [settings, setSettings] = useState<SettingsPage | null>(null);
	const [inboxOpen, setInboxOpen] = useState(false);
	const [searchOpen, setSearchOpen] = useState(false);
	const [draftRequest, setDraftRequest] = useState<DraftRequest | null>(null);
	const [docPath, setDocPath] = useState<string | null>(null);
	const [panelMaximized, setPanelMaximized] = useState(false);
	const [background, setBackground] = useState<string | null>(null);
	const [browserClosed, setBrowserClosed] = useState(false);
	const [sending, setSending] = useState(false);
	const [stopping, setStopping] = useState(false);
	const [view, setView] = useState<SidebarView>("chat");
	const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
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
	const [chatBg, setChatBg] = useState<ChatBgPreset>(() => readChatBg());
	const [chatWallpaper, setChatWallpaper] = useState<ChatWallpaperId>(() => readChatWallpaper());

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

	const handleChatBgChange = useCallback((next: ChatBgPreset) => {
		setChatBg(applyChatBg(next));
	}, []);

	const handleChatWallpaperChange = useCallback((next: ChatWallpaperId) => {
		setChatWallpaper(applyChatWallpaper(next));
	}, []);

	const wallpaperSrc = chatWallpaperSrc(chatWallpaper);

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

	const handleSidebarResizeStart = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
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
			}
		};
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, []);

	const running = data.tasks.find(item => !["cancelled", "completed", "waiting_user", "failed"].includes(item.task.status)
		&& (item.task.status === "running" || item.runs.some(run => run.status === "running" || run.status === "pending")));
	const thinking = sending || data.conversation.thinking;
	const state: BotState = thinking ? "thinking" : data.conversation.failed || data.pending.some(card => ["attention", "connection", "error"].includes(card.kind)) ? "stuck"
		: running || data.conversation.working ? "working" : data.pending.length || data.conversation.waiting ? "waiting" : "idle";
	const { count: approvalCount, waiting: approvalDot } = data.approvalAttention;
	const activeTasks = useMemo(() => data.tasks.filter(item => ACTIVE.has(item.task.status)
		&& (item.task.status === "running" || item.runs.some(run => run.status === "running" || run.status === "pending"))), [data.tasks]);
	const topBallsVisible = collapsed && activeTasks.length > 0;
	const [renderTopBalls, setRenderTopBalls] = useState(topBallsVisible);
	useEffect(() => {
		if (topBallsVisible) {
			setRenderTopBalls(true);
			return;
		}
		const timer = window.setTimeout(() => setRenderTopBalls(false), 150);
		return () => window.clearTimeout(timer);
	}, [topBallsVisible]);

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
	const usagePauses = useMemo(() => activeUsagePauses(data.events), [data.events]);
	const route: AppRoute = view === "task" && selectedTaskId
		? { kind: "task", taskId: selectedTaskId }
		: { kind: view === "task" ? "chat" : view };

	const mailCard = mailCardId ? data.cards.find(card => card.id === mailCardId) ?? null : null;
	const panelContent: PanelContent | null = docPath ? { kind: "document", path: docPath }
		: mailCard ? { kind: "mail", card: mailCard }
			: browserActive && !browserClosed ? { kind: "browser" }
				: route.kind === "task" ? { kind: "task", taskId: route.taskId } : null;

	function openTask(taskId: string) {
		setSelectedTaskId(taskId);
		switchView("task");
		void data.loadTaskDetail(taskId);
	}
	const openArtifact = useCallback((path: string) => { setDocPath(path); setPanelMaximized(false); }, []);
	function closePanel() { setDocPath(null); setMailCardId(null); setBrowserClosed(true); setPanelMaximized(false); }

	function startPrompt(template: string) {
		setDraftRequest({ key: Date.now(), text: template });
		switchView("chat");
	}

	function handleCreateFromTopBar() {
		startPrompt(AUTOMATION_PROMPT_TEMPLATE);
	}

	async function toggleAutomation(item: AutomationItem) {
		setActionError(null);
		try {
			await patchAutomation(item.id, { enabled: !item.enabled });
			await data.refresh();
		} catch (exc) {
			setActionError(errorText(exc));
		}
	}
	async function editDeterministicRule(item: AutomationItem, deterministic: boolean) {
		const source = item.trigger.source;
		if (item.trigger_kind !== "event" || typeof source !== "string") return;
		await patchAutomation(item.id, { trigger: { ...item.trigger, source, deterministic } });
		await data.refresh();
	}
	async function reanchorAutomationRule(item: AutomationItem) {
		if (!item.reanchor_message_id) return;
		if (!window.confirm(`确认将“${item.reanchor_quote ?? ""}”绑定为自动化设定吗？`)) return;
		setActionError(null);
		try {
			await reanchorAutomation(item.id, item.reanchor_message_id);
			await data.refresh();
		} catch (exc) {
			setActionError(errorText(exc));
		}
	}
	async function convertAutomationToReminder(item: AutomationItem) {
		setActionError(null);
		try {
			const prompt = typeof item.action.prompt === "string" ? item.action.prompt : item.name;
			const conversationId = [item.action.conversation_id, item.trigger.conversation_id]
				.find((id): id is string => typeof id === "string" && Boolean(id.trim()));
			await patchAutomation(item.id, {
				action: { text: prompt, conversation_id: conversationId },
			});
			await data.refresh();
		} catch (exc) {
			setActionError(errorText(exc));
		}
	}
	async function stop() {
		if (!running || stopping) return;
		setStopping(true); setActionError(null);
		try { await data.act(running.task.id, { action: "cancel" }); }
		catch (exc) { setActionError(errorText(exc)); }
		finally { setStopping(false); }
	}

	// Center x of the chat column within <main> so the single Router avatar
	// tracks the chat column cleanly even when RightPanel is open.
	// Center x of the chat column within <main> so the single Router avatar
	// tracks the chat column cleanly even when a split RightPanel is open.
	// Single-Task progress floats cleanly on the right without splitting the grid.
	const splitRightPanel = Boolean(panelContent && panelContent.kind !== "task");
	const chatCenterLeft = splitRightPanel
		? panelMaximized
			? "calc(19.2308% - 22px)"
			: "calc((100% - 320px) / 2 - 22px)"
		: "calc(50% - 22px)";
	const cornerRight = desktop ? "calc(12px + 8rem)" : "12px";
	const avatarStyle: CSSProperties = view === "chat"
		? { left: chatCenterLeft, top: 14, width: 44, height: 44 }
		: { left: `calc(100% - ${cornerRight} - 28px)`, top: 10, width: 28, height: 28 };
	const topCreateVisible = view === "automation";
	const rightPanelHeaderReserve = (desktop ? 136 : 12) + (view !== "chat" ? 36 : 0) + (topCreateVisible ? 36 : 0);
	const topBarRightReserve = splitRightPanel
		? (panelMaximized ? "calc(61.5% + 12px)" : "332px")
		: `${rightPanelHeaderReserve}px`;
	const foregroundTask = running && background !== running.task.id ? running : null;
	const hasWorkContent = Boolean(running || state !== "idle");
	const activeBgLabel = CHAT_BG_OPTIONS.find(opt => opt.id === chatBg)?.shortLabel ?? "原图";
	const showChatConnectionStatus = !data.coreUnresponsive && (data.error || !data.connected);

	return <div
		className={`app ${collapsed ? "sidebar-collapsed" : "sidebar-expanded"} ${resizingSidebar ? "sidebar-resizing" : ""} ${searchOpen ? "search-open" : ""}`}
		style={{ "--left-w": `${sidebarWidth}px` } as CSSProperties}>
		{/* Persistent collapse/expand button (TASK-31 / TASK-32 / TASK-35): stays
		    mounted at left-3 top-2 above sidebar & docked search rail. */}
		<button type="button" onClick={() => setCollapsed(value => !value)}
			aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"} aria-expanded={!collapsed}
			className="sidebar-toggle absolute left-3 top-2 z-[65] flex size-8 items-center justify-center rounded-[10px] text-dim transition-colors duration-150 hover:bg-foreground/[0.07] hover:text-ink">
			<Icon name={collapsed ? "expand" : "collapse"} size={16} />
		</button>
		<WindowControls />
		{(coreFailure || coreInfo) && <div role={coreFailure ? "alert" : "status"}
			className="fixed left-1/2 top-12 z-[100] max-h-[50vh] w-max max-w-[calc(100%-2rem)] -translate-x-1/2 overflow-auto rounded-xl border border-border bg-popover px-4 py-3 text-sm text-popover-foreground shadow-xl">
			{coreFailure && <div className="whitespace-pre-wrap break-all">{coreFailure}</div>}
			{coreInfo && <div className="break-all">{coreInfo}</div>}
			<button type="button" className="text-dim underline" onClick={() => { setCoreFailure(null); setCoreInfo(null); }}>关闭</button>
		</div>}
		<Sidebar view={view} collapsed={collapsed}
			width={sidebarWidth} resizing={resizingSidebar}
			activeTasks={activeTasks} selectedTaskId={selectedTaskId}
			onGoChat={() => switchView("chat")}
			onNavigate={switchView} onSelectTask={openTask} onOpenSearch={() => setSearchOpen(true)}
			onResizeStart={handleSidebarResizeStart} onResizeReset={handleSidebarResizeReset} />

		{/* Persistent bottom-left Settings badge: circular badge that stays
		    mounted in place across sidebar expand/collapse so it never flickers;
		    collapsed mode shows only Settings at bottom-left. */}
		<button type="button" onClick={() => setSettings("settings")} aria-label="设置"
			className="sidebar-settings-toggle absolute bottom-2 left-3 z-50 flex size-8 items-center justify-center rounded-full border border-foreground/[0.14] bg-foreground/[0.06] text-ink/85 transition-colors duration-150 hover:bg-foreground/[0.11] hover:text-ink">
			<Icon name="settings" size={15} />
		</button>

		{!collapsed && <button type="button" className="sidebar-scrim" aria-label="收起侧边栏" onClick={() => setCollapsed(true)} />}
		<main className="relative col-start-2 row-start-1 min-h-0 min-w-0 overflow-x-clip">
			{/* Single unified top bar row (TASK-34 / TASK-35): z-[60] beats chat headers/veils;
			    when collapsed, pl-12 clears the persistent left-3 collapse toggle (or
			    clears the open left search rail cleanly). Only the middle flex-1 spacer drags. */}
			<div className={`pointer-events-none absolute inset-x-0 top-0 z-[60] flex h-10 items-center gap-2 pt-2 transition-[padding] duration-200 ease-out ${collapsed ? "pl-12" : "pl-3"}`}
				style={{ paddingRight: topBarRightReserve }}>
				<div className="pointer-events-auto flex min-w-0 shrink items-center gap-1.5">
					{collapsed && <button type="button" aria-label="搜索" onClick={() => setSearchOpen(true)}
						className="mr-1.5 flex size-8 shrink-0 items-center justify-center rounded-[10px] text-dim transition-colors duration-150 hover:bg-foreground/[0.07] hover:text-ink sidebar-top-search">
						<Icon name="search" size={16} />
					</button>}
					<button type="button" aria-label="收件箱" onClick={() => { setInboxOpen(true); void data.refresh(); }}
						className="flex size-8 shrink-0 items-center justify-center rounded-[10px] text-dim transition-colors hover:bg-foreground/[0.07] hover:text-ink">
						<Inbox size={16} aria-hidden="true" />
					</button>
					{view === "task" && selectedTask && <div key={`task-title:${selectedTask.id}`}
						className="task-title-enter flex min-w-0 max-w-[260px] shrink items-center gap-2">
						<TaskBall working={selectedTask.status === "running" && !usagePauses.has(selectedTask.id)} color={taskBallColor(selectedTask.id)} size={18} />
						<h1 className="pageview-title truncate text-[15px] font-semibold leading-none text-ink">{selectedTask.goal}</h1>
						{usagePauses.has(selectedTask.id) && <span className="shrink-0 text-xs text-warning">用量暂停</span>}
					</div>}
					{view !== "chat" && view !== "task" && <h1 className="pageview-title shrink-0 text-[15px] font-semibold leading-none text-ink">
						{PAGE_TITLES[view]}
					</h1>}
					{renderTopBalls && <div className={`transition-opacity duration-150 ease-out ${topBallsVisible ? "task-balls-fade-in opacity-100" : "pointer-events-none opacity-0"}`}>
						<TaskBallMenu activeTasks={activeTasks} details={data.details} events={data.events} onSelectTask={openTask} />
					</div>}
				</div>
				<div className="pointer-events-auto h-full min-w-3 flex-1" data-tauri-drag-region={desktop || undefined} aria-hidden="true" />
				{view === "chat" && (() => {
					const nextMode: ThemeMode = theme === "dark" ? "light" : "dark";
					const canToggleVariant = themeSupportsMode(colorTheme, nextMode);
					const isDefaultColor = colorTheme === DEFAULT_COLOR_THEME_ID;
					const lightLabel = isDefaultColor ? "纯白" : "亮色";
					const darkLabel = isDefaultColor ? "纯黑" : "暗色";
					return (
					<div className="pointer-events-auto flex shrink-0 items-center gap-1.5">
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
						<DropdownMenu>
							<DropdownMenuTrigger asChild>
								<Button type="button" variant="ghost" size="sm" aria-label="切换聊天背景">
									<Icon name="image" size={14} />
									<span className="hidden sm:inline">{activeBgLabel}</span>
								</Button>
							</DropdownMenuTrigger>
							<DropdownMenuContent align="end" sideOffset={6} className="w-48 border-border">
								<DropdownMenuLabel className="text-[11px] font-medium text-dim">视觉风格</DropdownMenuLabel>
								<DropdownMenuRadioGroup value={chatBg} onValueChange={value => handleChatBgChange(value as ChatBgPreset)}>
									{CHAT_BG_OPTIONS.map(opt => <DropdownMenuRadioItem key={opt.id} value={opt.id} className="text-xs">
										{opt.label}
									</DropdownMenuRadioItem>)}
								</DropdownMenuRadioGroup>
								{chatBg !== "photo" && chatBg !== "none" && <>
									<DropdownMenuSeparator />
									<DropdownMenuLabel className="text-[11px] font-medium text-dim">背景图片</DropdownMenuLabel>
									<DropdownMenuRadioGroup value={chatWallpaper} onValueChange={value => handleChatWallpaperChange(value as ChatWallpaperId)}>
										{CHAT_WALLPAPERS.map(wallpaper => <DropdownMenuRadioItem key={wallpaper.id} value={wallpaper.id} className="text-xs">
											{wallpaper.label}
										</DropdownMenuRadioItem>)}
									</DropdownMenuRadioGroup>
								</>}
							</DropdownMenuContent>
						</DropdownMenu>
					</div>
					);
				})()}
			</div>

			{/* Single persistent Router avatar (TASK-31 / TASK-32): glides smoothly
			    via FLIP between chat-top center (44px, >=14px halo clearance from
			    window top) and top-right aligned cleanly with window controls. */}
			<div ref={avatarRef} style={avatarStyle}
				className={`router-avatar-slot absolute z-50 flex items-center justify-center ${view === "chat" ? "pointer-events-none" : "pointer-events-auto"}`}>
				{view === "chat"
					? <Avatar state={state} size={44} badge={approvalCount} />
					: <button type="button" className="router-avatar flex size-7 items-center justify-center rounded-full outline-none transition-opacity duration-150 hover:opacity-80 focus-visible:ring-2 focus-visible:ring-ring"
						aria-label={approvalCount ? `回到聊天，${approvalCount} 项逾期待审批` : approvalDot ? "回到聊天，有待审批" : "回到聊天"}
						onClick={() => switchView("chat")}>
						<Avatar state={approvalDot ? "waiting" : state} size={26} badge={approvalCount} dot={approvalDot} />
					</button>}
			</div>

			{/* Top-bar "+" create action (TASK-31): placed in the window top bar
			    on pages that support creation; inserts a prompt template into Chat. */}
			{topCreateVisible && <div style={{ right: `calc(${cornerRight} + 36px)` }}
				className="bar-fade-enter absolute top-2 z-50 flex h-8 items-center">
				<button type="button" aria-label="新建自动化"
					onClick={handleCreateFromTopBar}
					className="flex size-8 items-center justify-center rounded-full text-dim transition-colors duration-150 hover:bg-foreground/[0.07] hover:text-ink">
					<Icon name="plus" size={16} />
				</button>
			</div>}

			<div className={`grid h-full min-h-0 min-w-0 ${splitRightPanel ? panelMaximized ? "grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]" : "grid-cols-[minmax(0,1fr)_320px]" : "grid-cols-[minmax(0,1fr)]"}`}>
				{(view === "library" || view === "automation" || view === "connectors") && <PageView key={view} kind={view} tasks={data.tasks}
					archivedTasks={data.archivedTasks} automations={data.automations}
					onTask={openTask} onToggleAutomation={item => void toggleAutomation(item)}
					onReanchorAutomation={item => void reanchorAutomationRule(item)}
					onConvertAutomationToReminder={item => void convertAutomationToReminder(item)}
					onDeterministicRule={editDeterministicRule} />}
				{view === "task" && selectedTaskId && <div className="relative flex min-h-0 min-w-0 flex-col">
					<div aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 z-30 h-[calc(var(--titlebar-h)+16px)]"
						style={{ background: "linear-gradient(to bottom, var(--veil-solid) 0px, var(--veil-solid) var(--titlebar-h), var(--veil-transparent) 100%)" }} />
					<TaskDetail taskId={selectedTaskId} detail={selectedTaskDetail} taskView={selectedTaskView}
						liveEvents={data.events} decisions={data.decisions}
						onDecide={data.decide} onOpenArtifact={openArtifact}
						onSendInstruction={data.sendTaskInstruction} />
				</div>}
				{view === "chat" && <section className="conversation view-enter relative isolate flex min-h-0 min-w-0 flex-col" data-chat-bg={chatBg} aria-label="聊天">
					<ChatBackdrop preset={chatBg} theme={theme} src={wallpaperSrc} />
					<div data-chat-veil="" aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 z-40 h-[var(--chat-content-top)]"
						style={{ background: chatVeil }} />
					<header className="pointer-events-none absolute inset-x-0 top-0 z-50 flex h-[var(--chat-header-h)] flex-col items-center pt-[14px]">
						{/* Spacer reserving exact vertical height for the floating persistent Router avatar. */}
						<div className="h-[44px] w-[44px] shrink-0" aria-hidden="true" />
						<div className="chat-status-capsule pointer-events-auto mt-1.5 inline-flex min-h-[30px] max-w-[min(460px,calc(100%-32px))] items-center justify-center gap-2 rounded-full border border-[var(--capsule-border)] bg-[var(--capsule-bg)] px-3.5 py-1 text-[12.5px] shadow-[var(--capsule-shadow)] transition-all duration-150">
							{!hasWorkContent ? <>
								<span className="font-medium leading-tight tracking-[-0.01em] text-ink">Lavender</span>
								<span className="text-dim/55" aria-hidden="true">·</span>
								<span className="text-dim" role="status">{stateLabels[state]}</span>
							</> : <>
								<span className="breathe size-1.5 shrink-0 rounded-full bg-bot" aria-hidden="true" />
								{foregroundTask ? <button type="button" onClick={() => openTask(foregroundTask.task.id)}
									className="min-w-0 max-w-[240px] truncate font-medium leading-tight text-ink transition-colors hover:text-bot">
									{foregroundTask.task.goal}
								</button> : running ? <button type="button" onClick={() => openTask(running.task.id)}
									className="min-w-0 max-w-[200px] truncate font-medium leading-tight text-ink/90 transition-colors hover:text-bot">
									{running.task.goal}
								</button> : null}
								<span className="shrink-0 text-dim" role="status">
									{running ? (foregroundTask ? `· ${stateLabels[state]}` : "· 后台中") : stateLabels[state]}
								</span>
								{running && <>
									<span aria-hidden="true" className="shrink-0 text-dim/35">|</span>
									{foregroundTask && <button type="button" className="shrink-0 text-dim transition-colors hover:text-ink" onClick={() => setBackground(running.task.id)}>转后台</button>}
									<button type="button" className="shrink-0 text-dim transition-colors hover:text-ink" disabled={stopping} onClick={() => void stop()}>{stopping ? "停止中…" : "停止"}</button>
								</>}
							</>}
						</div>
					</header>
					{(showChatConnectionStatus || actionError) && <div className={`pointer-events-none absolute inset-x-0 z-50 ${data.coreUnresponsive ? "top-[calc(var(--chat-header-h)+2rem)]" : "top-[var(--chat-header-h)]"}`}>
						<div className="chat-column flex flex-col items-center gap-2">
							{showChatConnectionStatus && <span className="pointer-events-auto flex items-center gap-3 rounded-full border border-border bg-popover px-3 py-1 text-xs text-dim shadow-md" role="status">
								<span>{data.error ? "暂时无法同步，请检查服务连接。" : data.loading ? "正在连接…" : "连接已断开，正在重连…"}</span>
								{data.error && <button type="button" className="text-dim underline underline-offset-2 hover:text-ink" onClick={() => void data.refresh()}>重试</button>}
							</span>}
							{actionError && <span role="alert" className="pointer-events-auto max-w-full truncate rounded-full border border-border bg-popover px-3 py-1 text-xs text-ink shadow-md">{actionError}</span>}
						</div>
					</div>}
					<Chat events={data.events} activities={data.activities} providerWaits={data.providerWaits} tasks={data.tasks} thinking={thinking} draftRequest={draftRequest}
						decisions={data.decisions}
						onDecide={data.decide} onDraftConsumed={() => setDraftRequest(null)}
						onSelectTask={openTask}
						onOpenArtifact={openArtifact} onSending={setSending} onEvent={data.ingest} />
				</section>}
				{panelContent && <RightPanel content={panelContent} task={selectedTaskView} detail={selectedTaskDetail}
					liveEvents={data.events} decisions={data.decisions}
					headerRightReserve={rightPanelHeaderReserve}
					onDecide={data.decide} onConnect={() => switchView("connectors")} onOpenArtifact={openArtifact}
					maximized={panelMaximized} onToggleMaximize={() => setPanelMaximized(value => !value)}
					onClose={closePanel} />}
			</div>
		</main>
		{data.coreUnresponsive && <div className={`pointer-events-none absolute inset-x-0 z-[80] col-start-2 row-start-1 flex justify-center px-3 ${view === "chat" ? "top-[var(--chat-header-h)]" : "top-[var(--titlebar-h)]"}`}>
			<span className="rounded-full border border-border bg-popover px-3 py-1 text-xs text-dim shadow-md" role="status">核心无响应，请重启</span>
		</div>}
		{inboxOpen && <InboxDialog inbox={data.inbox} error={data.error} onRefresh={data.refresh}
			onTask={taskId => { setInboxOpen(false); openTask(taskId); }} onClose={() => setInboxOpen(false)} />}
		{settings && <SettingsDialog page={settings} connected={data.connected} demoEnabled={data.demoEnabled} onToggleDemo={data.setDemoEnabled} theme={theme} onChangeTheme={handleThemeChange} colorTheme={colorTheme} onChangeColorTheme={handleColorThemeChange} chatBg={chatBg} onChangeChatBg={handleChatBgChange} chatWallpaper={chatWallpaper} onChangeChatWallpaper={handleChatWallpaperChange} onClose={() => setSettings(null)} />}
		<UsageGuardNotices pauses={usagePauses} events={data.events} />
		<SearchDialog open={searchOpen} collapsed={collapsed} onOpenChange={setSearchOpen}
			tasks={data.tasks} archivedTasks={data.archivedTasks}
			automations={data.automations} events={data.events}
			onSelectTask={openTask} onNavigate={switchView}
			onGoChat={() => switchView("chat")} onOpenSettings={setSettings} />
	</div>;
}
