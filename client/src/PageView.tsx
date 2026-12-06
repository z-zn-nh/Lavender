import { useEffect, useMemo, useState } from "react";
import { getLegacyBindings, getRssBindings, getRssWatches, setRssBinding, setRssWatch } from "./api";
import type { AutomationItem, LegacyBinding, RssBinding, TaskView } from "./api";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Empty, EmptyDescription } from "@/components/ui/empty";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
	Item,
	ItemActions,
	ItemContent,
	ItemDescription,
	ItemGroup,
	ItemTitle,
} from "@/components/ui/item";
import { ScrollArea } from "@/components/ui/scroll-area";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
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
	if (!iso) return "-";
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

/** Generic main-area page (TASK-26 / TASK-31 / Pine Slice 4): centered filter
    tabs, Pine ItemGroup list rows, Card-based connector settings, Skeleton and Empty states. */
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
		return (
			<Empty className="pageview-empty h-full">
				<EmptyDescription>{text}</EmptyDescription>
			</Empty>
		);
	}

	function taskRow(item: TaskView) {
		const archived = Boolean(item.archived_at ?? item.task.archived_at);
		return (
			<Item key={item.task.id} size="sm" variant="default" asChild>
				<Button
					type="button"
					variant="ghost"
					onClick={() => onTask(item.task.id)}
					className="h-auto w-full justify-between px-3 py-2.5 text-left font-normal whitespace-normal"
				>
					<ItemContent className="min-w-0">
						<ItemTitle className="w-full truncate font-normal text-foreground">{item.task.goal}</ItemTitle>
						<ItemDescription className="text-xs tabular-nums">
							{statusLabels[item.task.status] ?? item.task.status} · {timeLabel(item.task.created_at)}
						</ItemDescription>
					</ItemContent>
					{archived && (
						<ItemActions>
							<Badge variant="secondary" className="shrink-0">已归档</Badge>
						</ItemActions>
					)}
				</Button>
			</Item>
		);
	}

	function automationRow(item: AutomationItem) {
		const paused = !item.enabled;
		if (item.legacy) {
			return (
				<Item key={item.id} size="sm" variant="default" asChild>
					<Button
						type="button"
						variant="ghost"
						onClick={() => onTask(item.id)}
						className="h-auto w-full justify-between px-3 py-2.5 text-left font-normal whitespace-normal"
					>
						<ItemContent className="min-w-0">
							<ItemTitle className="w-full truncate font-normal text-foreground">{item.name}</ItemTitle>
							<ItemDescription className="text-xs">{triggerSummary(item)}</ItemDescription>
						</ItemContent>
						{paused && (
							<ItemActions>
								<Badge variant="outline" className="pageview-paused shrink-0">已暂停</Badge>
							</ItemActions>
						)}
					</Button>
				</Item>
			);
		}
		const precise = [item.trigger.include, item.trigger.from].some(list => Array.isArray(list)
			&& list.some(value => typeof value === "string" && value.trim()));
		const deterministic = item.trigger.deterministic === true;
		return (
			<Item key={item.id} size="sm" variant="default" className="hover:bg-muted/50">
				<ItemContent className="min-w-0">
					<ItemTitle className="w-full truncate font-normal text-foreground">{item.name}</ItemTitle>
					<ItemDescription className="text-xs">{triggerSummary(item)}</ItemDescription>
				</ItemContent>
				<ItemActions className="flex-wrap">
					{paused && <Badge variant="outline" className="pageview-paused shrink-0">已暂停</Badge>}
					{item.action_kind === "rss_watch" && <span className="text-xs text-muted-foreground">在连接器中管理</span>}
					{item.trigger_kind === "event" && item.action_kind === "router_work" && onDeterministicRule && (
						<label className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground"
							title={precise ? undefined : "确定性规则需要包含关键词或作者筛选"}>
							<Checkbox
								checked={deterministic}
								disabled={(!precise && !deterministic) || savingRule !== null || item.source_status === "blocked"}
								onCheckedChange={value => void saveDeterministicRule(item, value === true)}
							/>确定性规则
						</label>
					)}
					{item.action_kind !== "rss_watch" && onToggleAutomation && (!paused || item.source_status !== "blocked") && (
						<Button type="button" variant="ghost" size="xs" onClick={() => onToggleAutomation(item)}>
							{paused ? "启用" : "暂停"}
						</Button>
					)}
				</ItemActions>
				{item.action_kind === "router_work" && item.source_status === "blocked" && (
					<Alert variant="destructive" className="basis-full">
						<AlertDescription className="text-xs">
							<p>{item.blocked_reason || "缺少可验证的用户设定，自动启动已阻止。"}</p>
							{item.reanchor_quote && <p className="mt-1 whitespace-pre-wrap break-words text-foreground/75">用户设定：{item.reanchor_quote}</p>}
							{!item.reanchor_message_id && <p className="mt-1">请先在原会话中发送这条自动化的用户设定。</p>}
							<div className="mt-2 flex flex-wrap gap-2">
								{item.reanchor_message_id && onReanchorAutomation && <Button type="button"
									variant="ghost" size="xs"
									onClick={() => onReanchorAutomation(item)}>确认并重锚定</Button>}
								{onConvertAutomationToReminder && <Button type="button"
									variant="ghost" size="xs"
									onClick={() => onConvertAutomationToReminder(item)}>改为纯提醒</Button>}
							</div>
						</AlertDescription>
					</Alert>
				)}
			</Item>
		);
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
		return (
			<Item key={feedUrl} size="sm" variant="outline" aria-label={feedUrl} className="flex-col items-stretch gap-2">
				<ItemContent className="min-w-0">
					<ItemTitle className="break-all text-xs font-medium text-foreground">{feedUrl}</ItemTitle>
					{bindings.map(binding => (
						<ItemDescription key={binding.item_id ?? ""} className="text-xs">
							{binding.item_id ? `Item · ${binding.item_id}` : "整个 Feed"} → {rssTargets.get(binding.task_id)?.task.goal ?? "目标卷宗不可用"}
						</ItemDescription>
					))}
				</ItemContent>
				<div className="flex flex-wrap items-center gap-3 text-xs text-foreground">
					<label className="flex items-center gap-1.5">
						<Checkbox
							checked={enabled}
							disabled={busy}
							onCheckedChange={value => void saveRssWatch(feedUrl, value === true)}
						/>启用定时监听
					</label>
					<label className="flex items-center gap-1.5">轮询间隔（分钟）
						<Input
							type="number"
							min={5}
							max={1440}
							step={1}
							value={draft}
							disabled={busy}
							onChange={event => {
								const value = event.target.value;
								setRssIntervalDrafts(current => ({ ...current, [feedUrl]: value }));
							}}
							className="w-20 text-xs tabular-nums"
						/>
					</label>
					<Button type="button" variant="outline" size="xs" disabled={busy || !valid || minutes === savedMinutes}
						onClick={() => void saveRssWatch(feedUrl, enabled, minutes)}>保存间隔</Button>
				</div>
			</Item>
		);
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
		} else {
			body = <ItemGroup className="gap-1">{filteredAutomations.map(automationRow)}</ItemGroup>;
		}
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
		const canSaveRss = !rssSaving && Boolean(rssUrl.trim()) && Boolean(rssTarget) && Boolean(rssScope) && (rssScope !== "item" || Boolean(rssItem.trim()));
		body = <div className="flex flex-col gap-4 py-2">
			<GitHubConnector filter={showSetup ? (showBindings ? "all" : "unconfigured") : "configured"} targets={rssTargets} />
			<MailConnector filter={showSetup ? (showBindings ? "all" : "disconnected") : "connected"} />
			<LocalDirectoryConnector filter={showSetup ? (showBindings ? "all" : "disconnected") : "connected"} />
			<Card size="sm">
				<CardHeader>
					<CardTitle>RSS 订阅绑定</CardTitle>
					<CardDescription>将 RSS 订阅源绑定到目标卷宗，并按需配置定时轮询监听。</CardDescription>
				</CardHeader>
				<CardContent className="flex flex-col gap-4">
					{showSetup && <>
						<FieldGroup className="gap-3">
							<Field>
								<FieldLabel>Feed URL</FieldLabel>
								<Input
									aria-label="RSS Feed URL"
									type="url"
									value={rssUrl}
									onChange={event => setRssUrl(event.target.value)}
									placeholder="https://example.com/feed.xml"
								/>
							</Field>
							<Field>
								<FieldLabel>匹配范围</FieldLabel>
								<Select
									value={rssScope}
									onValueChange={value => setRssScope(value as "" | "item" | "feed")}
								>
									<SelectTrigger aria-label="匹配范围" className="w-full">
										<SelectValue placeholder="选择范围" />
									</SelectTrigger>
									<SelectContent>
										<SelectItem value="feed">整个 Feed</SelectItem>
										<SelectItem value="item">指定上游 Item ID</SelectItem>
									</SelectContent>
								</Select>
							</Field>
							{rssScope === "item" && (
								<Field>
									<FieldLabel>上游 Item ID</FieldLabel>
									<Input
										aria-label="上游 Item ID"
										value={rssItem}
										onChange={event => setRssItem(event.target.value)}
									/>
								</Field>
							)}
							<Field>
								<FieldLabel>目标卷宗</FieldLabel>
								<Select
									value={rssTarget}
									onValueChange={value => setRssTask(value)}
								>
									<SelectTrigger aria-label="目标卷宗" className="w-full">
										<SelectValue placeholder="选择卷宗" />
									</SelectTrigger>
									<SelectContent>
										{[...rssTargets.values()].map(item => (
											<SelectItem key={item.task.id} value={item.task.id}>
												{item.task.goal}
											</SelectItem>
										))}
									</SelectContent>
								</Select>
							</Field>
						</FieldGroup>
					</>}
					{rssError && (
						<Alert variant="destructive" role="alert">
							<AlertDescription>{rssError}</AlertDescription>
						</Alert>
					)}
					{showLegacyBindings && legacyBindings.length > 0 && <div className="border-t border-border pt-3">
						<h2 className="mb-2 text-sm font-medium text-foreground">已停用的旧绑定</h2>
						<ItemGroup className="gap-2">
							{legacyBindings.map(binding => (
								<Item key={`${binding.source}:${binding.thread_key}`} size="sm" variant="outline">
									<ItemContent>
										<ItemTitle className="text-xs font-normal text-foreground">{binding.source} · {binding.thread_key}</ItemTitle>
										<ItemDescription className="text-xs">原目标：{binding.target ?? "目标已不存在"} · {binding.reason}</ItemDescription>
									</ItemContent>
									<ItemActions>
										<RssRebindDialog initialUrl={binding.rss_feed_url ?? ""} targets={rssTargets} onSaved={saved => {
											setRssBindings(current => [...current.filter(item => item.feed_url !== saved.feed_url || item.item_id !== saved.item_id), saved]);
											setFilter("全部");
										}} />
									</ItemActions>
								</Item>
							))}
						</ItemGroup>
					</div>}
					{showBindings && <div className="border-t border-border pt-3">
						{!rssLoaded && !rssError && (
							<div role="status" aria-label="正在读取 RSS 订阅绑定…" className="flex flex-col gap-2">
								<Skeleton className="h-10 w-full" />
							</div>
						)}
						{feeds.size > 0 && (
							<ItemGroup className="gap-2">
								{[...feeds].map(([feedUrl, bindings]) => rssFeedRow(feedUrl, bindings))}
							</ItemGroup>
						)}
						{rssLoaded && !feeds.size && !rssError && (
							<Empty className="py-4">
								<EmptyDescription>尚无 RSS 绑定</EmptyDescription>
							</Empty>
						)}
					</div>}
				</CardContent>
				{showSetup && (
					<CardFooter>
						<Button
							type="button"
							variant="outline"
							size="sm"
							disabled={!canSaveRss}
							onClick={() => void saveRssBinding()}
						>
							{rssSaving ? "保存中…" : "保存绑定"}
						</Button>
					</CardFooter>
				)}
			</Card>
		</div>;
	} else {
		if (filter === "文件") { body = empty("文件即将接入"); isEmpty = true; }
		else if (libraryTasks.length === 0) { body = empty("还没有已归档的 Task"); isEmpty = true; }
		else body = <ItemGroup className="gap-1">{libraryTasks.map(taskRow)}</ItemGroup>;
	}

	return <section className="pageview view-enter relative flex h-full min-h-0 min-w-0 flex-col" aria-label={title}>
		<div
			data-banner={hasTopBanner || undefined}
			className="mx-auto flex w-full max-w-3xl justify-center px-6 pb-3 data-[banner]:pt-2 pt-[calc(var(--titlebar-h)+8px)]"
		>
			<ToggleGroup
				type="single"
				variant="outline"
				size="sm"
				value={filter}
				onValueChange={value => { if (value) setFilter(value); }}
				aria-label={title}
			>
				{filters.map(name => <ToggleGroupItem key={name} value={name}>
					{name}
				</ToggleGroupItem>)}
			</ToggleGroup>
		</div>
		<ScrollArea className="pageview-list min-h-0 flex-1">
			{isAutomation && ruleError && (
				<div className="mx-auto mb-2 max-w-3xl px-4 sm:px-6">
					<Alert variant="destructive" role="alert">
						<AlertDescription>{ruleError}</AlertDescription>
					</Alert>
				</div>
			)}
			<div className={`mx-auto w-full max-w-3xl px-4 pb-6 sm:px-6 ${isEmpty ? "h-full" : "flex flex-col gap-0.5"}`}>
				{body}
			</div>
		</ScrollArea>
	</section>;
}
