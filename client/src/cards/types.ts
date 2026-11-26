// Lavender Card System — Type Definitions
// Two-tier granularity:
//   1. Mid-granularity blocks (31 types) + 3 semantic layouts (stack / grid / carousel)
//   2. Coarse preset cards (9 kinds) compiled into standard CardSpec JSON
// Zero style fields allowed anywhere in JSON; visual styling is owned strictly by the theme.

export type LayoutKind = "stack" | "grid" | "carousel"

export type CoarsePresetKind =
  | "recommend"
  | "compare"
  | "ask"
  | "confirm"
  | "schedule"
  | "checklist"
  | "place"
  | "progress"
  | "summary"

export type CardFieldValue =
  | string
  | number
  | boolean
  | string[]
  | [number, number]
  | { from: string; to?: string }
  | null

export type CardValues = Record<string, CardFieldValue>

export interface CardSubmission {
  card_id: string
  values: CardValues
  summary: string
}

// ---------------------------------------------------------------------------
// 31 Mid-Granularity Blocks
// ---------------------------------------------------------------------------

// --- Display Blocks (21) ---

export interface HeadingBlock {
  type: "heading"
  title: string
  subtitle?: string
  meta?: string
}

export interface TextBlock {
  type: "text"
  content: string
  tone?: "default" | "muted"
}

export interface BadgesBlock {
  type: "badges"
  items: string[]
}

export interface KvListBlock {
  type: "kv_list"
  items: { key: string; value: string }[]
}

export interface TableBlock {
  type: "table"
  columns: string[]
  rows: string[][]
  caption?: string
}

export interface StatBlock {
  type: "stat"
  items: {
    label: string
    value: string
    note?: string
  }[]
}

export interface ProgressBlock {
  type: "progress"
  label: string
  value: number // 0 - 100
  detail?: string
}

export interface ImageBlock {
  type: "image"
  url: string
  alt: string
  caption?: string
  aspect?: "16:9" | "4:3" | "1:1"
}

export interface GalleryBlock {
  type: "gallery"
  items: {
    url: string
    alt: string
    caption?: string
  }[]
}

export interface MapBlock {
  type: "map"
  name: string
  address: string
  distance?: string
  eta?: string
  coords?: { lat: number; lng: number }
}

export interface ItemRowBlock {
  type: "item_row"
  id?: string
  image?: { url: string; alt: string }
  title: string
  subtitle?: string
  price?: string
  meta?: string
  tag?: string
  // Optional: allow clicking the item card directly as a selection value
  field?: string
  value?: string
  instantSubmit?: boolean
}

export interface PersonRowBlock {
  type: "person_row"
  name: string
  role?: string
  note?: string
  avatar_url?: string
  initials?: string
  meta?: string
}

export interface TimelineBlock {
  type: "timeline"
  items: {
    time: string
    title: string
    detail?: string
    status?: "done" | "current" | "upcoming"
  }[]
}

export interface ScheduleBlock {
  type: "schedule"
  dateLabel?: string
  items: {
    start: string
    end?: string
    title: string
    location?: string
    note?: string
  }[]
}

export interface StepsBlock {
  type: "steps"
  items: {
    title: string
    detail?: string
    status?: "done" | "current" | "pending"
  }[]
}

export interface LinksBlock {
  type: "links"
  items: {
    label: string
    url: string
    note?: string
  }[]
}

export interface SourcesBlock {
  type: "sources"
  title?: string
  items: {
    label: string
    url: string
  }[]
}

export interface SectionTitleBlock {
  type: "section_title"
  title: string
  meta?: string
}

export interface CalloutBlock {
  type: "callout"
  level: "info" | "warning"
  title?: string
  text: string
}

export interface SnippetBlock {
  type: "snippet"
  title?: string
  language?: string
  content: string
  copyable?: boolean
}

export interface DiagramBlock {
  type: "diagram"
  format: "mermaid" | "svg"
  title?: string
  source: string
  summary?: string
}

// --- Interactive Blocks (10) ---

export interface ChecklistBlock {
  type: "checklist"
  field: string
  label?: string
  items: {
    id: string
    label: string
    detail?: string
    checked?: boolean
  }[]
}

export interface SingleSelectBlock {
  type: "single_select"
  field: string
  label?: string
  description?: string
  variant?: "segmented" | "radio"
  options: {
    value: string
    label: string
    detail?: string
  }[]
  defaultValue?: string
  instantSubmit?: boolean
}

export interface MultiSelectBlock {
  type: "multi_select"
  field: string
  label?: string
  description?: string
  options: {
    value: string
    label: string
  }[]
  defaultValues?: string[]
  maxSelect?: number
}

