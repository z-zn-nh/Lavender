import { useEffect, useState } from "react";
import { getEventScreeningSettings, setEventScreeningSettings } from "./api";
import {
	DEFAULT_COLOR_THEME_ID,
	DEFAULT_THEME_PREVIEW,
	LOTION_THEMES,
	findLotionTheme,
	themePreviewColors,
	themeSupportsMode,
} from "./lotionThemes";
import type { ColorThemeId } from "./lotionThemes";
import type { SettingsPage } from "./Sidebar";
import type { ThemeMode } from "./workspaceModel";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Field, FieldContent, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Switch } from "@/components/ui/switch";

function ThemeDots({ background, text, accent }: { background: string; text: string; accent: string }) {
	return (
		<span className="inline-flex shrink-0 items-center gap-1" aria-hidden="true">
			{[background, text, accent].map((fill, idx) => (
				<svg key={idx} className="size-2.5 shrink-0" viewBox="0 0 10 10">
					<circle cx="5" cy="5" r="4.5" fill={fill} stroke="var(--border)" strokeWidth="1" />
				</svg>
			))}
		</span>
	);
}

export default function SettingsDialog({
	page,
	connected,
	theme = "dark",
	onChangeTheme,
	colorTheme = DEFAULT_COLOR_THEME_ID,
	onChangeColorTheme,
	onClose,
}: {
	page: SettingsPage;
	connected: boolean;
	theme?: ThemeMode;
	onChangeTheme?: (theme: ThemeMode) => void;
	colorTheme?: ColorThemeId;
	onChangeColorTheme?: (colorTheme: ColorThemeId) => void;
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
	const defaultDots = DEFAULT_THEME_PREVIEW[theme];

	return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
		<DialogContent aria-describedby={undefined} className="max-h-160 overflow-y-auto scrollbar-thin p-6 sm:max-w-lg">
			<DialogHeader>
				<DialogTitle>{titles[page]}</DialogTitle>
				<DialogDescription className="sr-only">{titles[page]}</DialogDescription>
			</DialogHeader>
			{page === "rename" && (
				<FieldGroup className="gap-3">
					<Field>
						<FieldLabel htmlFor="bot-name">名字</FieldLabel>
						<Input id="bot-name" value="Lavender" readOnly className="bg-muted" />
						<FieldDescription>改名功能暂未开放。</FieldDescription>
					</Field>
				</FieldGroup>
			)}
			{page === "persona" && (
				<Empty className="py-8">
					<EmptyHeader>
						<EmptyTitle>还没有可编辑的人设</EmptyTitle>
						<EmptyDescription>人设设置开放后，可以在这里调整。</EmptyDescription>
					</EmptyHeader>
				</Empty>
			)}
			{page === "settings" && (
				<FieldGroup className="gap-4 pb-1">
					<Card size="sm">
						<CardContent className="flex flex-col gap-4">
							<Field orientation="horizontal" className="justify-between">
								<FieldContent>
									<FieldLabel className="text-muted-foreground">外观</FieldLabel>
									{(!themeSupportsMode(colorTheme, "dark") || !themeSupportsMode(colorTheme, "light")) && (
										<FieldDescription className="text-xs">
											{activeThemeName}仅支持{theme === "dark" ? "暗色" : "亮色"}
										</FieldDescription>
									)}
								</FieldContent>
								<div
									className="inline-flex shrink-0 items-center gap-0.5 rounded-lg bg-muted p-0.5"
									role="radiogroup" aria-label="外观模式"
								>
									{([["dark", "暗色"], ["light", "亮色"]] as const).map(([value, label]) => {
										const active = theme === value;
										const supported = themeSupportsMode(colorTheme, value);
										return (
											<Button
												key={value}
												type="button"
												role="radio"
												aria-checked={active}
												size="xs"
												variant={active ? "default" : "ghost"}
												disabled={!supported}
												onClick={() => onChangeTheme?.(value)}
											>
												{label}
											</Button>
										);
									})}
								</div>
							</Field>

							<Field className="gap-2">
								<div className="flex items-center justify-between">
									<FieldLabel className="text-muted-foreground">配色</FieldLabel>
									<span className="text-xs text-muted-foreground">{activeThemeName}</span>
								</div>
								<Card size="sm" className="bg-muted/30 py-0">
									<ScrollArea className="w-full [&_[data-slot=scroll-area-viewport]]:max-h-52">
										<div className="grid grid-cols-2 gap-1.5 p-2" role="radiogroup" aria-label="配色主题">
											<Button
												type="button"
												role="radio"
												aria-checked={colorTheme === DEFAULT_COLOR_THEME_ID}
												variant={colorTheme === DEFAULT_COLOR_THEME_ID ? "secondary" : "ghost"}
												size="sm"
												onClick={() => onChangeColorTheme?.(DEFAULT_COLOR_THEME_ID)}
												className={`h-auto w-full justify-between px-2.5 py-2 ${colorTheme === DEFAULT_COLOR_THEME_ID ? "ring-1 ring-ring" : ""}`}
											>
												<span className="flex min-w-0 items-center gap-2">
													<ThemeDots {...defaultDots} />
													<span className="truncate text-xs">默认</span>
												</span>
											</Button>
											{LOTION_THEMES.map(item => {
												const active = colorTheme === item.id;
												const preview = themePreviewColors(item, theme);
												return (
													<Button
														key={item.id}
														type="button"
														role="radio"
														aria-checked={active}
														variant={active ? "secondary" : "ghost"}
														size="sm"
														onClick={() => onChangeColorTheme?.(item.id)}
														className={`h-auto w-full justify-between px-2.5 py-2 ${active ? "ring-1 ring-ring" : ""}`}
													>
														<span className="flex min-w-0 items-center gap-2">
															<ThemeDots background={preview.background} text={preview.text} accent={preview.accent} />
															<span className="truncate text-xs">{item.name}</span>
														</span>
														{preview.modeLabel && (
															<span className="shrink-0 text-xs text-muted-foreground">{preview.modeLabel}</span>
														)}
													</Button>
												);
											})}
										</div>
									</ScrollArea>
								</Card>
							</Field>
						</CardContent>
					</Card>

					<Card size="sm">
						<CardContent className="flex flex-col gap-3">
							<Field orientation="horizontal" className="justify-between">
								<span className="text-sm text-muted-foreground">服务连接</span>
								<Badge variant={connected ? "secondary" : "outline"}>{connected ? "已连接" : "正在重连"}</Badge>
							</Field>
							<Field orientation="horizontal" className="justify-between">
								<FieldLabel htmlFor="allow-main-model-switch" className="font-normal text-muted-foreground">
									未配置 Flash 时允许主力模型代审
								</FieldLabel>
								<Switch
									id="allow-main-model-switch"
									checked={allowMainModel === true}
									aria-label="未配置 Flash 时允许主力模型代审"
									disabled={!connected || allowMainModel === null || screeningBusy}
									onCheckedChange={checked => void saveScreening(checked)}
								/>
							</Field>
							{screeningError && (
								<Alert variant="destructive" role="alert">
									<AlertDescription>{screeningError}</AlertDescription>
								</Alert>
							)}
							<Field orientation="horizontal" className="justify-between">
								<span className="text-sm text-muted-foreground">应用</span>
								<span className="text-sm text-foreground">Lavender</span>
							</Field>
						</CardContent>
					</Card>
				</FieldGroup>
			)}
		</DialogContent>
	</Dialog>;
}
