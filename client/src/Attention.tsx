import { useState } from "react";
import type { Approval } from "./api";
import { approvalPreview, errorText } from "./workspaceModel";
import type { AttentionCard } from "./workspaceModel";
import { Icon } from "./ui";

export function ApprovalBody({ approval }: { approval: Approval }) {
  const preview = approvalPreview(approval);
  return <div className="approval-preview">
    {preview.outbound ? <>
      <div className="recipient"><span>收件人</span><strong>{preview.recipient || "此操作未提供收件人"}</strong></div>
      {preview.subject && <p className="draft-subject">{preview.subject}</p>}
      <p className="draft-preview plain-text">{preview.draft || preview.description || "此操作未提供草稿预览。"}</p>
    </> : <><span className="meta">{approval.tool_name}</span><p className="plain-text">{preview.description || "请确认是否允许这项操作。"}</p></>}
  </div>;
}

export function ApprovalActions({ approval, onDecide, onRevise }: {
  approval: Approval;
  onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
  onRevise: (approval: Approval) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function decide(action: "approve" | "reject", revise = false) {
    setBusy(true); setError(null);
    try { await onDecide(approval, action); if (revise) onRevise(approval); }
    catch (exc) { setError(errorText(exc)); }
    finally { setBusy(false); }
  }
  const outbound = approval.action_tiers.includes("send");
  return <>
    <div className="card-actions">
      <button className="primary" disabled={busy} onClick={() => void decide("approve")}>{busy ? "处理中…" : outbound ? "发吧" : "允许"}</button>
      <button className="secondary" disabled={busy} onClick={() => void decide("reject", outbound)}>{outbound ? "改一下" : "拒绝"}</button>
    </div>
    {error && <p className="inline-error" role="alert">{error}</p>}
  </>;
}

export function AttentionItem({ card, onOpen, onDecide, onRevise, onConnect, onRead }: {
  card: AttentionCard;
  onOpen: (card: AttentionCard) => void;
  onDecide: (approval: Approval, action: "approve" | "reject") => Promise<void>;
  onRevise: (approval: Approval) => void;
  onConnect: () => void;
  onRead: (card: AttentionCard) => void;
}) {
  const labels = { approval: "等你确认", result: "结果到了", attention: "需要你的回复", connection: "需要连接", error: "暂时卡住了" };
  return <article className={`attention-card attention-${card.kind}`}>
    <div className="card-kicker"><Icon name={card.kind === "result" ? "file" : card.kind === "connection" ? "plug" : "inbox"} size={14} />{labels[card.kind]}</div>
    <h3 title={card.title}>{card.title}</h3>
    {card.approval ? <><ApprovalBody approval={card.approval} /><ApprovalActions approval={card.approval} onDecide={onDecide} onRevise={onRevise} /></>
      : <><p className="card-body plain-text">{card.body || "打开查看完整内容。"}</p>
        <div className="card-actions">
          {card.kind === "connection" && <button className="primary" onClick={onConnect}>去连接</button>}
          {card.taskId && <button className={card.kind === "connection" ? "secondary" : "primary"} onClick={() => onOpen(card)}>{card.kind === "result" ? "查看结果" : "打开回复"}</button>}
          {card.kind === "result" && <button className="secondary" onClick={() => onRead(card)}>已阅</button>}
          {!card.taskId && <button className="secondary" onClick={() => onRead(card)}>知道了</button>}
        </div>
      </>}
  </article>;
}

export default function Attention({ cards, loading, ...actions }: {
  cards: AttentionCard[]; loading: boolean;
} & Omit<Parameters<typeof AttentionItem>[0], "card">) {
  return <aside className="attention" aria-label="等你处理">
    <div className="attention-heading"><h2>等你处理</h2><span className="quiet-count">{cards.length}</span></div>
    <p className="attention-subtitle">需要你时，我会放在这里。</p>
    <div className="attention-list">
      {cards.map(card => <AttentionItem key={card.id} card={card} {...actions} />)}
      {!cards.length && <div className="attention-empty"><span className="empty-symbol"><Icon name="check" size={21} /></span>
        <p>{loading ? "正在同步…" : "暂时没有待处理的事"}</p><span>{loading ? "稍等一下" : "你可以专心聊聊。"}</span></div>}
    </div>
  </aside>;
}
