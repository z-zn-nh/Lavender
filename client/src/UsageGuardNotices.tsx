import { useEffect, useRef, useState } from "react";
import { PauseCircle, X } from "lucide-react";
import { postInboxAction } from "./api";
import type { LavenderEvent } from "./api";
import { dailyUsageWarning } from "./usageGuardModel";
import type { DailyUsageWarning, UsagePause } from "./usageGuardModel";
import { errorText } from "./workspaceModel";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
	Card,
	CardAction,
	CardContent,
	CardDescription,
	CardFooter,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";

const SHOWN_DAY = "lavender.usageGuard.shownDay";

function PauseCard({ pause }: { pause: UsagePause }) {
	const [submitting, setSubmitting] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const submit = async (action: "usage_continue" | "usage_stop") => {
		setSubmitting(true);
		setError(null);
		try {
			await postInboxAction(pause.taskId, { action, episode: pause.episode });
			// The persisted decision event closes just this episode, including on reconnect.
		} catch (exc) {
			setError(errorText(exc));
			setSubmitting(false);
		}
	};
	return (
		<Card size="sm" className="pointer-events-auto bg-popover" aria-label="任务用量暂停">
			<CardHeader>
				<CardTitle className="flex items-center gap-1.5 text-sm font-medium text-destructive">
					<PauseCircle className="size-4 shrink-0" aria-hidden="true" />
					<span>任务用量暂停</span>
				</CardTitle>
				<CardDescription className="break-all text-foreground">{pause.goal}</CardDescription>
			</CardHeader>
			<CardContent className="flex flex-col gap-2">
				<ul className="flex flex-col gap-0.5 text-xs text-muted-foreground">
					{pause.reasons.map((reason) => (
						<li key={reason}>{reason}</li>
					))}
				</ul>
				{error && (
					<Alert variant="destructive">
						<AlertDescription className="break-all">{error}</AlertDescription>
					</Alert>
				)}
			</CardContent>
			<CardFooter className="justify-end gap-2">
				<Button type="button" variant="outline" size="xs" disabled={submitting} className="text-destructive hover:text-destructive" onClick={() => void submit("usage_stop")}>停止</Button>
				<Button type="button" size="xs" disabled={submitting} onClick={() => void submit("usage_continue")}>继续</Button>
			</CardFooter>
		</Card>
	);
}

export default function UsageGuardNotices({
	pauses,
	events,
}: {
	pauses: Map<string, UsagePause>;
	events: LavenderEvent[];
}) {
	const [warning, setWarning] = useState<DailyUsageWarning | null>(null);
	const shownDay = useRef<string | null>(null);
	useEffect(() => {
		let persisted = null;
		try {
			persisted = localStorage.getItem(SHOWN_DAY);
		} catch {
			/* In-memory deduplication still works. */
		}
		const today = dailyUsageWarning(events, new Date(), persisted ?? shownDay.current);
		if (!today) return;
		shownDay.current = today.day;
		try {
			localStorage.setItem(SHOWN_DAY, today.day);
		} catch {
			/* In-memory deduplication still works. */
		}
		setWarning(today);
	}, [events]);

	if (!warning && !pauses.size) return null;
	return (
		<aside
			aria-label="模型用量通知"
			className="pointer-events-none fixed right-3 bottom-20 z-50 flex max-h-96 w-80 max-w-full flex-col gap-2 overflow-y-auto"
		>
			{warning && (
				<Card size="sm" className="pointer-events-auto bg-popover" role="status">
					<CardHeader>
						<CardTitle className="text-sm font-medium">今日全局用量提醒</CardTitle>
						<CardAction>
							<Button
								type="button"
								variant="ghost"
								size="icon-xs"
								aria-label="关闭今日用量提醒"
								onClick={() => setWarning(null)}
							>
								<X />
							</Button>
						</CardAction>
					</CardHeader>
					<CardContent>
						<p className="text-xs leading-relaxed text-muted-foreground">
							北京时间今日用量已达 {warning.tokens.toLocaleString("zh-CN")} Token，超过提醒线{" "}
							{warning.limit.toLocaleString("zh-CN")}。模型请求不受影响。
						</p>
					</CardContent>
				</Card>
			)}
			{[...pauses.values()].map(pause => <PauseCard key={pause.episode} pause={pause} />)}
		</aside>
	);
}
