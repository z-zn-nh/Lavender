import { useEffect, useRef } from "react";
import type { SettingsPage } from "./Sidebar";
import { Icon } from "./ui";

export default function SettingsDialog({ page, connected, onClose }: { page: SettingsPage; connected: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  const titles = { rename: "怎么称呼我", persona: "人设", connectors: "连接器", settings: "设置" };
  return <dialog ref={ref} className="settings-dialog" onCancel={onClose} onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="dialog-content"><div className="dialog-heading"><h2>{titles[page]}</h2><button className="icon-button" aria-label="关闭" autoFocus onClick={onClose}><Icon name="close" /></button></div>
      {page === "rename" && <><label className="field-label" htmlFor="bot-name">名字</label><input id="bot-name" value="Lavender" readOnly /><p className="hint">改名功能暂未开放。</p></>}
      {page === "persona" && <div className="settings-empty"><p>还没有可编辑的人设</p><span>人设设置开放后，可以在这里调整。</span></div>}
      {page === "connectors" && <div className="settings-empty"><Icon name="plug" size={28} /><p>暂时没有可连接的服务</p><span>账号连接功能尚未开放。需要账号的任务，可以稍后回到 Inbox 继续。</span></div>}
      {page === "settings" && <div className="settings-rows"><div><span>外观</span><strong>暗色</strong></div><div><span>服务连接</span><strong>{connected ? "已连接" : "正在重连"}</strong></div><div><span>应用</span><strong>Lavender</strong></div></div>}
    </div>
  </dialog>;
}
