import type {
  ActionsBlock,
  CardNode,
  CardSpec,
  ChecklistBlock,
  ItemRowBlock,
  KvListBlock,
  LinksBlock,
  MapBlock,
  ScheduleBlock,
  SnippetBlock,
  SourcesBlock,
  StatBlock,
  TimelineBlock,
} from "./types.ts"

// ---------------------------------------------------------------------------
// 9 Coarse Preset Card Builders — ALL compile into pure mid-granularity CardSpec JSON.
// Zero dedicated/hardcoded UI per preset; rendered exclusively via CardRenderer.
// ---------------------------------------------------------------------------

// 1. 推荐卡 (recommend)
export interface RecommendCardInput {
  id: string
  title: string
  subtitle?: string
  meta?: string
  layout?: "grid" | "carousel"
  columns?: 2 | 3
  field?: string
  instantSubmit?: boolean
  items: Omit<ItemRowBlock, "type" | "field" | "instantSubmit">[]
  note?: string
}

export function createRecommendCard(input: RecommendCardInput): CardSpec {
  const field = input.field ?? "selected_item"
  const itemBlocks: ItemRowBlock[] = input.items.map((item, idx) => ({
    type: "item_row",
    ...item,
    field,
    value: item.value ?? item.id ?? `opt-${idx + 1}`,
    instantSubmit: input.instantSubmit ?? true,
  }))

  const listNode: CardNode =
    input.layout === "carousel"
      ? { layout: "carousel", children: itemBlocks }
      : {
          layout: "grid",
          columns: input.columns ?? (itemBlocks.length === 2 ? 2 : 3),
          children: itemBlocks,
        }

  const children: CardNode[] = [
    {
      type: "heading",
      title: input.title,
      subtitle: input.subtitle,
      meta: input.meta,
    },
    listNode,
  ]

  if (input.note) {
    children.push({ type: "text", content: input.note, tone: "muted" })
  }

  return {
    id: input.id,
    title: input.title,
    preset: "recommend",
    body: { layout: "stack", children },
  }
}

// 2. 比较卡 (compare)
export interface CompareCardInput {
  id: string
  title: string
  subtitle?: string
  columns: string[]
  rows: string[][]
  conclusion?: string
  pickField?: string
  pickLabel?: string
  pickOptions?: { value: string; label: string }[]
  instantSubmit?: boolean
}

export function createCompareCard(input: CompareCardInput): CardSpec {
  const children: CardNode[] = [
    { type: "heading", title: input.title, subtitle: input.subtitle, meta: "参数对比" },
    { type: "table", columns: input.columns, rows: input.rows },
  ]

  if (input.conclusion) {
    children.push({ type: "callout", level: "info", text: input.conclusion })
  }

  if (input.pickOptions && input.pickOptions.length > 0) {
    children.push({
      type: "single_select",
      field: input.pickField ?? "choice",
      label: input.pickLabel ?? "直接选一款",
      variant: "segmented",
      options: input.pickOptions,
      instantSubmit: input.instantSubmit ?? true,
    })
  }

  return {
    id: input.id,
    title: input.title,
    preset: "compare",
    body: { layout: "stack", children },
  }
}

// 3. 问的卡 (ask) — 选项 / 开关 / 区间 / 日期等组合表单
export interface AskCardInput {
  id: string
  title: string
  subtitle?: string
  submitLabel?: string
  fields: CardNode[]
}

export function createAskCard(input: AskCardInput): CardSpec {
  return {
    id: input.id,
    title: input.title,
    preset: "ask",
    submitLabel: input.submitLabel ?? "确定",
    body: {
      layout: "stack",
      children: [
        { type: "heading", title: input.title, subtitle: input.subtitle },
        ...input.fields,
      ],
    },
  }
}

// 4. 确认卡 (confirm) — 订单「下单」/ 草稿「发送」等
export interface ConfirmCardInput {
  id: string
  title: string
  subtitle?: string
  meta?: string
  warning?: string
  details?: KvListBlock["items"]
  draft?: Omit<SnippetBlock, "type">
  field?: string
  primaryLabel: string
  primaryValue?: string
  secondaryLabel?: string
  secondaryValue?: string
}

export function createConfirmCard(input: ConfirmCardInput): CardSpec {
  const children: CardNode[] = [
    {
      type: "heading",
      title: input.title,
      subtitle: input.subtitle,
      meta: input.meta ?? "待你确认",
    },
  ]

  if (input.warning) {
    children.push({ type: "callout", level: "warning", text: input.warning })
  }
  if (input.details && input.details.length > 0) {
    children.push({ type: "kv_list", items: input.details })
  }
  if (input.draft) {
    children.push({ type: "snippet", copyable: true, ...input.draft })
  }

  const buttons: ActionsBlock["buttons"] = [
    {
      label: input.primaryLabel,
      value: input.primaryValue ?? "confirm",
      role: "primary",
    },
  ]
  if (input.secondaryLabel) {
    buttons.push({
      label: input.secondaryLabel,
      value: input.secondaryValue ?? "cancel",
      role: "secondary",
    })
  }

  children.push({
    type: "actions",
    field: input.field ?? "decision",
    buttons,
  })

  return {
    id: input.id,
    title: input.title,
    preset: "confirm",
    body: { layout: "stack", children },
  }
}

// 5. 日程卡 (schedule)
export interface ScheduleCardInput {
  id: string
  title: string
  subtitle?: string
  dateLabel: string
  items: ScheduleBlock["items"]
  note?: string
  actions?: ActionsBlock["buttons"]
}

