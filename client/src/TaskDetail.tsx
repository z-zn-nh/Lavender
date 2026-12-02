import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { Approval, Brief, InboxDetail, LavenderEvent, TaskView } from "./api";
import { ActionApprovalCard, AdapterCooldownCard, AttachmentPill, USER_BUBBLE_SURFACE } from "./Chat";
import { Bubble, BubbleContent } from "./components/ai-elements/bubble";
import { taskBallColor } from "./demoTasks";
import { Markdown } from "./markdown";
import { buildTaskStream, persistedApprovalDecision } from "./taskDetailModel";
import { Avatar, Icon } from "./ui";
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

	useEffect(() => {
		const input = inputRef.current;
		if (!input) return;
		const minHeight = 32;
		const maxHeight = 200;
		input.style.height = "auto";
		const scroll = input.scrollHeight;
		const next = Math.min(Math.max(scroll, minHeight), maxHeight);
		input.style.height = `${next}px`;
		input.style.overflowY = scroll > maxHeight ? "auto" : "hidden";
	}, [draft]);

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
		<div className="chat-log min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden"
			ref={logRef} role="log" aria-label="Task 协作记录" aria-live="polite"
			onScroll={() => { const log = logRef.current; if (log) nearBottom.current = log.scrollHeight - log.scrollTop - log.clientHeight < 100; }}>
			<div className="chat-column flex min-h-full flex-col pt-[calc(var(--titlebar-h)+18px)]">
				{!task
					? <div className="flex flex-1 items-center justify-center pb-16 text-sm text-muted-foreground">正在加载 Task…</div>
					: <>
						<article aria-label="任务布置" className="task-brief-card mb-5 rounded-[12px] border border-border bg-secondary px-4 py-3.5">
							<div className="flex items-center gap-1.5 text-xs font-semibold text-muted-foreground">
								<Avatar state="idle" size={16} />
								<span>任务布置{initialBrief ? ` · v${initialBrief.version}` : ""}</span>
							</div>
							<h2 className="mt-1.5 break-words text-base font-semibold leading-snug text-foreground">{initialBrief?.goal || task.goal}</h2>
							{assignmentNote && <p className="mt-1.5 whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground/85">{assignmentNote}</p>}
							{verifyLines.length > 0 && <div className="mt-2.5 flex flex-wrap gap-1.5">
								{verifyLines.map((line, i) => <span key={i} className="rounded-md border border-border bg-background/50 px-2 py-0.5 text-xs text-muted-foreground">{line}</span>)}
							</div>}
						</article>

						{collabStream.length === 0
							? <p className="py-6 text-center text-xs text-muted-foreground">已布置任务，等待协作者汇报进度…</p>
							: <div className="flex flex-col gap-4 pb-6">
								{collabStream.map(item => {
									if (item.sender === "user") {
										return <div key={item.id} className="task-msg task-msg-user flex justify-end">
											<Bubble align="end" className={USER_BUBBLE_SURFACE}>
												<BubbleContent><p className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{item.text}</p></BubbleContent>
											</Bubble>
										</div>;
									}
									if (item.sender === "router") {
										return <div key={item.id} className="task-msg task-msg-router flex flex-col items-end gap-1.5">
											<div className="flex items-center gap-2">
												<span className="text-xs font-semibold text-muted-foreground">{item.senderLabel}</span>
												<Avatar state="idle" size={18} />
											</div>
											<div className="max-w-[78%] rounded-[18px] border border-border bg-secondary px-4 py-2.5 text-foreground">
												{item.cooldown && <AdapterCooldownCard card={item.cooldown} />}
												{item.text && <Markdown text={item.text} />}
												{item.artifacts && item.artifacts.length > 0 && <div className="mt-2.5 flex flex-wrap gap-2">
													{item.artifacts.map(path => <AttachmentPill key={path} path={path} onOpen={onOpenArtifact} />)}
												</div>}
												{item.approval && <div className="mt-2.5">
													<ActionApprovalCard approval={item.approval} decision={persistedApprovalDecision(item.approval, decisions[item.approval.id])} onDecide={onDecide} />
												</div>}
											</div>
										</div>;
									}
									return <div key={item.id} className={`task-msg task-msg-${item.sender} flex flex-col items-start gap-1.5`}>
										<div className="flex items-center gap-2">
											{item.sender === "coordinator"
												? <span className="flex size-[18px] shrink-0 items-center justify-center rounded-full bg-foreground/[0.08] text-foreground/90">
													<Icon name="sparkle" size={11} />
												</span>
												: <Avatar state={item.workerActive ? "working" : "idle"} size={18} color={taskBallColor(item.workerKey ?? `${taskId}:worker:${item.workerIndex ?? 1}`)} />}
											<span className="text-xs font-semibold text-muted-foreground">{item.senderLabel}</span>
										</div>
										<div className="min-w-0 max-w-full pl-[26px]">
											{item.text && <Markdown text={item.text} />}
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
			<div className="chat-column">
				{error && <div className="mb-2 rounded-md border border-border bg-foreground/[0.04] px-3 py-2 text-xs text-foreground" role="alert">{error}</div>}
				<form className={`composer flex min-h-[46px] items-end gap-1.5 ${cancelled ? "opacity-60" : ""}`}
					onSubmit={event => { event.preventDefault(); void send(); }}>
					<textarea ref={inputRef} value={draft} aria-label="追加指令" rows={1} disabled={sending || cancelled}
						placeholder={placeholder}
						className="min-h-[32px] max-h-[200px] flex-1 resize-none overflow-hidden bg-transparent px-2 py-1 text-sm leading-6 text-foreground outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed"
						onChange={event => setDraft(event.currentTarget.value)} onKeyDown={handleKey} />
					<button type="submit" disabled={!canSend} aria-label="发送指令"
						className={`flex size-8 shrink-0 items-center justify-center rounded-full transition-all duration-200 ease-out ${canSend ? "scale-100 bg-primary text-primary-foreground hover:bg-primary/85" : "scale-95 bg-foreground/[0.07] text-muted-foreground opacity-70"}`}>
						<Icon name="send" size={15} />
					</button>
				</form>
			</div>
		</div>
	</section>;
}
