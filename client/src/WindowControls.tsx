import { useEffect, useState } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import type { UnlistenFn } from "@tauri-apps/api/event";
import { Icon } from "./ui";

export const desktop = isTauri();

export default function WindowControls() {
  const [maximized, setMaximized] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!desktop) return;
    const window = getCurrentWindow();
    let disposed = false;
    let unlisten: UnlistenFn | undefined;
    const sync = async () => {
      try {
        const value = await window.isMaximized();
        if (!disposed) setMaximized(value);
      } catch {
        if (!disposed) setError("暂时无法读取窗口状态。");
      }
    };
    void window.onResized(() => void sync()).then(stop => {
      if (disposed) stop();
      else { unlisten = stop; void sync(); }
    }).catch(() => {
      if (!disposed) setError("暂时无法同步窗口状态。");
    });
    return () => { disposed = true; unlisten?.(); };
  }, []);

  async function act(action: "minimize" | "toggleMaximize" | "close") {
    if (busy) return;
    setBusy(true); setError(null);
    try {
      const window = getCurrentWindow();
      await window[action]();
      if (action === "toggleMaximize") setMaximized(await window.isMaximized());
    } catch {
      setError("窗口操作未完成，请重试。");
    } finally { setBusy(false); }
  }

  if (!desktop) return null;
  return <>
    <div className="window-controls" role="group" aria-label="窗口控制">
      <button aria-label="最小化" title="最小化" disabled={busy} onClick={() => void act("minimize")}><Icon name="minimize" size={16} /></button>
      <button aria-label={maximized ? "还原" : "最大化"} title={maximized ? "还原" : "最大化"} disabled={busy} onClick={() => void act("toggleMaximize")}><Icon name={maximized ? "restore" : "maximize"} size={15} /></button>
      <button className="window-close" aria-label="关闭窗口" title="关闭窗口" disabled={busy} onClick={() => void act("close")}><Icon name="close" size={16} /></button>
    </div>
    {error && <div className="window-error" role="alert">{error}<button aria-label="关闭提示" onClick={() => setError(null)}><Icon name="close" size={14} /></button></div>}
  </>;
}
