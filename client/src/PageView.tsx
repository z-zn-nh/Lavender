import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { getRssBindings, setRssBinding } from "./api";
import type { AutomationItem, RssBinding, TaskView } from "./api";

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
	const [rssBindings, setRssBindings] = useState<RssBinding[]>([]);
	const [rssUrl, setRssUrl] = useState("");
	const [rssScope, setRssScope] = useState<"" | "item" | "feed">("");
	const [rssItem, setRssItem] = useState("");
	const [rssTask, setRssTask] = useState("");
	const [rssError, setRssError] = useState("");
	const [rssSaving, setRssSaving] = useState(false);
	const rssTargets = useMemo(() => {
		const merged = new Map([...archivedTasks, ...tasks].map(item => [item.task.id, item]));
		return new Map([...merged].filter(([, { task, brief, dossier_stage, archived_at }]) =>
			task.kind === "single_step" && !task.parent_task_id && brief && dossier_stage !== "cold"
			&& task.status !== "cancelled" && task.status !== "failed"
			&& (!(archived_at ?? task.archived_at) || task.status === "completed")));
	}, [tasks, archivedTasks]);
	const rssTarget = rssTargets.has(rssTask) ? rssTask : "";
	useEffect(() => {
		if (!isConnectors) return;
		let active = true;
		void getRssBindings().then(value => { if (active) setRssBindings(value.bindings); })
			.catch(() => { if (active) setRssError("无法读取 RSS 订阅绑定"); });
		return () => { active = false; };
	}, [isConnectors]);
	useEffect(() => {
		if (rssTask && !rssTarget) setRssTask("");
	}, [rssTask, rssTarget]);

	async function saveRssBinding() {
		if (rssSaving || !rssTarget || !rssScope || !rssUrl.trim() || (rssScope === "item" && !rssItem.trim())) return;
		setRssSaving(true);
		setRssError("");
		try {
			const binding = await setRssBinding({
				feed_url: rssUrl.trim(),
				scope: rssScope,
				item_id: rssScope === "item" ? rssItem.trim() : null,
				task_id: rssTarget,
			});
			setRssBindings(current => [...current.filter(item => !(item.feed_url === binding.feed_url && item.item_id === binding.item_id)), binding]);
			setRssUrl("");
			setRssItem("");
		} catch (error) {
			setRssError(error instanceof Error ? error.message : "保存 RSS 绑定失败");
		} finally {
			setRssSaving(false);
		}
	}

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
		const showBindings = filter !== "未连接";
		const showSetup = filter !== "已连接";
		body = <div className="px-4 py-3 sm:px-6">
			{showSetup && <>
			<h2 className="mb-3 text-sm font-medium text-ink">RSS 订阅绑定</h2>
			<label className="mb-2 block text-xs text-dim">Feed URL<input aria-label="RSS Feed URL" type="url" value={rssUrl} onChange={event => setRssUrl(event.target.value)} placeholder="https://example.com/feed.xml" className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink" /></label>
			<label className="mb-2 block text-xs text-dim">匹配范围<select aria-label="匹配范围" value={rssScope} onChange={event => setRssScope(event.target.value as "" | "item" | "feed")} className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink"><option value="">选择范围</option><option value="feed">整个 Feed</option><option value="item">指定上游 Item ID</option></select></label>
			{rssScope === "item" && <label className="mb-2 block text-xs text-dim">上游 Item ID<input aria-label="上游 Item ID" value={rssItem} onChange={event => setRssItem(event.target.value)} className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink" /></label>}
			<label className="mb-3 block text-xs text-dim">目标卷宗<select aria-label="目标卷宗" value={rssTarget} onChange={event => setRssTask(event.target.value)} className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink"><option value="">选择卷宗</option>{[...rssTargets.values()].map(item => <option key={item.task.id} value={item.task.id}>{item.task.goal}</option>)}</select></label>
			<button type="button" disabled={rssSaving || !rssUrl.trim() || !rssTarget || !rssScope || (rssScope === "item" && !rssItem.trim())} onClick={() => void saveRssBinding()} className="rounded border border-border px-3 py-1.5 text-xs text-ink disabled:opacity-50">{rssSaving ? "保存中…" : "保存绑定"}</button>
			</>}
			{rssError && <p role="alert" className="mt-2 text-xs text-destructive">{rssError}</p>}
			{showBindings && <div className="mt-5 border-t border-border pt-3">
				{rssBindings.map(binding => <div key={JSON.stringify([binding.feed_url, binding.item_id])} className="border-b border-border py-2 text-xs text-dim">
					<div className="break-all text-ink">{binding.feed_url}</div>
					<div>{binding.item_id ? `Item · ${binding.item_id}` : "整个 Feed"} → {rssTargets.get(binding.task_id)?.task.goal ?? "目标卷宗不可用"}</div>
				</div>)}
				{!rssBindings.length && !rssError && <p className="text-xs text-dim">尚无 RSS 绑定</p>}
			</div>}
			{showSetup && <div className="mt-6 border-t border-border pt-3">{CONNECTOR_ITEMS.filter(item => item.id !== "rss").map(connectorRow)}</div>}
		</div>;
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
