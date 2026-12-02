import { useMemo, useState, useEffect } from "react";
import type { CSSProperties } from "react";
import {
	Activity,
	Blocks,
	ChevronDown,
	Folder,
	FolderPlus,
	GitPullRequest,
	Inbox,
	Layers,
	MessageSquarePlus,
	MoreHorizontal,
	Plug,
	Plus,
	Search,
	Settings,
	Trash2,
	Zap,
} from "lucide-react";
import type { ThreadView } from "./api";
import { desktop } from "./WindowControls";
import { elapsedText, errorText } from "./workspaceModel";
import { folderDisplayName, groupThreadsByFolder, threadMetaLabel } from "./v5WorkspaceModel";
import { threadRuntimeLabel } from "./threadRuntimeModel";
import { cn } from "@/lib/utils";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuRadioGroup,
	DropdownMenuRadioItem,
	DropdownMenuSeparator,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
	ItemContent,
	ItemDescription,
	ItemHeader,
	ItemTitle,
} from "@/components/ui/item";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import {
	Sidebar as ShadcnSidebar,
	SidebarContent,
	SidebarFooter,
	SidebarGroup,
	SidebarGroupContent,
	SidebarGroupLabel,
	SidebarHeader,
	SidebarMenu,
	SidebarMenuAction,
	SidebarMenuButton,
	SidebarMenuItem,
	SidebarProvider,
	SidebarRail,
	SidebarTrigger,
	useSidebar,
} from "@/components/ui/sidebar";
import {
	Tooltip,
	TooltipContent,
	TooltipTrigger,
} from "@/components/ui/tooltip";
import { CreateThreadDialog } from "./CreateThreadDialog";
import { RegisterFolderDialog } from "./RegisterFolderDialog";
import { ThreadStatusBall } from "./SidebarHelpers";
import type { NavTarget, ProjectScope, SettingsPage, SidebarProps } from "./SidebarHelpers";

export type { NavTarget, ProjectScope, SettingsPage };

export const SIDEBAR_DEFAULT_WIDTH = 256;
export const SIDEBAR_MIN_WIDTH = 220;
export const SIDEBAR_MAX_WIDTH = 320;

const ROLE_LABELS: Record<string, string> = {
	writer: "写",
	reviewer: "审",
};

function formatThreadRuntime(thread: Pick<ThreadView, "adapter" | "role">): string {
	const adapter = thread.adapter ?? "pi_rpc";
	const normalized = adapter.trim().toLowerCase();
	const runtime =
		normalized === "codex_app_server" || normalized === "claude_agent_sdk" || normalized === "pi_rpc" || !thread.adapter
			? threadRuntimeLabel(adapter)
			: threadMetaLabel({ adapter, role: "writer" }).split(" · ")[0];
	const roleLabel = ROLE_LABELS[thread.role] ?? "";
	return roleLabel ? `${runtime} · ${roleLabel}` : runtime;
}

function compareUnassignedThreads(a: ThreadView, b: ThreadView): number {
	const aMs = Date.parse(a.created_at);
	const bMs = Date.parse(b.created_at);
	if (Number.isFinite(aMs) && Number.isFinite(bMs) && aMs !== bMs) {
		return bMs - aMs;
	}
	return b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id);
}

