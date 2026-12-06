import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { ArrowUp, ClipboardList, Sparkles } from "lucide-react";
import type { Approval, Brief, InboxDetail, LavenderEvent, TaskView } from "./api";
import { ActionApprovalCard, AdapterCooldownCard, AttachmentPill, USER_BUBBLE_SURFACE } from "./Chat";
import { Bubble, BubbleContent } from "./components/ai-elements/bubble";
import { StreamdownMarkdown } from "./components/StreamdownMarkdown";
import { Pulse } from "@/components/pulse";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty";
import {
	InputGroup,
	InputGroupAddon,
	InputGroupButton,
	InputGroupTextarea,
} from "@/components/ui/input-group";
import { Skeleton } from "@/components/ui/skeleton";
import { buildTaskStream, persistedApprovalDecision } from "./taskDetailModel";
import { errorText, record, text } from "./workspaceModel";

export { buildTaskStream };
export type { TaskCollaborationItem, TaskSenderRole } from "./taskDetailModel";

function briefInstructions(brief: Brief | null): string {
	if (!brief) return "";
	const instructions = text(record(brief.context).instructions).trim();
	if (instructions) return instructions;
	const reason = brief.reason?.replace(/^coordinator:\s*/i, "").trim() ?? "";
	return reason && reason !== "initial delegation" ? reason : "";
}

