import { useEffect, useRef, useState } from "react";

import type {
  Budget, InboxActionRequest, InboxDetail, InboxResponse, LavenderEvent,
} from "./api";
import { getInbox, getInboxDetail, postInboxAction, revertProfile } from "./api";

function describeError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function budgetLabel(budget: Budget): string {
  const parts: string[] = [];
  if (budget.max_tokens !== null) parts.push(`${budget.max_tokens} tokens`);
  if (budget.max_seconds !== null) parts.push(`${budget.max_seconds}s`);
  if (budget.max_cost_usd !== null) parts.push(`$${budget.max_cost_usd}`);
  return parts.length > 0 ? parts.join(" · ") : "no limits";
}

function cardKind(card: LavenderEvent): string {
  return typeof card.payload.kind === "string" ? card.payload.kind : card.kind;
}

function cardLabel(card: LavenderEvent): string {
  const question = typeof card.payload.question === "string" ? card.payload.question : "";
  const reason = typeof card.payload.reason === "string" ? card.payload.reason : "";
  return question !== "" ? question : reason !== "" ? reason : "no details";
}

type ActionHandler = (request: InboxActionRequest) => Promise<boolean>;

const memoryLabels: Record<string, string> = {
  "dream.finished": "记忆整理完成",
  "dream.failed": "记忆整理失败",
  "memory.profile_changed": "档案已更新",
  "memory.profile_reverted": "档案变更已撤销",
};

function MemoryChanges({ inbox, refresh }: {
  inbox: InboxResponse | null;
  refresh: (event?: LavenderEvent) => void;
}) {
  const [pending, setPending] = useState<number | null>(null);
  const pendingRef = useRef(false);
  const [errors, setErrors] = useState<Record<number, string>>({});
  const [succeeded, setSucceeded] = useState<number[]>([]);
  const changes = inbox?.memory_changes ?? [];
  const reverted = new Set([
    ...succeeded,
    ...changes.filter((event) => event.kind === "memory.profile_reverted"
      && event.trust === "user_typed").map((event) => event.payload.change_event_id),
  ]);

  async function undo(eventId: number): Promise<void> {
    if (pendingRef.current || reverted.has(eventId)
      || eventId !== inbox?.profile_revert_event_id) return;
    pendingRef.current = true;
    setPending(eventId);
    setErrors((current) => ({ ...current, [eventId]: "" }));
    try {
      const event = await revertProfile(eventId);
      setSucceeded((current) => [...current, eventId]);
      refresh(event);
    } catch (exc) {
      setErrors((current) => ({ ...current, [eventId]: describeError(exc) }));
      refresh();
    } finally {
      pendingRef.current = false;
      setPending(null);
    }
  }

  return (
    <>
      <h2 className="detail-title">记忆变更</h2>
      {changes.length === 0 && <p className="hint">{inbox === null ? "正在加载…" : "暂无记忆变更。"}</p>}
      {changes.map((event) => {
        const profile = event.kind === "memory.profile_changed";
        const undone = reverted.has(event.id);
        const available = event.id === inbox?.profile_revert_event_id;
        const changed = Array.isArray(event.payload.changed)
          ? event.payload.changed.filter((path): path is string => typeof path === "string") : [];
        return (
          <section className="section memory-change" key={event.id}>
            <div className="row">
              <h3>{memoryLabels[event.kind] ?? event.kind}</h3>
              <time className="meta" dateTime={event.created_at}>
                {new Date(event.created_at).toLocaleString()}
              </time>
            </div>
            {event.kind === "dream.finished" && (
              <>
                <p className="summary">{changed.length > 0 ? changed.join(" · ") : "无文件变更"}</p>
                {typeof event.payload.notes === "string" && event.payload.notes !== ""
                  && <p className="summary">{event.payload.notes}</p>}
              </>
            )}
            {event.kind === "dream.failed" && typeof event.payload.reason === "string"
              && <p className="error summary">{event.payload.reason}</p>}
            {(profile || event.kind === "memory.profile_reverted") && (
              <details>
                <summary>查看档案变更</summary>
                <p className="hint">变更前</p>
                <pre className="summary">{typeof event.payload.before === "string" ? event.payload.before || "（空）" : "无记录"}</pre>
                <p className="hint">变更后</p>
                <pre className="summary">{typeof event.payload.after === "string" ? event.payload.after || "（空）" : "无记录"}</pre>
              </details>
            )}
            {profile && (
              <>
                <div className="actions">
                  <button type="button" disabled={pending !== null || undone || !available}
                    onClick={() => void undo(event.id)}>
                    {pending === event.id ? "正在撤销…" : undone ? "已撤销" : "撤销"}
                  </button>
                  {undone ? <span role="status">已撤销此档案变更。</span>
                    : !available && <span className="hint">仅可撤销最近且未被修改的档案变更。</span>}
                </div>
                {errors[event.id] && <p className="error summary" role="alert">撤销失败：{errors[event.id]}</p>}
              </>
            )}
          </section>
        );
      })}
    </>
  );
}

