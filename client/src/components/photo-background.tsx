import dotSrcUrl from "@/assets/dot-src.jpg"

// Photo + vertical fade-to-obsidian background (#0b0b0c).
// Shows dot-src.jpg clearly across the top ~40% of the viewport, then dissolves into #0b0b0c by ~70%.

export function PhotoBackground({ visible }: { visible: boolean }) {
  if (!visible) return null

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 z-0 overflow-hidden bg-[#0b0b0c]"
    >
      {/* Top hero photo band sized to a standard desktop viewport (100vh, capped at 980px so 3:2 frames cleanly) */}
      <div className="relative h-[min(100vh,980px)] w-full overflow-hidden">
        <img
          src={dotSrcUrl}
          alt=""
          className="h-full w-full scale-[1.01] object-cover object-top"
          style={{ filter: "blur(1px) saturate(1.1)" }}
        />

        {/* Vertical fade into #0b0b0c */}
        <div
          className="absolute inset-0"
          style={{
            background:
              "linear-gradient(to bottom, transparent 0%, rgba(11,11,12,0.35) 30%, rgba(11,11,12,0.85) 55%, #0b0b0c 70%)",
          }}
        />

        {/* Very subtle corner vignette (no central reading-column darkening) */}
        <div
          className="absolute inset-0"
          style={{
            background:
              "radial-gradient(ellipse 92% 88% at 50% 26%, rgba(11,11,12,0) 56%, rgba(11,11,12,0.36) 100%)",
          }}
        />
      </div>
    </div>
  )
}
