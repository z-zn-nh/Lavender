import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { LavenderEvent } from "./api";
import { postMessage } from "./api";
import { errorText, record, text } from "./workspaceModel";
import { Avatar, Icon } from "./ui";

export interface DraftRequest { key: number; text: string }

type ConfirmMode = "auto" | "confirm";

export default function Chat({ events, thinking, draftRequest, onSending, onEvent }: {
	events: LavenderEvent[];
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

	return <div className="flex min-h-0 flex-1 flex-col">
		<div className="chat-log flex min-h-0 flex-1 flex-col overflow-y-auto px-6"
			ref={logRef} role="log" aria-label="与 Lavender 的连续对话" aria-live="polite"
			onScroll={() => { const log = logRef.current; if (log) nearBottom.current = log.scrollHeight - log.scrollTop - log.clientHeight < 100; }}>
			<div aria-hidden="true" className="top-veil pointer-events-none sticky top-0 z-10 -mx-6 h-14 shrink-0 bg-gradient-to-b from-black/70 to-transparent backdrop-blur-md" />
			{entries.length === 0 && !optimistic && !busy && <div className="m-auto pb-16 text-center">
				<span className="text-xs tracking-wide text-dim">留一点空间，给想做的事</span>
				<h1 className="my-3.5 text-[22px] font-medium tracking-[-0.02em] text-ink">今天，想一起做点什么？</h1>
				<p className="text-sm leading-relaxed text-dim">一个问题，或一件想交给我的事。<br />从这里开始就好。</p>
			</div>}
			{(entries.length > 0 || optimistic || busy) && <div className="mt-auto flex flex-col gap-3.5 pb-6">
				{entries.map((entry, index) => {
					const continuation = index > 0 && entries[index - 1].user === entry.user;
					return <div key={entry.id}
						className={`appear flex gap-2.5 ${entry.user ? "justify-end" : "justify-start"} ${continuation ? "-mt-1.5" : ""}`}>
						{!entry.user && <span className="mt-0.5 shrink-0"><Avatar state="idle" size={24} /></span>}
						{entry.user
							? <div className="max-w-[78%] whitespace-pre-wrap break-words rounded-[10px] bg-primary px-3.5 py-2 text-sm leading-relaxed text-ink">{entry.text}</div>
							: <div className="max-w-[86%] whitespace-pre-wrap break-words py-0.5 text-sm leading-[1.7] text-ink">{entry.text}</div>}
					</div>;
				})}
				{optimistic && !entries.some(entry => entry.user && entry.text === optimistic.text && entry.id > optimistic.after)
					&& <div className="appear flex justify-end"><div className="max-w-[78%] whitespace-pre-wrap break-words rounded-[10px] bg-primary/70 px-3.5 py-2 text-sm leading-relaxed text-ink">{optimistic.text}</div></div>}
				{busy && <div className="appear flex items-center gap-2.5" role="status" aria-label="Lavender 正在思考">
					<span className="mt-0.5 shrink-0"><Avatar state="thinking" size={24} /></span>
					<span className="flex items-center gap-1 py-1"><i className="thinking-dot" /><i className="thinking-dot" /><i className="thinking-dot" /><span className="ml-1.5 text-xs text-dim">想一想…</span></span>
				</div>}
			</div>}
		</div>

		<div className="shrink-0 px-6 pb-4 pt-3">
			{error && <div className="mb-2 rounded-md bg-white/[0.04] px-3 py-2 text-xs text-ink" role="alert">{error}</div>}
			<form className="rounded-[10px] border border-white/[0.08] bg-white/[0.04] p-2 transition-colors focus-within:border-white/[0.16]"
				onSubmit={event => { event.preventDefault(); void send(); }}>
				<textarea ref={inputRef} value={draft} aria-label="消息" rows={1} disabled={sending}
					placeholder="和 Lavender 说说…"
					className="max-h-40 w-full resize-none bg-transparent px-2 pt-1.5 pb-1 text-sm leading-6 text-ink outline-none placeholder:text-dim disabled:opacity-60"
					onChange={event => setDraft(event.currentTarget.value)} onKeyDown={handleKey} />
				<div className="flex items-center gap-1.5 pt-1">
					<button type="button" aria-label="添加附件" title="添加附件"
						className="flex size-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-white/[0.06] hover:text-ink">
						<Icon name="plus" size={16} />
					</button>
					<button type="button" aria-pressed={mode === "auto"} onClick={() => setMode("auto")}
						className={`h-6 rounded-full px-2.5 text-xs transition-colors ${mode === "auto" ? "bg-white/[0.08] text-ink" : "text-dim hover:text-ink"}`}>Auto</button>
					<button type="button" aria-pressed={mode === "confirm"} onClick={() => setMode("confirm")}
						className={`h-6 rounded-full px-2.5 text-xs transition-colors ${mode === "confirm" ? "bg-white/[0.08] text-ink" : "text-dim hover:text-ink"}`}>需确认</button>
					<button type="submit" disabled={!canSend} aria-label="发送消息" title="发送消息"
						className={`ml-auto flex size-7 items-center justify-center rounded-full transition-colors ${canSend ? "bg-primary text-ink hover:bg-primary/85" : "bg-white/[0.06] text-dim"}`}>
						<Icon name="send" size={14} />
					</button>
				</div>
			</form>
			<p className="flex justify-center gap-4 pt-2 text-xs text-dim/80">
				<span><kbd>Enter</kbd> 发送</span><span><kbd>Shift</kbd> + <kbd>Enter</kbd> 换行</span>
			</p>
		</div>
	</div>;
}
