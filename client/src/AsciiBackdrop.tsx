import { useEffect, useRef } from "react";
import type { ThemeMode } from "./workspaceModel";

const ASCII_RAMP = " .·:-=+*#%@";
const CELL_W = 8;
const CELL_H = 13;

/**
 * Renders the user's horizon image onto a DPR-aware ASCII character canvas,
 * sampling each grid cell with native cover-fit geometry and adapting contrast
 * cleanly between dark and light themes.
 */
export default function AsciiBackdrop({ src, theme }: { src: string; theme: ThemeMode }) {
	const wrapRef = useRef<HTMLDivElement>(null);
	const canvasRef = useRef<HTMLCanvasElement>(null);

	useEffect(() => {
		const wrap = wrapRef.current;
		const canvas = canvasRef.current;
		if (!wrap || !canvas) return;

		let disposed = false;
		let raf = 0;
		const img = new Image();
		img.decoding = "async";

		const draw = () => {
			if (disposed || !img.complete || img.naturalWidth === 0) return;
			const rect = wrap.getBoundingClientRect();
			const width = Math.max(1, Math.floor(rect.width));
			const height = Math.max(1, Math.floor(rect.height));
			const cols = Math.max(12, Math.floor(width / CELL_W));
			const rows = Math.max(8, Math.floor(height / CELL_H));

			// Sample the image into an offscreen cols x rows grid using cover-fit math.
			const off = document.createElement("canvas");
			off.width = cols;
			off.height = rows;
			const offCtx = off.getContext("2d", { willReadFrequently: true });
			if (!offCtx) return;

			const scale = Math.max(cols / img.naturalWidth, rows / img.naturalHeight);
			const dw = img.naturalWidth * scale;
			const dh = img.naturalHeight * scale;
			const dx = (cols - dw) * 0.5;
			// Anchor slightly downward (0.68) so moons and ground horizon stay visible.
			const dy = (rows - dh) * 0.68;
			offCtx.drawImage(img, dx, dy, dw, dh);
			const pixels = offCtx.getImageData(0, 0, cols, rows).data;

			const dpr = Math.min(2, window.devicePixelRatio || 1);
			canvas.width = Math.floor(width * dpr);
			canvas.height = Math.floor(height * dpr);
			const ctx = canvas.getContext("2d");
			if (!ctx) return;

			ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
			const isLight = theme === "light";
			ctx.fillStyle = isLight ? "#f4f4fa" : "#08090d";
			ctx.fillRect(0, 0, width, height);

			ctx.font = `600 ${CELL_H - 2}px "Cascadia Mono", "JetBrains Mono", Consolas, ui-monospace, monospace`;
			ctx.textBaseline = "top";
			ctx.textAlign = "left";

			const offsetX = Math.floor((width - cols * CELL_W) / 2);
			const offsetY = Math.floor((height - rows * CELL_H) / 2);

			for (let row = 0; row < rows; row += 1) {
				const py = offsetY + row * CELL_H;
				for (let col = 0; col < cols; col += 1) {
					const idx = (row * cols + col) * 4;
					const r = pixels[idx];
					const g = pixels[idx + 1];
					const b = pixels[idx + 2];
					const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;

					if (isLight) {
						// Map silhouette and sky gradient onto crisp ink tones for light paper.
						const inkLevel = 1 - lum * 0.72;
						const charIdx = Math.min(
							ASCII_RAMP.length - 1,
							Math.max(1, Math.round(inkLevel * (ASCII_RAMP.length - 1))),
						);
						const ir = Math.round(r * 0.52);
						const ig = Math.round(g * 0.52);
						const ib = Math.round(b * 0.58);
						const alpha = (0.18 + inkLevel * 0.36).toFixed(3);
						ctx.fillStyle = `rgba(${ir}, ${ig}, ${ib}, ${alpha})`;
						ctx.fillText(ASCII_RAMP[charIdx], offsetX + col * CELL_W, py);
					} else {
						// Keep dark ruins subtly sketched while stars, moons and sunset glow.
						const lifted = Math.max(0.14, lum);
						const charIdx = Math.min(
							ASCII_RAMP.length - 1,
							Math.max(1, Math.round(lifted * (ASCII_RAMP.length - 1))),
						);
						const rr = Math.min(255, Math.round(r * 1.08 + 18));
						const gg = Math.min(255, Math.round(g * 1.06 + 18));
						const bb = Math.min(255, Math.round(b * 1.12 + 28));
						const alpha = (0.26 + lum * 0.62).toFixed(3);
						ctx.fillStyle = `rgba(${rr}, ${gg}, ${bb}, ${alpha})`;
						ctx.fillText(ASCII_RAMP[charIdx], offsetX + col * CELL_W, py);
					}
				}
			}
		};

		const scheduleDraw = () => {
			if (raf) cancelAnimationFrame(raf);
			raf = requestAnimationFrame(draw);
		};

		img.onload = scheduleDraw;
		img.src = src;
		const observer = new ResizeObserver(scheduleDraw);
		observer.observe(wrap);

		return () => {
			disposed = true;
			if (raf) cancelAnimationFrame(raf);
			observer.disconnect();
		};
	}, [src, theme]);

	return <div ref={wrapRef} aria-hidden="true" className="chat-backdrop pointer-events-none absolute inset-0 -z-10 overflow-hidden select-none">
		<canvas ref={canvasRef} className="block h-full w-full" />
	</div>;
}
