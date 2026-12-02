import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { getLegacyBindings, getRssBindings, getRssWatches, setRssBinding, setRssWatch } from "./api";
import type { AutomationItem, LegacyBinding, RssBinding, TaskView } from "./api";
import { RssRebindDialog } from "./RssRebindDialog";
import { GitHubConnector } from "./GitHubConnector";
import { LocalDirectoryConnector } from "./LocalDirectoryConnector";
import { MailConnector } from "./MailConnector";

export type PageKind = "library" | "automation" | "connectors";

const statusLabels: Record<string, string> = {
	open: "排队中",
	running: "运行中",
	waiting_user: "等你处理",
	completed: "已完成",
	failed: "失败",
	cancelled: "已取消",
};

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
export default function PageView({ kind, tasks, archivedTasks, automations, hasTopBanner = false, onTask, onToggleAutomation,
    onReanchorAutomation, onConvertAutomationToReminder, onDeterministicRule }: {
	kind: PageKind;
	tasks: TaskView[];
	archivedTasks: TaskView[];
	automations: AutomationItem[];
	hasTopBanner?: boolean;
	onTask: (taskId: string) => void;
	onToggleAutomation?: (item: AutomationItem) => void;
	onReanchorAutomation?: (item: AutomationItem) => void;
	onConvertAutomationToReminder?: (item: AutomationItem) => void;
	onDeterministicRule?: (item: AutomationItem, deterministic: boolean) => Promise<void>;
}) {
	const isAutomation = kind === "automation";
	const isConnectors = kind === "connectors";
	const [savingRule, setSavingRule] = useState<string | null>(null);
	const [ruleError, setRuleError] = useState("");

	async function saveDeterministicRule(item: AutomationItem, checked: boolean) {
		if (savingRule !== null || !onDeterministicRule) return;
		setSavingRule(item.id);
		setRuleError("");
		try {
			await onDeterministicRule(item, checked);
		} catch (error) {
			setRuleError(error instanceof Error ? error.message : "无法保存确定性规则");
		} finally {
			setSavingRule(null);
		}
	}
	const [rssBindings, setRssBindings] = useState<RssBinding[]>([]);
	const [legacyBindings, setLegacyBindings] = useState<LegacyBinding[]>([]);
	const [rssUrl, setRssUrl] = useState("");
	const [rssScope, setRssScope] = useState<"" | "item" | "feed">("");
	const [rssItem, setRssItem] = useState("");
	const [rssTask, setRssTask] = useState("");
	const [rssError, setRssError] = useState("");
	const [rssSaving, setRssSaving] = useState(false);
	const [rssWatches, setRssWatches] = useState<AutomationItem[]>([]);
	const [rssIntervalDrafts, setRssIntervalDrafts] = useState<Record<string, string>>({});
	const [rssWatchSaving, setRssWatchSaving] = useState<string | null>(null);
	const [rssLoaded, setRssLoaded] = useState(false);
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
		void Promise.all([getRssBindings(), getRssWatches(), getLegacyBindings()]).then(([bindings, watches, legacy]) => {
			if (active) {
				setRssBindings(bindings.bindings);
				setLegacyBindings(legacy.bindings);
				setRssWatches(watches.watches.filter(item => item.archived_at === null));
				setRssLoaded(true);
			}
		}).catch(() => { if (active) setRssError("无法读取 RSS 订阅设置"); });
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
		const precise = [item.trigger.include, item.trigger.from].some(list => Array.isArray(list)
			&& list.some(value => typeof value === "string" && value.trim()));
		const deterministic = item.trigger.deterministic === true;
		return <div key={item.id}
			className="pageview-row flex w-full flex-wrap items-center gap-3 rounded-[10px] px-4 py-3 text-left transition-colors duration-150 hover:bg-foreground/[0.05]">
			<span className="flex min-w-0 flex-1 flex-col gap-0.5">
				<span className="truncate text-sm text-ink">{item.name}</span>
				<span className="text-xs text-dim">{triggerSummary(item)}</span>
			</span>
			{paused && <span className="pageview-paused shrink-0 text-xs text-dim">已暂停</span>}
			{item.action_kind === "rss_watch" && <span className="text-xs text-dim">在连接器中管理</span>}
			{item.trigger_kind === "event" && item.action_kind === "router_work" && onDeterministicRule &&
				<label className="flex shrink-0 items-center gap-1.5 text-xs text-dim"
					title={precise ? undefined : "确定性规则需要包含关键词或作者筛选"}>
					<input type="checkbox" checked={deterministic}
						disabled={(!precise && !deterministic) || savingRule !== null || item.source_status === "blocked"}
						onChange={event => void saveDeterministicRule(item, event.target.checked)} />确定性规则
				</label>}
			{item.action_kind === "router_work" && item.source_status === "blocked" && <div
				className="min-w-0 flex-[2] rounded-md border border-warning/40 px-3 py-2 text-xs text-warning">
				<p>{item.blocked_reason || "缺少可验证的用户设定，自动启动已阻止。"}</p>
				{item.reanchor_quote && <p className="mt-1 whitespace-pre-wrap break-words text-foreground/75">用户设定：{item.reanchor_quote}</p>}
				{!item.reanchor_message_id && <p className="mt-1">请先在原会话中发送这条自动化的用户设定。</p>}
				<div className="mt-2 flex flex-wrap gap-2">
					{item.reanchor_message_id && onReanchorAutomation && <button type="button"
						onClick={() => onReanchorAutomation(item)}
						className="rounded px-2 py-1 text-ink hover:bg-foreground/[0.08]">确认并重锚定</button>}
					{onConvertAutomationToReminder && <button type="button"
						onClick={() => onConvertAutomationToReminder(item)}
						className="rounded px-2 py-1 text-ink hover:bg-foreground/[0.08]">改为纯提醒</button>}
				</div>
			</div>}
			{item.action_kind !== "rss_watch" && onToggleAutomation && (!paused || item.source_status !== "blocked") && <button type="button" onClick={() => onToggleAutomation(item)}
				className="shrink-0 rounded-full px-2.5 py-1 text-xs text-dim transition-colors duration-150 hover:bg-foreground/[0.07] hover:text-ink">
				{paused ? "启用" : "暂停"}
			</button>}
		</div>;
	}

	async function saveRssWatch(feedUrl: string, enabled: boolean, intervalMinutes?: number) {
		if (!rssLoaded || rssWatchSaving !== null) return;
		setRssWatchSaving(feedUrl);
		setRssError("");
		try {
			const watch = await setRssWatch({ feed_url: feedUrl, enabled, interval_minutes: intervalMinutes });
			setRssWatches(current => [...current.filter(item => item.action.feed_url !== feedUrl), watch]);
			if (intervalMinutes !== undefined) setRssIntervalDrafts(current => {
				const next = { ...current };
				delete next[feedUrl];
				return next;
			});
		} catch (error) {
			setRssError(error instanceof Error ? error.message : "更新 RSS 监听失败");
		} finally {
			setRssWatchSaving(null);
		}
	}

	function rssFeedRow(feedUrl: string, bindings: RssBinding[]) {
		const watch = rssWatches.find(item => item.action.feed_url === feedUrl);
		const savedMinutes = typeof watch?.trigger.seconds === "number" ? watch.trigger.seconds / 60 : 30;
		const draft = rssIntervalDrafts[feedUrl] ?? String(savedMinutes);
		const minutes = Number(draft);
		const valid = Number.isInteger(minutes) && minutes >= 5 && minutes <= 1440;
		const enabled = watch?.enabled === true;
		const busy = !rssLoaded || rssWatchSaving !== null;
		return <section key={feedUrl} aria-label={feedUrl} className="border-b border-border py-3 text-xs text-dim">
			<div className="break-all text-ink">{feedUrl}</div>
			{bindings.map(binding => <div key={binding.item_id ?? ""}>
				{binding.item_id ? `Item · ${binding.item_id}` : "整个 Feed"} → {rssTargets.get(binding.task_id)?.task.goal ?? "目标卷宗不可用"}
			</div>)}
			<div className="mt-2 flex flex-wrap items-center gap-3 text-ink">
				<label className="flex items-center gap-1.5">
					<input type="checkbox" checked={enabled} disabled={busy}
						onChange={event => void saveRssWatch(feedUrl, event.target.checked)} />启用定时监听
				</label>
				<label className="flex items-center gap-1.5">轮询间隔（分钟）
					<input type="number" min={5} max={1440} step={1} value={draft} disabled={busy}
						onChange={event => {
							const value = event.target.value;
							setRssIntervalDrafts(current => ({ ...current, [feedUrl]: value }));
						}} className="w-20 rounded border border-border bg-background px-2 py-1 text-ink" />
				</label>
				<button type="button" disabled={busy || !valid || minutes === savedMinutes}
					onClick={() => void saveRssWatch(feedUrl, enabled, minutes)}
					className="rounded border border-border px-2 py-1 text-ink disabled:opacity-50">保存间隔</button>
			</div>
		</section>;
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
		const showLegacyBindings = filter === "全部" || filter === "未连接";
		const feeds = new Map<string, RssBinding[]>();
		for (const binding of rssBindings) {
			const group = feeds.get(binding.feed_url);
			if (group) group.push(binding);
			else feeds.set(binding.feed_url, [binding]);
		}
		body = <div className="px-4 py-3 sm:px-6">
			<GitHubConnector filter={showSetup ? (showBindings ? "all" : "unconfigured") : "configured"} targets={rssTargets} />
			<MailConnector filter={showSetup ? (showBindings ? "all" : "disconnected") : "connected"} />
			<LocalDirectoryConnector filter={showSetup ? (showBindings ? "all" : "disconnected") : "connected"} />
			{showSetup && <>
			<h2 className="mb-3 text-sm font-medium text-ink">RSS 订阅绑定</h2>
			<label className="mb-2 block text-xs text-dim">Feed URL<input aria-label="RSS Feed URL" type="url" value={rssUrl} onChange={event => setRssUrl(event.target.value)} placeholder="https://example.com/feed.xml" className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink" /></label>
			<label className="mb-2 block text-xs text-dim">匹配范围<select aria-label="匹配范围" value={rssScope} onChange={event => setRssScope(event.target.value as "" | "item" | "feed")} className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink"><option value="">选择范围</option><option value="feed">整个 Feed</option><option value="item">指定上游 Item ID</option></select></label>
			{rssScope === "item" && <label className="mb-2 block text-xs text-dim">上游 Item ID<input aria-label="上游 Item ID" value={rssItem} onChange={event => setRssItem(event.target.value)} className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink" /></label>}
			<label className="mb-3 block text-xs text-dim">目标卷宗<select aria-label="目标卷宗" value={rssTarget} onChange={event => setRssTask(event.target.value)} className="mt-1 block w-full rounded border border-border bg-background px-2 py-1.5 text-sm text-ink"><option value="">选择卷宗</option>{[...rssTargets.values()].map(item => <option key={item.task.id} value={item.task.id}>{item.task.goal}</option>)}</select></label>
			<button type="button" disabled={rssSaving || !rssUrl.trim() || !rssTarget || !rssScope || (rssScope === "item" && !rssItem.trim())} onClick={() => void saveRssBinding()} className="rounded border border-border px-3 py-1.5 text-xs text-ink disabled:opacity-50">{rssSaving ? "保存中…" : "保存绑定"}</button>
			</>}
			{rssError && <p role="alert" className="mt-2 text-xs text-destructive">{rssError}</p>}
			{showLegacyBindings && legacyBindings.length > 0 && <div className="mt-5 border-t border-border pt-3">
				<h2 className="mb-2 text-sm font-medium text-ink">已停用的旧绑定</h2>
				{legacyBindings.map(binding => <div key={`${binding.source}:${binding.thread_key}`} className="border-b border-border py-2 text-xs">
					<p className="text-ink">{binding.source} · {binding.thread_key}</p>
					<p className="mt-1 text-dim">原目标：{binding.target ?? "目标已不存在"} · {binding.reason}</p>
					<RssRebindDialog initialUrl={binding.rss_feed_url ?? ""} targets={rssTargets} onSaved={saved => {
						setRssBindings(current => [...current.filter(item => item.feed_url !== saved.feed_url || item.item_id !== saved.item_id), saved]);
						setFilter("全部");
					}} />
				</div>)}
			</div>}
			{showBindings && <div className="mt-5 border-t border-border pt-3">
				{[...feeds].map(([feedUrl, bindings]) => rssFeedRow(feedUrl, bindings))}
				{rssLoaded && !feeds.size && !rssError && <p className="text-xs text-dim">尚无 RSS 绑定</p>}
			</div>}
		</div>;
	} else {
		if (filter === "文件") { body = empty("文件即将接入"); isEmpty = true; }
		else if (libraryTasks.length === 0) { body = empty("还没有已归档的 Task"); isEmpty = true; }
		else body = libraryTasks.map(taskRow);
	}

	return <section className="pageview view-enter relative flex h-full min-h-0 min-w-0 flex-col" aria-label={title}>
		<div
			className="mx-auto flex w-full max-w-[760px] justify-center px-6 pb-3 pt-[calc(var(--titlebar-h)+8px)]"
			style={hasTopBanner ? { paddingTop: 8 } : undefined}
		>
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
			{isAutomation && ruleError && <p role="alert" className="mx-auto max-w-[760px] px-4 text-xs text-warning sm:px-6">{ruleError}</p>}
			<div className={`mx-auto w-full max-w-[760px] px-4 sm:px-6 ${isEmpty ? "h-full" : "flex flex-col gap-0.5"}`}>
				{body}
			</div>
		</div>
	</section>;
}
