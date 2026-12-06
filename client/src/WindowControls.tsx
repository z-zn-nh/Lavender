import { useEffect, useState } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import type { UnlistenFn } from "@tauri-apps/api/event";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Copy, Minus, Square, X } from "lucide-react";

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
			<Button type="button" variant="ghost" size="icon-sm" aria-label="最小化" disabled={busy} onClick={() => void act("minimize")}>
				<Minus className="size-4" aria-hidden="true" />
			</Button>
			<Button type="button" variant="ghost" size="icon-sm" aria-label={maximized ? "还原" : "最大化"} disabled={busy} onClick={() => void act("toggleMaximize")}>
				{maximized ? <Copy className="size-3.5" aria-hidden="true" /> : <Square className="size-3.5" aria-hidden="true" />}
			</Button>
			<Button type="button" variant="ghost" size="icon-sm" className="hover:bg-destructive/15 hover:text-destructive" aria-label="关闭窗口" disabled={busy} onClick={() => void act("close")}>
				<X className="size-4" aria-hidden="true" />
			</Button>
		</div>
		{error && (
			<div className="absolute right-3 top-11 z-[75] w-72">
				<Alert variant="destructive">
					<AlertDescription>
						<div className="flex w-full items-center justify-between gap-2">
							<span>{error}</span>
							<Button type="button" variant="ghost" size="icon-xs" aria-label="关闭提示" onClick={() => setError(null)}>
								<X className="size-3.5" aria-hidden="true" />
							</Button>
						</div>
					</AlertDescription>
				</Alert>
			</div>
		)}
	</>;
}