export function createScheduleCard(input: ScheduleCardInput): CardSpec {
  const children: CardNode[] = [
    {
      type: "heading",
      title: input.title,
      subtitle: input.subtitle,
      meta: input.dateLabel,
    },
    {
      type: "schedule",
      dateLabel: input.dateLabel,
      items: input.items,
    },
  ]
  if (input.note) {
    children.push({ type: "callout", level: "info", text: input.note })
  }
  if (input.actions && input.actions.length > 0) {
    children.push({
      type: "actions",
      field: "schedule_action",
      buttons: input.actions,
    })
  }
  return {
    id: input.id,
    title: input.title,
    preset: "schedule",
    body: { layout: "stack", children },
  }
}

// 6. 清单卡 (checklist)
export interface ChecklistCardInput {
  id: string
  title: string
  subtitle?: string
  field?: string
  items: ChecklistBlock["items"]
  submitLabel?: string
}

export function createChecklistCard(input: ChecklistCardInput): CardSpec {
  const checkedCount = input.items.filter((i) => i.checked).length
  const pct = input.items.length > 0 ? Math.round((checkedCount / input.items.length) * 100) : 0

  return {
    id: input.id,
    title: input.title,
    preset: "checklist",
    submitLabel: input.submitLabel ?? "保存勾选",
    body: {
      layout: "stack",
      children: [
        {
          type: "heading",
          title: input.title,
          subtitle: input.subtitle,
          meta: `${checkedCount}/${input.items.length}`,
        },
        {
          type: "progress",
          label: "当前完成度",
          value: pct,
          detail: `已准备 ${checkedCount} / ${input.items.length} 项`,
        },
        {
          type: "checklist",
          field: input.field ?? "items",
          items: input.items,
        },
      ],
    },
  }
}

// 7. 地点卡 (place)
export interface PlaceCardInput {
  id: string
  title: string
  subtitle?: string
  badges?: string[]
  image?: { url: string; alt: string; caption?: string }
  map: Omit<MapBlock, "type">
  info: KvListBlock["items"]
  links?: LinksBlock["items"]
  actions?: ActionsBlock["buttons"]
}

export function createPlaceCard(input: PlaceCardInput): CardSpec {
  const children: CardNode[] = [
    { type: "heading", title: input.title, subtitle: input.subtitle, meta: input.map.distance },
  ]
  if (input.badges && input.badges.length > 0) {
    children.push({ type: "badges", items: input.badges })
  }
  if (input.image) {
    children.push({
      type: "image",
      url: input.image.url,
      alt: input.image.alt,
      caption: input.image.caption,
      aspect: "16:9",
    })
  }
  children.push({ type: "map", ...input.map })
  if (input.info.length > 0) {
    children.push({ type: "kv_list", items: input.info })
  }
  if (input.links && input.links.length > 0) {
    children.push({ type: "links", items: input.links })
  }
  if (input.actions && input.actions.length > 0) {
    children.push({
      type: "actions",
      field: "place_action",
      buttons: input.actions,
    })
  }
  return {
    id: input.id,
    title: input.title,
    preset: "place",
    body: { layout: "stack", children },
  }
}

// 8. 进度 / 任务结果卡 (progress)
export interface ProgressCardInput {
  id: string
  title: string
  subtitle?: string
  meta?: string
  percent: number
  progressDetail?: string
  stats?: StatBlock["items"]
  timeline?: TimelineBlock["items"]
  sources?: SourcesBlock["items"]
}

export function createProgressCard(input: ProgressCardInput): CardSpec {
  const children: CardNode[] = [
    {
      type: "heading",
      title: input.title,
      subtitle: input.subtitle,
      meta: input.meta ?? `${input.percent}%`,
    },
    {
      type: "progress",
      label: "整体进度",
      value: input.percent,
      detail: input.progressDetail,
    },
  ]
  if (input.stats && input.stats.length > 0) {
    children.push({ type: "stat", items: input.stats })
  }
  if (input.timeline && input.timeline.length > 0) {
    children.push({ type: "timeline", items: input.timeline })
  }
  if (input.sources && input.sources.length > 0) {
    children.push({ type: "sources", items: input.sources })
  }
  return {
    id: input.id,
    title: input.title,
    preset: "progress",
    body: { layout: "stack", children },
  }
}

// 9. 摘要卡 (summary)
export interface SummaryCardInput {
  id: string
  title: string
  subtitle?: string
  badges?: string[]
  summary: string
  highlights?: KvListBlock["items"]
  memo?: Omit<SnippetBlock, "type">
  sources?: SourcesBlock["items"]
}

export function createSummaryCard(input: SummaryCardInput): CardSpec {
  const children: CardNode[] = [
    { type: "heading", title: input.title, subtitle: input.subtitle, meta: "要点摘要" },
  ]
  if (input.badges && input.badges.length > 0) {
    children.push({ type: "badges", items: input.badges })
  }
  children.push({ type: "text", content: input.summary })
  if (input.highlights && input.highlights.length > 0) {
    children.push({ type: "kv_list", items: input.highlights })
  }
  if (input.memo) {
    children.push({ type: "snippet", copyable: true, ...input.memo })
  }
  if (input.sources && input.sources.length > 0) {
    children.push({ type: "sources", items: input.sources })
  }
  return {
    id: input.id,
    title: input.title,
    preset: "summary",
    body: { layout: "stack", children },
  }
}
