import { useEffect, useState } from "react";
import { getEventScreeningSettings, setEventScreeningSettings } from "./api";
import type { SettingsPage } from "./Sidebar";
import {
	CHAT_BG_OPTIONS,
	CHAT_WALLPAPERS,
	type ChatBgPreset,
	type ChatWallpaperId,
	type ThemeMode,
} from "./workspaceModel";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogTitle,
} from "./components/ui/dialog";
import { Input } from "./components/ui/input";

const BG_SWATCH: Record<ChatBgPreset, string> = {
	photo: "bg-gradient-to-b from-zinc-400 via-zinc-700 to-zinc-950",
	clear: "bg-gradient-to-br from-zinc-400 via-zinc-600 to-zinc-800",
	frosted: "bg-gradient-to-br from-zinc-300/85 via-zinc-500/80 to-zinc-700/85",
	vignette: "bg-gradient-to-br from-zinc-900 via-zinc-800 to-zinc-950",
	grain: "bg-gradient-to-br from-zinc-700 via-zinc-800 to-zinc-950",
	ascii: "bg-gradient-to-br from-zinc-500 via-zinc-700 to-zinc-900",
	none: "bg-foreground/20",
};

export default function SettingsDialog({
	page,
	connected,
	demoEnabled = false,
	onToggleDemo,
	theme = "dark",
	onChangeTheme,
	chatBg = "photo",
	onChangeChatBg,
	chatWallpaper = "lavender",
	onChangeChatWallpaper,
	onClose,
}: {
	page: SettingsPage;
	connected: boolean;
	demoEnabled?: boolean;
	onToggleDemo?: (enabled: boolean) => void;
	theme?: ThemeMode;
	onChangeTheme?: (theme: ThemeMode) => void;
	chatBg?: ChatBgPreset;
	onChangeChatBg?: (preset: ChatBgPreset) => void;
	chatWallpaper?: ChatWallpaperId;
	onChangeChatWallpaper?: (wallpaper: ChatWallpaperId) => void;
	onClose: () => void;
}) {
	const titles = { rename: "怎么称呼我", persona: "人设", settings: "设置" };
	const [allowMainModel, setAllowMainModel] = useState<boolean | null>(null);
	const [screeningError, setScreeningError] = useState("");
	const [screeningBusy, setScreeningBusy] = useState(false);
	useEffect(() => {
		if (page !== "settings" || !connected) return;
		let active = true;
		setScreeningError("");
		void getEventScreeningSettings().then(settings => {
			if (active) setAllowMainModel(settings.allow_main_model);
		}).catch(() => { if (active) setScreeningError("无法读取事件初筛设置"); });
		return () => { active = false; };
	}, [page, connected]);

	async function saveScreening(enabled: boolean) {
		setScreeningBusy(true);
		setScreeningError("");
		try {
			const saved = await setEventScreeningSettings(enabled);
			setAllowMainModel(saved.allow_main_model);
		} catch {
			setScreeningError("未能保存事件初筛设置");
		} finally {
			setScreeningBusy(false);
		}
	}

	return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
		<DialogContent aria-describedby={undefined} className="gap-0 p-6">
			<div className="flex items-center justify-between pb-5">
				<DialogTitle>{titles[page]}</DialogTitle>
				<DialogDescription className="sr-only">{titles[page]}</DialogDescription>
			</div>
			{page === "rename" && <>
				<label className="mb-2 block text-xs text-dim" htmlFor="bot-name">名字</label>
				<Input id="bot-name" value="Lavender" readOnly className="h-9 bg-foreground/[0.04] text-sm text-ink" />
				<p className="mt-3 text-xs text-dim">改名功能暂未开放。</p>
			</>}
			{page === "persona" && <div className="pb-2 text-dim">
				<p className="mb-2 text-sm text-ink">还没有可编辑的人设</p>
				<span className="text-xs">人设设置开放后，可以在这里调整。</span>
			</div>}
			{page === "settings" && <div className="flex flex-col gap-1 pb-2">
				<div className="flex items-center justify-between py-2.5 text-sm">
					<span className="text-dim">外观</span>
					<div className="inline-flex items-center rounded-full border border-border bg-foreground/[0.04] p-0.5" role="radiogroup" aria-label="外观模式">
						{([["dark", "暗色"], ["light", "亮色"]] as const).map(([value, label]) => {
							const active = theme === value;
							return <button key={value} type="button" role="radio" aria-checked={active}
								onClick={() => onChangeTheme?.(value)}
								className={`rounded-full px-3 py-0.5 text-xs font-medium transition-colors duration-150 ${active ? "bg-primary text-primary-foreground shadow-xs" : "text-dim hover:text-ink"}`}>
								{label}
							</button>;
						})}
					</div>
				</div>
				<div className="flex flex-col gap-2 py-2.5 text-sm">
					<div className="flex items-center justify-between">
						<span className="text-dim">背景图片</span>
						<span className="text-xs text-dim">{CHAT_WALLPAPERS.find(w => w.id === chatWallpaper)?.description}</span>
					</div>
					<div className="grid grid-cols-2 gap-2" role="radiogroup" aria-label="聊天背景图片">
						{CHAT_WALLPAPERS.map(wallpaper => {
							const active = chatWallpaper === wallpaper.id;
							return <button key={wallpaper.id} type="button" role="radio" aria-checked={active}
								onClick={() => onChangeChatWallpaper?.(wallpaper.id)}
								className={`group flex items-center gap-2.5 rounded-[10px] border p-1.5 text-left transition-colors duration-150 ${active ? "border-ring/60 bg-primary/15 text-ink" : "border-border bg-foreground/[0.03] text-dim hover:bg-foreground/[0.06] hover:text-ink"}`}>
								<img src={wallpaper.src} alt="" className="h-9 w-12 shrink-0 rounded-[6px] object-cover ring-1 ring-white/10" />
								<span className="min-w-0 flex-1 truncate text-xs font-medium">{wallpaper.label}</span>
							</button>;
						})}
					</div>
				</div>
				<div className="flex flex-col gap-2 py-2.5 text-sm">
					<div className="flex items-center justify-between">
						<span className="text-dim">聊天背景</span>
						<span className="text-xs text-dim">{CHAT_BG_OPTIONS.find(o => o.id === chatBg)?.description}</span>
					</div>
					<div className="flex flex-wrap items-center gap-1.5" role="radiogroup" aria-label="聊天背景预设">
						{CHAT_BG_OPTIONS.map(option => {
							const active = chatBg === option.id;
							return <button key={option.id} type="button" role="radio" aria-checked={active}
								onClick={() => onChangeChatBg?.(option.id)}
								className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors duration-150 ${active ? "border-primary/50 bg-primary text-primary-foreground shadow-xs" : "border-border bg-foreground/[0.03] text-dim hover:bg-foreground/[0.07] hover:text-ink"}`}>
								<span className={`size-2.5 shrink-0 rounded-full ring-1 ring-white/25 ${BG_SWATCH[option.id]}`} aria-hidden="true" />
								<span>{option.label}</span>
							</button>;
						})}
					</div>
				</div>
				<div className="flex items-center justify-between py-2.5 text-sm"><span className="text-dim">服务连接</span><strong className="font-normal text-ink">{connected ? "已连接" : "正在重连"}</strong></div>
				<div className="flex items-center justify-between py-2.5 text-sm">
					<span className="text-dim">演示 Task 动画</span>
					<button
						type="button"
						role="switch"
						aria-checked={demoEnabled}
						aria-label="演示 Task 动画"
						onClick={() => onToggleDemo?.(!demoEnabled)}
						className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${demoEnabled ? "bg-primary" : "bg-foreground/[0.14]"}`}>
						<span className={`pointer-events-none block size-4 rounded-full bg-white shadow-xs transition-transform duration-150 ${demoEnabled ? "translate-x-4" : "translate-x-0.5"}`} />
					</button>
				</div>
				<label className="flex items-center justify-between gap-3 py-2.5 text-sm text-dim">
					<span>未配置 Flash 时允许主力模型代审</span>
					<button type="button" role="switch" aria-checked={allowMainModel === true}
						aria-label="未配置 Flash 时允许主力模型代审"
						disabled={!connected || allowMainModel === null || screeningBusy}
						onClick={() => void saveScreening(!allowMainModel)}
						className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 ${allowMainModel ? "bg-primary" : "bg-foreground/[0.14]"}`}>
						<span className={`pointer-events-none block size-4 rounded-full bg-white shadow-xs transition-transform duration-150 ${allowMainModel ? "translate-x-4" : "translate-x-0.5"}`} />
					</button>
				</label>
				{screeningError && <p role="alert" className="text-xs text-warning">{screeningError}</p>}
				<div className="flex items-center justify-between py-2.5 text-sm"><span className="text-dim">应用</span><strong className="font-normal text-ink">Lavender</strong></div>
			</div>}
		</DialogContent>
	</Dialog>;
}
