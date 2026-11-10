import { useEffect, useState } from "react";
import type { Approval, InboxActionRequest, InboxDetail } from "./api";
import { getInboxDetail } from "./api";
import type { AttentionCard } from "./workspaceModel";
import { errorText, needsConnection } from "./workspaceModel";
import { ApprovalActions, ApprovalBody, AttentionItem } from "./Attention";
import { Icon } from "./ui";

const statusLabels: Record<string, string> = { open: "准备中", running: "工作中", waiting_user: "等你", completed: "已完成", failed: "卡住", cancelled: "已停止", pending: "准备中", delivered: "已送达", stuck: "等你回复" };

function TaskDetail({ detail, onAct, onDecide, onRevise, onConnect }: {
  detail: InboxDetail;
  onAct: (taskId: string, request: InboxActionRequest) => Promise<void>;
  onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
  onRevise: (approval: Approval) => void;
  onConnect: () => void;
}) {
  const [answer, setAnswer] = useState("");
  const [mode, setMode] = useState<"next_run" | "immediate">("next_run");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const task = detail.task;
  const lastRun = detail.runs[detail.runs.length - 1];
  const canAnswer = task.status === "waiting_user" && lastRun?.status === "stuck";
  const canRetry = task.status === "waiting_user" && lastRun?.status === "failed";
  const brief = detail.briefs.reduce<InboxDetail["briefs"][number] | null>((latest, item) => !latest || item.version > latest.version ? item : latest, null);
  async function act(request: InboxActionRequest) {
    setBusy(true); setError(null);
    try { await onAct(task.id, request); if (request.action === "answer" || request.action === "feedback") setAnswer(""); }
    catch (exc) { setError(errorText(exc)); }
    finally { setBusy(false); }
  }
  return <>
    <header className="letter-heading"><span className="eyebrow">{statusLabels[task.status] ?? task.status}</span><h2>{task.goal}</h2></header>
    {detail.cards.map(card => <p key={card.id} className="letter-callout plain-text">{String(card.payload.question ?? card.payload.reason ?? "任务需要你的处理。")}</p>)}
    {detail.cards.some(card => needsConnection(String(card.payload.question ?? card.payload.reason ?? "")))
      && <div className="letter-section"><button className="primary" onClick={onConnect}>去连接</button></div>}
    {detail.approvals.map(approval => <section key={approval.id} className="letter-section"><h3>等你确认</h3><ApprovalBody approval={approval} /><ApprovalActions approval={{ ...approval, task_id: task.id }} onDecide={onDecide} onRevise={onRevise} /></section>)}
    <section className="letter-section"><h3>结果</h3>
      {detail.results.length ? detail.results.slice().reverse().map(result => <div className="letter-result" key={result.id}><p className="plain-text">{result.summary}</p>
        {result.artifacts.length > 0 && <div className="artifact-list"><span className="meta">相关文件</span>{result.artifacts.map((artifact, index) => <span key={index} className="plain-text">{artifact}</span>)}</div>}
      </div>) : <p className="hint">还没有结果，新的进展会送到这里。</p>}
    </section>
    {task.status !== "cancelled" && <section className="letter-section reply-section"><h3>{canAnswer ? "回复 Lavender" : "补充或反馈"}</h3>
      <form onSubmit={event => { event.preventDefault(); if (answer.trim()) void act(canAnswer ? { action: "answer", answer: answer.trim() } : { action: "feedback", text: answer.trim(), mode }); }}>
        <textarea aria-label="Inbox 回复" value={answer} placeholder={canAnswer ? "告诉我该怎么继续…" : "还有什么需要调整？"} onChange={event => setAnswer(event.currentTarget.value)} disabled={busy} />
        <div className="reply-actions">{!canAnswer && <select aria-label="反馈生效时间" value={mode} disabled={busy} onChange={event => setMode(event.currentTarget.value === "immediate" ? "immediate" : "next_run")}><option value="next_run">下次执行时应用</option><option value="immediate">立即调整</option></select>}
          <button className="primary" type="submit" disabled={busy || !answer.trim()}>{busy ? "发送中…" : "发送回复"}</button></div>
      </form>
    </section>}
    <div className="card-actions">{canRetry && <button className="secondary" disabled={busy} onClick={() => void act({ action: "retry" })}>重试任务</button>}
      {["open", "running", "waiting_user"].includes(task.status) && <button className="secondary" disabled={busy} onClick={() => void act({ action: "cancel" })}>停止任务</button>}</div>
    {error && <p className="inline-error" role="alert">{error}</p>}
    {detail.feedback.length > 0 && <section className="letter-section"><h3>往来回复</h3>{detail.feedback.slice().reverse().map(item => <div className="feedback-item" key={item.id}><p className="plain-text">{item.text}</p><span className="meta">{item.mode === "immediate" ? "立即调整" : "下次执行时应用"}{item.consumed_by_run_id ? " · 已应用" : ""}</span></div>)}</section>}
    <details className="task-details"><summary>任务详情</summary>
      {brief && <div><h3>当前安排</h3><p className="plain-text">{brief.goal}</p><p className="meta">版本 {brief.version}{brief.budget.max_tokens !== null ? ` · ${brief.budget.max_tokens} tokens` : ""}{brief.budget.max_seconds !== null ? ` · ${brief.budget.max_seconds} 秒` : ""}{brief.budget.max_cost_usd !== null ? ` · 预算 $${brief.budget.max_cost_usd}` : ""}</p>
        {brief.verify.length > 0 && <p className="plain-text meta">{brief.verify.map(command => command.join(" ")).join("\n")}</p>}</div>}
      <h3>执行记录</h3>{detail.runs.length ? detail.runs.slice().reverse().map(run => <p className="run-row" key={run.id}><span>{statusLabels[run.status] ?? run.status}{run.retry_count > 0 ? ` · 重试 ${run.retry_count}` : ""}</span><span className="meta">{run.usage.input_tokens + run.usage.output_tokens} tokens</span></p>) : <p className="hint">还没有执行记录。</p>}
    </details>
  </>;
}

