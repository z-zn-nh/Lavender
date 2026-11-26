import { useEffect, useState } from "react";
import { getEventScreeningSettings, setEventScreeningSettings } from "./api";
import {
	DEFAULT_COLOR_THEME_ID,
	LOTION_THEMES,
	findLotionTheme,
	themePreviewColors,
	themeSupportsMode,
} from "./lotionThemes";
import type { ColorThemeId } from "./lotionThemes";
import type { SettingsPage } from "./Sidebar";
import {
	CHAT_BG_OPTIONS,
	CHAT_WALLPAPERS,
	type ChatBgPreset,
	type ChatWallpaperId,
	type ThemeMode,
} from "./workspaceModel";
import { Button } from "./components/ui/button";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogTitle,
} from "./components/ui/dialog";
import { Input } from "./components/ui/input";
import { ScrollArea } from "./components/ui/scroll-area";

const BG_SWATCH: Record<ChatBgPreset, string> = {
	photo: "bg-gradient-to-b from-zinc-400 via-zinc-700 to-zinc-950",
	clear: "bg-gradient-to-br from-zinc-400 via-zinc-600 to-zinc-800",
	frosted: "bg-gradient-to-br from-zinc-300/85 via-zinc-500/80 to-zinc-700/85",
	vignette: "bg-gradient-to-br from-zinc-900 via-zinc-800 to-zinc-950",
	grain: "bg-gradient-to-br from-zinc-700 via-zinc-800 to-zinc-950",
	ascii: "bg-gradient-to-br from-zinc-500 via-zinc-700 to-zinc-900",
	none: "bg-foreground/20",
};

function ThemeDots({ background, text, accent }: { background: string; text: string; accent: string }) {
	return (
		<span className="inline-flex shrink-0 items-center gap-1" aria-hidden="true">
			<span className="size-2.5 rounded-full border border-border" style={{ backgroundColor: background }} />
			<span className="size-2.5 rounded-full border border-border" style={{ backgroundColor: text }} />
			<span className="size-2.5 rounded-full border border-border" style={{ backgroundColor: accent }} />
		</span>
	);
}

