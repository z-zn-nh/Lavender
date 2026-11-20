import { useState } from "react";
import { Library, MessageSquare, Zap } from "lucide-react";
import type { ComponentType, PointerEvent as ReactPointerEvent, SVGProps } from "react";
import type { TaskView } from "./api";
import { taskBallColor } from "./demoTasks";
import { Icon, TaskBall } from "./ui";
import { desktop } from "./WindowControls";
import { elapsedText, taskStatusLabels } from "./workspaceModel";

export type SettingsPage = "rename" | "persona" | "settings";
export type NavTarget = "library" | "automation" | "connectors";

export const SIDEBAR_DEFAULT_WIDTH = 240;
export const SIDEBAR_MIN_WIDTH = 200;
export const SIDEBAR_MAX_WIDTH = 300;
export const MAX_SIDEBAR_TASKS = 6;

function NavButton({ glyph: Glyph, label, selected, onSelect }: {
	glyph: ComponentType<SVGProps<SVGSVGElement>>; label: string;
	selected: boolean; onSelect: () => void;
}) {
	return <button type="button" onClick={onSelect} aria-current={selected ? "page" : undefined}
		className={`sidebar-nav flex h-8 items-center gap-2.5 rounded-[8px] px-2.5 text-left text-sm transition-colors duration-[120ms] ${selected ? "bg-foreground/[0.08] font-medium text-ink" : "text-dim hover:bg-foreground/[0.05] hover:text-ink"}`}>
		<Glyph width={16} height={16} strokeWidth={1.75} aria-hidden="true" className="shrink-0" />
		<span className="truncate">{label}</span>
	</button>;
}

/**
 * Left navigation sidebar: top search row, 对话 / Library / 自动化 navigation links,
 * compact active Task list when expanded (omitted when empty or collapsed),
 * bottom Settings + Connectors row, and a 200-300px right-edge width resizer.
 */
