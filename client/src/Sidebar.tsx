import { useEffect, useMemo, useState } from "react";
import { ChevronRight, Folder, FolderGit2, FolderKanban, FolderPlus, Layers, MessageSquarePlus, Newspaper, Plug, Plus, Search, Settings, Trash2, Zap } from "lucide-react";
import { desktop } from "./WindowControls";
import { errorText } from "./workspaceModel";
import { groupThreadsByFolder, threadMetaLabel } from "./v5WorkspaceModel";
import { threadRuntimeLabel } from "./threadRuntimeModel";
import { cn } from "@/lib/utils";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Sidebar as ShadcnSidebar, SidebarContent, SidebarFooter, SidebarHeader, SidebarProvider, SidebarRail, SidebarTrigger, useSidebar } from "@/components/ui/sidebar";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { CreateThreadDialog } from "./CreateThreadDialog";
import { RegisterFolderDialog } from "./RegisterFolderDialog";
import { THREAD_STATUS_LABELS, ThreadStatusBall, formatThreadTime } from "./SidebarHelpers";
import type { NavTarget, SettingsPage, SidebarProps, SidebarTab } from "./SidebarHelpers";

export type { NavTarget, SettingsPage, SidebarTab };

export const SIDEBAR_DEFAULT_WIDTH = 256;
export const SIDEBAR_MIN_WIDTH = 220;
export const SIDEBAR_MAX_WIDTH = 320;

