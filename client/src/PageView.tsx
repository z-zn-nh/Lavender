import { useLayoutEffect, useMemo, useRef, useState } from "react";
import type { AutomationItem, TaskView } from "./api";

export type PageKind = "library" | "automation" | "connectors";

const statusLabels: Record<string, string> = {
	open: "排队中",
	running: "运行中",
	waiting_user: "等你处理",
	completed: "已完成",
	failed: "失败",
	cancelled: "已取消",
};

const CONNECTOR_ITEMS = [
	{ id: "rss", name: "RSS 订阅源", detail: "监听文章与资讯更新" },
	{ id: "github", name: "GitHub", detail: "关注仓库动态、Issue 与 PR" },
	{ id: "mail", name: "邮箱（Mail）", detail: "读取来信与确认对外发送" },
];

function timeLabel(iso: string | null | undefined): string {
	if (!iso) return "—";
	const date = new Date(iso);
	if (Number.isNaN(date.getTime())) return iso;
	return date.toLocaleString();
}

function triggerSummary(item: AutomationItem): string {
	if (item.trigger_kind === "time") {
		return item.next_fire_at ? `下次运行 ${timeLabel(item.next_fire_at)}` : "定时触发";
	}
	const source = typeof item.trigger.source === "string" ? item.trigger.source : "event";
	const action = item.action_kind === "remind" ? "提醒" : "交给 Router";
	return `事件 · ${source} · ${action}`;
}

/** Generic main-area page (TASK-26 / TASK-31): aligned title, centered filter
    tabs with a sliding pill, lightweight borderless list rows, and 16px bottom margin. */
