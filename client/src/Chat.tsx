import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { LavenderEvent } from "./api";
import { postMessage } from "./api";
import { errorText, record, text } from "./workspaceModel";
import { Avatar, Icon } from "./ui";

export interface DraftRequest { key: number; text: string }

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

  return <div className="chat">
    <div className="chat-log" ref={logRef} role="log" aria-label="与 Lavender 的连续对话" aria-live="polite"
      onScroll={() => { const log = logRef.current; if (log) nearBottom.current = log.scrollHeight - log.scrollTop - log.clientHeight < 100; }}>
      {entries.length === 0 && !optimistic && <div className="chat-welcome">
        <span className="eyebrow">留一点空间，给想做的事</span>
        <h1>今天，想一起做点什么？</h1>
        <p>一个问题，或一件想交给我的事。<br />从这里开始就好。</p>
      </div>}
      {entries.map((entry, index) => <div key={entry.id} className={`message-row ${entry.user ? "from-user" : "from-bot"} ${index > 0 && entries[index - 1].user === entry.user ? "message-continuation" : ""}`}>
        {!entry.user && <Avatar state="idle" size={26} />}
        <div className={`bubble ${entry.user ? "user" : "reply"}`}>{entry.text}</div>
      </div>)}
      {optimistic && !entries.some(entry => entry.user && entry.text === optimistic.text && entry.id > optimistic.after)
        && <div className="message-row from-user"><div className="bubble user pending-message">{optimistic.text}</div></div>}
      {(thinking || sending) && <div className="message-row from-bot thinking-row" role="status" aria-label="Lavender 正在思考">
        <Avatar state="thinking" size={26} /><div className="bubble reply thinking-bubble"><i /><i /><i /><span>想一想…</span></div>
      </div>}
    </div>
    <div className="composer-wrap">
      {error && <div className="inline-error" role="alert">{error}</div>}
      <form className="composer" onSubmit={event => { event.preventDefault(); void send(); }}>
        <textarea ref={inputRef} value={draft} aria-label="消息" rows={1} disabled={sending}
          placeholder="和 Lavender 说说…" onChange={event => setDraft(event.currentTarget.value)} onKeyDown={handleKey} />
        <button className="send-button" type="submit" disabled={sending || !draft.trim()} aria-label="发送消息" title="发送消息"><Icon name="arrow" size={20} /></button>
      </form>
      <p className="composer-hint"><span><kbd>Enter</kbd> 发送</span><span><kbd>Shift</kbd> + <kbd>Enter</kbd> 换行</span></p>
    </div>
  </div>;
}