function SidebarInner({
	view, collapsed, onToggleCollapsed, folders = [], threads = [], panels = [], pendingApprovals = [], pendingApprovalTotal,
	resourceErrors, onRetryResource, workersCount = 0, selectedThreadId = null, selectedPanelId = null, width = SIDEBAR_DEFAULT_WIDTH,
	resizing = false, hideRail = false, onGoChat, onNavigate, onSelectThread = () => {}, onSelectPanel = () => {}, onOpenSearch, onOpenSettings,
	onOpenWorkers, onRegisterFolder, onRemoveFolder, onCreateThread, onResizeStart, onResizeReset,
}: SidebarProps & { hideRail?: boolean }) {
	const { isMobile } = useSidebar();
	const [activeTab, setActiveTab] = useState<SidebarTab>("threads");
	const [folderOpenOverrides, setFolderOpenOverrides] = useState<Record<string, boolean>>({});
	const [registerOpen, setRegisterOpen] = useState(false);
	const [createThreadState, setCreateThreadState] = useState<{ open: boolean; folderId?: string }>({ open: false });
	const [folderActionError, setFolderActionError] = useState<string | null>(null);

	const closeMobileDrawer = () => {
		if (isMobile || (typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches)) onToggleCollapsed?.(true);
	};

	const groups = useMemo(() => groupThreadsByFolder(folders, threads), [folders, threads]);
	const pendingCount = pendingApprovalTotal ?? pendingApprovals.length;
	const inMainChat = view === "chat";
	const foldersOrThreadsError = resourceErrors?.folders ?? resourceErrors?.threads ?? null;
	const panelsError = resourceErrors?.panels ?? null;
	const workersError = resourceErrors?.workers ?? null;
	const openCreateThreadDialog = (folderId?: string) => setCreateThreadState({ open: true, folderId });

	async function handleDeleteFolder(folderId: string) {
		if (!onRemoveFolder) return;
		setFolderActionError(null);
		try {
			await onRemoveFolder(folderId);
		} catch (exc) {
			setFolderActionError(errorText(exc));
		}
	}

	return (
		<ShadcnSidebar collapsible="none" className="w-[var(--left-w)]">
			<SidebarHeader className="p-0">
				<div className="flex h-11 shrink-0 items-center justify-between gap-1 px-2.5">
					<Tooltip delayDuration={380}>
						<TooltipTrigger asChild>
							<Button type="button" variant={inMainChat ? "secondary" : "ghost"} size="sm"
								onClick={() => { onGoChat?.(); closeMobileDrawer(); }}
								className="group/home min-w-0 justify-start gap-2 text-left">
								<span aria-hidden="true" className="flex size-5 shrink-0 items-center justify-center rounded-sm bg-foreground text-xs font-semibold leading-none text-background">L</span>
								<span className="truncate text-sm font-semibold">Lavender</span>
								{inMainChat ? (
									<span aria-hidden="true" className="size-1.5 shrink-0 rounded-full bg-sidebar-foreground/55" />
								) : (
									<span className="shrink-0 text-xs font-normal text-muted-foreground opacity-0 transition-opacity group-hover/home:opacity-100">← 主聊</span>
								)}
							</Button>
						</TooltipTrigger>
						<TooltipContent side="right">回到主聊天 · Ctrl+0</TooltipContent>
					</Tooltip>
					<span className="h-7 min-w-1 flex-1" data-tauri-drag-region={desktop || undefined} aria-hidden="true" />
					<div className="flex shrink-0 items-center gap-0.5">
						<Button type="button" variant="ghost" size="icon-xs" aria-label="搜索" onClick={() => onOpenSearch?.()} className="text-muted-foreground">
							<Search className="size-4" strokeWidth={1.75} />
						</Button>
						<DropdownMenu>
							<Tooltip delayDuration={380}>
								<TooltipTrigger asChild>
									<DropdownMenuTrigger asChild>
										<Button type="button" variant="ghost" size="icon-xs" aria-label="新建" className="text-muted-foreground">
											<Plus className="size-4" strokeWidth={1.75} />
										</Button>
									</DropdownMenuTrigger>
								</TooltipTrigger>
								<TooltipContent side="bottom">新建线程 / 登记文件夹</TooltipContent>
							</Tooltip>
							<DropdownMenuContent align="end" className="min-w-40">
								<DropdownMenuItem onSelect={() => (folders.length === 0 ? setRegisterOpen(true) : openCreateThreadDialog())}>
									<MessageSquarePlus className="size-4" strokeWidth={1.75} /><span>新建线程</span>
								</DropdownMenuItem>
								<DropdownMenuItem onSelect={() => setRegisterOpen(true)}>
									<FolderPlus className="size-4" strokeWidth={1.75} /><span>登记文件夹</span>
								</DropdownMenuItem>
							</DropdownMenuContent>
						</DropdownMenu>
						<SidebarTrigger aria-label="折叠侧栏" onClick={isMobile ? (event) => { event.preventDefault(); onToggleCollapsed?.(!collapsed); } : undefined} className="text-muted-foreground" />
					</div>
				</div>
			</SidebarHeader>

			<SidebarContent className="px-2.5 py-1.5">
				{folderActionError && (
					<Alert variant="destructive" className="mb-2">
						<AlertDescription className="text-xs">
							<div className="flex w-full items-center justify-between gap-2">
								<span className="min-w-0 flex-1 truncate">{folderActionError}</span>
								<Button type="button" variant="outline" size="xs" onClick={() => setFolderActionError(null)}>关闭</Button>
							</div>
						</AlertDescription>
					</Alert>
				)}
				{activeTab === "threads" ? (
					<div aria-label="文件夹与线程" className="flex flex-col gap-3">
						{foldersOrThreadsError && (
							<Alert variant="destructive">
								<AlertDescription className="text-xs">
									<div className="flex w-full items-center justify-between gap-2">
										<span className="min-w-0 flex-1 break-words">
											{foldersOrThreadsError.restrictedLocal ? "仅本地可访问文件夹/线程（403）" : "工作区同步失败"}：{foldersOrThreadsError.message}
										</span>
										{onRetryResource && <Button type="button" variant="outline" size="xs" onClick={() => onRetryResource()}>重试</Button>}
									</div>
								</AlertDescription>
							</Alert>
						)}
						{groups.length === 0 ? (
							<div className="flex flex-col items-center justify-center gap-1 rounded-lg px-3 py-8 text-center">
								<p className="text-sm font-medium text-sidebar-foreground">
									{foldersOrThreadsError ? (foldersOrThreadsError.restrictedLocal ? "当前访问受限（403）" : "文件夹与线程加载失败") : "还没有登记文件夹"}
								</p>
								<p className="text-xs leading-relaxed text-muted-foreground">
									{foldersOrThreadsError ? foldersOrThreadsError.message : "登记本地代码仓库或工作目录后，可在其下创建线程。"}
								</p>
								{foldersOrThreadsError ? (onRetryResource && <Button type="button" variant="outline" size="sm" onClick={() => onRetryResource()} className="mt-3">重试</Button>) : (
									<Button type="button" variant="outline" size="sm" onClick={() => setRegisterOpen(true)} className="mt-3">
										<FolderPlus className="size-4" strokeWidth={1.75} /><span>登记文件夹</span>
									</Button>
								)}
							</div>
						) : (
							groups.map((group) => {
								const expanded = folderOpenOverrides[group.folder.id] ?? group.defaultExpanded;
								const FolderGlyph = group.threads.some((t) => t.role === "writer" || t.role === "reviewer") ? FolderGit2 : Folder;
								return (
									<Collapsible key={group.folder.id} open={expanded} onOpenChange={(next) => setFolderOpenOverrides((prev) => ({ ...prev, [group.folder.id]: next }))} className="group/folder flex flex-col">
										<div className="group/folder-row flex h-8 items-center gap-1 rounded-md px-1 hover:bg-sidebar-accent">
											<Tooltip delayDuration={380}>
												<TooltipTrigger asChild>
													<CollapsibleTrigger asChild>
														<Button type="button" variant="ghost" size="sm" className="min-w-0 flex-1 justify-start gap-1.5 text-left">
															<ChevronRight aria-hidden="true" strokeWidth={1.75} className={cn("size-3.5 shrink-0 transition-transform", expanded && "rotate-90")} />
															<FolderGlyph aria-hidden="true" strokeWidth={1.75} className="size-4 shrink-0" />
															<span className="min-w-0 flex-1 truncate text-sm font-medium">{group.displayName}</span>
														</Button>
													</CollapsibleTrigger>
												</TooltipTrigger>
												<TooltipContent side="right" className="max-w-64 break-all">{group.folder.root_path}</TooltipContent>
											</Tooltip>
											<div className="flex shrink-0 items-center gap-0.5">
												{!expanded && group.threads.length > 0 && <Badge variant="secondary" className="tabular-nums group-hover/folder-row:hidden">{group.threads.length}</Badge>}
												<Button type="button" variant="ghost" size="icon-xs" aria-label={`在 ${group.displayName} 中新建线程`} onClick={(event) => { event.stopPropagation(); openCreateThreadDialog(group.folder.id); }} className="hidden group-hover/folder-row:inline-flex focus-visible:inline-flex">
													<Plus className="size-3.5" strokeWidth={1.75} />
												</Button>
												{group.threads.length === 0 && (
													<Button type="button" variant="ghost" size="icon-xs" aria-label={`移除文件夹 ${group.displayName}`} onClick={(event) => { event.stopPropagation(); void handleDeleteFolder(group.folder.id); }} className="hidden text-destructive group-hover/folder-row:inline-flex focus-visible:inline-flex">
														<Trash2 className="size-3.5" strokeWidth={1.75} />
													</Button>
												)}
											</div>
										</div>
										<CollapsibleContent className="relative mt-0.5 flex flex-col gap-0.5 pl-6">
											<span aria-hidden="true" className="pointer-events-none absolute top-0.5 bottom-0.5 left-4 w-px bg-sidebar-border" />
											{group.threads.length === 0 ? (
												<Button type="button" variant="ghost" size="sm" onClick={() => openCreateThreadDialog(group.folder.id)} className="justify-start text-xs text-muted-foreground">
													<span className="truncate">暂无线程 · 点击新建</span>
												</Button>
											) : group.threads.map((thread) => {
												const isActive = view === "thread" && selectedThreadId === thread.id;
												const meta = threadMetaLabel(thread);
												const statusLabel = THREAD_STATUS_LABELS[thread.status] ?? thread.status;
												return (
													<Tooltip key={thread.id} delayDuration={380}>
														<TooltipTrigger asChild>
															<Button type="button" variant={isActive ? "secondary" : "ghost"} size="sm" aria-current={isActive ? "page" : undefined} onClick={() => { onSelectThread(thread.id); closeMobileDrawer(); }} className="group/thread w-full min-w-0 items-center justify-start gap-2 text-left">
																<span className="flex size-4 shrink-0 items-center justify-center"><ThreadStatusBall thread={thread} /></span>
																<span className="min-w-0 flex-1 truncate text-sm">{thread.goal}</span>
																<Badge variant="outline">{threadRuntimeLabel(thread.adapter)}</Badge>
																<span className="shrink-0 text-xs text-muted-foreground tabular-nums opacity-0 transition-opacity group-hover/thread:opacity-100">{meta}</span>
															</Button>
														</TooltipTrigger>
														<TooltipContent side="right" className="max-w-64">
															<div className="font-medium text-foreground">{thread.goal}</div>
															<div className="mt-0.5 text-xs text-muted-foreground tabular-nums">{meta} · {statusLabel} · {formatThreadTime(thread.created_at)}</div>
														</TooltipContent>
													</Tooltip>
												);
											})}
										</CollapsibleContent>
									</Collapsible>
								);
							})
						)}
					</div>
				) : (
					<div aria-label="R 的产出" className="flex flex-col gap-5">
						<section className="flex flex-col gap-0.5">
							<div className="px-2 pb-1 text-xs font-medium text-muted-foreground">面板</div>
							{panelsError && (
								<Alert variant="destructive" className="mb-1">
									<AlertDescription className="text-xs">
										<div className="flex w-full items-center justify-between gap-2">
											<span className="min-w-0 flex-1 break-words">{panelsError.restrictedLocal ? "仅本地可访问面板（403）" : "面板加载失败"}</span>
											{onRetryResource && <Button type="button" variant="outline" size="xs" onClick={() => onRetryResource()}>重试</Button>}
										</div>
									</AlertDescription>
								</Alert>
							)}
							{panels.length === 0 ? (
								<p className="px-2 py-1.5 text-xs text-muted-foreground">{panelsError ? "面板列表同步失败，请重试" : "暂无面板"}</p>
							) : panels.map((panel) => {
								const isActive = view === "panel" && selectedPanelId === panel.id;
								return (
									<Button key={panel.id} type="button" variant={isActive ? "secondary" : "ghost"} size="sm" aria-current={isActive ? "page" : undefined} onClick={() => { onSelectPanel(panel.id); closeMobileDrawer(); }} className="group/panel w-full min-w-0 justify-start gap-2 text-left">
										<Newspaper aria-hidden="true" strokeWidth={1.75} className="size-4 shrink-0" />
										<span className="min-w-0 flex-1 truncate text-sm">RSS 订阅 · {panel.id}</span>
										{panel.enabled && <span aria-hidden="true" className="size-1.5 shrink-0 rounded-full bg-status-running group-hover/panel:hidden" />}
										<span className="hidden shrink-0 text-xs text-muted-foreground tabular-nums group-hover/panel:inline">{panel.items.length} 条</span>
									</Button>
								);
							})}
						</section>
						<section className="flex flex-col gap-0.5">
							<div className="px-2 pb-1 text-xs font-medium text-muted-foreground">成果与旧记录</div>
							<Button type="button" variant={view === "library" ? "secondary" : "ghost"} size="sm" aria-current={view === "library" ? "page" : undefined} onClick={() => { onNavigate("library"); closeMobileDrawer(); }} className="w-full min-w-0 justify-start gap-2 text-left">
								<Layers aria-hidden="true" strokeWidth={1.75} className="size-4 shrink-0" /><span className="min-w-0 flex-1 truncate text-sm">成果与历史任务</span>
							</Button>
							<Button type="button" variant={view === "automation" ? "secondary" : "ghost"} size="sm" aria-current={view === "automation" ? "page" : undefined} onClick={() => { onNavigate("automation"); closeMobileDrawer(); }} className="w-full min-w-0 justify-start gap-2 text-left">
								<Zap aria-hidden="true" strokeWidth={1.75} className="size-4 shrink-0" /><span className="min-w-0 flex-1 truncate text-sm">自动化</span>
							</Button>
							<Button type="button" variant={view === "connectors" ? "secondary" : "ghost"} size="sm" aria-current={view === "connectors" ? "page" : undefined} onClick={() => { onNavigate("connectors"); closeMobileDrawer(); }} className="w-full min-w-0 justify-start gap-2 text-left">
								<Plug aria-hidden="true" strokeWidth={1.75} className="size-4 shrink-0" /><span className="min-w-0 flex-1 truncate text-sm">连接器</span>
							</Button>
						</section>
					</div>
				)}
			</SidebarContent>

			<SidebarFooter className="gap-0 p-0">
				<div className="px-2.5 pt-2 pb-2">
					<ToggleGroup type="single" role="tablist" aria-label="侧栏视图切换" value={activeTab} onValueChange={(value) => { if (value) setActiveTab(value as SidebarTab); }} variant="outline" size="sm" className="w-full">
						<ToggleGroupItem value="threads" role="tab" aria-selected={activeTab === "threads"} className="flex-1 gap-1.5">
							<FolderKanban aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1.75} /><span>线程</span>
							{pendingCount > 0 && <Badge variant="secondary">{pendingCount}</Badge>}
						</ToggleGroupItem>
						<ToggleGroupItem value="outputs" role="tab" aria-selected={activeTab === "outputs"} className="flex-1 gap-1.5">
							<Layers aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1.75} /><span>产出</span>
						</ToggleGroupItem>
					</ToggleGroup>
				</div>
				<div className="flex h-10 items-center justify-between border-t border-sidebar-border px-2.5">
					<Button type="button" variant="ghost" size="xs" onClick={() => { onOpenSettings?.("settings"); closeMobileDrawer(); }} className="text-muted-foreground hover:text-sidebar-foreground">
						<Settings aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1.75} /><span>设置</span>
					</Button>
					<Button type="button" variant="ghost" size="xs" aria-label={workersError ? `后台 · ${workersCount}，同步失败` : `后台 · ${workersCount}`} onClick={() => { onOpenWorkers?.(); closeMobileDrawer(); }}>
						<Badge variant={workersError ? "destructive" : "secondary"}>后台 · {workersCount}</Badge>
					</Button>
				</div>
			</SidebarFooter>

			<RegisterFolderDialog open={registerOpen} onOpenChange={setRegisterOpen} onRegisterFolder={onRegisterFolder} onRegistered={(folder) => setFolderOpenOverrides((prev) => ({ ...prev, [folder.id]: true }))} />
			<CreateThreadDialog open={createThreadState.open} initialFolderId={createThreadState.folderId} folders={folders} onOpenChange={(open) => setCreateThreadState((prev) => ({ ...prev, open }))} onCreateThread={onCreateThread}
				onCreated={(detail) => { setFolderOpenOverrides((prev) => ({ ...prev, [detail.folder_id]: true })); onSelectThread(detail.id); closeMobileDrawer(); }} />
			{!collapsed && !hideRail && (
				<SidebarRail role="separator" aria-orientation="vertical" aria-label="调整侧边栏宽度" aria-valuemin={SIDEBAR_MIN_WIDTH} aria-valuemax={SIDEBAR_MAX_WIDTH} aria-valuenow={width} title={undefined}
					onClick={(event) => event.preventDefault()} onPointerDown={onResizeStart} onDoubleClick={onResizeReset}
					className={cn("sidebar-resizer right-0 left-auto z-30 w-1.5 translate-x-0 cursor-col-resize after:right-0 after:left-auto after:w-px", resizing ? "resizing after:bg-foreground/30" : "hover:after:bg-foreground/20")} />
			)}
		</ShadcnSidebar>
	);
}

