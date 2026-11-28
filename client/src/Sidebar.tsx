import { useMemo, useState } from "react";
import type { CSSProperties, FormEvent, PointerEvent as ReactPointerEvent } from "react";
import {
	Blocks,
	ChevronDown,
	CircleDot,
	Folder,
	FolderPlus,
	GitPullRequest,
	Inbox,
	Layers,
	Loader2,
	MessageSquare,
	MoreHorizontal,
	Plug,
	Plus,
	Search,
	Settings,
	Zap,
} from "lucide-react";
import type { AutomationItem, TaskStatus, TaskView } from "./api";
import { desktop } from "./WindowControls";
import type { AttentionCard } from "./workspaceModel";
import { elapsedText, taskStatusLabels } from "./workspaceModel";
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

export type SettingsPage = "rename" | "persona" | "settings";
export type NavTarget = "library" | "automation" | "connectors" | "plugins";
export type ProjectScope = "all" | "none";

export const SIDEBAR_DEFAULT_WIDTH = 240;
export const SIDEBAR_MIN_WIDTH = 200;
export const SIDEBAR_MAX_WIDTH = 300;
export const MAX_SIDEBAR_TASKS = 6;

function ThreadStatusIcon({ status }: { status: TaskStatus }) {
	if (status === "running") {
		return <Loader2 strokeWidth={1.5} className="mt-[2px] animate-spin" />;
	}
	if (status === "waiting_user") {
		return <CircleDot strokeWidth={1.5} className="mt-[2px]" />;
	}
	return <MessageSquare strokeWidth={1.5} className="mt-[2px]" />;
}

interface SidebarInnerProps {
	view: string;
	collapsed?: boolean;
	onToggleCollapsed?: (collapsed: boolean) => void;
	tasks: TaskView[];
	pendingCards: AttentionCard[];
	selectedTaskId: string | null;
	width: number;
	resizing: boolean;
	onNavigate: (view: NavTarget) => void;
	onSelectTask: (taskId: string) => void;
	onOpenSearch?: () => void;
	onOpenSettings?: (page: SettingsPage) => void;
	onResizeStart?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
	onResizeReset?: () => void;
}

