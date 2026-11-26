import type {
  BlockNode,
  CardNode,
  CardSpec,
  CardSubmission,
  CardValues,
  InteractiveBlock,
  ItemRowBlock,
} from "./types.ts"

function walkBlocks(node: CardNode, visit: (block: BlockNode) => void) {
  if ("layout" in node) {
    for (const child of node.children) walkBlocks(child, visit)
  } else {
    visit(node)
  }
}

export function collectBlocks(spec: CardSpec): BlockNode[] {
  const list: BlockNode[] = []
  walkBlocks(spec.body, (b) => list.push(b))
  return list
}

export function isInteractiveBlock(block: BlockNode): block is InteractiveBlock {
  return (
    block.type === "checklist" ||
    block.type === "single_select" ||
    block.type === "multi_select" ||
    block.type === "toggle" ||
    block.type === "range_slider" ||
    block.type === "stepper" ||
    block.type === "date_picker" ||
    block.type === "text_input" ||
    block.type === "rating" ||
    block.type === "actions"
  )
}

export function isSelectableItemRow(block: BlockNode): block is ItemRowBlock & {
  field: string
  value: string
} {
  return block.type === "item_row" && Boolean(block.field && block.value)
}

export function extractInitialValues(spec: CardSpec): CardValues {
  const values: CardValues = {}
  for (const block of collectBlocks(spec)) {
    switch (block.type) {
      case "checklist":
        values[block.field] = block.items.filter((i) => i.checked).map((i) => i.id)
        break
      case "single_select":
        values[block.field] = block.defaultValue ?? null
        break
      case "multi_select":
        values[block.field] = block.defaultValues ?? []
        break
      case "toggle":
        values[block.field] = block.defaultValue ?? false
        break
      case "range_slider":
        values[block.field] = [...block.defaultValue] as [number, number]
        break
      case "stepper":
        values[block.field] = block.defaultValue
        break
      case "date_picker":
        values[block.field] = block.defaultValue ?? null
        break
      case "text_input":
        values[block.field] = block.defaultValue ?? ""
        break
      case "rating":
        values[block.field] = block.defaultValue ?? null
        break
      case "actions":
        if (!(block.field in values)) values[block.field] = null
        break
      case "item_row":
        if (block.field && !(block.field in values)) {
          values[block.field] = null
        }
        break
    }
  }
  return values
}

export function hasAnyInteractive(spec: CardSpec): boolean {
  return collectBlocks(spec).some(
    (b) => isInteractiveBlock(b) || isSelectableItemRow(b)
  )
}

export function needsFooterSubmit(spec: CardSpec): boolean {
  const blocks = collectBlocks(spec)
  const hasActions = blocks.some((b) => b.type === "actions")
  if (hasActions) return false

  let hasDeferredInteractive = false
  for (const b of blocks) {
    if (b.type === "single_select" && !b.instantSubmit) hasDeferredInteractive = true
    else if (b.type === "rating" && !b.instantSubmit) hasDeferredInteractive = true
    else if (isSelectableItemRow(b) && !b.instantSubmit) hasDeferredInteractive = true
    else if (
      b.type === "checklist" ||
      b.type === "multi_select" ||
      b.type === "toggle" ||
      b.type === "range_slider" ||
      b.type === "stepper" ||
      b.type === "date_picker" ||
      b.type === "text_input"
    ) {
      hasDeferredInteractive = true
    }
  }
  return hasDeferredInteractive
}

function formatIsoShort(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
  if (!m) return iso
  return `${Number(m[2])}/${Number(m[3])}`
}

