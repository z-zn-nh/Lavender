export interface AvatarEyeMetrics {
	eyeWidth: number;
	eyeHeight: number;
	eyeY: number;
	leftEyeX: number;
	rightEyeX: number;
	eyeRx: number;
	stuckStrokeWidth: number;
}

function parseRgbColor(color: string): [number, number, number] | null {
	const trimmed = color.trim();
	if (trimmed.startsWith("#")) {
		const hex = trimmed.slice(1);
		if (hex.length === 3 || hex.length === 4) {
			const r = Number.parseInt(hex[0] + hex[0], 16);
			const g = Number.parseInt(hex[1] + hex[1], 16);
			const b = Number.parseInt(hex[2] + hex[2], 16);
			if (Number.isFinite(r) && Number.isFinite(g) && Number.isFinite(b)) return [r, g, b];
		}
		if (hex.length === 6 || hex.length === 8) {
			const r = Number.parseInt(hex.slice(0, 2), 16);
			const g = Number.parseInt(hex.slice(2, 4), 16);
			const b = Number.parseInt(hex.slice(4, 6), 16);
			if (Number.isFinite(r) && Number.isFinite(g) && Number.isFinite(b)) return [r, g, b];
		}
		return null;
	}
	const rgbMatch = /^rgba?\(\s*(\d+(?:\.\d+)?)\s*[, ]\s*(\d+(?:\.\d+)?)\s*[, ]\s*(\d+(?:\.\d+)?)/i.exec(trimmed);
	if (rgbMatch) {
		return [
			Math.min(255, Math.max(0, Number(rgbMatch[1]))),
			Math.min(255, Math.max(0, Number(rgbMatch[2]))),
			Math.min(255, Math.max(0, Number(rgbMatch[3]))),
		];
	}
	return null;
}

export function relativeLuminance([r, g, b]: [number, number, number]): number {
	const toLinear = (c: number) => {
		const s = c / 255;
		return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
	};
	return 0.2126 * toLinear(r) + 0.7152 * toLinear(g) + 0.0722 * toLinear(b);
}

/** Picks dark or white eye fill with >= 3:1 WCAG contrast against the given background color. */
export function pickContrastEyeColor(color: string): "#09090b" | "#ffffff" {
	const rgb = parseRgbColor(color);
	if (!rgb) return "#09090b";
	const bgLum = relativeLuminance(rgb);
	const darkLum = relativeLuminance([9, 9, 11]);
	const contrastWithWhite = (1.0 + 0.05) / (bgLum + 0.05);
	const contrastWithDark = (bgLum + 0.05) / (darkLum + 0.05);
	return contrastWithDark >= contrastWithWhite ? "#09090b" : "#ffffff";
}

/** Computes avatar eye bar geometry; thickens bars on small avatars (size <= 18) so rendered width stays >= ~2px. */
export function avatarEyeMetrics(size: number): AvatarEyeMetrics {
	const isSmall = size <= 18;
	const eyeWidth = isSmall ? Math.min(18, Math.max(12.5, Math.ceil((2.2 / Math.max(12, size)) * 1000) / 10)) : 9;
	const eyeHeight = isSmall ? 24 : 22;
	const eyeY = isSmall ? 38 : 38.5;
	return {
		eyeWidth,
		eyeHeight,
		eyeY,
		leftEyeX: (isSmall ? 36.5 : 37.5) - eyeWidth / 2,
		rightEyeX: (isSmall ? 63.5 : 62.5) - eyeWidth / 2,
		eyeRx: eyeWidth / 2,
		stuckStrokeWidth: isSmall ? 8.5 : 6,
	};
}