function SidebarInner({
	view,
	collapsed,
	onToggleCollapsed,
	tasks,
	pendingCards,
	selectedTaskId,
	width,
	resizing,
	onNavigate,
	onSelectTask,
	onOpenSearch,
	onOpenSettings,
	onResizeStart,
	onResizeReset,
}: SidebarInnerProps) {
	const { isMobile } = useSidebar();
	const [projectScope, setProjectScope] = useState<ProjectScope>("all");
	const [newFolderOpen, setNewFolderOpen] = useState(false);

	const closeMobileDrawer = () => {
		if (isMobile || (typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches)) {
			onToggleCollapsed?.(true);
		}
	};

	const sortedTasks = useMemo(
		() => [...tasks].sort((a, b) => Date.parse(b.task.created_at) - Date.parse(a.task.created_at)),
		[tasks],
	);

	const pendingCountByTask = useMemo(() => {
		const map = new Map<string, number>();
		for (const card of pendingCards) {
			if (card.kind === "approval" && card.taskId) {
				map.set(card.taskId, (map.get(card.taskId) ?? 0) + 1);
			}
		}
		return map;
	}, [pendingCards]);

	const scopeLabel = projectScope === "all" ? "All projects" : "No project";

	const renderThreadItem = (item: TaskView) => {
		const isActive = view === "task" && selectedTaskId === item.task.id;
		const statusLabel = taskStatusLabels[item.task.status] ?? item.task.status;
		const timeText = elapsedText(item.task.created_at);
		const pendingCount = pendingCountByTask.get(item.task.id) ?? 0;
		const metaText = item.runs.length > 0 ? `${statusLabel} · ${item.runs.length} 轮` : statusLabel;

		return (
			<SidebarMenuItem key={item.task.id}>
				<SidebarMenuButton
					size="lg"
					isActive={isActive}
					aria-current={isActive ? "page" : undefined}
					onClick={() => {
						onSelectTask(item.task.id);
						closeMobileDrawer();
					}}
				>
					<ThreadStatusIcon status={item.task.status} />
					<ItemContent className="min-w-0 gap-0">
						<ItemHeader className="w-full min-w-0 basis-auto">
							<ItemTitle className="block min-w-0 flex-1 truncate text-[14px] leading-[20px] font-medium">
								{item.task.goal}
							</ItemTitle>
							<span className="shrink-0 text-[12px] leading-[16px] font-normal tabular-nums text-sidebar-muted">
								{timeText}
							</span>
						</ItemHeader>
						<ItemDescription className="line-clamp-none block w-full min-w-0 font-mono text-[12px] leading-[16px] text-sidebar-muted">
							<span className="flex w-full min-w-0 items-center gap-1 whitespace-nowrap">
								<span className="min-w-0 truncate">{metaText}</span>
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

	return (
		<ShadcnSidebar collapsible="none" className="w-[var(--left-w)]">
			<SidebarHeader>
				<div className="flex h-8 shrink-0 items-center justify-between px-1">
					<SidebarTrigger
						aria-label="折叠侧栏"
						onClick={isMobile ? (event) => {
							event.preventDefault();
							onToggleCollapsed?.(!collapsed);
						} : undefined}
						className="text-sidebar-icon hover:bg-sidebar-hover hover:text-sidebar-accent-foreground"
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
						aria-label="新建文件夹"
						onClick={() => setNewFolderOpen(true)}
						className="text-sidebar-icon hover:bg-sidebar-hover hover:text-sidebar-accent-foreground [&>svg]:size-[var(--sidebar-icon-size)]"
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
									onClick={() => onOpenSearch?.()}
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
										<SidebarMenuButton size="sm">
											<Folder strokeWidth={1.5} />
											<span className="truncate">{scopeLabel}</span>
											<ChevronDown strokeWidth={1.5} className="ml-auto" />
										</SidebarMenuButton>
									</DropdownMenuTrigger>
									<DropdownMenuContent align="start">
										<DropdownMenuRadioGroup
											value={projectScope}
											onValueChange={(value) => {
												if (value === "all" || value === "none") {
													setProjectScope(value);
													closeMobileDrawer();
												}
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
									className="text-sidebar-icon hover:bg-sidebar-hover hover:text-sidebar-accent-foreground"
								>
									<MoreHorizontal strokeWidth={1.5} />
								</Button>
							</DropdownMenuTrigger>
							<DropdownMenuContent align="end">
								<DropdownMenuLabel>范围：{scopeLabel}</DropdownMenuLabel>
								<DropdownMenuSeparator />
								<DropdownMenuItem disabled>
									在当前范围新建线程（即将上线）
								</DropdownMenuItem>
								<DropdownMenuItem onSelect={() => setProjectScope("all")}>
									All projects
								</DropdownMenuItem>
							</DropdownMenuContent>
						</DropdownMenu>
						<Tooltip>
							<TooltipTrigger asChild>
								<span className="inline-flex">
									<Button
										type="button"
										variant="ghost"
										size="icon-xs"
										aria-label="新建线程"
										disabled
										className="text-sidebar-icon"
									>
										<Plus strokeWidth={1.5} />
									</Button>
								</span>
							</TooltipTrigger>
							<TooltipContent>线程即将上线</TooltipContent>
						</Tooltip>
					</SidebarGroupLabel>

					<SidebarGroupContent>
						{projectScope === "all" ? (
							<div className="flex flex-col gap-[var(--sidebar-folder-gap)]">
								{sortedTasks.length > 0 ? (
									<SidebarGroup className="p-0">
										<SidebarGroupLabel>
											<Inbox strokeWidth={1.5} />
											<span className="truncate">No project</span>
										</SidebarGroupLabel>
										<SidebarGroupContent>
											<SidebarMenu>
												{sortedTasks.map(renderThreadItem)}
											</SidebarMenu>
										</SidebarGroupContent>
									</SidebarGroup>
								) : (
									<SidebarMenu>
										<SidebarMenuItem>
											<SidebarMenuButton size="sm" disabled>
												<span>暂无线程</span>
											</SidebarMenuButton>
										</SidebarMenuItem>
									</SidebarMenu>
								)}
							</div>
						) : (
							<SidebarMenu>
								{sortedTasks.length === 0 ? (
									<SidebarMenuItem>
										<SidebarMenuButton size="sm" disabled>
											<span>暂无线程</span>
										</SidebarMenuButton>
									</SidebarMenuItem>
								) : (
									sortedTasks.map(renderThreadItem)
								)}
							</SidebarMenu>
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

			<Dialog open={newFolderOpen} onOpenChange={setNewFolderOpen}>
				<DialogContent>
					<DialogHeader>
						<DialogTitle>新建文件夹</DialogTitle>
						<DialogDescription>
							项目文件夹功能暂未接入后端，当前线程默认归属「No project」。
						</DialogDescription>
					</DialogHeader>
					<form
						onSubmit={(event: FormEvent) => {
							event.preventDefault();
							setNewFolderOpen(false);
						}}
					>
						<DialogFooter className="mt-4">
							<Button type="submit">知道了</Button>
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
						"sidebar-resizer right-0 left-auto z-30 w-1.5 translate-x-0 cursor-col-resize after:left-auto after:right-0 after:w-px",
						resizing ? "resizing after:bg-foreground/30" : "hover:after:bg-foreground/20",
					)}
				/>
			)}
		</ShadcnSidebar>
	);
}

/**
 * Left navigation sidebar (v5): top collapse + new-folder bar, 搜索 (opens SearchDialog),
 * 插件 (placeholder), 空间 (real Space / Library), 自动化 (real Automation), All projects scope dropdown,
 * grouped 2-line Threads list from real tasks, bottom 设置 + 连接器 footer, and 200-300px SidebarRail resizer.
 */
export default function Sidebar({
	view,
	collapsed,
	onToggleCollapsed,
	activeTasks = [],
	tasks,
	pendingCards = [],
	selectedTaskId = null,
	width = SIDEBAR_DEFAULT_WIDTH,
	resizing = false,
	onNavigate,
	onSelectTask,
	onOpenSearch,
	onOpenSettings,
	onResizeStart,
	onResizeReset,
}: {
	view: string;
	collapsed?: boolean;
	onToggleCollapsed?: (collapsed: boolean) => void;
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
	onSelectTask: (taskId: string) => void;
	onOpenSearch?: () => void;
	onOpenSettings?: (page: SettingsPage) => void;
	onResizeStart?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
	onResizeReset?: () => void;
}) {
	const threadTasks = tasks ?? activeTasks;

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
						tasks={threadTasks}
						pendingCards={pendingCards}
						selectedTaskId={selectedTaskId}
						width={width}
						resizing={resizing}
						onNavigate={onNavigate}
						onSelectTask={onSelectTask}
						onOpenSearch={onOpenSearch}
						onOpenSettings={onOpenSettings}
						onResizeStart={onResizeStart}
						onResizeReset={onResizeReset}
					/>
				</SidebarProvider>
			</div>
		</aside>
	);
}
