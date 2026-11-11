import { useState } from "react";
import type { TaskView } from "./api";
import type { BotState } from "./workspaceModel";
import { stateLabels } from "./workspaceModel";
import { Avatar, Icon } from "./ui";
import { desktop } from "./WindowControls";
import { OverflowFadeContainer } from "./components/overflow-fade/OverflowFadeContainer";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "./components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "./components/ui/tooltip";

export type SettingsPage = "rename" | "persona" | "connectors" | "settings";

const profilePages: Array<[Exclude<SettingsPage, "settings">, string]> = [
	["rename", "改名"],
	["persona", "人设"],
	["connectors", "连接器"],
];

function firstLine(value: string | null | undefined): string {
	if (!value) return "";
	return value.split(/\r?\n/, 1)[0].trim();
}

function scheduleTime(item: TaskView): string {
	if (!item.schedule) return "";
	if (!item.schedule.enabled) return "已暂停";
	if (!item.schedule.next_fire_at) return "等待中";
	return new Date(item.schedule.next_fire_at).toLocaleString("zh-CN", {
		month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
	});
}

function schedulePreview(item: TaskView): string {
	const latest = item.results[item.results.length - 1];
	return firstLine(latest?.summary) || firstLine(item.brief?.goal)
		|| (item.schedule?.enabled ? "等待下次推送" : "已暂停");
}

export default function Sidebar({ collapsed, state, count, view, schedules, unreadTasks, activeTaskId, onCollapse, onChat, onInbox, onTask, onSettings }: {
	collapsed: boolean; state: BotState; count: number; view: "chat" | "inbox";
	schedules: TaskView[]; unreadTasks: Set<string>; activeTaskId?: string | null;
	onCollapse: () => void; onChat: () => void; onInbox: () => void;
	onTask: (id: string) => void; onSettings: (page: SettingsPage) => void;
}) {
	const [menu, setMenu] = useState(false);
	return <aside id="sidebar" className="sidebar min-w-0 overflow-hidden" inert={collapsed} aria-hidden={collapsed}>
		<div className="flex h-full w-[248px] flex-col border-r border-white/[0.06] bg-sidebar px-3">
			{/* Inbox row + collapse control */}
			<div className="flex h-11 shrink-0 items-center gap-1 pt-1.5">
				<button onClick={onInbox} aria-current={view === "inbox" ? "page" : undefined}
					className={`flex h-8 min-w-0 flex-1 items-center gap-2 rounded-md px-2 text-sm transition-colors hover:bg-white/[0.04] ${view === "inbox" ? "bg-white/[0.04] text-ink" : "text-ink"}`}>
					<Icon name="inbox" size={16} className="shrink-0 text-dim" />
					<span className="min-w-0 flex-1 truncate text-left">Inbox</span>
					<span className="shrink-0 text-xs tabular-nums text-dim" aria-label={`${count} 件待处理`}>{count}</span>
				</button>
				<Tooltip>
					<TooltipTrigger asChild>
						<button aria-label="折叠侧边栏" aria-expanded={!collapsed} onClick={onCollapse}
							className="flex size-8 shrink-0 items-center justify-center rounded-md text-dim transition-colors hover:bg-white/[0.06] hover:text-ink">
							<Icon name="panel" size={16} />
						</button>
					</TooltipTrigger>
					<TooltipContent side="bottom">折叠侧边栏</TooltipContent>
				</Tooltip>
			</div>

			{/* Identity */}
			<div className="flex shrink-0 flex-col items-center gap-2 pb-5 pt-4" data-tauri-drag-region={desktop || undefined}>
				<button className="rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring" onClick={onChat} aria-label="回到聊天">
					<Avatar state={state} size={80} />
				</button>
				<div className="flex items-center gap-0.5">
					<button onClick={onChat} className="text-sm font-semibold tracking-[-0.01em] text-ink">Lavender</button>
					<DropdownMenu open={menu} onOpenChange={setMenu}>
						<DropdownMenuTrigger asChild>
							<button aria-label="更多选项" aria-expanded={menu}
								className="flex size-6 items-center justify-center rounded-md text-dim transition-colors hover:bg-white/[0.06] hover:text-ink">
								<Icon name="more" size={14} />
							</button>
						</DropdownMenuTrigger>
						<DropdownMenuContent align="center" side="bottom" className="w-36">
							{profilePages.map(([page, label]) => (
								<DropdownMenuItem key={page} onSelect={() => { setMenu(false); onSettings(page); }}>{label}</DropdownMenuItem>
							))}
						</DropdownMenuContent>
					</DropdownMenu>
				</div>
				<span className="text-xs text-dim" aria-live="polite">{stateLabels[state]}</span>
			</div>

			{/* Scheduled work */}
			<section className="flex min-h-0 flex-1 flex-col" aria-label="定时">
				<h2 className="shrink-0 px-2 pb-1 text-xs font-medium tracking-wide text-dim">定时</h2>
				<OverflowFadeContainer className="min-h-0 flex-1 overflow-y-auto pb-2" fadeEdges={["bottom"]}>
					{schedules.length === 0
						? <div className="px-2 py-8 text-center">
							<Icon name="clock" size={18} className="mx-auto text-dim/60" />
							<p className="mt-3 text-xs text-dim">还没有定时推送</p>
						</div>
						: schedules.map(item => {
							const unread = unreadTasks.has(item.task.id);
							const active = activeTaskId === item.task.id;
							const time = scheduleTime(item);
							return <button key={item.task.id} onClick={() => onTask(item.task.id)}
								className={`relative mb-0.5 flex w-full flex-col gap-0.5 rounded-[6px] px-2 py-1.5 text-left transition-colors hover:bg-white/[0.04] ${active ? "bg-white/[0.04]" : ""}`}>
								<span className="flex min-w-0 items-center gap-2">
									<Icon name="clock" size={14} className="shrink-0 text-dim" />
									<span className="min-w-0 flex-1 truncate text-sm text-ink">{item.task.goal}</span>
									{time && <span className="shrink-0 text-xs tabular-nums text-dim">{time}</span>}
								</span>
								<span className="flex min-w-0 items-center gap-2 pl-6">
									<span className="min-w-0 flex-1 truncate text-xs text-dim">{schedulePreview(item)}</span>
									{unread && <i className="size-1.5 shrink-0 rounded-full bg-bot" aria-label="有新内容" />}
								</span>
							</button>;
						})}
				</OverflowFadeContainer>
			</section>

			{/* Connect apps + settings */}
			<div className="flex shrink-0 items-center gap-2 border-t border-white/[0.06] py-3">
				<button onClick={() => onSettings("connectors")}
					className="flex h-8 min-w-0 flex-1 items-center gap-2 rounded-full bg-white/[0.04] px-3 text-xs text-ink transition-colors hover:bg-white/[0.07]">
					<Icon name="plug" size={14} className="shrink-0 text-dim" />
					<span className="truncate">Connect apps</span>
				</button>
				<Tooltip>
					<TooltipTrigger asChild>
						<button aria-label="设置" onClick={() => onSettings("settings")}
							className="flex size-8 shrink-0 items-center justify-center rounded-full text-dim transition-colors hover:bg-white/[0.06] hover:text-ink">
							<Icon name="settings" size={16} />
						</button>
					</TooltipTrigger>
					<TooltipContent side="top">设置</TooltipContent>
				</Tooltip>
			</div>
		</div>
	</aside>;
}
