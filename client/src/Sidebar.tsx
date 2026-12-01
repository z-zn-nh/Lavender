import { useMemo, useState } from "react";
import type { CSSProperties, FormEvent, PointerEvent as ReactPointerEvent } from "react";
import {
	ChevronRight,
	Folder,
	FolderGit2,
	FolderKanban,
	FolderPlus,
	Layers,
	Loader2,
	MessageSquarePlus,
	Newspaper,
	Plug,
	Plus,
	Search,
	Settings,
	Trash2,
	Zap,
} from "lucide-react";
import { getThreadRuntimes } from "./api";
import type {
	AutomationItem,
	FolderView,
	RssPanelResponse,
	ThreadRuntime,
	TaskView,
	ThreadCreateRequest,
	ThreadDetail,
	ThreadRole,
	ThreadView,
} from "./api";
import { desktop } from "./WindowControls";
import type { AttentionCard } from "./workspaceModel";
import { errorText } from "./workspaceModel";
import {
	groupThreadsByFolder,
	threadMetaLabel,
	threadStatusKind,
} from "./v5WorkspaceModel";
import { threadRuntimeLabel, threadRuntimeOptionText, visibleThreadRuntimes } from "./threadRuntimeModel";
import type { PendingApprovalItem } from "./v5WorkspaceModel";
import type { ResourceErrors } from "./useWorkspace";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
	Sidebar as ShadcnSidebar,
	SidebarContent,
	SidebarFooter,
	SidebarHeader,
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

export type SettingsPage = "rename" | "persona" | "settings";
export type NavTarget = "library" | "automation" | "connectors" | "plugins";
export type SidebarTab = "threads" | "outputs";

export const SIDEBAR_DEFAULT_WIDTH = 256;
export const SIDEBAR_MIN_WIDTH = 220;
export const SIDEBAR_MAX_WIDTH = 320;

const THREAD_STATUS_LABELS: Record<string, string> = {
	open: "排队中",
	running: "运行中",
	waiting_user: "待确认",
	completed: "已完成",
	failed: "失败",
	cancelled: "已取消",
};


function formatThreadTime(iso: string): string {
	const parsed = new Date(iso);
	if (Number.isNaN(parsed.getTime())) return iso;
	return parsed.toLocaleTimeString("zh-CN", {
		hour: "2-digit",
		minute: "2-digit",
	});
}

function ThreadStatusBall({ thread }: { thread: ThreadView }) {
	const kind = threadStatusKind(thread);
	if (kind === "running") {
		return (
			<Loader2
				aria-hidden="true"
				strokeWidth={2}
				className="size-[13px] animate-spin text-[var(--status-running)]"
			/>
		);
	}
	if (kind === "waiting") {
		return (
			<span
				aria-hidden="true"
				className="size-[6px] rounded-full bg-[var(--status-attention)] shadow-[0_0_0_2.5px_var(--status-attention-soft)]"
			/>
		);
	}
	if (kind === "error") {
		return (
			<span
				aria-hidden="true"
				className="size-[6px] rounded-full bg-[var(--status-error)]"
			/>
		);
	}
	return (
		<span
			aria-hidden="true"
			className="size-[4.5px] rounded-full bg-[var(--status-idle)]"
		/>
	);
}

interface SidebarInnerProps {
	view: string;
	collapsed?: boolean;
	onToggleCollapsed?: (collapsed: boolean) => void;
	folders: FolderView[];
	threads: ThreadView[];
	panels: RssPanelResponse[];
	pendingApprovals: PendingApprovalItem[];
	pendingApprovalTotal?: number;
	resourceErrors?: ResourceErrors;
	onRetryResource?: () => void;
	workersCount: number;
	selectedThreadId: string | null;
	selectedPanelId: string | null;
	width: number;
	resizing: boolean;
	onGoChat?: () => void;
	onNavigate: (view: NavTarget) => void;
	onSelectThread: (threadId: string) => void;
	onSelectPanel: (panelId: string) => void;
	onOpenSearch?: () => void;
	onOpenSettings?: (page: SettingsPage) => void;
	onOpenWorkers?: () => void;
	onRegisterFolder?: (rootPath: string) => Promise<FolderView>;
	onRemoveFolder?: (folderId: string) => Promise<void>;
	onCreateThread?: (payload: ThreadCreateRequest) => Promise<ThreadDetail>;
	onResizeStart?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
	onResizeReset?: () => void;
}

