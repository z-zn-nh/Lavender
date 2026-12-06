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

function deriveUserBubble(palette: LotionPalette, surfaceCard: string): string {
	if (palette.accent) {
		const weights = palette.isDark ? [0.2, 0.14, 0.09] : [0.12, 0.08, 0.05];
		for (const weight of weights) {
			const candidate = mixHex(palette.background, palette.accent, weight);
			if (
				contrastRatio(palette.text, candidate) >= 4.5 &&
				candidate.toLowerCase() !== surfaceCard.toLowerCase()
			) {
				return candidate;
			}
		}
	}
	const fallback = mixHex(palette.background, palette.text, palette.isDark ? 0.11 : 0.07);
	if (fallback.toLowerCase() === surfaceCard.toLowerCase()) {
		return mixHex(palette.background, palette.text, palette.isDark ? 0.15 : 0.1);
	}
	return fallback;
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
	"--border",
	"--input",
	"--ring",
	"--link",
	"--sidebar",
	"--sidebar-foreground",
	"--sidebar-accent",
	"--sidebar-accent-foreground",
	"--sidebar-hover",
	"--sidebar-muted",
	"--sidebar-icon",
	"--sidebar-border",
	"--sidebar-ring",
	"--bubble-agent",
	"--bubble-user",
	"--inline-code",
	"--marker",
	"--composer-bg",
	"--composer-border",
	"--composer-focus-border",
	"--veil-solid",
	"--veil-transparent",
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
	const sidebarForeground = mixHex(sidebar, palette.text, palette.isDark ? 0.58 : 0.66);
	const sidebarMuted = mixHex(sidebar, palette.text, palette.isDark ? 0.44 : 0.48);
	const sidebarIcon = mixHex(sidebar, palette.text, palette.isDark ? 0.48 : 0.52);
	const sidebarHover = mixHex(sidebar, palette.text, palette.isDark ? 0.045 : 0.035);
	const sidebarAccent = mixHex(sidebar, palette.text, palette.isDark ? 0.085 : 0.07);
	const bubbleUser = deriveUserBubble(palette, surface);

	const [bgR, bgG, bgB] = parseHex(palette.background);
	const [txtR, txtG, txtB] = parseHex(palette.text);
	const [priR, priG, priB] = parseHex(primary);
	const selectionBg = `rgb(${priR} ${priG} ${priB} / ${palette.isDark ? "24%" : "16%"})`;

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
		"--border": palette.rule,
		"--input": palette.rule,
		"--ring": faint,
		"--link": primary,
		"--sidebar": sidebar,
		"--sidebar-foreground": sidebarForeground,
		"--sidebar-accent": sidebarAccent,
		"--sidebar-accent-foreground": palette.text,
		"--sidebar-hover": sidebarHover,
		"--sidebar-muted": sidebarMuted,
		"--sidebar-icon": sidebarIcon,
		"--sidebar-border": `rgb(${txtR} ${txtG} ${txtB} / 8%)`,
		"--sidebar-ring": faint,
		"--bubble-agent": surface,
		"--bubble-user": bubbleUser,
		"--inline-code": palette.inlineCode,
		"--marker": palette.marker,
		"--composer-bg": surface,
		"--composer-border": palette.rule,
		"--composer-focus-border": faint,
		"--veil-solid": palette.background,
		"--veil-transparent": `rgb(${bgR} ${bgG} ${bgB} / 0%)`,
		"--selection-bg": selectionBg,
		"--avatar-eyes": palette.background,
	};
}