export default function Inbox({ cards, taskId, cardId, revision, onSelect, onBack, onAct, ...actions }: {
  cards: AttentionCard[]; taskId: string | null; cardId: string | null; revision: number;
  onSelect: (card: AttentionCard) => void; onBack: () => void;
  onAct: (taskId: string, request: InboxActionRequest) => Promise<void>;
} & Omit<Parameters<typeof AttentionItem>[0], "card" | "onOpen">) {
  const [detail, setDetail] = useState<InboxDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [filter, setFilter] = useState<"all" | "unread">("all");
  useEffect(() => {
    let cancelled = false;
    setError(null);
    setDetail(current => current?.task.id === taskId ? current : null);
    if (taskId) getInboxDetail(taskId).then(value => { if (!cancelled) setDetail(value); }, exc => { if (!cancelled) setError(errorText(exc)); });
    return () => { cancelled = true; };
  }, [taskId, revision, reload]);
  const active = cards.find(card => card.id === cardId);
  async function act(id: string, request: InboxActionRequest) { await onAct(id, request); setReload(value => value + 1); }
  async function decide(approval: Approval, action: "approve" | "reject") { await actions.onDecide(approval, action); setReload(value => value + 1); }
  return <div className={`inbox ${taskId || active ? "has-selection" : ""}`}>
    <div className="inbox-list"><div className="inbox-heading"><h1>Inbox</h1><span className="quiet-count">{cards.filter(card => !card.read).length}</span></div>
      <p className="hint">只留下需要你看的事。</p><div className="inbox-filters" aria-label="筛选"><button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>全部</button><button aria-pressed={filter === "unread"} onClick={() => setFilter("unread")}>待处理</button></div>
      <div className="letters">{cards.filter(card => filter === "all" || !card.read).map(card => <button key={card.id} className={`letter ${card.id === cardId ? "active" : ""}`} onClick={() => onSelect(card)}>
        <span className="letter-topline"><span>{card.kind === "result" ? "结果" : card.kind === "approval" ? "审批" : "等你处理"}</span>{!card.read && <i aria-label="待处理" />}</span>
        <strong>{card.title}</strong><span className="letter-excerpt">{card.body}</span><time>{new Date(card.createdAt).toLocaleDateString("zh-CN", { month: "short", day: "numeric" })}</time>
      </button>)}{!cards.filter(card => filter === "all" || !card.read).length && <div className="mail-empty"><Icon name="inbox" size={28} /><p>这里暂时很安静</p><span>审批、需要回复的任务和结果<br />都会送到这里。</span></div>}</div>
    </div>
    <div className="inbox-detail"><button className="text-button inbox-back" onClick={onBack}><Icon name="back" size={16} />返回</button>
      {error ? <div role="alert" className="inline-error">{error}<button className="secondary" onClick={() => setReload(value => value + 1)}>重试</button></div>
        : taskId ? detail?.task.id === taskId ? <TaskDetail key={taskId} detail={detail} onAct={act} onDecide={decide} onRevise={actions.onRevise} onConnect={actions.onConnect} /> : <p className="hint">正在打开…</p>
          : active ? <AttentionItem card={active} onOpen={onSelect} {...actions} onDecide={decide} />
            : <div className="letter-placeholder"><Icon name="inbox" size={32} /><p>选一封，慢慢看。</p></div>}
    </div>
  </div>;
}