export interface ToggleBlock {
  type: "toggle"
  field: string
  label: string
  description?: string
  onLabel?: string
  offLabel?: string
  defaultValue?: boolean
}

export interface RangeSliderBlock {
  type: "range_slider"
  field: string
  label: string
  description?: string
  min: number
  max: number
  step?: number
  prefix?: string
  suffix?: string
  defaultValue: [number, number]
}

export interface StepperBlock {
  type: "stepper"
  field: string
  label: string
  description?: string
  min: number
  max: number
  step?: number
  unit?: string
  defaultValue: number
}

export interface DatePickerBlock {
  type: "date_picker"
  field: string
  label: string
  description?: string
  mode: "single" | "range"
  defaultValue?: { from: string; to?: string } // YYYY-MM-DD
}

export interface TextInputBlock {
  type: "text_input"
  field: string
  label: string
  description?: string
  placeholder?: string
  defaultValue?: string
  maxLength?: number
}

export interface RatingBlock {
  type: "rating"
  field: string
  label?: string
  description?: string
  max?: number // 3 - 5, default 5
  defaultValue?: number
  instantSubmit?: boolean
}

export interface ActionsBlock {
  type: "actions"
  field: string
  buttons: {
    label: string
    value: string
    role?: "primary" | "secondary"
  }[]
}

export type DisplayBlock =
  | HeadingBlock
  | TextBlock
  | BadgesBlock
  | KvListBlock
  | TableBlock
  | StatBlock
  | ProgressBlock
  | ImageBlock
  | GalleryBlock
  | MapBlock
  | ItemRowBlock
  | PersonRowBlock
  | TimelineBlock
  | ScheduleBlock
  | StepsBlock
  | LinksBlock
  | SourcesBlock
  | SectionTitleBlock
  | CalloutBlock
  | SnippetBlock
  | DiagramBlock

export type InteractiveBlock =
  | ChecklistBlock
  | SingleSelectBlock
  | MultiSelectBlock
  | ToggleBlock
  | RangeSliderBlock
  | StepperBlock
  | DatePickerBlock
  | TextInputBlock
  | RatingBlock
  | ActionsBlock

export type BlockNode = DisplayBlock | InteractiveBlock

// ---------------------------------------------------------------------------
// 3 Semantic Layouts
// ---------------------------------------------------------------------------

export interface StackLayout {
  layout: "stack"
  children: CardNode[]
}

export interface GridLayout {
  layout: "grid"
  columns: 2 | 3
  children: CardNode[]
}

export interface CarouselLayout {
  layout: "carousel"
  children: CardNode[]
}

export type LayoutNode = StackLayout | GridLayout | CarouselLayout

export type CardNode = LayoutNode | BlockNode

// ---------------------------------------------------------------------------
// Card Spec & Templates
// ---------------------------------------------------------------------------

export interface CardSpec {
  id: string
  title?: string
  preset?: CoarsePresetKind
  templateId?: string
  /** Structural signature used to detect repeated custom card patterns (3x -> propose save) */
  compositionSignature?: string
  /** Whether the user can save this custom card as a reusable slot template */
  saveable?: boolean
  /** Optional footer submit button label when card contains non-instant interactive blocks */
  submitLabel?: string
  /** Optional summary template override, e.g. "柔和，¥400–1400" (if omitted, auto-generated) */
  body: CardNode
}

export interface CardTemplate {
  id: string
  name: string
  description: string
  slots: string[]
  useCount: number
  specTemplate: CardSpec
}

export interface ValidationResult {
  ok: boolean
  spec: CardSpec
  errors: string[]
  degraded: boolean
}

export const DISPLAY_BLOCK_TYPES = [
  "heading",
  "text",
  "badges",
  "kv_list",
  "table",
  "stat",
  "progress",
  "image",
  "gallery",
  "map",
  "item_row",
  "person_row",
  "timeline",
  "schedule",
  "steps",
  "links",
  "sources",
  "section_title",
  "callout",
  "snippet",
  "diagram",
] as const

export const INTERACTIVE_BLOCK_TYPES = [
  "checklist",
  "single_select",
  "multi_select",
  "toggle",
  "range_slider",
  "stepper",
  "date_picker",
  "text_input",
  "rating",
  "actions",
] as const

export const ALL_BLOCK_TYPES = [
  ...DISPLAY_BLOCK_TYPES,
  ...INTERACTIVE_BLOCK_TYPES,
] as const

export type BlockType = (typeof ALL_BLOCK_TYPES)[number]
