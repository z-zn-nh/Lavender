import {
	DEFAULT_THEME_META_COLORS,
	DEFAULT_THEME_PREVIEW,
	LOTION_THEMES,
} from "./lotionThemesData.ts";
import type { LotionPalette, LotionTheme } from "./lotionThemesData.ts";

export { DEFAULT_THEME_META_COLORS, DEFAULT_THEME_PREVIEW, LOTION_THEMES };
export type { LotionPalette, LotionTheme };

export const DEFAULT_COLOR_THEME_ID = "default" as const;
export type ColorThemeId = typeof DEFAULT_COLOR_THEME_ID | (string & {});

const THEME_BY_ID = new Map<string, LotionTheme>(LOTION_THEMES.map((item) => [item.id, item]));

export function isValidColorThemeId(id: string | null | undefined): id is ColorThemeId {
	if (!id) return false;
	return id === DEFAULT_COLOR_THEME_ID || THEME_BY_ID.has(id);
}

export function findLotionTheme(id: string | null | undefined): LotionTheme | null {
	if (!id || id === DEFAULT_COLOR_THEME_ID) return null;
	return THEME_BY_ID.get(id) ?? null;
}

export function themeSupportsMode(id: string, mode: "dark" | "light"): boolean {
	const theme = findLotionTheme(id);
	if (!theme) return true;
	return mode === "dark" ? theme.dark !== null : theme.light !== null;
}

export function resolveThemePalette(
	colorThemeId: string,
	mode: "dark" | "light",
): { palette: LotionPalette | null; effectiveMode: "dark" | "light"; theme: LotionTheme | null } {
	const theme = findLotionTheme(colorThemeId);
	if (!theme) {
		return { palette: null, effectiveMode: mode, theme: null };
	}
	const palette = mode === "dark" ? (theme.dark ?? theme.light) : (theme.light ?? theme.dark);
	if (!palette) {
		return { palette: null, effectiveMode: mode, theme: null };
	}
	return {
		palette,
		effectiveMode: palette.isDark ? "dark" : "light",
		theme,
	};
}

export function themePreviewColors(
	theme: LotionTheme,
	preferredMode: "dark" | "light",
): { background: string; text: string; accent: string; modeLabel: string | null } {
	const palette = preferredMode === "dark" ? (theme.dark ?? theme.light!) : (theme.light ?? theme.dark!);
	const modeLabel = theme.dark && theme.light ? null : theme.dark ? "仅暗" : "仅亮";
	return {
		background: palette.background,
		text: palette.text,
		accent: palette.accent ?? palette.text,
		modeLabel,
	};
}

