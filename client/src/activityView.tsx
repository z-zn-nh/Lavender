import { memo, useEffect, useState } from "react";
import {
	Check,
	Clock,
	FileText,
	Globe,
	ListChecks,
	PenLine,
	Plus,
	Search,
	Sparkles,
	Terminal,
	X,
	type LucideIcon,
} from "lucide-react";
import {
	Trace,
	TraceCollapsible,
	TraceCollapsibleContent,
	TraceCollapsibleTrigger,
	TraceDescription,
	TraceIcon,
	TraceLine,
	TraceTitle,
} from "@/components/ai-elements/trace";
import { Printed } from "@/components/printed";
import { Pulse } from "@/components/pulse";
import { Button } from "@/components/ui/button";
import type { ActivityItem } from "./activity";
import {
	activityArtifact,
	elapsedSeconds,
	finishedActivities,
	formatDuration,
	runningActivities,
	visibleRunning,
} from "./activity";
import { artifactName } from "./panel";

export type ToolIconName = "pencil" | "file" | "search" | "close" | "terminal" | "globe" | "plus" | "clock" | "sparkle";

export function OutputBlock({ item }: { item: ActivityItem }) {
	if (item.tool === "run_command" || item.output !== "") {
		return (
			<Printed
				text={item.output || "（暂无输出）"}
				variant={item.status === "failed" ? "destructive" : "default"}
			/>
		);
	}
	return item.shortResult ? (
		<Printed
			text={item.shortResult}
			variant={item.status === "failed" ? "destructive" : "default"}
			copyable={false}
		/>
	) : null;
}

function RunningRow({ item, now }: { item: ActivityItem; now: number }) {
	const hasOutput = item.tool === "run_command" || item.output !== "" || Boolean(item.shortResult);
	const line = (
		<TraceLine status="running">
			<TraceIcon>
				<Pulse label="进行中" />
			</TraceIcon>
			<TraceTitle>{item.summary || "工作中"}</TraceTitle>
			<TraceDescription>{elapsedSeconds(item, now).toFixed(1)}s</TraceDescription>
		</TraceLine>
	);
	if (!hasOutput) return line;
	return (
		<TraceCollapsible>
			<TraceCollapsibleTrigger>{line}</TraceCollapsibleTrigger>
			<TraceCollapsibleContent>
				<OutputBlock item={item} />
			</TraceCollapsibleContent>
		</TraceCollapsible>
	);
}

/** The live strip above the input box: running activities, at most three. */
export function ActivityStrip({ items }: { items: ActivityItem[] }) {
	const [, tick] = useState(0);
	const hasRunning = items.some((item) => item.status === "running");
	useEffect(() => {
		if (!hasRunning) return;
		const timer = window.setInterval(() => tick((value) => value + 1), 500);
		return () => window.clearInterval(timer);
	}, [hasRunning]);
	const { visible, hidden } = visibleRunning(items);
	if (visible.length === 0) return null;
	const now = Date.now();
	return (
		<Trace className="mb-2" role="status" aria-label="Lavender 正在进行的操作">
			{visible.map((item) => (
				<RunningRow key={item.id} item={item} now={now} />
			))}
			{hidden > 0 && <span className="pl-6 text-xs text-muted-foreground">+{hidden}</span>}
		</Trace>
	);
}

function FinishedRow({ item }: { item: ActivityItem }) {
	const ok = item.status === "ok";
	const hasOutput = item.tool === "run_command" || item.output !== "" || Boolean(item.shortResult);
	const line = (
		<TraceLine status={ok ? undefined : "error"}>
			<TraceIcon>{ok ? <Check /> : <X />}</TraceIcon>
			<TraceTitle>{item.summary || item.shortResult || "已完成"}</TraceTitle>
			{item.durationMs !== null && <TraceDescription>{formatDuration(item.durationMs)}</TraceDescription>}
		</TraceLine>
	);
	if (!hasOutput) return line;
	return (
		<TraceCollapsible>
			<TraceCollapsibleTrigger>{line}</TraceCollapsibleTrigger>
			<TraceCollapsibleContent>
				<OutputBlock item={item} />
			</TraceCollapsibleContent>
		</TraceCollapsible>
	);
}

/** Collapsed result lines shown under the reply. */
export function FinishedActivities({ items }: { items: ActivityItem[] }) {
	if (items.length === 0) return null;
	return (
		<Trace>
			{items.map((item) => (
				<FinishedRow key={item.id} item={item} />
			))}
		</Trace>
	);
}

