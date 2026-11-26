import dotSrcUrl from "@/assets/dot-src.jpg"

// Photo + vertical fade-to-obsidian background (#0b0b0c).
// Shows dot-src.jpg clearly across the top ~40% of the viewport, then dissolves into #0b0b0c by ~70%.

export function PhotoBackground({ visible }: { visible: boolean }) {
  if (!visible) return null

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 z-0 overflow-hidden bg-background"
    >
      {/* Top hero photo band sized to a standard desktop viewport (100vh, capped at 980px so 3:2 frames cleanly) */}
      <div className="relative h-[min(100vh,980px)] w-full overflow-hidden">
        <img
          src={dotSrcUrl}
          alt=""
          className="h-full w-full scale-[1.01] object-cover object-top"
          style={{ filter: "blur(1px) saturate(1.1)" }}
        />

        {/* Vertical fade into theme --background */}
        <div
          className="absolute inset-0"
          style={{
            background:
              "linear-gradient(to bottom, transparent 0%, color-mix(in srgb, var(--background) 35%, transparent) 30%, color-mix(in srgb, var(--background) 85%, transparent) 55%, var(--background) 70%)",
          }}
        />

        {/* Very subtle corner vignette (no central reading-column darkening) */}
        <div
          className="absolute inset-0"
          style={{
            background:
              "radial-gradient(ellipse 92% 88% at 50% 26%, transparent 56%, color-mix(in srgb, var(--background) 36%, transparent) 100%)",
          }}
        />
      </div>
    </div>
  )
}