function parseHex(hex: string): [number, number, number] {
	const clean = hex.trim().replace(/^#/, "");
	const full = clean.length === 3
		? clean.split("").map((ch) => ch + ch).join("")
		: clean.slice(0, 6);
	const num = Number.parseInt(full, 16);
	if (Number.isNaN(num)) return [0, 0, 0];
	return [(num >> 16) & 255, (num >> 8) & 255, num & 255];
}

function toHex(r: number, g: number, b: number): string {
	const clamp = (v: number) => Math.max(0, Math.min(255, Math.round(v)));
	return `#${[clamp(r), clamp(g), clamp(b)].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}

export function mixHex(hexA: string, hexB: string, weightB: number): string {
	const w = Math.max(0, Math.min(1, weightB));
	const [r1, g1, b1] = parseHex(hexA);
	const [r2, g2, b2] = parseHex(hexB);
	return toHex(
		r1 + (r2 - r1) * w,
		g1 + (g2 - g1) * w,
		b1 + (b2 - b1) * w,
	);
}

function relativeLuminance(hex: string): number {
	const [r, g, b] = parseHex(hex).map((channel) => {
		const c = channel / 255;
		return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
	});
	return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(hexA: string, hexB: string): number {
	const lumA = relativeLuminance(hexA);
	const lumB = relativeLuminance(hexB);
	const lighter = Math.max(lumA, lumB);
	const darker = Math.min(lumA, lumB);
	return (lighter + 0.05) / (darker + 0.05);
}

function ensureSurfaceContrast(surface: string, background: string, text: string): string {
	if (contrastRatio(text, background) >= 4.5 && contrastRatio(text, surface) < 4.5) {
		for (const step of [0.25, 0.5, 0.75]) {
			const candidate = mixHex(surface, background, step);
			if (contrastRatio(text, candidate) >= 4.5) return candidate;
		}
		return background;
	}
	return surface;
}

function pickPrimaryForeground(palette: LotionPalette, primary: string): string {
	if (palette.accent === null) return palette.background;
	const bgContrast = contrastRatio(palette.background, primary);
	const textContrast = contrastRatio(palette.text, primary);
	if (bgContrast >= 4.5 && bgContrast >= textContrast) return palette.background;
	if (textContrast >= 4.5 && textContrast > bgContrast) return palette.text;
	return contrastRatio("#ffffff", primary) >= contrastRatio("#0b0b0c", primary)
		? "#ffffff"
		: "#0b0b0c";
}

function readableColor(base: string, background: string, text: string, minRatio: number): string {
	if (contrastRatio(base, background) >= minRatio) return base;
	for (let step = 0.05; step <= 1; step += 0.05) {
		const candidate = mixHex(base, text, step);
		if (contrastRatio(candidate, background) >= minRatio) return candidate;
	}
	return text;
}

export const THEME_CSS_VAR_KEYS = [
	"--bg",
	"--surface",
	"--raised",
	"--sunk",
	"--side",
	"--hover",
	"--press",
	"--line",
	"--line-soft",
	"--text",
	"--text-muted",
	"--faint",
	"--brand",
	"--on-accent",
	"--warn",
	"--warn-soft",
	"--bad",
	"--info",
	"--plan",
	"--add",
	"--del",
	"--select",
	"--background",
	"--foreground",
	"--card",
	"--card-foreground",
	"--popover",
	"--popover-foreground",
	"--primary",
	"--primary-foreground",
	"--secondary",
	"--secondary-foreground",
	"--muted",
	"--muted-foreground",
	"--accent",
	"--accent-foreground",
	"--destructive",
	"--border",
	"--input",
	"--ring",
	"--link",
	"--chart-1",
	"--chart-2",
	"--chart-3",
	"--chart-4",
	"--chart-5",
	"--sidebar",
	"--sidebar-foreground",
	"--sidebar-primary",
	"--sidebar-primary-foreground",
	"--sidebar-accent",
	"--sidebar-accent-foreground",
	"--sidebar-border",
	"--sidebar-ring",
	"--inline-code",
	"--marker",
	"--diff-add-bg",
	"--diff-add-fg",
	"--diff-del-bg",
	"--diff-del-fg",
	"--code-text",
	"--code-comment",
	"--code-meta",
	"--code-keyword",
	"--code-definition",
	"--code-control",
	"--code-modifier",
	"--code-string",
	"--code-regexp",
	"--code-literal",
	"--code-null",
	"--code-name",
	"--code-attribute",
	"--code-call",
	"--code-function",
	"--code-type",
	"--code-namespace",
	"--code-tag",
	"--code-heading",
	"--code-emphasis",
	"--code-link",
	"--code-inserted",
	"--code-deleted",
	"--code-punctuation",
	"--code-operator",
	"--selection-bg",
	"--avatar-eyes",
] as const;

export function deriveThemeCssVars(palette: LotionPalette): Record<(typeof THEME_CSS_VAR_KEYS)[number], string> {
	const surface = ensureSurfaceContrast(palette.codeBackground, palette.background, palette.text);
	const raised = mixHex(surface, palette.text, palette.isDark ? 0.04 : 0.025);
	const sunk = palette.isDark
		? mixHex(palette.background, "#000000", 0.14)
		: mixHex(palette.background, palette.text, 0.035);
	const primary = palette.accent ?? palette.text;
	const primaryForeground = pickPrimaryForeground(palette, primary);
	const accentHover = mixHex(surface, palette.text, palette.isDark ? 0.08 : 0.05);
	const press = mixHex(surface, palette.text, palette.isDark ? 0.12 : 0.08);
	const lineSoft = mixHex(palette.background, palette.rule, 0.65);
	const faint = mixHex(palette.background, palette.secondary, palette.isDark ? 0.72 : 0.68);
	const sidebar = palette.isDark
		? (relativeLuminance(palette.background) < 0.012
			? mixHex(palette.background, "#ffffff", 0.04)
			: mixHex(palette.background, "#000000", 0.14))
		: mixHex(palette.background, "#78716c", 0.035);
	const sidebarForeground = palette.secondary;
	const sidebarAccent = mixHex(sidebar, palette.text, palette.isDark ? 0.085 : 0.07);

	const warn = readableColor(palette.isDark ? "#f2c97d" : "#b45309", palette.background, palette.text, 4.5);
	const bad = readableColor(palette.isDark ? "#ef6b5b" : "#c63527", palette.background, palette.text, 4.5);
	const info = readableColor(palette.isDark ? "#7cc4fa" : "#0369a1", palette.background, palette.text, 4.5);
	const plan = readableColor(palette.isDark ? "#7dd3fc" : "#0284c7", palette.background, palette.text, 4.5);
	const add = readableColor(palette.isDark ? "#5de4c7" : "#0f766e", palette.background, palette.text, 4.5);
	const del = bad;

	const [txtR, txtG, txtB] = parseHex(palette.text);
	const [priR, priG, priB] = parseHex(primary);
	const [warnR, warnG, warnB] = parseHex(warn);
	const [addR, addG, addB] = parseHex(add);
	const [delR, delG, delB] = parseHex(del);
	const selectionBg = `rgb(${priR} ${priG} ${priB} / ${palette.isDark ? "24%" : "16%"})`;
	const warnSoft = `rgb(${warnR} ${warnG} ${warnB} / 12%)`;
	const diffAddBg = `rgb(${addR} ${addG} ${addB} / 12%)`;
	const diffDelBg = `rgb(${delR} ${delG} ${delB} / 12%)`;

	const codeComment = readableColor(faint, surface, palette.text, 3.0);
	const codeKeyword = readableColor(palette.accent ?? info, surface, palette.text, 4.5);
	const codeDefinition = readableColor(info, surface, palette.text, 4.5);
	const codeControl = readableColor(add, surface, palette.text, 4.5);
	const codeRegexp = readableColor(mixHex(add, info, 0.35), surface, palette.text, 4.5);
	const codeLiteral = readableColor(warn, surface, palette.text, 4.5);
	const codeNull = readableColor(del, surface, palette.text, 4.5);
	const codeCall = readableColor(mixHex(palette.text, info, 0.35), surface, palette.text, 4.5);
	const codeType = readableColor(plan, surface, palette.text, 4.5);
	const codeHeading = readableColor(primary, surface, palette.text, 4.5);

	return {
		"--bg": palette.background,
		"--surface": surface,
		"--raised": raised,
		"--sunk": sunk,
		"--side": sidebar,
		"--hover": accentHover,
		"--press": press,
		"--line": palette.rule,
		"--line-soft": lineSoft,
		"--text": palette.text,
		"--text-muted": palette.secondary,
		"--faint": faint,
		"--brand": primary,
		"--on-accent": primaryForeground,
		"--warn": warn,
		"--warn-soft": warnSoft,
		"--bad": bad,
		"--info": info,
		"--plan": plan,
		"--add": add,
		"--del": del,
		"--select": selectionBg,
		"--background": palette.background,
		"--foreground": palette.text,
		"--card": surface,
		"--card-foreground": palette.text,
		"--popover": surface,
		"--popover-foreground": palette.text,
		"--primary": primary,
		"--primary-foreground": primaryForeground,
		"--secondary": raised,
		"--secondary-foreground": palette.text,
		"--muted": sunk,
		"--muted-foreground": palette.secondary,
		"--accent": accentHover,
		"--accent-foreground": palette.text,
		"--destructive": bad,
		"--border": palette.rule,
		"--input": palette.rule,
		"--ring": faint,
		"--link": primary,
		"--chart-1": primary,
		"--chart-2": info,
		"--chart-3": plan,
		"--chart-4": warn,
		"--chart-5": bad,
		"--sidebar": sidebar,
		"--sidebar-foreground": sidebarForeground,
		"--sidebar-primary": primary,
		"--sidebar-primary-foreground": primaryForeground,
		"--sidebar-accent": sidebarAccent,
		"--sidebar-accent-foreground": palette.text,
		"--sidebar-border": `rgb(${txtR} ${txtG} ${txtB} / 8%)`,
		"--sidebar-ring": faint,
		"--inline-code": palette.inlineCode,
		"--marker": palette.marker,
		"--diff-add-bg": diffAddBg,
		"--diff-add-fg": add,
		"--diff-del-bg": diffDelBg,
		"--diff-del-fg": del,
		"--code-text": palette.text,
		"--code-comment": codeComment,
		"--code-meta": palette.secondary,
		"--code-keyword": codeKeyword,
		"--code-definition": codeDefinition,
		"--code-control": codeControl,
		"--code-modifier": codeControl,
		"--code-string": codeControl,
		"--code-regexp": codeRegexp,
		"--code-literal": codeLiteral,
		"--code-null": codeNull,
		"--code-name": palette.text,
		"--code-attribute": codeDefinition,
		"--code-call": codeCall,
		"--code-function": codeDefinition,
		"--code-type": codeType,
		"--code-namespace": codeType,
		"--code-tag": codeControl,
		"--code-heading": codeHeading,
		"--code-emphasis": palette.secondary,
		"--code-link": codeDefinition,
		"--code-inserted": add,
		"--code-deleted": del,
		"--code-punctuation": palette.secondary,
		"--code-operator": codeDefinition,
		"--selection-bg": selectionBg,
		"--avatar-eyes": palette.background,
	};
}