export default function PageView({ kind, tasks, archivedTasks, automations, onTask, onToggleAutomation, onCreatePrompt }: {
	kind: PageKind;
	tasks: TaskView[];
	archivedTasks: TaskView[];
	automations: AutomationItem[];
	onTask: (taskId: string) => void;
	onToggleAutomation?: (item: AutomationItem) => void;
	onCreatePrompt?: () => void;
}) {
	const isAutomation = kind === "automation";
	const isConnectors = kind === "connectors";
	const title = isAutomation ? "自动化" : isConnectors ? "连接器" : "Library";
	const filters = isAutomation
		? ["全部", "定时", "事件", "插件"]
		: isConnectors
			? ["全部", "已连接", "未连接"]
			: ["全部", "已归档 Task", "文件"];
	const [filter, setFilter] = useState(filters[0]);

	// Sliding background pill for the active filter tab (TASK-30).
	const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
	const [pill, setPill] = useState<{ left: number; width: number } | null>(null);
	useLayoutEffect(() => {
		const index = filters.indexOf(filter);
		const el = tabRefs.current[index];
		if (!el) return;
		setPill({ left: el.offsetLeft, width: el.offsetWidth });
	}, [filter, kind]);

	// Library: combine finished unarchived tasks and GET /tasks?archived=1.
	const libraryTasks = useMemo(() => {
		const merged = new Map<string, TaskView>();
		for (const item of [...archivedTasks, ...tasks]) {
			if (!["completed", "failed", "cancelled"].includes(item.task.status) && !item.archived_at && !item.task.archived_at) {
				continue;
			}
			merged.set(item.task.id, item);
		}
		return [...merged.values()].sort(
			(a, b) => new Date(b.task.created_at).getTime() - new Date(a.task.created_at).getTime(),
		);
	}, [tasks, archivedTasks]);

	const filteredAutomations = useMemo(() => {
		if (filter === "定时") return automations.filter(item => item.trigger_kind === "time");
		if (filter === "事件") return automations.filter(item => item.trigger_kind === "event");
		return automations;
	}, [automations, filter]);

	function empty(text: string) {
		return <div className="pageview-empty flex h-full items-center justify-center px-6 text-center text-sm text-dim">{text}</div>;
	}

	function taskRow(item: TaskView) {
		const archived = Boolean(item.archived_at ?? item.task.archived_at);
		return <button key={item.task.id} type="button" onClick={() => onTask(item.task.id)}
			className="pageview-row flex w-full items-center gap-3 rounded-[10px] px-4 py-3 text-left transition-colors duration-150 hover:bg-foreground/[0.05]">
			<span className="flex min-w-0 flex-1 flex-col gap-0.5">
				<span className="truncate text-sm text-ink">{item.task.goal}</span>
				<span className="text-xs text-dim">
					{statusLabels[item.task.status] ?? item.task.status} · {timeLabel(item.task.created_at)}
				</span>
			</span>
			{archived && <span className="shrink-0 text-xs text-dim">已归档</span>}
		</button>;
	}

	function automationRow(item: AutomationItem) {
		const paused = !item.enabled;
		if (item.legacy) {
			return <button key={item.id} type="button" onClick={() => onTask(item.id)}
				className="pageview-row flex w-full items-center gap-3 rounded-[10px] px-4 py-3 text-left transition-colors duration-150 hover:bg-foreground/[0.05]">
				<span className="flex min-w-0 flex-1 flex-col gap-0.5">
					<span className="truncate text-sm text-ink">{item.name}</span>
					<span className="text-xs text-dim">{triggerSummary(item)}</span>
				</span>
				{paused && <span className="pageview-paused shrink-0 text-xs text-dim">已暂停</span>}
			</button>;
		}
		return <div key={item.id}
			className="pageview-row flex w-full items-center gap-3 rounded-[10px] px-4 py-3 text-left transition-colors duration-150 hover:bg-foreground/[0.05]">
			<span className="flex min-w-0 flex-1 flex-col gap-0.5">
				<span className="truncate text-sm text-ink">{item.name}</span>
				<span className="text-xs text-dim">{triggerSummary(item)}</span>
			</span>
			{paused && <span className="pageview-paused shrink-0 text-xs text-dim">已暂停</span>}
			{onToggleAutomation && <button type="button" onClick={() => onToggleAutomation(item)}
				className="shrink-0 rounded-full px-2.5 py-1 text-xs text-dim transition-colors duration-150 hover:bg-foreground/[0.07] hover:text-ink">
				{paused ? "启用" : "暂停"}
			</button>}
		</div>;
	}

	function connectorRow(item: { id: string; name: string; detail: string }) {
		return <button key={item.id} type="button" onClick={onCreatePrompt}
			className="pageview-row flex w-full items-center gap-3 rounded-[10px] px-4 py-3 text-left transition-colors duration-150 hover:bg-foreground/[0.05]">
			<span className="flex min-w-0 flex-1 flex-col gap-0.5">
				<span className="truncate text-sm text-ink">{item.name}</span>
				<span className="text-xs text-dim">{item.detail}</span>
			</span>
			<span className="shrink-0 text-xs text-dim">未连接</span>
		</button>;
	}

	let body;
	let isEmpty = false;
	if (isAutomation) {
		if (filter === "插件") { body = empty("即将接入"); isEmpty = true; }
		else if (filteredAutomations.length === 0) {
			const label = filter === "定时" ? "还没有定时自动化，点顶部 + 在聊天里新建"
				: filter === "事件" ? "还没有事件自动化，点顶部 + 在聊天里新建"
					: "还没有自动化，点顶部 + 在聊天里新建";
			body = empty(label);
			isEmpty = true;
		} else body = filteredAutomations.map(automationRow);
	} else if (isConnectors) {
		if (filter === "已连接") { body = empty("还没有已连接的连接器，点顶部 + 在聊天里接入"); isEmpty = true; }
		else body = CONNECTOR_ITEMS.map(connectorRow);
	} else {
		if (filter === "文件") { body = empty("文件即将接入"); isEmpty = true; }
		else if (libraryTasks.length === 0) { body = empty("还没有已归档的 Task"); isEmpty = true; }
		else body = libraryTasks.map(taskRow);
	}

	return <section className="pageview view-enter relative flex h-full min-h-0 min-w-0 flex-col" aria-label={title}>
		<div className="mx-auto flex w-full max-w-[760px] justify-center px-6 pb-3 pt-[calc(var(--titlebar-h)+8px)]">
			<div className="pageview-filters relative flex w-fit items-center gap-1 rounded-full border border-border bg-foreground/[0.03] p-0.5" role="tablist">
				{pill && <span aria-hidden="true"
					className="pageview-chip-indicator pointer-events-none absolute top-0.5 bottom-0.5 left-0 rounded-full bg-foreground/[0.09] transition-[transform,width] duration-200 ease-out"
					style={{ width: pill.width, transform: `translateX(${pill.left}px)` }} />}
				{filters.map((name, index) => <button key={name} ref={el => { tabRefs.current[index] = el; }}
					type="button" role="tab" aria-selected={filter === name}
					onClick={() => setFilter(name)}
					className={`pageview-chip relative z-10 rounded-full px-3.5 py-1 text-xs transition-colors duration-150 ${filter === name ? "pageview-chip-active font-medium text-ink" : "text-dim hover:text-ink"}`}>
					{name}
				</button>)}
			</div>
		</div>
		<div className="pageview-list min-h-0 flex-1 overflow-y-auto pb-4">
			<div className={`mx-auto w-full max-w-[760px] px-4 sm:px-6 ${isEmpty ? "h-full" : "flex flex-col gap-0.5"}`}>
				{body}
			</div>
		</div>
	</section>;
}
