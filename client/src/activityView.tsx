import { memo, useEffect, useRef, useState } from "react";
import {
	Check,
	Clock,
	FileText,
	Globe,
	PenLine,
	Plus,
	Search,
	Sparkles,
	Terminal,
	X,
	type LucideIcon,
} from "lucide-react";
import type { ActivityItem } from "./activity";
import { activityArtifact, elapsedSeconds, finishedActivities, formatDuration, runningActivities, visibleRunning } from "./activity";
import { artifactName } from "./panel";
import { Avatar, Icon } from "./ui";
import type { IconName } from "./ui";

// The collapsed output block follows the theme palette: monospace on a muted
// surface with neutral border, no unstyled buttons (TASK-20).
function StreamOutput({ item }: { item: ActivityItem }) {
	const ref = useRef<HTMLPreElement>(null);
	useEffect(() => {
		const node = ref.current;
		if (node) node.scrollTop = node.scrollHeight;
	}, [item.output]);
	return <pre ref={ref} aria-label={`${item.summary} 的输出`}
		className="mt-1 max-h-[240px] overflow-auto rounded-md border border-border bg-muted p-2 font-mono text-xs leading-5 text-foreground/90">
		{item.output || "（暂无输出）"}
	</pre>;
}

export function OutputBlock({ item }: { item: ActivityItem }) {
	if (item.tool === "run_command" || item.output !== "") return <StreamOutput item={item} />;
	return item.shortResult
		? <p className="mt-1 whitespace-pre-wrap break-words rounded-md border border-border bg-muted px-2 py-1 text-xs leading-5 text-muted-foreground">{item.shortResult}</p>
		: null;
}

function RunningRow({ item, now }: { item: ActivityItem; now: number }) {
	const [expanded, setExpanded] = useState(false);
	return <div className="rounded-md">
		<button type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}
			className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left transition-colors hover:bg-foreground/[0.05]">
			<i className="breathe size-1.5 shrink-0 rounded-full bg-foreground" aria-hidden="true" />
			<span className="truncate text-xs text-muted-foreground">{item.summary || "工作中"}</span>
			<span className="ml-auto shrink-0 text-xs tabular-nums text-muted-foreground">{elapsedSeconds(item, now).toFixed(1)}s</span>
		</button>
		{expanded && <div className="px-2 pb-1"><OutputBlock item={item} /></div>}
	</div>;
}

/** The live strip above the input box: running activities, at most three. */
export function ActivityStrip({ items }: { items: ActivityItem[] }) {
	const [, tick] = useState(0);
	const hasRunning = items.some(item => item.status === "running");
	useEffect(() => {
		if (!hasRunning) return;
		const timer = window.setInterval(() => tick(value => value + 1), 500);
		return () => window.clearInterval(timer);
	}, [hasRunning]);
	const { visible, hidden } = visibleRunning(items);
	if (visible.length === 0) return null;
	const now = Date.now();
	return <div className="mb-2 flex flex-col gap-0.5 rounded-[10px] border border-border bg-muted/40 p-1" role="status" aria-label="Lavender 正在进行的操作">
		{visible.map(item => <RunningRow key={item.id} item={item} now={now} />)}
		{hidden > 0 && <span className="px-2 pb-0.5 text-xs text-muted-foreground">+{hidden}</span>}
	</div>;
}

function FinishedRow({ item }: { item: ActivityItem }) {
	const [expanded, setExpanded] = useState(false);
	const ok = item.status === "ok";
	return <div className="flex flex-col">
		<button type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}
			className="flex max-w-full items-center gap-1.5 self-start rounded-md px-1 py-0.5 text-left transition-colors hover:bg-foreground/[0.05]">
			{ok
				? <Check className="size-3 shrink-0 text-muted-foreground" strokeWidth={2} aria-hidden="true" />
				: <X className="size-3 shrink-0 text-destructive" strokeWidth={2} aria-hidden="true" />}
			<span className="truncate text-xs text-muted-foreground">{item.summary || item.shortResult || "已完成"}</span>
			{item.durationMs !== null && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">· {formatDuration(item.durationMs)}</span>}
		</button>
		{expanded && <div className="pl-4"><OutputBlock item={item} /></div>}
	</div>;
}

/** Collapsed result lines shown under the reply. */
export function FinishedActivities({ items }: { items: ActivityItem[] }) {
	if (items.length === 0) return null;
	return <div className="flex flex-col gap-0.5">
		{items.map(item => <FinishedRow key={item.id} item={item} />)}
	</div>;
}

// One icon per tool, so every step reads as `icon + action + status` (TASK-23,
// the "live status card" the user asked for). Unknown tools fall back to a
// sparkle rather than an empty cell.
export const toolIcons: Record<string, IconName> = {
	ws_write: "pencil",
	ws_edit: "pencil",
	ws_read: "file",
	ws_list: "search",
	ws_delete: "close",
	run_command: "terminal",
	web_fetch: "globe",
	web_search: "search",
	search_archive: "search",
	read_topic: "file",
	create_worker_task: "plus",
	create_script_task: "plus",
	create_multi_step_task: "plus",
	run_background: "clock",
	propose_soul_edit: "pencil",
};

const ICON_TO_LUCIDE: Partial<Record<IconName, LucideIcon>> = {
	pencil: PenLine,
	file: FileText,
	search: Search,
	close: X,
	terminal: Terminal,
	globe: Globe,
	plus: Plus,
	clock: Clock,
	sparkle: Sparkles,
};

export function toolIcon(tool: string): IconName {
	return toolIcons[tool] ?? "sparkle";
}

export function toolLucideIcon(tool?: string): LucideIcon {
	return ICON_TO_LUCIDE[toolIcon(tool ?? "")] ?? Sparkles;
}

