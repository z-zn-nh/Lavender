import type { CardNode, CardSpec, CardTemplate } from "./types.ts"

// Template mechanism:
// 1. Mid-granularity cards composed by R can be saved as slot-based templates (`{{slot_name}}`).
// 2. Two save triggers:
//    a) Explicit: user clicks "以后用这个样式" on a custom-composed card.
//    b) Automatic proposal: when R composes the same structural signature 3 times, R asks once.
// 3. Context budget: R's system prompt only carries a single-line template index (id + name + slots).

export const TEMPLATE_PROPOSE_THRESHOLD = 3


function interpolateValue(value: unknown, slots: Record<string, string>): unknown {
  if (typeof value === "string") {
    return value.replace(/\{\{(\w+)\}\}/g, (_, key: string) =>
      key in slots ? slots[key] : `{{${key}}}`
    )
  }
  if (Array.isArray(value)) {
    return value.map((v) => interpolateValue(v, slots))
  }
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = interpolateValue(v, slots)
    }
    return out
  }
  return value
}

export function instantiateTemplate(
  template: CardTemplate,
  cardId: string,
  slots: Record<string, string>
): CardSpec {
  return interpolateValue(template.specTemplate, {
    card_id: cardId,
    ...slots,
  }) as CardSpec
}

/** Single-line compact index injected into R's context so R knows available templates at minimal token cost. */
export function formatTemplateIndexForContext(templates: CardTemplate[]): string {
  if (templates.length === 0) return "templates: (none)"
  return (
    "templates: " +
    templates
      .map((t) => `${t.id}[${t.name}](${t.slots.join(",")})`)
      .join(" | ")
  )
}

export function computeCompositionSignature(node: CardNode): string {
  if ("layout" in node) {
    const inner = node.children.map(computeCompositionSignature).join("+")
    return node.layout === "stack" ? inner : `${node.layout}(${inner})`
  }
  return node.type
}

export function extractTemplateFromCard(spec: CardSpec): CardTemplate {
  const sig = spec.compositionSignature ?? computeCompositionSignature(spec.body)
  const slug = spec.id.replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 20) || "custom"
  const title = spec.title ?? "自定义卡片"
  return {
    id: `tpl-${slug}`,
    name: title.slice(0, 14),
    description: `结构：${sig}`,
    slots: ["title", "subtitle", "primary_value"],
    useCount: 1,
    specTemplate: {
      ...spec,
      id: "{{card_id}}",
      templateId: `tpl-${slug}`,
      compositionSignature: sig,
      saveable: false,
    },
  }
}

export function shouldProposeSavingTemplate(
  signature: string,
  signatureCounts: Record<string, number>,
  existingTemplates: CardTemplate[]
): boolean {
  const alreadySaved = existingTemplates.some(
    (t) => t.specTemplate.compositionSignature === signature
  )
  if (alreadySaved) return false
  return (signatureCounts[signature] ?? 0) >= TEMPLATE_PROPOSE_THRESHOLD
}
