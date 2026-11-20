import { useEffect, useState } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import type { UnlistenFn } from "@tauri-apps/api/event";
import { Icon } from "./ui";

export const desktop = isTauri();

const controlClass = "flex h-8 w-10 items-center justify-center rounded-md text-dim transition-colors hover:bg-foreground/[0.07] hover:text-ink disabled:pointer-events-none disabled:opacity-40";

export default function WindowControls() {
	const [maximized, setMaximized] = useState(false);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);

	useEffect(() => {
		if (!desktop) return;
		const window = getCurrentWindow();
		let disposed = false;
		let unlisten: UnlistenFn | undefined;
		// Coalesce the resize storm into at most one `isMaximized` IPC per frame
		// and skip the state write unless the value actually changed. Previously
		// every drag/resize event fired its own IPC round-trip and setState, which
		// is what made dragging and restoring the window stutter.
		let frame: number | null = null;
		let querying = false;
		let current = false;
		const sync = async () => {
			if (querying) return;
			querying = true;
			try {
				const value = await window.isMaximized();
				if (!disposed && value !== current) { current = value; setMaximized(value); }
			} catch {
				if (!disposed) setError("暂时无法读取窗口状态。");
			} finally { querying = false; }
		};
		const schedule = () => {
			if (frame !== null) return;
			frame = requestAnimationFrame(() => { frame = null; void sync(); });
		};
		void window.onResized(schedule).then(stop => {
			if (disposed) stop();
			else { unlisten = stop; void sync(); }
		}).catch(() => {
			if (!disposed) setError("暂时无法同步窗口状态。");
		});
		return () => { disposed = true; if (frame !== null) cancelAnimationFrame(frame); unlisten?.(); };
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
		<div className="absolute right-3 top-2 z-[70] flex h-8 items-center gap-0.5" role="group" aria-label="窗口控制">
			<button className={controlClass} aria-label="最小化" disabled={busy} onClick={() => void act("minimize")}><Icon name="minimize" size={15} /></button>
			<button className={controlClass} aria-label={maximized ? "还原" : "最大化"} disabled={busy} onClick={() => void act("toggleMaximize")}><Icon name={maximized ? "restore" : "maximize"} size={13} /></button>
			<button className={`${controlClass} hover:bg-[#ff655d] hover:text-white`} aria-label="关闭窗口" disabled={busy} onClick={() => void act("close")}><Icon name="close" size={15} /></button>
		</div>
		{error && <div className="absolute right-3 top-11 z-[75] flex items-center gap-3 rounded-lg border border-border bg-popover px-3 py-2 text-xs text-ink shadow-lg" role="alert">
			{error}
			<button aria-label="关闭提示" className="text-dim transition-colors hover:text-ink" onClick={() => setError(null)}><Icon name="close" size={13} /></button>
		</div>}
	</>;
}