function StatusMark({ item }: { item: ActivityItem }) {
	if (item.status === "running") return <i className="breathe size-1.5 shrink-0 rounded-full bg-foreground" aria-label="进行中" />;
	return <span aria-label={item.status === "ok" ? "已完成" : "失败"} className="inline-flex shrink-0 items-center">
		{item.status === "ok"
			? <Check className="size-3 text-muted-foreground" strokeWidth={2} aria-hidden="true" />
			: <X className="size-3 text-destructive" strokeWidth={2} aria-hidden="true" />}
	</span>;
}

/**
 * One step of the live card: an icon, the redacted summary, a status mark and,
 * for a finished write, a file pill that opens the document panel. Rows expand
 * to the streamed output / short result.
 *
 * Memoised: `LiveActivityCard` ticks every 500 ms while anything is running, and
 * only the running rows need the fresh `now` (their elapsed time). Finished rows
 * receive a constant `now`, so their memo holds and the tick no longer
 * re-renders the whole step list.
 */
const CardRow = memo(function CardRow({ item, now, onOpenArtifact }: { item: ActivityItem; now: number; onOpenArtifact: (path: string) => void }) {
	const [expanded, setExpanded] = useState(false);
	const path = activityArtifact(item);
	const duration = item.status === "running" ? `${elapsedSeconds(item, now).toFixed(1)}s` : formatDuration(item.durationMs);
	return <div className="flex flex-col">
		<button type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}
			className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left transition-colors hover:bg-foreground/[0.05]">
			<Icon name={toolIcon(item.tool)} size={13} className="shrink-0 text-muted-foreground" />
			<span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{item.summary || "工作中"}</span>
			{duration && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{duration}</span>}
			<StatusMark item={item} />
		</button>
		{expanded && <div className="px-2 pb-1"><OutputBlock item={item} /></div>}
		{path && <button type="button" onClick={() => onOpenArtifact(path)} aria-label={`预览 ${artifactName(path)}`}
			className="ml-7 mt-1 flex max-w-[calc(100%-1.75rem)] items-center gap-1.5 self-start rounded-full border border-border bg-muted/40 px-2.5 py-1 text-xs text-muted-foreground transition-colors hover:border-foreground/20 hover:text-foreground">
			<Icon name="file" size={12} className="shrink-0" /><span className="truncate">{artifactName(path)}</span>
		</button>}
	</div>;
});

/**
 * The live status card (TASK-23). It sits at r's message position in the chat:
 * while a turn is running it names the current step ("正在写入 notes.md…") and
 * lists every step as `icon + action + status`; when the turn finishes it
 * collapses to one grey summary line that can be expanded for details and
 * output. Written files surface as clickable pills, and the card replaces the
 * old strip above the composer so there is a single live surface.
 */
export function LiveActivityCard({ items, thinking, onOpenArtifact }: {
	items: ActivityItem[]; thinking: boolean; onOpenArtifact: (path: string) => void;
}) {
	const running = runningActivities(items);
	const finished = finishedActivities(items);
	const active = running.length > 0;
	const [override, setOverride] = useState<boolean | null>(null);
	const [, tick] = useState(0);
	useEffect(() => {
		if (!active) return;
		const timer = window.setInterval(() => tick(value => value + 1), 500);
		return () => window.clearInterval(timer);
	}, [active]);
	// A new step auto-expands the card even if the previous turn was collapsed.
	const headId = running[running.length - 1]?.id ?? "";
	useEffect(() => { setOverride(null); }, [headId]);

	if (!active && finished.length === 0) {
		if (!thinking) return null;
		return <div className="appear flex items-center gap-2.5" role="status" aria-label="Lavender 正在思考">
			<span className="mt-0.5 shrink-0"><Avatar state="thinking" size={24} /></span>
			<span className="flex items-center gap-1 py-1"><i className="thinking-dot" /><i className="thinking-dot" /><i className="thinking-dot" /><span className="ml-1.5 text-xs text-muted-foreground">想一想…</span></span>
		</div>;
	}

	const ordered = [...items].sort((a, b) => a.startedAt - b.startedAt);
	const latest = running[running.length - 1];
	const chain = ordered.slice(-4).map(item => item.summary || item.shortResult || "已完成").join(" → ");
	const show = override ?? active;
	const now = Date.now();

	return <div className="appear flex min-w-0 max-w-full gap-2.5 justify-start" data-live-activity="true">
		<span className="mt-0.5 shrink-0"><Avatar state={active ? "working" : "idle"} size={24} /></span>
		<div className="min-w-0 flex-1">
			<div className="rounded-[10px] border border-border bg-muted/40 p-1" role="status" aria-label="Lavender 正在进行的操作">
				<button type="button" aria-expanded={show} onClick={() => setOverride(!show)}
					className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left transition-colors hover:bg-foreground/[0.05]">
					{active
						? <>
							<i className="breathe size-1.5 shrink-0 rounded-full bg-foreground" aria-hidden="true" />
							<span className="min-w-0 flex-1 truncate text-xs text-foreground">{latest?.summary ? `正在${latest.summary}…` : "工作中…"}</span>
						</>
						: <>
							<Check className="size-3 shrink-0 text-muted-foreground" strokeWidth={2} aria-hidden="true" />
							<span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">已完成 {ordered.length} 步 · {chain}</span>
						</>}
					<Icon name="chevron" size={12} className={`shrink-0 text-muted-foreground transition-transform ${show ? "rotate-180" : ""}`} />
				</button>
				{show && <div className="mt-0.5 flex flex-col gap-0.5">
					{ordered.map(item => <CardRow key={item.id} item={item} now={item.status === "running" ? now : 0} onOpenArtifact={onOpenArtifact} />)}
				</div>}
			</div>
		</div>
	</div>;
}