export function buildCardSubmission(
  spec: CardSpec,
  values: CardValues,
  triggerField?: string
): CardSubmission {
  const blocks = collectBlocks(spec)
  const parts: string[] = []
  const seenFields = new Set<string>()

  // If triggered by an action button, prioritize its label unless other fields also have input
  if (triggerField) {
    const actionBlock = blocks.find(
      (b) => b.type === "actions" && b.field === triggerField
    )
    if (actionBlock && actionBlock.type === "actions") {
      const val = values[triggerField]
      const btn = actionBlock.buttons.find((item) => item.value === val)
      if (btn) {
        parts.push(btn.label)
        seenFields.add(triggerField)
      }
    }
  }

  for (const block of blocks) {
    if (isSelectableItemRow(block) && !seenFields.has(block.field)) {
      const val = values[block.field]
      if (typeof val === "string" && val) {
        const matched = blocks.find(
          (b) =>
            isSelectableItemRow(b) &&
            b.field === block.field &&
            b.value === val
        )
        if (matched && matched.type === "item_row") {
          parts.push(matched.price ? `选「${matched.title}」（${matched.price}）` : `选「${matched.title}」`)
          seenFields.add(block.field)
        }
      }
      continue
    }

    if (!isInteractiveBlock(block)) continue
    if (seenFields.has(block.field)) continue
    seenFields.add(block.field)

    const val = values[block.field]

    switch (block.type) {
      case "single_select": {
        if (typeof val === "string" && val) {
          const opt = block.options.find((o) => o.value === val)
          parts.push(opt ? opt.label : val)
        }
        break
      }
      case "multi_select": {
        if (Array.isArray(val) && val.length > 0) {
          const labels = val.map((v) => {
            const matched = block.options.find((o) => o.value === v)?.label
            if (matched) return matched
            return typeof v === "string" ? v : ""
          }).filter(Boolean)
          if (labels.length > 0) parts.push(labels.join("、"))
        }
        break
      }
      case "toggle": {
        if (val === true) {
          parts.push(block.onLabel ?? block.label)
        }
        break
      }
      case "range_slider": {
        if (Array.isArray(val) && val.length === 2) {
          const pre = block.prefix ?? ""
          const suf = block.suffix ?? ""
          parts.push(`${pre}${val[0]}–${val[1]}${suf}`)
        }
        break
      }
      case "stepper": {
        if (typeof val === "number") {
          parts.push(`${val}${block.unit ?? ""}`)
        }
        break
      }
      case "date_picker": {
        if (val && typeof val === "object" && "from" in val && val.from) {
          parts.push(
            val.to && val.to !== val.from
              ? `${formatIsoShort(val.from)}–${formatIsoShort(val.to)}`
              : formatIsoShort(val.from)
          )
        }
        break
      }
      case "text_input": {
        if (typeof val === "string" && val.trim()) {
          parts.push(val.trim())
        }
        break
      }
      case "rating": {
        if (typeof val === "number" && val > 0) {
          parts.push(`${val}/${block.max ?? 5} 星`)
        }
        break
      }
      case "checklist": {
        if (Array.isArray(val)) {
          const total = block.items.length
          const checkedLabels = block.items
            .filter((it) => (val as string[]).includes(it.id))
            .map((it) => it.label)
          if (checkedLabels.length === 0) {
            parts.push(`未勾选（0/${total}）`)
          } else if (checkedLabels.length <= 3) {
            parts.push(`已勾 ${checkedLabels.length}/${total}：${checkedLabels.join("、")}`)
          } else {
            parts.push(
              `已勾 ${checkedLabels.length}/${total}：${checkedLabels.slice(0, 2).join("、")}等`
            )
          }
        }
        break
      }
      case "actions": {
        if (typeof val === "string" && val) {
          const btn = block.buttons.find((b) => b.value === val)
          if (btn) parts.push(btn.label)
        }
        break
      }
    }
  }

  const summary = parts.length > 0 ? parts.join("，") : "已确认"

  return {
    card_id: spec.id,
    values,
    summary,
  }
}

export function getCardQuoteLabel(spec: CardSpec): string {
  if (spec.title) return spec.title
  const heading = collectBlocks(spec).find((b) => b.type === "heading")
  if (heading && heading.type === "heading") return heading.title
  return "卡片"
}
