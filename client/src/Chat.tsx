import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { LavenderEvent } from "./api";
import { postMessage } from "./api";
import { errorText, record, text } from "./workspaceModel";
import { finishedActivities } from "./activity";
import type { ActivityItem } from "./activity";
import { ActivityStrip, FinishedActivities } from "./activityView";
import { Avatar, Icon } from "./ui";
import { Markdown } from "./markdown";

export interface DraftRequest { key: number; text: string }

type ConfirmMode = "auto" | "confirm";

const userPill = "max-w-[70%] whitespace-pre-wrap break-words rounded-[18px] bg-primary px-3.5 py-2 text-sm leading-relaxed text-ink";

export default function Chat({ events, activities, thinking, draftRequest, onSending, onEvent }: {
	events: LavenderEvent[];
	activities: ActivityItem[];
	thinking: boolean;
	draftRequest: DraftRequest | null;
	onSending: (sending: boolean) => void;
	onEvent: (event: LavenderEvent) => void;
}) {
	const entries = useMemo(() => events.filter(event => event.conversation_id === "default")
		.flatMap(event => {
			const content = event.kind === "message.received" ? text(record(event.payload.message).content)
				: event.kind === "reply.created" ? text(event.payload.text) : "";
			return content ? [{ id: event.id, text: content, user: event.kind === "message.received" }] : [];
		}), [events]);
	const finished = useMemo(() => finishedActivities(activities), [activities]);
	const [draft, setDraft] = useState("");
	const [mode, setMode] = useState<ConfirmMode>("auto");
	const [sending, setSending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [optimistic, setOptimistic] = useState<{ text: string; after: number } | null>(null);
	const logRef = useRef<HTMLDivElement>(null);
	const inputRef = useRef<HTMLTextAreaElement>(null);
	const nearBottom = useRef(true);
	const sendLock = useRef(false);

	useEffect(() => {
		if (draftRequest) { setDraft(draftRequest.text); inputRef.current?.focus(); }
	}, [draftRequest]);
	useEffect(() => {
		const log = logRef.current;
		if (log && nearBottom.current) log.scrollTop = log.scrollHeight;
	}, [entries.length, thinking, optimistic]);
	useEffect(() => {
		const input = inputRef.current;
		if (input) { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, 160)}px`; }
	}, [draft]);

	async function send() {
		const content = draft.trim();
		if (!content || sendLock.current) return;
		sendLock.current = true;
		setSending(true); onSending(true); setError(null);
		setOptimistic({ text: content, after: events[events.length - 1]?.id ?? 0 });
		setDraft(""); nearBottom.current = true;
		try {
			const response = await postMessage(content);
			onEvent({ id: response.event_id, conversation_id: "default", kind: "message.received",
				payload: { message: response.message }, trust: "user_typed", created_at: response.message.created_at });
		} catch (exc) {
			setError(`发送失败：${errorText(exc)}`); setDraft(content);
		} finally {
			setOptimistic(null); setSending(false); onSending(false); sendLock.current = false;
			requestAnimationFrame(() => inputRef.current?.focus());
		}
	}
	function handleKey(event: KeyboardEvent<HTMLTextAreaElement>) {
		if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
			event.preventDefault(); void send();
		}
	}
	const busy = thinking || sending;
	const canSend = !sending && draft.trim() !== "";

	return <div className="relative z-0 flex min-h-0 flex-1 flex-col">
		<div className="chat-log min-h-0 flex-1 overflow-y-auto"
			ref={logRef} role="log" aria-label="与 Lavender 的连续对话" aria-live="polite"
			onScroll={() => { const log = logRef.current; if (log) nearBottom.current = log.scrollHeight - log.scrollTop - log.clientHeight < 100; }}>
			<div className="mx-auto flex min-h-full w-full max-w-[680px] flex-col px-6 pt-[var(--chat-content-top)]">
				{entries.length === 0 && !optimistic && !busy
					? <div className="flex flex-1 flex-col items-center justify-center pb-16 text-center">
						<span className="text-xs tracking-wide text-dim">留一点空间，给想做的事</span>
						<h1 className="my-3.5 text-[22px] font-medium tracking-[-0.02em] text-ink">今天，想一起做点什么？</h1>
						<p className="text-sm leading-relaxed text-dim">一个问题，或一件想交给我的事。<br />从这里开始就好。</p>
					</div>
					: <div className="mt-auto flex flex-col gap-5 pb-6">
						{entries.map(entry => <div key={entry.id}
							className={`appear flex gap-2.5 ${entry.user ? "justify-end" : "justify-start"}`}>
							{!entry.user && <span className="mt-0.5 shrink-0"><Avatar state="idle" size={24} /></span>}
							{entry.user
								? <div className={userPill}>{entry.text}</div>
								: <div className="min-w-0 flex-1 py-0.5"><Markdown text={entry.text} /></div>}
						</div>)}
						{optimistic && !entries.some(entry => entry.user && entry.text === optimistic.text && entry.id > optimistic.after)
							&& <div className="appear flex justify-end"><div className={`${userPill} bg-primary/70`}>{optimistic.text}</div></div>}
						{busy && <div className="appear flex items-center gap-2.5" role="status" aria-label="Lavender 正在思考">
							<span className="mt-0.5 shrink-0"><Avatar state="thinking" size={24} /></span>
							<span className="flex items-center gap-1 py-1"><i className="thinking-dot" /><i className="thinking-dot" /><i className="thinking-dot" /><span className="ml-1.5 text-xs text-dim">想一想…</span></span>
						</div>}
						<FinishedActivities items={finished} />
					</div>}
			</div>
		</div>

		<div className="shrink-0 pb-4 pt-2">
			<div className="mx-auto w-full max-w-[680px] px-6">
				<ActivityStrip items={activities} />
				{error && <div className="mb-2 rounded-md bg-white/[0.04] px-3 py-2 text-xs text-ink" role="alert">{error}</div>}
				<form className="rounded-[14px] border border-white/[0.08] bg-white/[0.04] p-3 transition-colors focus-within:border-white/[0.20]"
					onSubmit={event => { event.preventDefault(); void send(); }}>
					<textarea ref={inputRef} value={draft} aria-label="消息" rows={2} disabled={sending}
						placeholder="和 Lavender 说说…"
						className="max-h-40 w-full resize-none bg-transparent px-0.5 text-sm leading-6 text-ink outline-none placeholder:text-dim disabled:opacity-60"
						onChange={event => setDraft(event.currentTarget.value)} onKeyDown={handleKey} />
					<div className="mt-2 flex items-center gap-1.5">
						<button type="button" aria-label="添加附件" title="添加附件"
							className="flex size-8 items-center justify-center rounded-full text-dim transition-colors hover:bg-white/[0.06] hover:text-ink">
							<Icon name="plus" size={16} />
						</button>
						<button type="button" aria-pressed={mode === "auto"} onClick={() => setMode("auto")}
							className={`h-6 rounded-full border px-2.5 text-xs transition-colors ${mode === "auto" ? "border-white/[0.16] bg-white/[0.08] text-ink" : "border-white/[0.08] text-dim hover:text-ink"}`}>Auto</button>
						<button type="button" aria-pressed={mode === "confirm"} onClick={() => setMode("confirm")}
							className={`h-6 rounded-full border px-2.5 text-xs transition-colors ${mode === "confirm" ? "border-white/[0.16] bg-white/[0.08] text-ink" : "border-white/[0.08] text-dim hover:text-ink"}`}>需确认</button>
						<button type="submit" disabled={!canSend} aria-label="发送消息" title="发送消息"
							className={`ml-auto flex size-8 items-center justify-center rounded-full transition-colors ${canSend ? "bg-primary text-ink hover:bg-primary/85" : "bg-white/[0.06] text-dim"}`}>
							<Icon name="send" size={15} />
						</button>
					</div>
				</form>
				<p className="flex justify-center gap-4 pt-2 text-[11px] text-dim">
					<span><kbd>Enter</kbd> 发送</span><span><kbd>Shift</kbd> + <kbd>Enter</kbd> 换行</span>
				</p>
			</div>
		</div>
	</div>;
}