function SidebarInner({
	view,
	collapsed,
	onToggleCollapsed,
	folders = [],
	threads = [],
	resourceErrors,
	onRetryResource,
	workersCount = 0,
	selectedThreadId = null,
	width = SIDEBAR_DEFAULT_WIDTH,
	resizing = false,
	hideRail = false,
	onNavigate,
	onSelectThread = () => {},
	onOpenSearch,
	onOpenSettings,
	onOpenWorkers,
	onRegisterFolder,
	onRemoveFolder,
	onCreateThread,
	onResizeStart,
	onResizeReset,
}: SidebarProps & { hideRail?: boolean }) {
	const { isMobile } = useSidebar();
	const [projectScope, setProjectScope] = useState<ProjectScope>("all");
	const [registerOpen, setRegisterOpen] = useState(false);
	const [createThreadState, setCreateThreadState] = useState<{ open: boolean; folderId?: string }>({ open: false });
	const [folderActionError, setFolderActionError] = useState<string | null>(null);

	const closeMobileDrawer = () => {
		if (isMobile || (typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches)) {
			onToggleCollapsed?.(true);
		}
	};

	const resolvedScope: ProjectScope = useMemo(() => {
		if (projectScope === "all" || projectScope === "none") return projectScope;
		return folders.some((folder) => folder.id === projectScope) ? projectScope : "all";
	}, [folders, projectScope]);

	const groups = useMemo(() => groupThreadsByFolder(folders, threads), [folders, threads]);

	const unassignedThreads = useMemo(() => {
		const folderIds = new Set(folders.map((folder) => folder.id));
		return threads.filter((thread) => !folderIds.has(thread.folder_id)).sort(compareUnassignedThreads);
	}, [folders, threads]);

	const selectedFolderGroup = useMemo(() => {
		if (resolvedScope === "all" || resolvedScope === "none") return null;
		return groups.find((group) => group.folder.id === resolvedScope) ?? null;
	}, [groups, resolvedScope]);

	const scopeLabel =
		resolvedScope === "all"
			? "All projects"
			: resolvedScope === "none"
				? "No project"
				: selectedFolderGroup?.displayName ?? "All projects";

	const foldersOrThreadsError = resourceErrors?.folders ?? resourceErrors?.threads ?? null;
	const workersError = resourceErrors?.workers ?? null;

	const openCreateThreadDialog = (folderId?: string) => {
		const targetFolderId =
			folderId ?? (resolvedScope !== "all" && resolvedScope !== "none" ? resolvedScope : undefined);
		setCreateThreadState({ open: true, folderId: targetFolderId });
	};

	async function handleDeleteFolder(folderId: string) {
		if (!onRemoveFolder) return;
		setFolderActionError(null);
		try {
			await onRemoveFolder(folderId);
			if (projectScope === folderId) setProjectScope("all");
		} catch (exc) {
			setFolderActionError(errorText(exc));
		}
	}

	const renderThreadItem = (thread: ThreadView) => {
		const isActive = view === "thread" && selectedThreadId === thread.id;
		const timeText = elapsedText(thread.created_at);
		const runtimeText = formatThreadRuntime(thread);
		const pendingCount = thread.pending_approvals;

		return (
			<SidebarMenuItem key={thread.id}>
				<SidebarMenuButton
					size="lg"
					isActive={isActive}
					aria-current={isActive ? "page" : undefined}
					onClick={() => {
						onSelectThread(thread.id);
						closeMobileDrawer();
					}}
				>
					<span className="mt-0.5 flex size-4 shrink-0 items-center justify-center">
						<ThreadStatusBall thread={thread} />
					</span>
					<ItemContent className="min-w-0 gap-0">
						<ItemHeader className="w-full min-w-0 basis-auto">
							<ItemTitle className="block min-w-0 flex-1 truncate font-medium leading-tight">
								{thread.goal}
							</ItemTitle>
							<span className="shrink-0 text-xs font-normal leading-tight tabular-nums text-sidebar-muted">
								{timeText}
							</span>
						</ItemHeader>
						<ItemDescription className="line-clamp-none block w-full min-w-0 font-mono text-xs leading-tight text-sidebar-muted">
							<span className="flex w-full min-w-0 items-center gap-1 whitespace-nowrap">
								<span className="min-w-0 truncate">{runtimeText}</span>
								{pendingCount > 0 && (
									<span className="inline-flex shrink-0 items-center gap-1 text-warning">
										<span aria-hidden="true">·</span>
										<GitPullRequest className="size-3" strokeWidth={1.5} />
										<span>{pendingCount}</span>
									</span>
								)}
							</span>
						</ItemDescription>
					</ItemContent>
				</SidebarMenuButton>
			</SidebarMenuItem>
		);
	};

	const renderEmptyThreadsRow = (label: string, onClick?: () => void) => (
		<SidebarMenu>
			<SidebarMenuItem>
				<SidebarMenuButton size="sm" disabled={!onClick} onClick={onClick}>
					<span className="truncate">{label}</span>
				</SidebarMenuButton>
			</SidebarMenuItem>
		</SidebarMenu>
	);

	return (
		<ShadcnSidebar collapsible="none" className="w-[var(--left-w)] min-w-0">
			<SidebarHeader>
				<div className="flex h-8 shrink-0 items-center justify-between gap-1 px-1">
					<SidebarTrigger
						aria-label="折叠侧栏"
						onClick={isMobile ? (event) => {
							event.preventDefault();
							onToggleCollapsed?.(!collapsed);
						} : undefined}
						className="shrink-0 text-sidebar-icon"
					/>
					<span
						className="h-7 min-w-2 flex-1"
						data-tauri-drag-region={desktop || undefined}
						aria-hidden="true"
					/>
					<Button
						type="button"
						variant="ghost"
						size="icon-xs"
						aria-label="登记文件夹"
						onClick={() => setRegisterOpen(true)}
						className="shrink-0 text-sidebar-icon"
					>
						<FolderPlus strokeWidth={1.5} />
					</Button>
				</div>
			</SidebarHeader>

			<SidebarContent>
				<SidebarGroup>
					<SidebarGroupContent>
						<SidebarMenu>
							<SidebarMenuItem>
								<SidebarMenuButton
									size="sm"
									aria-label="搜索"
									onClick={() => {
										onOpenSearch?.();
										closeMobileDrawer();
									}}
								>
									<Search strokeWidth={1.5} />
									<span>搜索</span>
								</SidebarMenuButton>
							</SidebarMenuItem>

							<SidebarMenuItem>
								<SidebarMenuButton
									size="sm"
									isActive={view === "plugins"}
									aria-current={view === "plugins" ? "page" : undefined}
									onClick={() => {
										onNavigate("plugins");
										closeMobileDrawer();
									}}
								>
									<Blocks strokeWidth={1.5} />
									<span>插件</span>
								</SidebarMenuButton>
							</SidebarMenuItem>

							<SidebarMenuItem>
								<SidebarMenuButton
									size="sm"
									isActive={view === "library"}
									aria-current={view === "library" ? "page" : undefined}
									onClick={() => {
										onNavigate("library");
										closeMobileDrawer();
									}}
								>
									<Layers strokeWidth={1.5} />
									<span>空间</span>
								</SidebarMenuButton>
							</SidebarMenuItem>

							<SidebarMenuItem>
								<SidebarMenuButton
									size="sm"
									isActive={view === "automation"}
									aria-current={view === "automation" ? "page" : undefined}
									onClick={() => {
										onNavigate("automation");
										closeMobileDrawer();
									}}
								>
									<Zap strokeWidth={1.5} />
									<span>自动化</span>
								</SidebarMenuButton>
							</SidebarMenuItem>

							<SidebarMenuItem>
								<DropdownMenu>
									<DropdownMenuTrigger asChild>
										<SidebarMenuButton size="sm" aria-label={`项目范围：${scopeLabel}`}>
											{resolvedScope === "none" ? (
												<Inbox strokeWidth={1.5} />
											) : (
												<Folder strokeWidth={1.5} />
											)}
											<span className="truncate">{scopeLabel}</span>
											<ChevronDown strokeWidth={1.5} className="ml-auto" />
										</SidebarMenuButton>
									</DropdownMenuTrigger>
									<DropdownMenuContent align="start">
										<DropdownMenuRadioGroup
											value={resolvedScope}
											onValueChange={(value) => {
												setProjectScope(value as ProjectScope);
												closeMobileDrawer();
											}}
										>
											<DropdownMenuRadioItem value="all">
												<Folder strokeWidth={1.5} />
												<span>All projects</span>
											</DropdownMenuRadioItem>
											<DropdownMenuRadioItem value="none">
												<Inbox strokeWidth={1.5} />
												<span>No project</span>
											</DropdownMenuRadioItem>
											{folders.length > 0 && <DropdownMenuSeparator />}
											{folders.map((folder) => {
												const label = folderDisplayName(folder.root_path) || folder.root_path;
												return (
													<DropdownMenuRadioItem key={folder.id} value={folder.id}>
														<Folder strokeWidth={1.5} />
														<span className="truncate">{label}</span>
													</DropdownMenuRadioItem>
												);
											})}
										</DropdownMenuRadioGroup>
									</DropdownMenuContent>
								</DropdownMenu>
							</SidebarMenuItem>
						</SidebarMenu>
					</SidebarGroupContent>
				</SidebarGroup>

				<SidebarGroup aria-label="Threads">
					<SidebarGroupLabel>
						<span className="mr-auto">Threads</span>
						<DropdownMenu>
							<DropdownMenuTrigger asChild>
								<Button
									type="button"
									variant="ghost"
									size="icon-xs"
									aria-label="线程列表操作"
									className="text-sidebar-icon"
								>
									<MoreHorizontal strokeWidth={1.5} />
								</Button>
							</DropdownMenuTrigger>
							<DropdownMenuContent align="end">
								<DropdownMenuLabel>范围：{scopeLabel}</DropdownMenuLabel>
								<DropdownMenuSeparator />
								<DropdownMenuItem
									onSelect={() =>
										folders.length === 0 ? setRegisterOpen(true) : openCreateThreadDialog()
									}
								>
									<MessageSquarePlus strokeWidth={1.5} />
									<span>{folders.length === 0 ? "先登记文件夹再新建线程" : "新建线程"}</span>
								</DropdownMenuItem>
								<DropdownMenuItem onSelect={() => setRegisterOpen(true)}>
									<FolderPlus strokeWidth={1.5} />
									<span>登记文件夹</span>
								</DropdownMenuItem>
								{onOpenWorkers && (
									<DropdownMenuItem
										onSelect={() => {
											onOpenWorkers();
											closeMobileDrawer();
										}}
									>
										<Activity strokeWidth={1.5} />
										<span>
											{workersError ? `后台 Worker · ${workersCount}（同步失败）` : `后台 Worker · ${workersCount}`}
										</span>
									</DropdownMenuItem>
								)}
								<DropdownMenuSeparator />
								<DropdownMenuItem onSelect={() => setProjectScope("all")}>
									All projects
								</DropdownMenuItem>
							</DropdownMenuContent>
						</DropdownMenu>
						<Tooltip>
							<TooltipTrigger asChild>
								<Button
									type="button"
									variant="ghost"
									size="icon-xs"
									aria-label="新建线程"
									onClick={() =>
										folders.length === 0 ? setRegisterOpen(true) : openCreateThreadDialog()
									}
									className="text-sidebar-icon"
								>
									<Plus strokeWidth={1.5} />
								</Button>
							</TooltipTrigger>
							<TooltipContent>{folders.length === 0 ? "先登记文件夹" : "新建线程"}</TooltipContent>
						</Tooltip>
					</SidebarGroupLabel>

					<SidebarGroupContent>
						{folderActionError && (
							<Alert variant="destructive" className="mb-2">
								<AlertDescription className="text-xs">
									<div className="flex w-full items-center justify-between gap-2">
										<span className="min-w-0 flex-1 truncate">{folderActionError}</span>
										<Button
											type="button"
											variant="outline"
											size="xs"
											onClick={() => setFolderActionError(null)}
										>
											关闭
										</Button>
									</div>
								</AlertDescription>
							</Alert>
						)}

						{foldersOrThreadsError && (
							<Alert variant="destructive" className="mb-2">
								<AlertDescription className="text-xs">
									<div className="flex w-full items-center justify-between gap-2">
										<span className="min-w-0 flex-1 break-words">
											{foldersOrThreadsError.restrictedLocal ? "仅本地可访问文件夹/线程（403）" : "工作区同步失败"}：{foldersOrThreadsError.message}
										</span>
										{onRetryResource && (
											<Button
												type="button"
												variant="outline"
												size="xs"
												onClick={() => onRetryResource()}
											>
												重试
											</Button>
										)}
									</div>
								</AlertDescription>
							</Alert>
						)}

						{resolvedScope === "all" ? (
							<div className="flex flex-col gap-3">
								{groups.map((group) => (
									<SidebarGroup key={group.folder.id} className="group/folder p-0">
										<SidebarGroupLabel>
											<Folder strokeWidth={1.5} />
											<span className="mr-auto min-w-0 truncate">{group.displayName}</span>
											<Button
												type="button"
												variant="ghost"
												size="icon-xs"
												aria-label={`在 ${group.displayName} 中新建线程`}
												onClick={() => openCreateThreadDialog(group.folder.id)}
												className="opacity-0 transition-opacity group-hover/folder:opacity-100 focus-visible:opacity-100"
											>
												<Plus strokeWidth={1.5} />
											</Button>
											{group.threads.length === 0 && (
												<Button
													type="button"
													variant="ghost"
													size="icon-xs"
													aria-label={`移除文件夹 ${group.displayName}`}
													onClick={() => void handleDeleteFolder(group.folder.id)}
													className="text-destructive opacity-0 transition-opacity group-hover/folder:opacity-100 focus-visible:opacity-100"
												>
													<Trash2 strokeWidth={1.5} />
												</Button>
											)}
										</SidebarGroupLabel>
										<SidebarGroupContent>
											{group.threads.length === 0 ? (
												renderEmptyThreadsRow("暂无线程 · 点击新建", () =>
													openCreateThreadDialog(group.folder.id),
												)
											) : (
												<SidebarMenu>{group.threads.map(renderThreadItem)}</SidebarMenu>
											)}
										</SidebarGroupContent>
									</SidebarGroup>
								))}

								{unassignedThreads.length > 0 && (
									<SidebarGroup className="p-0">
										<SidebarGroupLabel>
											<Inbox strokeWidth={1.5} />
											<span className="truncate">No project</span>
										</SidebarGroupLabel>
										<SidebarGroupContent>
											<SidebarMenu>{unassignedThreads.map(renderThreadItem)}</SidebarMenu>
										</SidebarGroupContent>
									</SidebarGroup>
								)}

								{groups.length === 0 &&
									unassignedThreads.length === 0 &&
									renderEmptyThreadsRow("暂无线程 · 登记文件夹", () => setRegisterOpen(true))}
							</div>
						) : resolvedScope === "none" ? (
							unassignedThreads.length === 0 ? (
								renderEmptyThreadsRow("暂无线程")
							) : (
								<SidebarMenu>{unassignedThreads.map(renderThreadItem)}</SidebarMenu>
							)
						) : !selectedFolderGroup || selectedFolderGroup.threads.length === 0 ? (
							renderEmptyThreadsRow("暂无线程 · 点击新建", () => openCreateThreadDialog(resolvedScope))
						) : (
							<SidebarMenu>{selectedFolderGroup.threads.map(renderThreadItem)}</SidebarMenu>
						)}
					</SidebarGroupContent>
				</SidebarGroup>
			</SidebarContent>

			<SidebarFooter>
				<SidebarMenu>
					<SidebarMenuItem>
						<SidebarMenuButton
							size="sm"
							onClick={() => {
								onOpenSettings?.("settings");
								closeMobileDrawer();
							}}
						>
							<Settings strokeWidth={1.5} />
							<span>设置</span>
						</SidebarMenuButton>

						<SidebarMenuAction
							aria-label="连接器"
							onClick={() => {
								onNavigate("connectors");
								closeMobileDrawer();
							}}
							className={view === "connectors" ? "bg-sidebar-accent text-sidebar-accent-foreground" : undefined}
						>
							<Plug strokeWidth={1.5} />
							<span className="sr-only">连接器</span>
						</SidebarMenuAction>
					</SidebarMenuItem>
				</SidebarMenu>
			</SidebarFooter>

			<RegisterFolderDialog
				open={registerOpen}
				onOpenChange={setRegisterOpen}
				onRegisterFolder={onRegisterFolder}
				onRegistered={(folder) => {
					if (projectScope === "none") {
						setProjectScope("all");
					} else if (projectScope !== "all") {
						setProjectScope(folder.id);
					}
				}}
			/>

			<CreateThreadDialog
				open={createThreadState.open}
				initialFolderId={createThreadState.folderId}
				folders={folders}
				onOpenChange={(open) => setCreateThreadState((prev) => ({ ...prev, open }))}
				onCreateThread={onCreateThread}
				onCreated={(detail) => {
					if (projectScope !== "all" && projectScope !== detail.folder_id) {
						setProjectScope(detail.folder_id);
					}
					onSelectThread(detail.id);
					closeMobileDrawer();
				}}
			/>

			{!collapsed && !hideRail && (
				<SidebarRail
					role="separator"
					aria-orientation="vertical"
					aria-label="调整侧边栏宽度"
					aria-valuemin={SIDEBAR_MIN_WIDTH}
					aria-valuemax={SIDEBAR_MAX_WIDTH}
					aria-valuenow={width}
					title={undefined}
					onClick={(event) => event.preventDefault()}
					onPointerDown={onResizeStart}
					onDoubleClick={onResizeReset}
					className={cn(
						"sidebar-resizer right-0 left-auto z-30 w-1.5 translate-x-0 cursor-col-resize after:right-0 after:left-auto after:w-px",
						resizing ? "resizing after:bg-foreground/30" : "hover:after:bg-foreground/20",
					)}
				/>
			)}
		</ShadcnSidebar>
	);
}

