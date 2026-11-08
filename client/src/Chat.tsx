import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";

import type { LavenderEvent } from "./api";
import { postMessage, postConversationApproval } from "./api";

const CONVERSATION_ID = "default";

type Entry =
  | { kind: "approval"; id: number; approvalId: string; tool: string; body: string; status: string }
  | { kind: "user"; id: number; text: string }
  | { kind: "reply"; id: number; text: string }
  | { kind: "result"; id: number; taskId: string; summary: string }
  | { kind: "card"; id: number; taskId: string; title: string; body: string };

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : null;
}

function toEntry(event: LavenderEvent): Entry | null {
  if (event.conversation_id !== CONVERSATION_ID) return null;
  const payload = event.payload;
  if ((event.kind === "approvals.created" || event.kind === "approval.reassigned")
      && payload.task_id == null && typeof payload.id === "string") {
    return { kind: "approval", id: event.id, approvalId: payload.id,
      tool: String(payload.tool_name), body: JSON.stringify(payload.arguments ?? {}, null, 2),
      status: String(payload.status ?? "pending") };
  }
  if (event.kind === "message.received") {
    const message = asRecord(payload.message);
    const content = message?.content;
    return typeof content === "string"
      ? { kind: "user", id: event.id, text: content }
      : null;
  }
  if (event.kind === "reply.created") {
    const text = payload.text;
    return typeof text === "string" && text !== ""
      ? { kind: "reply", id: event.id, text }
      : null;
  }
  if (event.kind === "result.created") {
    const taskId = payload.task_id;
    if (typeof taskId !== "string") return null;
    const card = asRecord(payload.card);
    const stored = asRecord(payload.result);
    const summary = typeof card?.summary === "string"
      ? card.summary
      : typeof stored?.summary === "string" ? stored.summary : "";
    return { kind: "result", id: event.id, taskId, summary };
  }
  if (event.kind === "card.inserted") {
    const taskId = payload.task_id;
    if (typeof taskId !== "string") return null;
    const cardKind = typeof payload.kind === "string" ? payload.kind : "";
    if (cardKind === "task_result") return null;
    const title = cardKind === "task_stuck" ? "Task needs your answer"
      : cardKind === "task_paused" ? "Task paused"
      : cardKind === "task_failed" ? "Task failed"
      : "Task update";
    const body = typeof payload.question === "string" ? payload.question
      : typeof payload.reason === "string" ? payload.reason
      : "";
    return { kind: "card", id: event.id, taskId, title, body };
  }
  return null;
}

export default function Chat({ events, onOpenTask }: {
  events: LavenderEvent[];
  onOpenTask: (taskId: string) => void;
}) {
  const entries = useMemo<Entry[]>(
    () => events.map(toEntry).filter((entry: Entry | null): entry is Entry => entry !== null).map(entry => {
      if (entry.kind !== "approval") return entry;
      const decision = [...events].reverse().find(event => event.conversation_id === CONVERSATION_ID
        && event.kind === "approval.decided" && event.payload.id === entry.approvalId);
      return decision ? { ...entry, status: String(decision.payload.status) } : entry;
    }),
    [events],
  );
  const [approving, setApproving] = useState<string | null>(null);
  const [decisions, setDecisions] = useState<Record<string, string>>({});
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const logRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const log = logRef.current;
    if (log !== null) log.scrollTop = log.scrollHeight;
  }, [entries.length]);

  async function send(): Promise<void> {
    const text = draft.trim();
    if (text === "" || sending) return;
    setSending(true);
    setError(null);
    try {
      await postMessage(text);
      setDraft("");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setSending(false);
    }
  }

  async function decide(approvalId: string, action: "approve" | "reject"): Promise<void> {
    setApproving(approvalId);
    setError(null);
    try {
      const approval = await postConversationApproval(CONVERSATION_ID, approvalId, action);
      setDecisions(current => ({ ...current, [approvalId]: approval.status }));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setApproving(null);
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>): void {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send();
    }
  }

  return (
    <div className="chat">
      <div className="chat-log" ref={logRef}>
        {entries.length === 0 && <p className="hint">No messages yet. Say hello.</p>}
        {entries.map((entry) => {
          if (entry.kind === "approval") {
            const status = decisions[entry.approvalId] ?? entry.status;
            return <div key={entry.id} className="bubble card">
              <span className="card-title">Approval required: {entry.tool}</span>
              <pre className="card-summary">{entry.body}</pre>
              {status === "pending" ? <div>
                <button type="button" disabled={approving !== null}
                  onClick={() => void decide(entry.approvalId, "approve")}>Approve</button>
                <button type="button" disabled={approving !== null}
                  onClick={() => void decide(entry.approvalId, "reject")}>Reject</button>
              </div> : <span className="meta">{status}</span>}
            </div>;
          }
          if (entry.kind === "user" || entry.kind === "reply") {
            return (
              <div key={entry.id} className={`bubble ${entry.kind}`}>{entry.text}</div>
            );
          }
          if (entry.kind === "result") {
            return (
              <button key={entry.id} type="button" className="bubble card"
                onClick={() => onOpenTask(entry.taskId)}>
                <span className="card-title">Result</span>
                <span className="card-summary">
                  {entry.summary !== "" ? entry.summary : "Task delivered."}
                </span>
                <span className="meta">Open in Inbox →</span>
              </button>
            );
          }
          return (
            <button key={entry.id} type="button" className="bubble card"
              onClick={() => onOpenTask(entry.taskId)}>
              <span className="card-title">{entry.title}</span>
              {entry.body !== "" && <span className="card-summary">{entry.body}</span>}
              <span className="meta">Open in Inbox →</span>
            </button>
          );
        })}
      </div>
      {error !== null && <div className="error">{error}</div>}
      <div className="composer">
        <textarea
          value={draft}
          placeholder="Message Lavender (Enter to send, Shift+Enter for a new line)"
          onChange={(event) => setDraft(event.currentTarget.value)}
          onKeyDown={handleKeyDown}
        />
        <button type="button" onClick={() => void send()} disabled={sending || draft.trim() === ""}>
          Send
        </button>
      </div>
    </div>
  );
}
