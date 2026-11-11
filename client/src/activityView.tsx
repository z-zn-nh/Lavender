import { useEffect, useRef, useState } from "react";
import type { ActivityItem } from "./activity";
import { elapsedSeconds, formatDuration, visibleRunning } from "./activity";

// The collapsed output block follows the palette: monospace on a near-black
// panel, purple accents, no white buttons (TASK-20).
function StreamOutput({ item }: { item: ActivityItem }) {
	const ref = useRef<HTMLPreElement>(null);
	useEffect(() => {
		const node = ref.current;
		if (node) node.scrollTop = node.scrollHeight;
	}, [item.output]);
	return <pre ref={ref} aria-label={`${item.summary} 的输出`}
		className="mt-1 max-h-[240px] overflow-auto rounded-md border border-white/[0.06] bg-black/60 p-2 font-mono text-[11px] leading-5 text-ink/90">
		{item.output || "（暂无输出）"}
	</pre>;
}

function OutputBlock({ item }: { item: ActivityItem }) {
	if (item.tool === "run_command" || item.output !== "") return <StreamOutput item={item} />;
	return item.shortResult
		? <p className="mt-1 whitespace-pre-wrap break-words rounded-md border border-white/[0.06] bg-black/45 px-2 py-1 text-[11px] leading-5 text-dim">{item.shortResult}</p>
		: null;
}

function RunningRow({ item, now }: { item: ActivityItem; now: number }) {
	const [expanded, setExpanded] = useState(false);
	return <div className="rounded-md">
		<button type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}
			className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left transition-colors hover:bg-white/[0.04]">
			<i className="breathe size-1.5 shrink-0 rounded-full bg-bot" aria-hidden="true" />
			<span className="truncate text-xs text-dim" title={item.summary}>{item.summary || "工作中"}</span>
			<span className="ml-auto shrink-0 text-[11px] tabular-nums text-dim">{elapsedSeconds(item, now).toFixed(1)}s</span>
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
	return <div className="mb-2 flex flex-col gap-0.5 rounded-[10px] border border-white/[0.06] bg-white/[0.03] p-1" role="status" aria-label="Lavender 正在进行的操作">
		{visible.map(item => <RunningRow key={item.id} item={item} now={now} />)}
		{hidden > 0 && <span className="px-2 pb-0.5 text-[11px] text-dim">+{hidden}</span>}
	</div>;
}

function FinishedRow({ item }: { item: ActivityItem }) {
	const [expanded, setExpanded] = useState(false);
	const ok = item.status === "ok";
	return <div className="flex flex-col">
		<button type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}
			className="flex max-w-full items-center gap-1.5 self-start rounded-md px-1 py-0.5 text-left transition-colors hover:bg-white/[0.04]">
			<span aria-hidden="true" className={ok ? "text-dim" : "text-red-400/70"}>{ok ? "✓" : "✕"}</span>
			<span className="truncate text-xs text-dim" title={item.summary}>{item.summary || item.shortResult || "已完成"}</span>
			{item.durationMs !== null && <span className="shrink-0 text-[11px] tabular-nums text-dim">· {formatDuration(item.durationMs)}</span>}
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
