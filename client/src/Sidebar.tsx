import { useState } from "react";
import type { TaskView } from "./api";
import type { BotState } from "./workspaceModel";
import { stateLabels } from "./workspaceModel";
import { Avatar, Icon } from "./ui";
import { desktop } from "./WindowControls";

export type SettingsPage = "rename" | "persona" | "connectors" | "settings";

export default function Sidebar({ collapsed, state, count, view, schedules, unreadTasks, onCollapse, onChat, onInbox, onTask, onSettings }: {
  collapsed: boolean; state: BotState; count: number; view: "chat" | "inbox";
  schedules: TaskView[]; unreadTasks: Set<string>;
  onCollapse: () => void; onChat: () => void; onInbox: () => void;
  onTask: (id: string) => void; onSettings: (page: SettingsPage) => void;
}) {
  const [menu, setMenu] = useState(false);
  return <aside id="sidebar" className="sidebar" inert={collapsed} aria-hidden={collapsed}>
    <div className="sidebar-inner">
      <button className="icon-button collapse-button" aria-label="折叠侧边栏" aria-expanded={!collapsed} onClick={onCollapse}><Icon name="panel" /></button>
      <div className="sidebar-profile" data-tauri-drag-region={desktop || undefined}>
        <button className="avatar-button" onClick={onChat} aria-label="回到聊天"><Avatar state={state} size={88} badge={count} /></button>
        <div className="profile-name-row"><button className="profile-name" onClick={onChat}>Lavender</button>
          <div className="profile-menu" onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setMenu(false); }}>
            <button className="icon-button" aria-label="更多选项" aria-expanded={menu} onClick={() => setMenu(!menu)} onKeyDown={event => { if (event.key === "Escape") setMenu(false); }}><Icon name="more" /></button>
            {menu && <div className="profile-popover">
              {([["rename", "改名"], ["persona", "人设"], ["connectors", "连接器"]] as const).map(([page, label]) => <button key={page} onClick={() => { setMenu(false); onSettings(page); }}>{label}</button>)}
            </div>}
          </div>
        </div>
        <span className="profile-status" aria-live="polite">{stateLabels[state]}</span>
      </div>
      <nav aria-label="主导航">
        <button className={`nav-item ${view === "inbox" ? "selected" : ""}`} onClick={onInbox} aria-current={view === "inbox" ? "page" : undefined}>
          <Icon name="inbox" /><span>Inbox</span><span className={count ? "unread-badge" : "nav-count"} aria-label={`${count} 件待处理`}>{count}</span>
        </button>
      </nav>
      <section className="schedule-section" aria-label="定时">
        <h2><Icon name="clock" size={14} />定时</h2>
        {schedules.length === 0 ? <div className="schedule-empty"><span className="schedule-empty-icon"><Icon name="clock" size={22} /></span><p>还没有定时推送</p><span>有安排时，会在这里等你。</span></div>
          : schedules.map(item => <button className={`schedule-item ${unreadTasks.has(item.task.id) ? "has-update" : ""}`} key={item.task.id} onClick={() => onTask(item.task.id)}>
            <span>{item.task.goal}</span>
            <small>{item.schedule?.enabled ? item.schedule.next_fire_at ? new Date(item.schedule.next_fire_at).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "等待下次推送" : "已暂停"}</small>
            {unreadTasks.has(item.task.id) && <i aria-label="有新内容" />}
          </button>)}
      </section>
      <div className="sidebar-footer"><button onClick={() => onSettings("connectors")}><Icon name="plug" size={17} />连接器</button>
        <button className="icon-button" aria-label="设置" onClick={() => onSettings("settings")}><Icon name="settings" /></button></div>
    </div>
  </aside>;
}