/**
 * Left navigation sidebar (fix39 layout wired to v5 folders & threads):
 * top collapse + register-folder bar, 搜索 / 插件 / 空间 / 自动化, All projects / folder / No project scope,
 * 2-line Threads list from real V5 threads, bottom 设置 + 连接器 footer, and 220-320px SidebarRail resizer.
 */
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
					<SidebarProvider
						open={!props.collapsed}
						onOpenChange={(open) => props.onToggleCollapsed?.(!open)}
						className="h-full min-h-0 w-[var(--left-w)] min-w-0"
						style={{ "--sidebar-width": "var(--left-w)" } as CSSProperties}
					>
						<SidebarInner {...props} hideRail />
					</SidebarProvider>
				</SheetContent>
			</Sheet>
		);
	}

	return (
		<aside id="sidebar" className="sidebar col-start-1 row-start-1 min-w-0 overflow-hidden"
			inert={props.collapsed}
			aria-hidden={props.collapsed}
		>
			<div
				className={`flex h-full w-[var(--left-w)] flex-col bg-sidebar transition-opacity duration-200 ease-out ${props.collapsed ? "opacity-0" : "opacity-100"}`}
			>
				<SidebarProvider
					open={!props.collapsed}
					onOpenChange={(open) => props.onToggleCollapsed?.(!open)}
					className="h-full min-h-0 w-[var(--left-w)] min-w-0"
					style={{ "--sidebar-width": "var(--left-w)" } as CSSProperties}
				>
					<SidebarInner {...props} />
				</SidebarProvider>
			</div>
		</aside>
	);
}