export default function Sidebar({
	view, collapsed, activeTasks = [], selectedTaskId = null,
	width = SIDEBAR_DEFAULT_WIDTH, resizing = false,
	onGoChat, onNavigate, onSelectTask, onOpenSearch, onResizeStart, onResizeReset,
}: {
	view: string;
	collapsed?: boolean;
	activeTasks?: TaskView[];
	selectedTaskId?: string | null;
	width?: number;
	resizing?: boolean;
	onGoChat?: () => void;
	onNavigate: (view: NavTarget) => void;
	onSelectTask: (taskId: string) => void;
	onOpenSearch?: () => void;
	onResizeStart?: (event: ReactPointerEvent<HTMLDivElement>) => void;
	onResizeReset?: () => void;
}) {
	const [showAllTasks, setShowAllTasks] = useState(false);
	const visibleTasks = showAllTasks ? activeTasks : activeTasks.slice(0, MAX_SIDEBAR_TASKS);
	const hiddenTaskCount = activeTasks.length - visibleTasks.length;

	return <aside id="sidebar" className="sidebar col-start-1 row-start-1 min-w-0 overflow-hidden" inert={collapsed} aria-hidden={collapsed}>
		<div className={`flex h-full w-[var(--left-w)] flex-col bg-sidebar px-3 pb-2.5 pt-2 transition-opacity duration-200 ease-out ${collapsed ? "opacity-0" : "opacity-100"}`}>
			{/* Top row: left spacer sits underneath the persistent collapse
			    toggle in App; middle gap drags; search stays on the right. */}
			<div className="flex h-8 shrink-0 items-center justify-between gap-1">
				<span className="size-8 shrink-0" aria-hidden="true" />
				<span className="h-full min-w-2 flex-1" data-tauri-drag-region={desktop || undefined} aria-hidden="true" />
				<button type="button" aria-label="搜索" onClick={onOpenSearch}
					className="flex size-8 shrink-0 items-center justify-center rounded-[10px] text-dim transition-colors hover:bg-foreground/[0.07] hover:text-ink">
					<Icon name="search" size={16} />
				</button>
			</div>

			{/* Main-area navigation; 对话, Library & 自动化. */}
			<nav className="mt-3 flex shrink-0 flex-col gap-0.5" aria-label="导航">
				{onGoChat && <NavButton glyph={MessageSquare} label="对话" selected={view === "chat"} onSelect={onGoChat} />}
				<NavButton glyph={Library} label="Library" selected={view === "library"} onSelect={() => onNavigate("library")} />
				<NavButton glyph={Zap} label="自动化" selected={view === "automation"} onSelect={() => onNavigate("automation")} />
			</nav>

			{/* Compact active Task list: shown only when sidebar is expanded and
			    activeTasks exist; omitted with zero placeholder otherwise. Uses airy
			    agent-sidebar spacing, subtle section header, and 18px status orb. */}
			{!collapsed && activeTasks.length > 0 && <section aria-label="Task" className="mt-3.5 flex min-h-0 flex-col gap-0.5 overflow-y-auto">
				<div className="px-2.5 pb-1 text-[11px] font-medium tracking-[0.02em] text-dim/75">
					任务 · {activeTasks.length}
				</div>
				{visibleTasks.map((item, index) => {
					const selected = view === "task" && selectedTaskId === item.task.id;
					const status = item.task.status;
					const statusText = taskStatusLabels[status] ?? status;
					const elapsed = elapsedText(item.task.created_at);
					return <button key={item.task.id} type="button" onClick={() => onSelectTask(item.task.id)}
						aria-current={selected ? "page" : undefined}
						className={`sidebar-task flex min-h-[46px] shrink-0 items-center gap-2.5 rounded-[10px] px-2.5 py-1.5 text-left transition-colors duration-[120ms] ${selected ? "bg-foreground/[0.08] text-ink" : "text-dim hover:bg-foreground/[0.05] hover:text-ink"}`}>
						<TaskBall working={status === "running"} color={taskBallColor(item.task.id)} size={18} index={index} />
						<span className="flex min-w-0 flex-1 flex-col gap-0.5">
							<span className="flex items-center justify-between gap-2">
								<span className={`min-w-0 flex-1 truncate text-[13px] font-medium leading-[1.35] ${selected ? "text-ink" : "text-ink/90"}`}>{item.task.goal}</span>
								{elapsed && <span className="shrink-0 text-[11px] tabular-nums leading-[1.35] text-dim/75">{elapsed}</span>}
							</span>
							<span className={`truncate text-[11px] leading-[1.3] ${status === "waiting_user" ? "text-warning" : "text-dim/85"}`}>{statusText}</span>
						</span>
					</button>;
				})}
				{hiddenTaskCount > 0 && <button type="button" onClick={() => setShowAllTasks(true)}
					className="sidebar-task-more flex h-8 shrink-0 items-center rounded-[8px] px-2.5 text-left text-xs text-dim transition-colors duration-[120ms] hover:bg-foreground/[0.05] hover:text-ink">
					还有 {hiddenTaskCount} 个
				</button>}
			</section>}

			{/* Bottom row: left spacer sits underneath the persistent Settings circular
			    badge in App; Connectors renders as a bordered pill spanning
			    all remaining sidebar width. */}
			<div className="mt-auto flex shrink-0 items-center gap-1.5 border-t border-sidebar-border/80 pt-2.5">
				<span className="size-8 shrink-0" aria-hidden="true" />
				<button type="button" onClick={() => onNavigate("connectors")}
					aria-current={view === "connectors" ? "page" : undefined}
					className={`sidebar-connectors-pill flex h-8 min-w-0 flex-1 items-center justify-center gap-2 rounded-full border px-2.5 text-xs transition-colors duration-[120ms] ${view === "connectors" ? "border-ring/45 bg-foreground/[0.12] font-medium text-ink" : "border-foreground/[0.14] bg-foreground/[0.06] text-ink/85 hover:bg-foreground/[0.10] hover:text-ink"}`}>
					<Icon name="plug" size={13} className="shrink-0" />
					<span className="truncate">连接器</span>
					<span aria-hidden="true" className="inline-flex shrink-0 items-center -space-x-1">
						<span className="size-2 rounded-full bg-emerald-400/90 ring-1 ring-sidebar" />
						<span className="size-2 rounded-full bg-sky-400/90 ring-1 ring-sidebar" />
						<span className="size-2 rounded-full bg-amber-400/90 ring-1 ring-sidebar" />
					</span>
				</button>
			</div>
		</div>
		{!collapsed && <div role="separator" aria-orientation="vertical" aria-label="调整侧边栏宽度"
			aria-valuemin={SIDEBAR_MIN_WIDTH} aria-valuemax={SIDEBAR_MAX_WIDTH} aria-valuenow={width}
			onPointerDown={onResizeStart} onDoubleClick={onResizeReset}
			className={`sidebar-resizer group absolute inset-y-0 right-0 z-30 flex w-1.5 cursor-col-resize justify-end ${resizing ? "resizing" : ""}`}>
			<span aria-hidden="true" className={`h-full w-px transition-colors duration-150 ${resizing ? "bg-foreground/30" : "bg-transparent group-hover:bg-foreground/20"}`} />
		</div>}
	</aside>;
}