function SidebarInner({
	view,
	collapsed,
	onToggleCollapsed,
	folders,
	threads,
	panels,
	pendingApprovals,
	pendingApprovalTotal,
	resourceErrors,
	onRetryResource,
	workersCount,
	selectedThreadId,
	selectedPanelId,
	width,
	resizing,
	onGoChat,
	onNavigate,
	onSelectThread,
	onSelectPanel,
	onOpenSearch,
	onOpenSettings,
	onOpenWorkers,
	onRegisterFolder,
	onRemoveFolder,
	onCreateThread,
	onResizeStart,
	onResizeReset,
}: SidebarInnerProps) {
	const { isMobile } = useSidebar();
	const [activeTab, setActiveTab] = useState<SidebarTab>("threads");
	const [folderOpenOverrides, setFolderOpenOverrides] = useState<Record<string, boolean>>({});
	const [registerOpen, setRegisterOpen] = useState(false);
	const [rootPathDraft, setRootPathDraft] = useState("");
	const [registerBusy, setRegisterBusy] = useState(false);
	const [registerError, setRegisterError] = useState<string | null>(null);

	const [createThreadOpen, setCreateThreadOpen] = useState(false);
	const [threadFolderId, setThreadFolderId] = useState("");
	const [threadGoalDraft, setThreadGoalDraft] = useState("");
	const [threadRole, setThreadRole] = useState<ThreadRole>("writer");
	const [threadAdapter, setThreadAdapter] = useState<NonNullable<ThreadCreateRequest["adapter"]>>("pi_rpc");
	const [threadRuntimes, setThreadRuntimes] = useState<ThreadRuntime[] | null>(null);
	const [createThreadBusy, setCreateThreadBusy] = useState(false);
	const [createThreadError, setCreateThreadError] = useState<string | null>(null);
	const [folderActionError, setFolderActionError] = useState<string | null>(null);

	const closeMobileDrawer = () => {
		if (isMobile || (typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches)) {
			onToggleCollapsed?.(true);
		}
	};

	const groups = useMemo(
		() => groupThreadsByFolder(folders, threads),
		[folders, threads],
	);

	const pendingCount = pendingApprovalTotal ?? pendingApprovals.length;
	const inMainChat = view === "chat";
	const foldersOrThreadsError = resourceErrors?.folders ?? resourceErrors?.threads ?? null;
	const panelsError = resourceErrors?.panels ?? null;
	const workersError = resourceErrors?.workers ?? null;

	function openRegisterDialog() {
		setRegisterError(null);
		setRegisterOpen(true);
	}

	function openCreateThreadDialog(preselectedFolderId?: string) {
		setCreateThreadError(null);
		const fallbackFolderId = preselectedFolderId || folders[0]?.id || "";
		setThreadFolderId(fallbackFolderId);
		setThreadGoalDraft("");
		setThreadRole("writer");
		setThreadAdapter("pi_rpc");
		setCreateThreadOpen(true);
		if (threadRuntimes === null) {
			void getThreadRuntimes().then(({ runtimes }) => setThreadRuntimes(runtimes))
				.catch((exc) => setCreateThreadError(errorText(exc)));
		}
	}

	async function handleRegisterSubmit(event: FormEvent) {
		event.preventDefault();
		if (registerBusy || !onRegisterFolder) return;
		const trimmed = rootPathDraft.trim();
		if (!trimmed) {
			setRegisterError("请输入本地目录路径。");
			return;
		}
		setRegisterBusy(true);
		setRegisterError(null);
		try {
			const folder = await onRegisterFolder(trimmed);
			setFolderOpenOverrides(prev => ({ ...prev, [folder.id]: true }));
			setRootPathDraft("");
			setRegisterOpen(false);
		} catch (exc) {
			setRegisterError(errorText(exc));
		} finally {
			setRegisterBusy(false);
		}
	}

	async function handleCreateThreadSubmit(event: FormEvent) {
		event.preventDefault();
		if (createThreadBusy || !onCreateThread) return;
		const folderId = threadFolderId || folders[0]?.id || "";
		const goal = threadGoalDraft.trim();
		if (!folderId) {
			setCreateThreadError("请先登记至少一个文件夹。");
			return;
		}
		if (!goal) {
			setCreateThreadError("请输入线程目标。");
			return;
		}
		const selectedRuntime = threadRuntimes?.find(runtime => runtime.adapter === threadAdapter);
		if (!selectedRuntime?.available) {
			setCreateThreadError(selectedRuntime?.reason ?? "正在检查运行时可用性，请稍候。");
			return;
		}
		setCreateThreadBusy(true);
		setCreateThreadError(null);
		try {
			const detail = await onCreateThread({
				folder_id: folderId,
				goal,
				adapter: threadAdapter,
				role: threadRole,
			});
			setFolderOpenOverrides(prev => ({ ...prev, [detail.folder_id]: true }));
			setThreadGoalDraft("");
			setCreateThreadOpen(false);
			onSelectThread(detail.id);
			closeMobileDrawer();
		} catch (exc) {
			setCreateThreadError(errorText(exc));
		} finally {
			setCreateThreadBusy(false);
		}
	}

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
							<button
								type="button"
								onClick={() => {
									onGoChat?.();
									closeMobileDrawer();
								}}
								className={cn(
									"group/home flex h-8 min-w-0 items-center gap-2 rounded-[7px] px-2 text-left transition-[background-color,color,transform] duration-100 ease-out active:scale-[0.985]",
									inMainChat
										? "bg-[var(--sidebar-hover)] text-sidebar-foreground"
										: "text-sidebar-foreground hover:bg-[var(--sidebar-hover)]",
								)}
							>
								<span
									aria-hidden="true"
									className="flex size-5 shrink-0 items-center justify-center rounded-[5px] bg-foreground text-[11px] font-semibold leading-none text-background"
								>
									L
								</span>
								<span className="truncate text-[13.5px] leading-5 font-semibold tracking-[-0.015em]">
									Lavender
								</span>
								{inMainChat ? (
									<span
										aria-hidden="true"
										className="size-[5px] shrink-0 rounded-full bg-sidebar-foreground/55"
									/>
								) : (
									<span className="shrink-0 text-[11px] font-normal text-sidebar-muted opacity-0 transition-[opacity,transform] duration-150 group-hover/home:-translate-x-0.5 group-hover/home:opacity-100">
										← 主聊
									</span>
								)}
							</button>
						</TooltipTrigger>
						<TooltipContent side="right">回到主聊天 · Ctrl+0</TooltipContent>
					</Tooltip>

					<span
						className="h-7 min-w-1 flex-1"
						data-tauri-drag-region={desktop || undefined}
						aria-hidden="true"
					/>

					<div className="flex shrink-0 items-center gap-0.5">
						<Button
							type="button"
							variant="ghost"
							size="icon-xs"
							aria-label="搜索"
							onClick={() => onOpenSearch?.()}
							className="size-7 rounded-[7px] text-sidebar-icon hover:bg-sidebar-hover hover:text-sidebar-foreground"
						>
							<Search className="size-[15px]" strokeWidth={1.75} />
						</Button>

						<DropdownMenu>
							<Tooltip delayDuration={380}>
								<TooltipTrigger asChild>
									<DropdownMenuTrigger asChild>
										<Button
											type="button"
											variant="ghost"
											size="icon-xs"
											aria-label="新建"
											className="size-7 rounded-[7px] text-sidebar-icon hover:bg-sidebar-hover hover:text-sidebar-foreground"
										>
											<Plus className="size-[15px]" strokeWidth={1.75} />
										</Button>
									</DropdownMenuTrigger>
								</TooltipTrigger>
								<TooltipContent side="bottom">新建线程 / 登记文件夹</TooltipContent>
							</Tooltip>
							<DropdownMenuContent align="end" className="min-w-38">
								<DropdownMenuItem
									onSelect={() => {
										if (folders.length === 0) {
											openRegisterDialog();
										} else {
											openCreateThreadDialog();
										}
									}}
								>
									<MessageSquarePlus className="size-[15px]" strokeWidth={1.75} />
									<span>新建线程</span>
								</DropdownMenuItem>
								<DropdownMenuItem onSelect={openRegisterDialog}>
									<FolderPlus className="size-[15px]" strokeWidth={1.75} />
									<span>登记文件夹</span>
								</DropdownMenuItem>
							</DropdownMenuContent>
						</DropdownMenu>

						<SidebarTrigger
							aria-label="折叠侧栏"
							onClick={isMobile ? (event) => {
								event.preventDefault();
								onToggleCollapsed?.(!collapsed);
							} : undefined}
							className="size-7 rounded-[7px] text-sidebar-icon hover:bg-sidebar-hover hover:text-sidebar-foreground [&>svg]:size-[15px]"
						/>
					</div>
				</div>
			</SidebarHeader>

			<SidebarContent className="px-2.5 py-1.5">
				{folderActionError && (
					<div
						role="alert"
						className="mb-2 flex items-center justify-between gap-2 rounded-[7px] bg-[var(--status-error-soft)] px-2.5 py-1.5 text-[11.5px] text-[var(--status-error)]"
					>
						<span className="min-w-0 truncate">{folderActionError}</span>
						<button
							type="button"
							onClick={() => setFolderActionError(null)}
							className="shrink-0 underline underline-offset-2"
						>
							关闭
						</button>
					</div>
				)}

				{activeTab === "threads" ? (
					<div aria-label="文件夹与线程" className="flex flex-col gap-[var(--sidebar-folder-gap)]">
						{foldersOrThreadsError && (
							<div
								role="alert"
								className="flex items-center justify-between gap-2 rounded-[7px] border border-border bg-[var(--status-error-soft)] px-2.5 py-1.5 text-[11.5px] text-[var(--status-error)]"
							>
								<span className="min-w-0 flex-1 break-words">
									{foldersOrThreadsError.restrictedLocal ? "仅本地可访问文件夹/线程（403）" : "工作区同步失败"}
									：{foldersOrThreadsError.message}
								</span>
								{onRetryResource && (
									<button
										type="button"
										onClick={() => onRetryResource()}
										className="shrink-0 underline underline-offset-2"
									>
										重试
									</button>
								)}
							</div>
						)}
						{groups.length === 0 ? (
							foldersOrThreadsError ? (
								<div className="rounded-[9px] border border-dashed border-border px-3 py-5 text-center">
									<p className="text-[12.5px] font-medium text-sidebar-foreground">
										{foldersOrThreadsError.restrictedLocal ? "当前访问受限（403）" : "文件夹与线程加载失败"}
									</p>
									<p className="mt-1 text-[11.5px] leading-relaxed text-sidebar-muted">
										{foldersOrThreadsError.message}
									</p>
									{onRetryResource && (
										<Button
											type="button"
											variant="outline"
											size="sm"
											onClick={() => onRetryResource()}
											className="mt-3 h-7 gap-1.5 rounded-[7px] px-2.5 text-xs"
										>
											<span>重试</span>
										</Button>
									)}
								</div>
							) : (
								<div className="rounded-[9px] border border-dashed border-[var(--sidebar-divider)] px-3 py-5 text-center">
									<p className="text-[12.5px] font-medium text-sidebar-foreground">
										还没有登记文件夹
									</p>
									<p className="mt-1 text-[11.5px] leading-relaxed text-sidebar-muted">
										登记本地代码仓库或工作目录后，可在其下创建线程。
									</p>
									<Button
										type="button"
										variant="outline"
										size="sm"
										onClick={openRegisterDialog}
										className="mt-3 h-7 gap-1.5 rounded-[7px] px-2.5 text-xs"
									>
										<FolderPlus className="size-[15px]" strokeWidth={1.75} />
										<span>登记文件夹</span>
									</Button>
								</div>
							)
						) : (
							groups.map((group) => {
								const expanded = folderOpenOverrides[group.folder.id] ?? group.defaultExpanded;
								const isRepo = group.threads.some((t) => t.role === "writer" || t.role === "reviewer");
								const FolderGlyph = isRepo ? FolderGit2 : Folder;

								return (
									<section key={group.folder.id} className="group/folder flex flex-col">
										<div className="group/folder-row flex h-[30px] items-center gap-1 rounded-[7px] px-2 transition-colors duration-100 hover:bg-[var(--sidebar-hover)]">
											<Tooltip delayDuration={380}>
												<TooltipTrigger asChild>
													<button
														type="button"
														aria-expanded={expanded}
														onClick={() =>
															setFolderOpenOverrides((prev) => ({
																...prev,
																[group.folder.id]: !expanded,
															}))
														}
														className="flex h-full min-w-0 flex-1 items-center gap-1.5 text-left transition-transform duration-100 ease-out active:scale-[0.985]"
													>
														<ChevronRight
															aria-hidden="true"
															strokeWidth={1.75}
															className={cn(
																"size-3 shrink-0 text-sidebar-icon transition-transform duration-200 ease-[cubic-bezier(0.32,0.72,0,1)] group-hover/folder-row:text-sidebar-foreground",
																expanded && "rotate-90",
															)}
														/>
														<FolderGlyph
															aria-hidden="true"
															strokeWidth={1.75}
															className="size-[15px] shrink-0 text-sidebar-icon group-hover/folder-row:text-sidebar-foreground"
														/>
														<span className="min-w-0 flex-1 truncate text-[12.5px] leading-[18px] font-medium text-[var(--sidebar-folder)] group-hover/folder-row:text-sidebar-foreground">
															{group.displayName}
														</span>
													</button>
												</TooltipTrigger>
												<TooltipContent side="right" className="max-w-64 break-all">
													{group.folder.root_path}
												</TooltipContent>
											</Tooltip>

											<div className="flex shrink-0 items-center gap-0.5">
												{!expanded && group.threads.length > 0 && (
													<span className="px-1 text-[11.5px] leading-4 text-sidebar-muted tabular-nums group-hover/folder-row:hidden">
														{group.threads.length}
													</span>
												)}
												<button
													type="button"
													aria-label={`在 ${group.displayName} 中新建线程`}
													onClick={(event) => {
														event.stopPropagation();
														openCreateThreadDialog(group.folder.id);
													}}
													className="hidden size-5 items-center justify-center rounded-[5px] text-sidebar-icon transition-colors hover:bg-sidebar-active hover:text-sidebar-foreground group-hover/folder-row:inline-flex focus-visible:inline-flex"
												>
													<Plus className="size-3" strokeWidth={1.75} />
												</button>
												{group.threads.length === 0 && (
													<button
														type="button"
														aria-label={`移除文件夹 ${group.displayName}`}
														onClick={(event) => {
															event.stopPropagation();
															void handleDeleteFolder(group.folder.id);
														}}
														className="hidden size-5 items-center justify-center rounded-[5px] text-sidebar-icon transition-colors hover:bg-[var(--status-error-soft)] hover:text-[var(--status-error)] group-hover/folder-row:inline-flex focus-visible:inline-flex"
													>
														<Trash2 className="size-3" strokeWidth={1.75} />
													</button>
												)}
											</div>
										</div>

										{expanded && (
											<div className="relative mt-0.5 flex flex-col gap-0.5 pl-[26px]">
												<span
													aria-hidden="true"
													className="pointer-events-none absolute top-0.5 bottom-0.5 left-[17px] w-px bg-[var(--sidebar-tree-guide)] transition-colors duration-150 group-hover/folder:bg-[var(--sidebar-tree-guide-hover)]"
												/>
												{group.threads.length === 0 ? (
													<button
														type="button"
														onClick={() => openCreateThreadDialog(group.folder.id)}
														className="flex h-[30px] items-center rounded-[7px] px-2 text-left text-[12px] text-sidebar-muted transition-colors hover:bg-[var(--sidebar-hover)] hover:text-sidebar-foreground"
													>
														<span className="truncate">暂无线程 · 点击新建</span>
													</button>
												) : (
													group.threads.map((thread) => {
														const isActive = view === "thread" && selectedThreadId === thread.id;
														const meta = threadMetaLabel(thread);
														const statusLabel = THREAD_STATUS_LABELS[thread.status] ?? thread.status;

														return (
															<Tooltip key={thread.id} delayDuration={380}>
																<TooltipTrigger asChild>
																	<button
																		type="button"
																		aria-current={isActive ? "page" : undefined}
																		onClick={() => {
																			onSelectThread(thread.id);
																			closeMobileDrawer();
																		}}
																		style={isActive ? { boxShadow: "inset 0 0 0 1px var(--sidebar-active-border)" } : undefined}
																		className={cn(
																			"group/thread flex h-[30px] w-full min-w-0 items-center gap-2 rounded-[7px] px-2 text-left transition-[background-color,color,transform] duration-100 ease-out active:scale-[0.985]",
																			isActive
																				? "bg-[var(--sidebar-active)] font-medium text-sidebar-foreground"
																				: "font-normal text-[var(--sidebar-item)] hover:bg-[var(--sidebar-hover)] hover:text-sidebar-foreground",
																		)}
																	>
																		<span className="flex size-4 shrink-0 items-center justify-center">
																			<ThreadStatusBall thread={thread} />
																		</span>
																		<span className="min-w-0 flex-1 truncate text-[13px] leading-5">
																			{thread.goal}
																		</span>
																		<span className="shrink-0 rounded bg-muted/70 px-1 text-[9px] leading-4 text-sidebar-muted" title={threadRuntimeLabel(thread.adapter)}>
																			{threadRuntimeLabel(thread.adapter)}
																		</span>
																		<span className="shrink-0 text-[11.5px] leading-4 text-sidebar-muted tabular-nums opacity-0 transition-opacity duration-120 group-hover/thread:opacity-100">
																			{meta}
																		</span>
																	</button>
																</TooltipTrigger>
																<TooltipContent side="right" className="max-w-64">
																	<div className="font-medium text-foreground">{thread.goal}</div>
																	<div className="mt-0.5 text-[11px] text-muted-foreground tabular-nums">
																		{meta} · {statusLabel} · {formatThreadTime(thread.created_at)}
																	</div>
																</TooltipContent>
															</Tooltip>
														);
													})
												)}
											</div>
										)}
									</section>
								);
							})
						)}
					</div>
				) : (
					<div aria-label="R 的产出" className="flex flex-col gap-5">
						<section className="flex flex-col gap-0.5">
							<div className="px-2 pb-1 text-[11.5px] font-medium text-sidebar-muted">
								面板
							</div>
							{panelsError && (
								<div
									role="alert"
									className="mb-1 flex items-center justify-between gap-2 rounded-[7px] border border-border bg-[var(--status-error-soft)] px-2.5 py-1.5 text-[11.5px] text-[var(--status-error)]"
								>
									<span className="min-w-0 flex-1 break-words">
										{panelsError.restrictedLocal ? "仅本地可访问面板（403）" : "面板加载失败"}
									</span>
									{onRetryResource && (
										<button
											type="button"
											onClick={() => onRetryResource()}
											className="shrink-0 underline underline-offset-2"
										>
											重试
										</button>
									)}
								</div>
							)}
							{panels.length === 0 ? (
								<p className="px-2 py-1.5 text-[12px] text-sidebar-muted">
									{panelsError ? "面板列表同步失败，请重试" : "暂无面板"}
								</p>
							) : (
								panels.map((panel) => {
									const isActive = view === "panel" && selectedPanelId === panel.id;
									return (
										<button
											key={panel.id}
											type="button"
											aria-current={isActive ? "page" : undefined}
											onClick={() => {
												onSelectPanel(panel.id);
												closeMobileDrawer();
											}}
											style={isActive ? { boxShadow: "inset 0 0 0 1px var(--sidebar-active-border)" } : undefined}
											className={cn(
												"group/panel flex h-8 w-full min-w-0 items-center gap-2 rounded-[7px] px-2 text-left transition-[background-color,color,transform] duration-100 ease-out active:scale-[0.985]",
												isActive
													? "bg-[var(--sidebar-active)] font-medium text-sidebar-foreground"
													: "font-normal text-[var(--sidebar-item)] hover:bg-[var(--sidebar-hover)] hover:text-sidebar-foreground",
											)}
										>
											<Newspaper
												aria-hidden="true"
												strokeWidth={1.75}
												className="size-[15px] shrink-0 text-sidebar-icon group-hover/panel:text-sidebar-foreground"
											/>
											<span className="min-w-0 flex-1 truncate text-[13px] leading-5">
												RSS 订阅 · {panel.id}
											</span>
											{panel.enabled ? (
												<span
													aria-hidden="true"
													className="size-[6px] shrink-0 rounded-full bg-[var(--status-running)] group-hover/panel:hidden"
												/>
											) : null}
											<span className="hidden shrink-0 text-[11.5px] leading-4 text-sidebar-muted tabular-nums group-hover/panel:inline">
												{panel.items.length} 条
											</span>
										</button>
									);
								})
							)}
						</section>

						<section className="flex flex-col gap-0.5">
							<div className="px-2 pb-1 text-[11.5px] font-medium text-sidebar-muted">
								成果与旧记录
							</div>
							<button
								type="button"
								aria-current={view === "library" ? "page" : undefined}
								onClick={() => {
									onNavigate("library");
									closeMobileDrawer();
								}}
								style={view === "library" ? { boxShadow: "inset 0 0 0 1px var(--sidebar-active-border)" } : undefined}
								className={cn(
									"flex h-8 w-full min-w-0 items-center gap-2 rounded-[7px] px-2 text-left transition-[background-color,color,transform] duration-100 ease-out active:scale-[0.985]",
									view === "library"
										? "bg-[var(--sidebar-active)] font-medium text-sidebar-foreground"
										: "font-normal text-[var(--sidebar-item)] hover:bg-[var(--sidebar-hover)] hover:text-sidebar-foreground",
								)}
							>
								<Layers aria-hidden="true" strokeWidth={1.75} className="size-[15px] shrink-0 text-sidebar-icon" />
								<span className="min-w-0 flex-1 truncate text-[13px] leading-5">成果与历史任务</span>
							</button>

							<button
								type="button"
								aria-current={view === "automation" ? "page" : undefined}
								onClick={() => {
									onNavigate("automation");
									closeMobileDrawer();
								}}
								style={view === "automation" ? { boxShadow: "inset 0 0 0 1px var(--sidebar-active-border)" } : undefined}
								className={cn(
									"flex h-8 w-full min-w-0 items-center gap-2 rounded-[7px] px-2 text-left transition-[background-color,color,transform] duration-100 ease-out active:scale-[0.985]",
									view === "automation"
										? "bg-[var(--sidebar-active)] font-medium text-sidebar-foreground"
										: "font-normal text-[var(--sidebar-item)] hover:bg-[var(--sidebar-hover)] hover:text-sidebar-foreground",
								)}
							>
								<Zap aria-hidden="true" strokeWidth={1.75} className="size-[15px] shrink-0 text-sidebar-icon" />
								<span className="min-w-0 flex-1 truncate text-[13px] leading-5">自动化</span>
							</button>

							<button
								type="button"
								aria-current={view === "connectors" ? "page" : undefined}
								onClick={() => {
									onNavigate("connectors");
									closeMobileDrawer();
								}}
								style={view === "connectors" ? { boxShadow: "inset 0 0 0 1px var(--sidebar-active-border)" } : undefined}
								className={cn(
									"flex h-8 w-full min-w-0 items-center gap-2 rounded-[7px] px-2 text-left transition-[background-color,color,transform] duration-100 ease-out active:scale-[0.985]",
									view === "connectors"
										? "bg-[var(--sidebar-active)] font-medium text-sidebar-foreground"
										: "font-normal text-[var(--sidebar-item)] hover:bg-[var(--sidebar-hover)] hover:text-sidebar-foreground",
								)}
							>
								<Plug aria-hidden="true" strokeWidth={1.75} className="size-[15px] shrink-0 text-sidebar-icon" />
								<span className="min-w-0 flex-1 truncate text-[13px] leading-5">连接器</span>
							</button>
						</section>
					</div>
				)}
			</SidebarContent>

			<SidebarFooter className="gap-0 p-0">
				<div className="px-2.5 pt-2 pb-2">
					<div
						role="tablist"
						aria-label="侧栏视图切换"
						className="relative flex h-[34px] w-full items-center rounded-[9px] bg-[var(--switcher-track)] p-[3px]"
					>
						<span
							aria-hidden="true"
							className="pointer-events-none absolute top-[3px] left-[3px] h-[28px] w-[calc(50%-3px)] rounded-[6.5px] bg-[var(--switcher-thumb)] transition-transform duration-200 ease-[cubic-bezier(0.32,0.72,0,1)]"
							style={{
								boxShadow: "var(--switcher-thumb-shadow)",
								transform: activeTab === "outputs" ? "translateX(100%)" : "translateX(0%)",
							}}
						/>
						<button
							type="button"
							role="tab"
							aria-selected={activeTab === "threads"}
							onClick={() => setActiveTab("threads")}
							className={cn(
								"relative z-10 flex h-full w-1/2 items-center justify-center gap-1.5 rounded-[6.5px] text-[12px] leading-4 font-medium transition-colors duration-150",
								activeTab === "threads"
									? "text-sidebar-foreground"
									: "text-sidebar-muted hover:text-sidebar-foreground",
							)}
						>
							<FolderKanban aria-hidden="true" className="size-[14px] shrink-0" strokeWidth={1.75} />
							<span>线程</span>
							{pendingCount > 0 && (
								<span className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-[var(--status-attention-soft)] px-1 text-[10.5px] font-medium tabular-nums text-[var(--status-attention)]">
									{pendingCount}
								</span>
							)}
						</button>
						<button
							type="button"
							role="tab"
							aria-selected={activeTab === "outputs"}
							onClick={() => setActiveTab("outputs")}
							className={cn(
								"relative z-10 flex h-full w-1/2 items-center justify-center gap-1.5 rounded-[6.5px] text-[12px] leading-4 font-medium transition-colors duration-150",
								activeTab === "outputs"
									? "text-sidebar-foreground"
									: "text-sidebar-muted hover:text-sidebar-foreground",
							)}
						>
							<Layers aria-hidden="true" className="size-[14px] shrink-0" strokeWidth={1.75} />
							<span>产出</span>
						</button>
					</div>
				</div>

				<div className="flex h-[38px] items-center justify-between border-t border-[var(--sidebar-divider)] px-2.5">
					<button
						type="button"
						onClick={() => {
							onOpenSettings?.("settings");
							closeMobileDrawer();
						}}
						className="flex h-7 items-center gap-1.5 rounded-[6px] px-2 text-[12px] font-normal text-sidebar-muted transition-[background-color,color,transform] duration-100 ease-out hover:bg-[var(--sidebar-hover)] hover:text-sidebar-foreground active:scale-[0.985]"
					>
						<Settings aria-hidden="true" className="size-[15px] shrink-0" strokeWidth={1.75} />
						<span>设置</span>
					</button>

					<button
						type="button"
						aria-label={workersError ? `后台 Worker 同步失败：${workersError.message}` : `后台 · ${workersCount}`}
						onClick={() => {
							onOpenWorkers?.();
							closeMobileDrawer();
						}}
						className="flex h-6 items-center gap-1.5 rounded-full bg-[var(--sidebar-hover)] px-2 text-[11.5px] text-sidebar-muted tabular-nums transition-[background-color,color,transform] duration-100 ease-out hover:bg-[var(--sidebar-active)] hover:text-sidebar-foreground active:scale-[0.985]"
					>
						<span
							aria-hidden="true"
							className="size-[5px] shrink-0 rounded-full"
							style={{
								backgroundColor: workersError
									? "var(--status-error)"
									: workersCount > 0
										? "var(--status-running)"
										: "var(--status-idle)",
							}}
						/>
						<span>后台 · {workersCount}</span>
						{workersError && (
							<span className="text-[var(--status-error)]" aria-hidden="true">!</span>
						)}
					</button>
				</div>
			</SidebarFooter>

			<Dialog open={registerOpen} onOpenChange={setRegisterOpen}>
				<DialogContent className="max-w-md">
					<DialogHeader>
						<DialogTitle>登记文件夹</DialogTitle>
						<DialogDescription>
							输入本地目录或 Git 仓库绝对路径，登记后可在该目录下创建并管理线程。
						</DialogDescription>
					</DialogHeader>
					<form onSubmit={(event) => void handleRegisterSubmit(event)} className="flex flex-col gap-3">
						<input
							type="text"
							value={rootPathDraft}
							onChange={(event) => setRootPathDraft(event.currentTarget.value)}
							placeholder="例如 D:\Lavender 或 /Users/name/project"
							aria-label="文件夹路径"
							className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground outline-none focus:border-ring"
						/>
						{registerError && (
							<p role="alert" className="text-xs text-[var(--status-error)]">
								{registerError}
							</p>
						)}
						<DialogFooter>
							<Button type="button" variant="ghost" onClick={() => setRegisterOpen(false)}>
								取消
							</Button>
							<Button type="submit" disabled={registerBusy}>
								{registerBusy ? "登记中…" : "登记"}
							</Button>
						</DialogFooter>
					</form>
				</DialogContent>
			</Dialog>

			<Dialog open={createThreadOpen} onOpenChange={setCreateThreadOpen}>
				<DialogContent className="max-w-md">
					<DialogHeader>
						<DialogTitle>新建线程</DialogTitle>
						<DialogDescription>
							在已登记文件夹下开启一个独立 Agent 线程（默认 Pi RPC）。
						</DialogDescription>
					</DialogHeader>
					<form onSubmit={(event) => void handleCreateThreadSubmit(event)} className="flex flex-col gap-3">
						<label className="flex flex-col gap-1 text-xs text-muted-foreground">
							<span>所属文件夹</span>
							<select
								value={threadFolderId}
								onChange={(event) => setThreadFolderId(event.currentTarget.value)}
								className="h-9 rounded-md border border-input bg-background px-2.5 text-sm text-foreground outline-none focus:border-ring"
							>
								{folders.map((folder) => (
									<option key={folder.id} value={folder.id}>
										{folder.root_path}
									</option>
								))}
							</select>
						</label>

						<label className="flex flex-col gap-1 text-xs text-muted-foreground">
							<span>运行时</span>
							<select
								value={threadAdapter}
								onChange={(event) => setThreadAdapter(event.currentTarget.value as NonNullable<ThreadCreateRequest["adapter"]>)}
								className="h-9 rounded-md border border-input bg-background px-2.5 text-sm text-foreground outline-none focus:border-ring"
							>
								{threadRuntimes === null ? <option value="pi_rpc" disabled>正在检查本地运行时…</option> : visibleThreadRuntimes(threadRuntimes).map((runtime) => (
									<option key={runtime.adapter} value={runtime.adapter} disabled={!runtime.available}
										title={runtime.reason ?? runtime.version ?? runtime.label}>
										{threadRuntimeOptionText(runtime)}
									</option>
								))}
							</select>
						</label>

						<label className="flex flex-col gap-1 text-xs text-muted-foreground">
							<span>线程目标</span>
							<textarea
								rows={2}
								value={threadGoalDraft}
								onChange={(event) => setThreadGoalDraft(event.currentTarget.value)}
								placeholder="描述这条线程需要完成的目标…"
								className="w-full resize-none rounded-md border border-input bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-ring"
							/>
						</label>

						<div className="flex flex-col gap-1 text-xs text-muted-foreground">
							<span>角色</span>
							<div className="grid grid-cols-2 gap-2">
								<button
									type="button"
									onClick={() => setThreadRole("writer")}
									className={cn(
										"flex h-9 items-center justify-center rounded-md border text-xs font-medium transition-colors",
										threadRole === "writer"
											? "border-foreground/30 bg-accent text-foreground"
											: "border-border text-muted-foreground hover:bg-muted/50",
									)}
								>
									写（writer）
								</button>
								<button
									type="button"
									onClick={() => setThreadRole("reviewer")}
									className={cn(
										"flex h-9 items-center justify-center rounded-md border text-xs font-medium transition-colors",
										threadRole === "reviewer"
											? "border-foreground/30 bg-accent text-foreground"
											: "border-border text-muted-foreground hover:bg-muted/50",
									)}
								>
									审（reviewer · 只读）
								</button>
							</div>
						</div>

						{createThreadError && (
							<p role="alert" className="text-xs text-[var(--status-error)]">
								{createThreadError}
							</p>
						)}

						<DialogFooter>
							<Button type="button" variant="ghost" onClick={() => setCreateThreadOpen(false)}>
								取消
							</Button>
							<Button type="submit" disabled={createThreadBusy || !threadRuntimes?.some(runtime => runtime.adapter === threadAdapter && runtime.available)}>
								{createThreadBusy ? "创建中…" : "新建线程"}
							</Button>
						</DialogFooter>
					</form>
				</DialogContent>
			</Dialog>

			{!collapsed && (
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
 * Left navigation sidebar (v5): top Lavender home button + search/create/collapse actions,
 * folder-grouped single-line threads, R's outputs (panels + workspace views),
 * full-width segmented switcher, bottom utility row (设置 + 后台 · N), and 220-320px resizer.
 */
export default function Sidebar({
	view,
	collapsed,
	onToggleCollapsed,
	folders = [],
	threads = [],
	panels = [],
	pendingApprovals = [],
	pendingApprovalTotal,
	resourceErrors,
	onRetryResource,
	workersCount = 0,
	selectedThreadId = null,
	selectedPanelId = null,
	width = SIDEBAR_DEFAULT_WIDTH,
	resizing = false,
	onGoChat,
	onNavigate,
	onSelectThread,
	onSelectPanel,
	onOpenSearch,
	onOpenSettings,
	onOpenWorkers,
	onRegisterFolder,
	onRemoveFolder,
	onCreateThread,
	onResizeStart,
	onResizeReset,
}: {
	view: string;
	collapsed?: boolean;
	onToggleCollapsed?: (collapsed: boolean) => void;
	folders?: FolderView[];
	threads?: ThreadView[];
	panels?: RssPanelResponse[];
	pendingApprovals?: PendingApprovalItem[];
	pendingApprovalTotal?: number;
	resourceErrors?: ResourceErrors;
	onRetryResource?: () => void;
	workersCount?: number;
	selectedThreadId?: string | null;
	selectedPanelId?: string | null;
	activeTasks?: TaskView[];
	tasks?: TaskView[];
	archivedTasks?: TaskView[];
	automations?: AutomationItem[];
	pendingCards?: AttentionCard[];
	selectedTaskId?: string | null;
	width?: number;
	resizing?: boolean;
	searchOpen?: boolean;
	onOpenSearchChange?: (open: boolean) => void;
	onGoChat?: () => void;
	onNavigate: (view: NavTarget) => void;
	onSelectTask?: (taskId: string) => void;
	onSelectThread?: (threadId: string) => void;
	onSelectPanel?: (panelId: string) => void;
	onOpenSearch?: () => void;
	onOpenSettings?: (page: SettingsPage) => void;
	onOpenWorkers?: () => void;
	onRegisterFolder?: (rootPath: string) => Promise<FolderView>;
	onRemoveFolder?: (folderId: string) => Promise<void>;
	onCreateThread?: (payload: ThreadCreateRequest) => Promise<ThreadDetail>;
	onResizeStart?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
	onResizeReset?: () => void;
}) {
	return (
		<aside id="sidebar" className="sidebar col-start-1 row-start-1 min-w-0 overflow-hidden"
			inert={collapsed}
			aria-hidden={collapsed}
		>
			<div
				className={`flex h-full w-[var(--left-w)] flex-col bg-sidebar transition-opacity duration-200 ease-out ${collapsed ? "opacity-0" : "opacity-100"}`}
			>
				<SidebarProvider
					open={!collapsed}
					onOpenChange={(open) => onToggleCollapsed?.(!open)}
					className="h-full min-h-0 w-[var(--left-w)] min-w-0"
					style={{ "--sidebar-width": "var(--left-w)" } as CSSProperties}
				>
					<SidebarInner
						view={view}
						collapsed={collapsed}
						onToggleCollapsed={onToggleCollapsed}
						folders={folders}
						threads={threads}
						panels={panels}
						pendingApprovals={pendingApprovals}
						pendingApprovalTotal={pendingApprovalTotal}
						resourceErrors={resourceErrors}
						onRetryResource={onRetryResource}
						workersCount={workersCount}
						selectedThreadId={selectedThreadId}
						selectedPanelId={selectedPanelId}
						width={width}
						resizing={resizing}
						onGoChat={onGoChat}
						onNavigate={onNavigate}
						onSelectThread={onSelectThread ?? (() => {})}
						onSelectPanel={onSelectPanel ?? (() => {})}
						onOpenSearch={onOpenSearch}
						onOpenSettings={onOpenSettings}
						onOpenWorkers={onOpenWorkers}
						onRegisterFolder={onRegisterFolder}
						onRemoveFolder={onRemoveFolder}
						onCreateThread={onCreateThread}
						onResizeStart={onResizeStart}
						onResizeReset={onResizeReset}
					/>
				</SidebarProvider>
			</div>
		</aside>
	);
}