export default function Sidebar(props: SidebarProps) {
	const [mobileViewport, setMobileViewport] = useState(() =>
		typeof window !== "undefined" ? window.matchMedia("(max-width: 760px)").matches : false,
	);

	useEffect(() => {
		if (typeof window === "undefined") return;
		const query = window.matchMedia("(max-width: 760px)");
		const sync = () => setMobileViewport(query.matches);
		query.addEventListener("change", sync);
		sync();
		return () => query.removeEventListener("change", sync);
	}, []);

	if (mobileViewport) {
		return (
			<Sheet open={!props.collapsed} onOpenChange={(open) => props.onToggleCollapsed?.(!open)}>
				<SheetContent side="left" showCloseButton={false}>
					<SheetHeader className="sr-only">
						<SheetTitle>侧边栏</SheetTitle>
					</SheetHeader>
					<SidebarProvider open={!props.collapsed} onOpenChange={(open) => props.onToggleCollapsed?.(!open)} className="h-full min-h-0 w-[var(--left-w)] min-w-0">
						<SidebarInner {...props} hideRail />
					</SidebarProvider>
				</SheetContent>
			</Sheet>
		);
	}

	return (
		<aside id="sidebar" className="sidebar col-start-1 row-start-1 min-w-0 overflow-hidden" inert={props.collapsed} aria-hidden={props.collapsed}>
			<div className={`flex h-full w-[var(--left-w)] flex-col bg-sidebar transition-opacity duration-200 ease-out ${props.collapsed ? "opacity-0" : "opacity-100"}`}>
				<SidebarProvider open={!props.collapsed} onOpenChange={(open) => props.onToggleCollapsed?.(!open)} className="h-full min-h-0 w-[var(--left-w)] min-w-0">
					<SidebarInner {...props} />
				</SidebarProvider>
			</div>
		</aside>
	);
}
