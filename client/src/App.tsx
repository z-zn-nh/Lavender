import { useRef, useState } from "react";
import type { Approval } from "./api";
import Chat from "./Chat";
import type { DraftRequest } from "./Chat";
import Inbox from "./Inbox";
import Attention from "./Attention";
import Sidebar from "./Sidebar";
import type { SettingsPage } from "./Sidebar";
import SettingsDialog from "./SettingsDialog";
import WindowControls, { desktop } from "./WindowControls";
import { Avatar, Icon } from "./ui";
import { approvalPreview, errorText, stateLabels } from "./workspaceModel";
import type { AttentionCard, BotState } from "./workspaceModel";
import { useWorkspace } from "./useWorkspace";
import "./App.css";

export default function App() {
  const data = useWorkspace();
  const [view, setView] = useState<"chat" | "inbox">("chat");
  const [collapsed, setCollapsed] = useState(() => window.matchMedia("(max-width: 760px)").matches);
  const [settings, setSettings] = useState<SettingsPage | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [cardId, setCardId] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [draftRequest, setDraftRequest] = useState<DraftRequest | null>(null);
  const [background, setBackground] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const expandRef = useRef<HTMLButtonElement>(null);
  const running = data.tasks.find(item => !["cancelled", "completed", "waiting_user", "failed"].includes(item.task.status)
    && (item.task.status === "running" || item.runs.some(run => run.status === "running" || run.status === "pending")));
  const thinking = sending || data.conversation.thinking;
  const state: BotState = thinking ? "thinking" : data.conversation.failed || data.pending.some(card => ["attention", "connection", "error"].includes(card.kind)) ? "stuck"
    : running || data.conversation.working ? "working" : data.pending.length || data.conversation.waiting ? "waiting" : "idle";
  const schedules = data.tasks.filter(item => item.schedule !== null && !item.task.one_shot && item.task.status !== "cancelled");
  const unreadTasks = new Set(data.pending.filter(card => card.kind === "result" && card.taskId).map(card => card.taskId!));

  function openCard(card: AttentionCard) {
    setTaskId(card.taskId); setCardId(card.id); setView("inbox"); data.markRead(card);
    if (window.innerWidth <= 760) setCollapsed(true);
  }
  function openTask(id: string) {
    setTaskId(id); setCardId(null); setView("inbox");
    data.cards.filter(card => card.taskId === id && card.kind === "result").forEach(data.markRead);
    if (window.innerWidth <= 760) setCollapsed(true);
  }
  function revise(approval: Approval) {
    const preview = approvalPreview(approval);
    setDraftRequest({ key: Date.now(), text: `请修改刚才的${preview.outbound ? "发送草稿" : "操作"}${preview.recipient ? `（收件人：${preview.recipient}）` : ""}：\n${preview.draft}\n\n修改要求：` });
    setView("chat");
  }
  async function stop() {
    if (!running || stopping) return;
    setStopping(true); setActionError(null);
    try { await data.act(running.task.id, { action: "cancel" }); }
    catch (exc) { setActionError(errorText(exc)); }
    finally { setStopping(false); }
  }
  const actions = { onOpen: openCard, onDecide: data.decide, onRevise: revise,
    onConnect: () => setSettings("connectors"), onRead: data.markRead };

  return <div className={`app ${desktop ? "desktop" : ""} ${collapsed ? "sidebar-collapsed" : "sidebar-expanded"}`}>
    <WindowControls />
    <Sidebar collapsed={collapsed} state={state} count={data.pending.length} view={view} schedules={schedules} unreadTasks={unreadTasks}
      onCollapse={() => { setCollapsed(true); requestAnimationFrame(() => expandRef.current?.focus()); }}
      onChat={() => { setView("chat"); if (window.innerWidth <= 760) setCollapsed(true); }}
      onInbox={() => { setView("inbox"); setTaskId(null); setCardId(null); if (window.innerWidth <= 760) setCollapsed(true); }}
      onTask={openTask} onSettings={setSettings} />
    {!collapsed && <button className="sidebar-scrim" aria-label="收起侧边栏" onClick={() => setCollapsed(true)} />}
    <main className="workspace">
      {desktop && view === "inbox" && <div className="inbox-drag-space" data-tauri-drag-region aria-hidden="true" />}
      {collapsed && <button ref={expandRef} className="icon-button expand-button" aria-label="展开侧边栏" aria-controls="sidebar" aria-expanded={false}
        onClick={() => { setCollapsed(false); requestAnimationFrame(() => document.querySelector<HTMLButtonElement>(".collapse-button")?.focus()); }}><Icon name="panel" /></button>}
      <div className="chat-layout" hidden={view !== "chat"}>
        <section className="conversation" aria-label="聊天">
          <header className="chat-header" data-tauri-drag-region={desktop || undefined}><div className="bot-identity">
            <Avatar state={state} size={collapsed ? 104 : 28} badge={collapsed ? data.pending.length : 0} />
            <span className="header-name">Lavender</span><div className="header-status-line"><span className="header-status" role="status">{stateLabels[state]}</span>
              {running && <span className="job-actions">{background !== running.task.id ? <button onClick={() => setBackground(running.task.id)}>转后台</button> : <span>后台继续中</span>}<span>·</span><button disabled={stopping} onClick={() => void stop()}>{stopping ? "停止中…" : "停止"}</button></span>}
            </div>
          </div></header>
          {running && background !== running.task.id && <div className="active-job"><span className="working-dot" /><span>{running.task.goal}</span></div>}
          {(data.error || !data.connected) && <div className="connection-notice" role="status"><span>{data.error ? "暂时无法同步，请检查服务连接。" : data.loading ? "正在连接…" : "连接已断开，正在重连…"}</span>{data.error && <button onClick={() => void data.refresh()}>重试</button>}</div>}
          {actionError && <p role="alert" className="inline-error">{actionError}</p>}
          <Chat events={data.events} thinking={thinking} draftRequest={draftRequest} onSending={setSending} onEvent={data.ingest} />
          <button className="mobile-inbox-button" onClick={() => { setView("inbox"); setTaskId(null); setCardId(null); }}><Icon name="inbox" size={16} />等你处理<span>{data.pending.length}</span></button>
        </section>
        <Attention cards={data.pending} loading={data.loading} {...actions} />
      </div>
      {view === "inbox" && <Inbox cards={data.cards} taskId={taskId} cardId={cardId} revision={data.events.length}
        onSelect={openCard} onBack={() => { if (taskId || cardId) { setTaskId(null); setCardId(null); } else setView("chat"); }}
        onAct={data.act} onDecide={data.decide} onRevise={revise} onConnect={actions.onConnect} onRead={data.markRead} />}
    </main>
    {settings && <SettingsDialog page={settings} connected={data.connected} onClose={() => setSettings(null)} />}
  </div>;
}