export default function TaskDetail({
	taskId,
	detail,
	taskView,
	liveEvents,
	decisions,
	onDecide,
	onOpenArtifact,
	onSendInstruction,
}: {
	taskId: string;
	detail: InboxDetail | null;
	taskView: TaskView | null;
	liveEvents: LavenderEvent[];
	decisions: Record<string, string>;
	onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
	onOpenArtifact: (path: string) => void;
	onSendInstruction: (taskId: string, text: string) => Promise<void>;
}) {
	const [draft, setDraft] = useState("");
	const [sending, setSending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const logRef = useRef<HTMLDivElement>(null);
	const inputRef = useRef<HTMLTextAreaElement>(null);
	const nearBottom = useRef(true);
	const sendLock = useRef(false);

	const task = detail?.task ?? taskView?.task ?? null;
	const stream = useMemo(
		() => buildTaskStream(detail, taskView, liveEvents, taskId),
		[detail, liveEvents, taskId, taskView],
	);
	const initialBrief = useMemo(() => {
		const list = detail?.briefs?.length
			? [...detail.briefs].sort((a, b) => a.version - b.version || a.created_at.localeCompare(b.created_at))
			: (taskView?.brief ? [taskView.brief] : []);
		return list[0] ?? null;
	}, [detail?.briefs, taskView?.brief]);
	const collabStream = useMemo(
		() => initialBrief ? stream.filter(item => item.id !== `brief:${initialBrief.id}`) : stream,
		[initialBrief, stream],
	);
	const assignmentNote = briefInstructions(initialBrief);
	const verifyLines = useMemo(
		() => (initialBrief?.verify ?? []).map(pair => pair.filter(Boolean).join(" · ")).filter(Boolean),
		[initialBrief],
	);

	const runs = detail?.runs?.length ? detail.runs : (taskView?.runs ?? []);
	const latestRun = runs[runs.length - 1];
	const cancelled = task?.status === "cancelled";
	const waitingAnswer = task?.status === "waiting_user" && latestRun?.status === "stuck";
	const prevStreamLen = useRef(0);

	useEffect(() => {
		setDraft("");
		setError(null);
		nearBottom.current = false;
		prevStreamLen.current = collabStream.length;
		if (logRef.current) logRef.current.scrollTop = 0;
	}, [taskId]);

	useEffect(() => {
		const log = logRef.current;
		const grew = collabStream.length > prevStreamLen.current;
		prevStreamLen.current = collabStream.length;
		if (!log || !grew || !nearBottom.current) return;
		log.scrollTop = log.scrollHeight;
	}, [collabStream.length]);

	async function send() {
		const content = draft.trim();
		if (!content || cancelled || sendLock.current) return;
		sendLock.current = true;
		setSending(true);
		setError(null);
		setDraft("");
		nearBottom.current = true;
		try {
			await onSendInstruction(taskId, content);
		} catch (exc) {
			setError(`发送失败：${errorText(exc)}`);
			setDraft(content);
		} finally {
			setSending(false);
			sendLock.current = false;
			requestAnimationFrame(() => inputRef.current?.focus());
		}
	}

	function handleKey(event: KeyboardEvent<HTMLTextAreaElement>) {
		if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
			event.preventDefault();
			void send();
		}
	}

	const canSend = !cancelled && !sending && draft.trim() !== "";
	const placeholder = cancelled
		? "任务已取消，无法追加指令"
		: waitingAnswer
			? "回答 Worker 的问题…"
			: "给这个 Task 追加指令…";

	return <section className="task-detail view-enter relative isolate flex min-h-0 min-w-0 flex-1 flex-col" aria-label={task?.goal ?? "Task 详情"}>
		<div className="chat-log scroll-fade-y scrollbar-thin min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden"
			ref={logRef} role="log" aria-label="Task 协作记录" aria-live="polite"
			onScroll={() => { const log = logRef.current; if (log) nearBottom.current = log.scrollHeight - log.scrollTop - log.clientHeight < 100; }}>
			<div className="chat-column flex min-h-full flex-col pt-[calc(var(--titlebar-h)+18px)]">
				{!task
					? (
						<div role="status" aria-label="正在加载 Task…" className="skeleton-wait flex flex-1 flex-col justify-center gap-3 pb-16">
							<Skeleton className="h-24 w-full" />
							<Skeleton className="h-4 w-48" />
							<span className="sr-only">正在加载 Task…</span>
						</div>
					)
					: <>
						<article aria-label="任务布置" className="task-brief-card mb-5 rounded-xl bg-card px-4 py-3.5 text-card-foreground ring-1 ring-foreground/10">
							<div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
								<ClipboardList className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
								<span>任务布置{initialBrief ? ` · v${initialBrief.version}` : ""}</span>
							</div>
							<h2 className="mt-1.5 break-words text-base font-medium leading-snug text-foreground">{initialBrief?.goal || task.goal}</h2>
							{assignmentNote && <p className="mt-1.5 whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground/85">{assignmentNote}</p>}
							{verifyLines.length > 0 && <div className="mt-2.5 flex flex-wrap gap-1.5">
								{verifyLines.map((line, i) => <Badge key={i} variant="secondary">{line}</Badge>)}
							</div>}
						</article>

						{collabStream.length === 0
							? (
								<Empty className="py-8">
									<EmptyHeader>
										<EmptyDescription>已布置任务，等待协作者汇报进度…</EmptyDescription>
									</EmptyHeader>
								</Empty>
							)
							: <div className="flex flex-col gap-4 pb-6 [&_[data-slot=bubble-content]]:text-read [&_[data-slot=message]]:text-read">
								{collabStream.map(item => {
									if (item.sender === "user") {
										return <div key={item.id} className="task-msg task-msg-user flex justify-end">
											<Bubble variant="muted" align="end" className={USER_BUBBLE_SURFACE}>
												<BubbleContent><p className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{item.text}</p></BubbleContent>
											</Bubble>
										</div>;
									}
									if (item.sender === "router") {
										return <div key={item.id} className="task-msg task-msg-router flex flex-col items-end gap-1.5">
											<div className="flex items-center gap-2">
												<span className="text-xs font-medium text-muted-foreground">{item.senderLabel}</span>
												<Avatar size="sm"><AvatarFallback className="font-medium">R</AvatarFallback></Avatar>
											</div>
											<Bubble variant="muted" align="end" className="max-w-[78%] min-w-0">
												<BubbleContent className="w-full text-foreground">
													{item.cooldown && <AdapterCooldownCard card={item.cooldown} />}
													{item.text && <StreamdownMarkdown text={item.text} />}
													{item.artifacts && item.artifacts.length > 0 && <div className="mt-2.5 flex flex-wrap gap-2">
														{item.artifacts.map(path => <AttachmentPill key={path} path={path} onOpen={onOpenArtifact} />)}
													</div>}
													{item.approval && <div className="mt-2.5">
														<ActionApprovalCard approval={item.approval} decision={persistedApprovalDecision(item.approval, decisions[item.approval.id])} onDecide={onDecide} />
													</div>}
												</BubbleContent>
											</Bubble>
										</div>;
									}
									return <div key={item.id} className={`task-msg task-msg-${item.sender} flex flex-col items-start gap-1.5`}>
										<div className="flex items-center gap-2">
											{item.sender === "coordinator"
												? <span className="grid size-4 shrink-0 place-items-center rounded-full bg-muted text-muted-foreground" aria-hidden="true">
													<Sparkles className="size-3" />
												</span>
												: item.workerActive
													? <Pulse label="执行中" />
													: <Avatar size="sm"><AvatarFallback className="font-medium">W</AvatarFallback></Avatar>}
											<span className="text-xs font-medium text-muted-foreground">{item.senderLabel}</span>
										</div>
										<div className="min-w-0 max-w-full pl-6">
											{item.text && <StreamdownMarkdown text={item.text} />}
											{item.artifacts && item.artifacts.length > 0 && <div className="mt-2.5 flex flex-wrap gap-2">
												{item.artifacts.map(path => <AttachmentPill key={path} path={path} onOpen={onOpenArtifact} />)}
											</div>}
											{item.approval && <div className="mt-2.5">
												<ActionApprovalCard approval={item.approval} decision={persistedApprovalDecision(item.approval, decisions[item.approval.id])} onDecide={onDecide} />
											</div>}
										</div>
									</div>;
								})}
							</div>}
					</>}
			</div>
		</div>

		<div className="shrink-0 min-w-0 pb-5 pt-2">
			<div className="chat-column flex flex-col gap-2">
				{error && (
					<Alert variant="destructive">
						<AlertDescription className="text-xs">{error}</AlertDescription>
					</Alert>
				)}
				<form
					className={cancelled ? "w-full opacity-60" : "w-full"}
					onSubmit={event => { event.preventDefault(); void send(); }}
				>
					<InputGroup>
						<InputGroupTextarea
							ref={inputRef}
							value={draft}
							aria-label="追加指令"
							rows={1}
							disabled={sending || cancelled}
							placeholder={placeholder}
							className="min-h-10 max-h-40"
							onChange={event => setDraft(event.currentTarget.value)}
							onKeyDown={handleKey}
						/>
						<InputGroupAddon align="block-end">
							<InputGroupButton
								type="submit"
								variant="default"
								size="icon-sm"
								disabled={!canSend}
								aria-label="发送指令"
								className="ml-auto rounded-full"
							>
								<ArrowUp />
							</InputGroupButton>
						</InputGroupAddon>
					</InputGroup>
				</form>
			</div>
		</div>
	</section>;
}