export const toolIcons: Record<string, ToolIconName> = {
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

const ICON_TO_LUCIDE: Record<ToolIconName, LucideIcon> = {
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

export function toolIcon(tool: string): ToolIconName {
	return toolIcons[tool] ?? "sparkle";
}

export function toolLucideIcon(tool?: string): LucideIcon {
	return ICON_TO_LUCIDE[toolIcon(tool ?? "")] ?? Sparkles;
}

function StatusMark({ item }: { item: ActivityItem }) {
	if (item.status === "running") return <Pulse label="进行中" />;
	return item.status === "ok" ? <Check /> : <X />;
}

const CardRow = memo(function CardRow({
	item,
	now,
	onOpenArtifact,
}: {
	item: ActivityItem;
	now: number;
	onOpenArtifact: (path: string) => void;
}) {
	const path = activityArtifact(item);
	const duration =
		item.status === "running"
			? `${elapsedSeconds(item, now).toFixed(1)}s`
			: formatDuration(item.durationMs);
	const hasOutput = item.tool === "run_command" || item.output !== "" || Boolean(item.shortResult);
	const status = item.status === "running" ? "running" : item.status === "failed" ? "error" : undefined;

	const line = (
		<TraceLine status={status}>
			<TraceIcon>
				<StatusMark item={item} />
			</TraceIcon>
			<TraceTitle className="font-mono">{item.summary || "工作中"}</TraceTitle>
			{duration ? <TraceDescription>{duration}</TraceDescription> : null}
		</TraceLine>
	);

	return (
		<div className="flex flex-col gap-1">
			{hasOutput ? (
				<TraceCollapsible>
					<TraceCollapsibleTrigger>{line}</TraceCollapsibleTrigger>
					<TraceCollapsibleContent>
						<OutputBlock item={item} />
					</TraceCollapsibleContent>
				</TraceCollapsible>
			) : (
				line
			)}
			{path ? (
				<div className="pl-6">
					<Button
						type="button"
						variant="outline"
						size="xs"
						onClick={() => onOpenArtifact(path)}
						aria-label={`预览 ${artifactName(path)}`}
						className="max-w-full"
					>
						<FileText data-icon="inline-start" />
						<span className="truncate">{artifactName(path)}</span>
					</Button>
				</div>
			) : null}
		</div>
	);
});

/**
 * Live activity trace adapted to Pine's Work pattern:
 * - Thinking: quiet Pulse + stepped TraceLine (no bouncing dots or BrainIcon).
 * - Single completed step: unwrapped directly without an outer summary wrapper.
 * - Multi-step or running: collapsible Trace summary line that unfolds into steps.
 */
export function LiveActivityCard({
	items,
	thinking,
	onOpenArtifact,
}: {
	items: ActivityItem[];
	thinking: boolean;
	onOpenArtifact: (path: string) => void;
}) {
	const running = runningActivities(items);
	const finished = finishedActivities(items);
	const active = running.length > 0;
	const [override, setOverride] = useState<boolean | null>(null);
	const [, tick] = useState(0);
	useEffect(() => {
		if (!active) return;
		const timer = window.setInterval(() => tick((value) => value + 1), 500);
		return () => window.clearInterval(timer);
	}, [active]);
	const headId = running[running.length - 1]?.id ?? "";
	useEffect(() => {
		setOverride(null);
	}, [headId]);

	if (!active && finished.length === 0) {
		if (!thinking) return null;
		return (
			<Trace role="status" aria-label="Lavender 正在思考" data-live-activity="thinking">
				<TraceLine status="running">
					<TraceIcon>
						<Pulse label="思考中" />
					</TraceIcon>
					<TraceTitle>正在思考…</TraceTitle>
				</TraceLine>
			</Trace>
		);
	}

	const ordered = [...items].sort((a, b) => a.startedAt - b.startedAt);
	const latest = running[running.length - 1];
	const chain = ordered
		.slice(-4)
		.map((item) => item.summary || item.shortResult || "已完成")
		.join(" → ");
	const show = override ?? active;
	const now = Date.now();

	// Pine single-step auto-unwrap: when there is only 1 completed step, render it directly.
	if (ordered.length === 1 && !active) {
		return (
			<Trace data-live-activity="true" data-unwrapped="true">
				<CardRow item={ordered[0]} now={0} onOpenArtifact={onOpenArtifact} />
			</Trace>
		);
	}

	const failedCount = ordered.filter((item) => item.status === "failed").length;

	return (
		<Trace data-live-activity="true" role="status" aria-label="Lavender 正在进行的操作">
			<TraceCollapsible open={show} onOpenChange={(next) => setOverride(next)}>
				<TraceCollapsibleTrigger>
					<TraceLine status={active ? "running" : failedCount > 0 ? "error" : undefined}>
						<TraceIcon>{active ? <Pulse label="进行中" /> : <ListChecks />}</TraceIcon>
						<TraceTitle>
							{active
								? latest?.summary
									? `正在${latest.summary}…`
									: "工作中…"
								: `已完成 ${ordered.length} 步 · ${chain}`}
						</TraceTitle>
					</TraceLine>
				</TraceCollapsibleTrigger>
				<TraceCollapsibleContent className="flex flex-col gap-2">
					<Trace>
						{ordered.map((item) => (
							<CardRow
								key={item.id}
								item={item}
								now={item.status === "running" ? now : 0}
								onOpenArtifact={onOpenArtifact}
							/>
						))}
					</Trace>
				</TraceCollapsibleContent>
			</TraceCollapsible>
		</Trace>
	);
}
