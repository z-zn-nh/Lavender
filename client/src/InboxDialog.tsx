import { useState } from "react";
import { retryExternalScreening } from "./api";
import type { InboxResponse } from "./api";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./components/ui/dialog";

export default function InboxDialog({ inbox, error, onRefresh, onTask, onClose }: {
	inbox: InboxResponse;
	error: string | null;
	onRefresh: () => Promise<void>;
	onTask: (taskId: string) => void;
	onClose: () => void;
}) {
	const [retrying, setRetrying] = useState<number | null>(null);
	const [retryError, setRetryError] = useState("");
	const external = inbox.external_events ?? [];

	async function retry(id: number) {
		setRetrying(id);
		setRetryError("");
		try {
			await retryExternalScreening(id);
		} catch {
			setRetryError("初筛未能继续，条目仍保留在收件箱。");
		} finally {
			await onRefresh();
			setRetrying(null);
		}
	}

	return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
		<DialogContent className="max-h-[min(36rem,80dvh)] gap-3 overflow-y-auto p-6">
			<DialogTitle>收件箱</DialogTitle>
			<DialogDescription className="sr-only">任务和未处理的外部事件</DialogDescription>
			{error && <p role="alert" className="text-xs text-destructive">无法同步收件箱</p>}
			{retryError && <p role="alert" className="text-xs text-destructive">{retryError}</p>}
			{!error && !inbox.tasks.length && !external.length && <p className="text-sm text-muted-foreground">收件箱为空</p>}
			{inbox.tasks.length > 0 && <section aria-label="任务" className="divide-y divide-border">
				{inbox.tasks.map(item => <button key={item.task_id} type="button" onClick={() => onTask(item.task_id)}
					className="flex w-full items-center justify-between gap-3 py-2 text-left text-sm hover:text-primary">
					<span className="min-w-0 truncate" title={item.name}>{item.name}</span>
					{item.needs_user && <span className="shrink-0 text-xs text-destructive">等你处理</span>}
				</button>)}
			</section>}
			{external.length > 0 && <section aria-label="陌生来源" className="min-w-0">
				<h2 className="text-xs font-semibold text-muted-foreground">陌生来源</h2>
				<ul className="divide-y divide-border">
					{external.map(item => <li key={item.source_event_id} className="min-w-0 py-2.5">
						<details className="break-words text-sm">
							<summary title={item.title || "无标题"} className="cursor-pointer"><span className="block truncate">{item.title || "无标题"}</span></summary>
							{item.body && <p className="mt-1 whitespace-pre-wrap text-xs text-muted-foreground">{item.body}</p>}
						</details>
						<div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
							<span className="min-w-0 break-all">{item.source}{item.author && ` · ${item.author}`}</span>
							<time dateTime={item.received_at}>{new Date(item.received_at).toLocaleString()}</time>
							{item.retryable && <button type="button" disabled={retrying !== null} onClick={() => void retry(item.source_event_id)}
								className="rounded border border-border px-2 py-1 text-foreground disabled:opacity-50">
								{retrying === item.source_event_id ? "初筛中…" : "重试初筛"}
							</button>}
						</div>
					</li>)}
				</ul>
			</section>}
		</DialogContent>
	</Dialog>;
}