function TaskDetail({ detail, busy, act }: {
  detail: InboxDetail;
  busy: boolean;
  act: ActionHandler;
}) {
  const task = detail.task;
  const brief = detail.briefs.length > 0
    ? detail.briefs.reduce((a, b) => (b.version > a.version ? b : a))
    : null;
  const lastRun = detail.runs.length > 0 ? detail.runs[detail.runs.length - 1] : null;
  const canRetry = task.status === "waiting_user" && lastRun?.status === "failed";
  const canAnswer = task.status === "waiting_user" && lastRun?.status === "stuck";
  const [answer, setAnswer] = useState("");
  const [feedback, setFeedback] = useState("");
  const [mode, setMode] = useState<"next_run" | "immediate">("next_run");

  async function submitAnswer(): Promise<void> {
    const text = answer.trim();
    if (text === "") return;
    if (await act({ action: "answer", answer: text })) setAnswer("");
  }

  async function submitFeedback(): Promise<void> {
    const text = feedback.trim();
    if (text === "") return;
    if (await act({ action: "feedback", text, mode })) setFeedback("");
  }

  return (
    <>
      <div className="detail-header">
        <h2 className="detail-title">{task.goal}</h2>
        <span className="status">{task.status} · {task.kind}</span>
      </div>

      <section className="section">
        <h3>Actions</h3>
        <div className="actions">
          {canRetry && (
            <button type="button" disabled={busy} onClick={() => void act({ action: "retry" })}>
              Retry
            </button>
          )}
          {(task.status === "open" || task.status === "running"
            || task.status === "waiting_user") && (
            <button type="button" disabled={busy} onClick={() => void act({ action: "cancel" })}>
              Cancel
            </button>
          )}
        </div>
        {canAnswer && (
          <div className="actions">
            <textarea
              value={answer}
              placeholder="Answer this Task"
              onChange={(event) => setAnswer(event.currentTarget.value)}
            />
            <button type="button" disabled={busy || answer.trim() === ""}
              onClick={() => void submitAnswer()}>
              Answer
            </button>
          </div>
        )}
        {task.status !== "cancelled" && (
          <div className="actions">
            <textarea
              value={feedback}
              placeholder="Feedback for this Task"
              onChange={(event) => setFeedback(event.currentTarget.value)}
            />
            <select
              value={mode}
              onChange={(event) => setMode(
                event.currentTarget.value === "immediate" ? "immediate" : "next_run",
              )}
            >
              <option value="next_run">next run</option>
              <option value="immediate">immediate</option>
            </select>
            <button type="button" disabled={busy || feedback.trim() === ""}
              onClick={() => void submitFeedback()}>
              Send feedback
            </button>
          </div>
        )}
      </section>

      <section className="section">
        <h3>Current brief</h3>
        {brief === null ? <p className="hint">No Brief.</p> : (
          <div className="rows">
            <div className="row"><span>Goal</span><span className="meta">{brief.goal}</span></div>
            <div className="row">
              <span>Version</span>
              <span className="meta">v{brief.version} · {brief.created_by}</span>
            </div>
            <div className="row">
              <span>Budget</span>
              <span className="meta">{budgetLabel(brief.budget)}</span>
            </div>
            <div className="row">
              <span>Verify</span>
              <span className="meta">{brief.verify.length} command(s)</span>
            </div>
          </div>
        )}
      </section>

      <section className="section">
        <h3>Runs</h3>
        {detail.runs.length === 0 ? <p className="hint">No runs yet.</p> : (
          <div className="rows">
            {detail.runs.slice().reverse().map((run) => (
              <div className="row" key={run.id}>
                <span>{run.status} · retry {run.retry_count}</span>
                <span className="meta">
                  {run.usage.input_tokens + run.usage.output_tokens} tokens · {run.created_at}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="section">
        <h3>Results</h3>
        {detail.results.length === 0 ? <p className="hint">No results yet.</p> : (
          <div className="rows">
            {detail.results.slice().reverse().map((result) => (
              <div key={result.id}>
                <p className="summary">{result.summary.slice(0, 400)}</p>
                {result.artifacts.length > 0 && (
                  <p className="meta">{result.artifacts.join(" · ")}</p>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="section">
        <h3>Unhandled cards</h3>
        {detail.cards.length === 0 ? <p className="hint">No unhandled cards.</p> : (
          <div className="rows">
            {detail.cards.map((card) => (
              <div className="row" key={card.id}>
                <span>{cardKind(card)}</span>
                <span className="meta">{cardLabel(card)}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="section">
        <h3>Pending approvals</h3>
        {detail.approvals.length === 0 ? <p className="hint">None.</p> : (
          <div className="rows">
            {detail.approvals.map((approval) => (
              <div className="row" key={approval.id}>
                <span>{approval.tool_name} · {approval.action_tiers.join(", ")}</span>
                <span className="actions">
                  <button type="button" disabled={busy}
                    onClick={() => void act({ action: "approve", approval_id: approval.id })}>
                    Approve
                  </button>
                  <button type="button" disabled={busy}
                    onClick={() => void act({ action: "reject", approval_id: approval.id })}>
                    Reject
                  </button>
                </span>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="section">
        <h3>Feedback</h3>
        {detail.feedback.length === 0 ? <p className="hint">No feedback yet.</p> : (
          <div className="rows">
            {detail.feedback.slice().reverse().map((item) => (
              <div className="row" key={item.id}>
                <span>{item.text}</span>
                <span className="meta">
                  {item.mode} · {item.trust}
                  {item.consumed_by_run_id === null ? "" : " · consumed"}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  );
}

export default function Inbox({ seq, activeTask, onSelect }: {
  seq: number;
  activeTask: string | null;
  onSelect: (taskId: string) => void;
}) {
  const [showAll, setShowAll] = useState(false);
  const [inbox, setInbox] = useState<InboxResponse | null>(null);
  const [showMemory, setShowMemory] = useState(activeTask === null);
  const [refreshSeq, setRefreshSeq] = useState(0);
  const [detail, setDetail] = useState<InboxDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getInbox(showAll).then(
      (response) => {
        if (!cancelled) {
          setInbox(response);
          setError(null);
        }
      },
      (exc: unknown) => {
        if (!cancelled) setError(describeError(exc));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [showAll, seq, refreshSeq]);

  useEffect(() => {
    if (activeTask !== null) setShowMemory(false);
  }, [activeTask]);

  function refreshMemory(event?: LavenderEvent): void {
    if (event !== undefined) {
      setInbox((current) => current === null ? current : {
        ...current,
        memory_changes: [event, ...current.memory_changes.filter((item) => item.id !== event.id)],
        profile_revert_event_id: null,
      });
    }
    setRefreshSeq((value) => value + 1);
  }

  const activeRef = useRef(activeTask);
  activeRef.current = activeTask;

  useEffect(() => {
    setDetail((current) => (current !== null && current.task.id === activeTask ? current : null));
    if (activeTask === null) return;
    let cancelled = false;
    getInboxDetail(activeTask).then(
      (response) => {
        if (!cancelled) setDetail(response);
      },
      (exc: unknown) => {
        if (!cancelled) setError(describeError(exc));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [activeTask, seq]);

  async function act(request: InboxActionRequest): Promise<boolean> {
    const taskId = activeTask;
    if (taskId === null || detail === null || detail.task.id !== taskId) return false;
    setBusy(true);
    setError(null);
    try {
      await postInboxAction(taskId, request);
      const [nextDetail, nextInbox] = await Promise.all([
        getInboxDetail(taskId),
        getInbox(showAll),
      ]);
      if (activeRef.current === taskId) setDetail(nextDetail);
      setInbox(nextInbox);
      return true;
    } catch (exc) {
      setError(describeError(exc));
      return false;
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="inbox">
      <div className="inbox-list">
        <button type="button" className={showMemory ? "item active" : "item"}
          onClick={() => setShowMemory(true)}>
          <span className="item-name">记忆变更</span>
          <span className="item-meta">{inbox?.memory_changes.length ?? 0} 条记录</span>
        </button>
        <label className="toggle">
          <input
            type="checkbox"
            checked={showAll}
            onChange={(event) => setShowAll(event.currentTarget.checked)}
          />
          Show all
        </label>
        {inbox?.tasks.length === 0 && <p className="hint">No tasks yet.</p>}
        {(inbox?.tasks ?? []).map((item) => (
          <button
            type="button"
            key={item.task_id}
            className={!showMemory && item.task_id === activeTask ? "item active" : "item"}
            onClick={() => { setShowMemory(false); onSelect(item.task_id); }}
          >
            <span className="item-name">{item.name}</span>
            <span className="item-meta">{item.kind} · {item.status}</span>
            {item.needs_user && <span className="badge">needs you</span>}
          </button>
        ))}
      </div>
      <div className="inbox-detail">
        {error !== null && <div className="error">{error}</div>}
        {showMemory ? <MemoryChanges inbox={inbox} refresh={refreshMemory} /> : detail === null
          ? <p className="hint">Select a Task to see its Runs, results, and actions.</p>
          : <TaskDetail key={detail.task.id} detail={detail} busy={busy} act={act} />}
      </div>
    </div>
  );
}