export default function SettingsDialog({
	page,
	connected,
	demoEnabled = false,
	onToggleDemo,
	theme = "dark",
	onChangeTheme,
	colorTheme = DEFAULT_COLOR_THEME_ID,
	onChangeColorTheme,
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
	colorTheme?: ColorThemeId;
	onChangeColorTheme?: (colorTheme: ColorThemeId) => void;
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

	const activeThemeName = colorTheme === DEFAULT_COLOR_THEME_ID
		? "默认"
		: (findLotionTheme(colorTheme)?.name ?? "默认");
	const defaultDots = theme === "light"
		? { background: "#ffffff", text: "#09090b", accent: "#18181b" }
		: { background: "#0b0b0c", text: "#fafafa", accent: "#fafafa" };

	return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
		<DialogContent aria-describedby={undefined} className="max-h-[85vh] gap-0 overflow-y-auto p-6 sm:max-w-lg">
			<div className="flex items-center justify-between pb-5">
				<DialogTitle>{titles[page]}</DialogTitle>
				<DialogDescription className="sr-only">{titles[page]}</DialogDescription>
			</div>
			{page === "rename" && <>
				<label className="mb-2 block text-xs text-muted-foreground" htmlFor="bot-name">名字</label>
				<Input id="bot-name" value="Lavender" readOnly className="h-9 bg-muted text-sm text-foreground" />
				<p className="mt-3 text-xs text-muted-foreground">改名功能暂未开放。</p>
			</>}
			{page === "persona" && <div className="pb-2 text-muted-foreground">
				<p className="mb-2 text-sm text-foreground">还没有可编辑的人设</p>
				<span className="text-xs">人设设置开放后，可以在这里调整。</span>
			</div>}
			{page === "settings" && <div className="flex flex-col gap-1 pb-2">
				<div className="flex items-center justify-between py-2.5 text-sm">
					<span className="flex items-center gap-2 text-muted-foreground">
						<span>外观</span>
						{(!themeSupportsMode(colorTheme, "dark") || !themeSupportsMode(colorTheme, "light")) && (
							<span className="text-[11px] text-muted-foreground/80">
								（{activeThemeName}仅支持{theme === "dark" ? "暗色" : "亮色"}）
							</span>
						)}
					</span>
					<div className="inline-flex items-center rounded-full border border-border bg-muted p-0.5" role="radiogroup" aria-label="外观模式">
						{([["dark", "暗色"], ["light", "亮色"]] as const).map(([value, label]) => {
							const active = theme === value;
							const supported = themeSupportsMode(colorTheme, value);
							return <Button key={value} type="button" role="radio" aria-checked={active}
								size="xs"
								variant={active ? "default" : "ghost"}
								disabled={!supported}
								onClick={() => onChangeTheme?.(value)}
								className="rounded-full">
								{label}
							</Button>;
						})}
					</div>
				</div>
				<div className="flex flex-col gap-2 py-2.5 text-sm">
					<div className="flex items-center justify-between">
						<span className="text-muted-foreground">配色</span>
						<span className="text-xs text-muted-foreground">{activeThemeName}</span>
					</div>
					<ScrollArea className="w-full rounded-lg border border-border bg-background/50 [&_[data-slot=scroll-area-viewport]]:max-h-[212px]">
						<div className="grid grid-cols-2 gap-1.5 p-2" role="radiogroup" aria-label="配色主题">
							<Button
								type="button"
								role="radio"
								aria-checked={colorTheme === DEFAULT_COLOR_THEME_ID}
								variant={colorTheme === DEFAULT_COLOR_THEME_ID ? "secondary" : "ghost"}
								size="sm"
								onClick={() => onChangeColorTheme?.(DEFAULT_COLOR_THEME_ID)}
								className={`h-auto w-full justify-between px-2.5 py-2 ${colorTheme === DEFAULT_COLOR_THEME_ID ? "border border-ring" : "border border-transparent"}`}
							>
								<span className="flex min-w-0 items-center gap-2">
									<ThemeDots {...defaultDots} />
									<span className="truncate text-xs">默认</span>
								</span>
							</Button>
							{LOTION_THEMES.map(item => {
								const active = colorTheme === item.id;
								const preview = themePreviewColors(item, theme);
								return <Button
									key={item.id}
									type="button"
									role="radio"
									aria-checked={active}
									variant={active ? "secondary" : "ghost"}
									size="sm"
									onClick={() => onChangeColorTheme?.(item.id)}
									className={`h-auto w-full justify-between px-2.5 py-2 ${active ? "border border-ring" : "border border-transparent"}`}
								>
									<span className="flex min-w-0 items-center gap-2">
										<ThemeDots background={preview.background} text={preview.text} accent={preview.accent} />
										<span className="truncate text-xs">{item.name}</span>
									</span>
									{preview.modeLabel && (
										<span className="shrink-0 text-[10px] text-muted-foreground">{preview.modeLabel}</span>
									)}
								</Button>;
							})}
						</div>
					</ScrollArea>
				</div>
				<div className="flex flex-col gap-2 py-2.5 text-sm">
					<div className="flex items-center justify-between">
						<span className="text-muted-foreground">背景图片</span>
						<span className="text-xs text-muted-foreground">{CHAT_WALLPAPERS.find(w => w.id === chatWallpaper)?.description}</span>
					</div>
					<div className="grid grid-cols-2 gap-2" role="radiogroup" aria-label="聊天背景图片">
						{CHAT_WALLPAPERS.map(wallpaper => {
							const active = chatWallpaper === wallpaper.id;
							return <button key={wallpaper.id} type="button" role="radio" aria-checked={active}
								onClick={() => onChangeChatWallpaper?.(wallpaper.id)}
								className={`group flex items-center gap-2.5 rounded-[10px] border p-1.5 text-left transition-colors duration-150 ${active ? "border-ring/60 bg-primary/15 text-foreground" : "border-border bg-muted/50 text-muted-foreground hover:bg-muted hover:text-foreground"}`}>
								<img src={wallpaper.src} alt="" className="h-9 w-12 shrink-0 rounded-[6px] object-cover ring-1 ring-border" />
								<span className="min-w-0 flex-1 truncate text-xs font-medium">{wallpaper.label}</span>
							</button>;
						})}
					</div>
				</div>
				<div className="flex flex-col gap-2 py-2.5 text-sm">
					<div className="flex items-center justify-between">
						<span className="text-muted-foreground">聊天背景</span>
						<span className="text-xs text-muted-foreground">{CHAT_BG_OPTIONS.find(o => o.id === chatBg)?.description}</span>
					</div>
					<div className="flex flex-wrap items-center gap-1.5" role="radiogroup" aria-label="聊天背景预设">
						{CHAT_BG_OPTIONS.map(option => {
							const active = chatBg === option.id;
							return <button key={option.id} type="button" role="radio" aria-checked={active}
								onClick={() => onChangeChatBg?.(option.id)}
								className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors duration-150 ${active ? "border-primary/50 bg-primary text-primary-foreground shadow-xs" : "border-border bg-muted/50 text-muted-foreground hover:bg-muted hover:text-foreground"}`}>
								<span className={`size-2.5 shrink-0 rounded-full ring-1 ring-border ${BG_SWATCH[option.id]}`} aria-hidden="true" />
								<span>{option.label}</span>
							</button>;
						})}
					</div>
				</div>
				<div className="flex items-center justify-between py-2.5 text-sm"><span className="text-muted-foreground">服务连接</span><strong className="font-normal text-foreground">{connected ? "已连接" : "正在重连"}</strong></div>
				<div className="flex items-center justify-between py-2.5 text-sm">
					<span className="text-muted-foreground">演示 Task 动画</span>
					<button
						type="button"
						role="switch"
						aria-checked={demoEnabled}
						aria-label="演示 Task 动画"
						onClick={() => onToggleDemo?.(!demoEnabled)}
						className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${demoEnabled ? "bg-primary" : "bg-foreground/[0.14]"}`}>
						<span className={`pointer-events-none block size-4 rounded-full bg-background shadow-xs transition-transform duration-150 ${demoEnabled ? "translate-x-4" : "translate-x-0.5"}`} />
					</button>
				</div>
				<label className="flex items-center justify-between gap-3 py-2.5 text-sm text-muted-foreground">
					<span>未配置 Flash 时允许主力模型代审</span>
					<button type="button" role="switch" aria-checked={allowMainModel === true}
						aria-label="未配置 Flash 时允许主力模型代审"
						disabled={!connected || allowMainModel === null || screeningBusy}
						onClick={() => void saveScreening(!allowMainModel)}
						className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 ${allowMainModel ? "bg-primary" : "bg-foreground/[0.14]"}`}>
						<span className={`pointer-events-none block size-4 rounded-full bg-background shadow-xs transition-transform duration-150 ${allowMainModel ? "translate-x-4" : "translate-x-0.5"}`} />
					</button>
				</label>
				{screeningError && <p role="alert" className="text-xs text-warning">{screeningError}</p>}
				<div className="flex items-center justify-between py-2.5 text-sm"><span className="text-muted-foreground">应用</span><strong className="font-normal text-foreground">Lavender</strong></div>
			</div>}
		</DialogContent>
	</Dialog>;
}
