import {
  ALL_BLOCK_TYPES,
  type BlockType,
  type CardNode,
  type CardSpec,
  type ValidationResult,
} from "./types.ts"

export const CARD_LIMITS = {
  MAX_DEPTH: 3,
  MAX_BLOCKS: 24,
  MAX_TITLE_LENGTH: 120,
  MAX_TEXT_LENGTH: 800,
  MAX_SNIPPET_LENGTH: 2000,
  MAX_LIST_ITEMS: 12,
  MAX_TABLE_ROWS: 8,
  MAX_TABLE_COLS: 5,
} as const

export const FORBIDDEN_STYLE_KEYS = new Set([
  "style",
  "styles",
  "className",
  "class",
  "css",
  "sx",
  "color",
  "textColor",
  "bg",
  "bgColor",
  "background",
  "backgroundColor",
  "font",
  "fontSize",
  "fontWeight",
  "fontFamily",
  "lineHeight",
  "letterSpacing",
  "padding",
  "margin",
  "gap",
  "spacing",
  "border",
  "borderColor",
  "borderWidth",
  "borderRadius",
  "radius",
  "rounded",
  "width",
  "height",
  "maxWidth",
  "minWidth",
  "shadow",
  "boxShadow",
  "opacity",
  "theme",
  "accentColor",
])

const BLOCK_TYPE_SET = new Set<string>(ALL_BLOCK_TYPES)
const LAYOUT_SET = new Set<string>(["stack", "grid", "carousel"])
const PRESET_SET = new Set<string>([
  "recommend",
  "compare",
  "ask",
  "confirm",
  "schedule",
  "checklist",
  "place",
  "progress",
  "summary",
])

const CARD_SPEC_ALLOWED_KEYS = new Set([
  "id",
  "title",
  "preset",
  "templateId",
  "compositionSignature",
  "saveable",
  "submitLabel",
  "body",
])

const BLOCK_ALLOWED_KEYS: Record<BlockType, Set<string>> = {
  heading: new Set(["type", "title", "subtitle", "meta"]),
  text: new Set(["type", "content", "tone"]),
  badges: new Set(["type", "items"]),
  kv_list: new Set(["type", "items"]),
  table: new Set(["type", "columns", "rows", "caption"]),
  stat: new Set(["type", "items"]),
  progress: new Set(["type", "label", "value", "detail"]),
  image: new Set(["type", "url", "alt", "caption", "aspect"]),
  gallery: new Set(["type", "items"]),
  map: new Set(["type", "name", "address", "distance", "eta", "coords"]),
  item_row: new Set([
    "type",
    "id",
    "image",
    "title",
    "subtitle",
    "price",
    "meta",
    "tag",
    "field",
    "value",
    "instantSubmit",
  ]),
  person_row: new Set([
    "type",
    "name",
    "role",
    "note",
    "avatar_url",
    "initials",
    "meta",
  ]),
  timeline: new Set(["type", "items"]),
  schedule: new Set(["type", "dateLabel", "items"]),
  steps: new Set(["type", "items"]),
  links: new Set(["type", "items"]),
  sources: new Set(["type", "title", "items"]),
  section_title: new Set(["type", "title", "meta"]),
  callout: new Set(["type", "level", "title", "text"]),
  snippet: new Set(["type", "title", "language", "content", "copyable"]),
  diagram: new Set(["type", "format", "title", "source", "summary"]),
  checklist: new Set(["type", "field", "label", "items"]),
  single_select: new Set([
    "type",
    "field",
    "label",
    "description",
    "variant",
    "options",
    "defaultValue",
    "instantSubmit",
  ]),
  multi_select: new Set([
    "type",
    "field",
    "label",
    "description",
    "options",
    "defaultValues",
    "maxSelect",
  ]),
  toggle: new Set([
    "type",
    "field",
    "label",
    "description",
    "onLabel",
    "offLabel",
    "defaultValue",
  ]),
  range_slider: new Set([
    "type",
    "field",
    "label",
    "description",
    "min",
    "max",
    "step",
    "prefix",
    "suffix",
    "defaultValue",
  ]),
  stepper: new Set([
    "type",
    "field",
    "label",
    "description",
    "min",
    "max",
    "step",
    "unit",
    "defaultValue",
  ]),
  date_picker: new Set([
    "type",
    "field",
    "label",
    "description",
    "mode",
    "defaultValue",
  ]),
  text_input: new Set([
    "type",
    "field",
    "label",
    "description",
    "placeholder",
    "defaultValue",
    "maxLength",
  ]),
  rating: new Set([
    "type",
    "field",
    "label",
    "description",
    "max",
    "defaultValue",
    "instantSubmit",
  ]),
  actions: new Set(["type", "field", "buttons"]),
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v)
}

function isSafeUrl(url: string): boolean {
  const trimmed = url.trim()
  return (
    trimmed.startsWith("https://") ||
    trimmed.startsWith("http://") ||
    trimmed.startsWith("/") ||
    trimmed.startsWith("data:image/")
  )
}

function checkForbiddenAndUnknownKeys(
  obj: Record<string, unknown>,
  allowed: Set<string>,
  path: string,
  errors: string[]
) {
  for (const key of Object.keys(obj)) {
    if (FORBIDDEN_STYLE_KEYS.has(key)) {
      errors.push(`${path}: 不允许出现样式字段 "${key}"`)
    } else if (!allowed.has(key)) {
      errors.push(`${path}: 未知字段 "${key}"`)
    }
  }
}

function checkString(
  val: unknown,
  path: string,
  maxLen: number,
  errors: string[],
  required = true
) {
  if (val === undefined) {
    if (required) errors.push(`${path}: 缺少必填文本`)
    return
  }
  if (typeof val !== "string") {
    errors.push(`${path}: 必须为字符串`)
    return
  }
  if (required && val.trim().length === 0) {
    errors.push(`${path}: 不能为空字符串`)
    return
  }
  if (val.length > maxLen) {
    errors.push(`${path}: 超出长度上限（${val.length} > ${maxLen}）`)
  }
}

function checkStyleKeysDeep(
  value: unknown,
  path: string,
  errors: string[],
  depth = 0
) {
  if (depth > 6 || !value || typeof value !== "object") return
  if (Array.isArray(value)) {
    value.forEach((item, i) =>
      checkStyleKeysDeep(item, `${path}[${i}]`, errors, depth + 1)
    )
    return
  }
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    if (FORBIDDEN_STYLE_KEYS.has(k)) {
      errors.push(`${path}.${k}: 嵌套项不允许出现样式字段 "${k}"`)
    } else {
      checkStyleKeysDeep(v, `${path}.${k}`, errors, depth + 1)
    }
  }
}

function validateBlock(
  node: Record<string, unknown>,
  path: string,
  errors: string[]
) {
  const rawType = node.type
  if (typeof rawType !== "string" || !BLOCK_TYPE_SET.has(rawType)) {
    errors.push(`${path}: 未知部件类型 "${String(rawType)}"`)
    return
  }
  const type = rawType as BlockType
  checkForbiddenAndUnknownKeys(node, BLOCK_ALLOWED_KEYS[type], path, errors)
  checkStyleKeysDeep(node, path, errors)

  switch (type) {
    case "heading":
      checkString(node.title, `${path}.title`, CARD_LIMITS.MAX_TITLE_LENGTH, errors)
      checkString(node.subtitle, `${path}.subtitle`, CARD_LIMITS.MAX_TEXT_LENGTH, errors, false)
      checkString(node.meta, `${path}.meta`, 60, errors, false)
      break
    case "text":
      checkString(node.content, `${path}.content`, CARD_LIMITS.MAX_TEXT_LENGTH, errors)
      if (node.tone !== undefined && node.tone !== "default" && node.tone !== "muted") {
        errors.push(`${path}.tone: 仅支持 default | muted`)
      }
      break
    case "badges":
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 需要非空标签数组`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过数量上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        node.items.forEach((it, i) => checkString(it, `${path}.items[${i}]`, 48, errors))
      }
      break
    case "kv_list":
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 需要非空键值数组`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过数量上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkString(it.key, `${path}.items[${i}].key`, 60, errors)
          checkString(it.value, `${path}.items[${i}].value`, 240, errors)
        })
      }
      break
    case "table":
      if (!Array.isArray(node.columns) || node.columns.length === 0) {
        errors.push(`${path}.columns: 需要列头数组`)
      } else if (node.columns.length > CARD_LIMITS.MAX_TABLE_COLS) {
        errors.push(`${path}.columns: 列数超过上限 ${CARD_LIMITS.MAX_TABLE_COLS}`)
      }
      if (!Array.isArray(node.rows) || node.rows.length === 0) {
        errors.push(`${path}.rows: 需要数据行数组`)
      } else if (node.rows.length > CARD_LIMITS.MAX_TABLE_ROWS) {
        errors.push(`${path}.rows: 行数超过上限 ${CARD_LIMITS.MAX_TABLE_ROWS}`)
      } else {
        node.rows.forEach((row, r) => {
          if (!Array.isArray(row)) {
            errors.push(`${path}.rows[${r}]: 必须为字符串数组`)
          } else {
            row.forEach((cell, c) =>
              checkString(cell, `${path}.rows[${r}][${c}]`, 120, errors, false)
            )
          }
        })
      }
      checkString(node.caption, `${path}.caption`, 160, errors, false)
      break
    case "stat":
      if (!Array.isArray(node.items) || node.items.length === 0 || node.items.length > 4) {
        errors.push(`${path}.items: 需包含 1–4 个统计项`)
      } else {
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkString(it.label, `${path}.items[${i}].label`, 40, errors)
          checkString(it.value, `${path}.items[${i}].value`, 40, errors)
          checkString(it.note, `${path}.items[${i}].note`, 80, errors, false)
        })
      }
      break
    case "progress":
      checkString(node.label, `${path}.label`, 80, errors)
      if (typeof node.value !== "number" || Number.isNaN(node.value) || node.value < 0 || node.value > 100) {
        errors.push(`${path}.value: 必须为 0–100 的数字`)
      }
      checkString(node.detail, `${path}.detail`, 120, errors, false)
      break
    case "image":
      checkString(node.url, `${path}.url`, 24000, errors)
      if (typeof node.url === "string" && !isSafeUrl(node.url)) {
        errors.push(`${path}.url: 不允许的 URL 协议`)
      }
      checkString(node.alt, `${path}.alt`, 120, errors)
      checkString(node.caption, `${path}.caption`, 160, errors, false)
      break
    case "gallery":
      if (!Array.isArray(node.items) || node.items.length === 0 || node.items.length > 8) {
        errors.push(`${path}.items: 需包含 1–8 张图片`)
      } else {
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkString(it.url, `${path}.items[${i}].url`, 24000, errors)
          if (typeof it.url === "string" && !isSafeUrl(it.url)) {
            errors.push(`${path}.items[${i}].url: 不允许的 URL 协议`)
          }
          checkString(it.alt, `${path}.items[${i}].alt`, 120, errors)
        })
      }
      break
    case "map":
      checkString(node.name, `${path}.name`, 100, errors)
      checkString(node.address, `${path}.address`, 200, errors)
      break
    case "item_row":
      checkString(node.title, `${path}.title`, 100, errors)
      checkString(node.subtitle, `${path}.subtitle`, 160, errors, false)
      checkString(node.price, `${path}.price`, 40, errors, false)
      if (node.image !== undefined) {
        if (!isRecord(node.image)) {
          errors.push(`${path}.image: 必须为 { url, alt }`)
        } else {
          checkString(node.image.url, `${path}.image.url`, 24000, errors)
          if (typeof node.image.url === "string" && !isSafeUrl(node.image.url)) {
            errors.push(`${path}.image.url: 不允许的 URL 协议`)
          }
          checkString(node.image.alt, `${path}.image.alt`, 120, errors)
        }
      }
      break
    case "person_row":
      checkString(node.name, `${path}.name`, 60, errors)
      checkString(node.role, `${path}.role`, 80, errors, false)
      checkString(node.note, `${path}.note`, 160, errors, false)
      break
    case "timeline":
    case "schedule":
    case "steps":
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      }
      break
    case "links":
    case "sources":
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkString(it.label, `${path}.items[${i}].label`, 100, errors)
          checkString(it.url, `${path}.items[${i}].url`, 600, errors)
          if (typeof it.url === "string" && !isSafeUrl(it.url)) {
            errors.push(`${path}.items[${i}].url: 不允许的链接协议`)
          }
        })
      }
      break
    case "section_title":
      checkString(node.title, `${path}.title`, 80, errors)
      break
    case "callout":
      if (node.level !== "info" && node.level !== "warning") {
        errors.push(`${path}.level: 仅支持 info | warning`)
      }
      checkString(node.text, `${path}.text`, CARD_LIMITS.MAX_TEXT_LENGTH, errors)
      break
    case "snippet":
      checkString(node.content, `${path}.content`, CARD_LIMITS.MAX_SNIPPET_LENGTH, errors)
      break
    case "diagram":
      if (node.format !== "mermaid" && node.format !== "svg") {
        errors.push(`${path}.format: 仅支持 mermaid | svg`)
      }
      checkString(node.source, `${path}.source`, CARD_LIMITS.MAX_SNIPPET_LENGTH, errors)
      if (
        typeof node.source === "string" &&
        /<script|javascript:|on[a-z]+\s*=/i.test(node.source)
      ) {
        errors.push(`${path}.source: 示意图文本包含不安全脚本内容`)
      }
      break
    case "checklist":
      checkString(node.field, `${path}.field`, 60, errors)
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 清单不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      }
      break
    case "single_select":
    case "multi_select":
      checkString(node.field, `${path}.field`, 60, errors)
      if (!Array.isArray(node.options) || node.options.length === 0) {
        errors.push(`${path}.options: 选项不能为空`)
      } else if (node.options.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.options: 选项数超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      }
      break
    case "toggle":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      break
    case "range_slider":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      if (typeof node.min !== "number" || typeof node.max !== "number" || node.min >= node.max) {
        errors.push(`${path}: min 必须小于 max`)
      }
      if (!Array.isArray(node.defaultValue) || node.defaultValue.length !== 2) {
        errors.push(`${path}.defaultValue: 必须为二元数值数组`)
      }
      break
    case "stepper":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      if (typeof node.min !== "number" || typeof node.max !== "number" || node.min >= node.max) {
        errors.push(`${path}: min 必须小于 max`)
      }
      if (typeof node.defaultValue !== "number") {
        errors.push(`${path}.defaultValue: 必须为数字`)
      }
      break
    case "date_picker":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      if (node.mode !== "single" && node.mode !== "range") {
        errors.push(`${path}.mode: 仅支持 single | range`)
      }
      break
    case "text_input":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      break
    case "rating":
      checkString(node.field, `${path}.field`, 60, errors)
      if (node.max !== undefined && (typeof node.max !== "number" || node.max < 3 || node.max > 5)) {
        errors.push(`${path}.max: 仅支持 3–5`)
      }
      break
    case "actions":
      checkString(node.field, `${path}.field`, 60, errors)
      if (!Array.isArray(node.buttons) || node.buttons.length === 0 || node.buttons.length > 4) {
        errors.push(`${path}.buttons: 需包含 1–4 个按钮`)
      }
      break
  }
}

function validateNode(
  node: unknown,
  path: string,
  depth: number,
  counter: { blocks: number },
  errors: string[]
) {
  if (depth > CARD_LIMITS.MAX_DEPTH) {
    errors.push(`${path}: 嵌套深度超过上限 ${CARD_LIMITS.MAX_DEPTH}`)
    return
  }
  if (!isRecord(node)) {
    errors.push(`${path}: 节点必须为对象`)
    return
  }

  if ("layout" in node) {
    const layout = node.layout
    if (typeof layout !== "string" || !LAYOUT_SET.has(layout)) {
      errors.push(`${path}.layout: 仅支持 stack | grid | carousel`)
      return
    }
    const allowed =
      layout === "grid"
        ? new Set(["layout", "columns", "children"])
        : new Set(["layout", "children"])
    checkForbiddenAndUnknownKeys(node, allowed, path, errors)

    if (layout === "grid" && node.columns !== 2 && node.columns !== 3) {
      errors.push(`${path}.columns: grid 仅允许 2 或 3 列`)
    }
    if (!Array.isArray(node.children) || node.children.length === 0) {
      errors.push(`${path}.children: 布局子节点不能为空`)
      return
    }
    node.children.forEach((child, idx) =>
      validateNode(child, `${path}.children[${idx}]`, depth + 1, counter, errors)
    )
    return
  }

  counter.blocks += 1
  if (counter.blocks > CARD_LIMITS.MAX_BLOCKS) {
    errors.push(`${path}: 卡片部件总数超过上限 ${CARD_LIMITS.MAX_BLOCKS}`)
    return
  }
  validateBlock(node, path, errors)
}

function extractReadableLines(raw: unknown, out: string[], depth = 0) {
  if (depth > 5 || out.length >= 8 || raw === null || raw === undefined) return
  if (typeof raw === "string") {
    const trimmed = raw.trim()
    if (trimmed && !trimmed.startsWith("data:image/") && !trimmed.startsWith("http")) {
      out.push(trimmed.slice(0, 140))
    }
    return
  }
  if (Array.isArray(raw)) {
    for (const item of raw) extractReadableLines(item, out, depth + 1)
    return
  }
  if (isRecord(raw)) {
    for (const key of ["title", "subtitle", "content", "text", "label", "name"]) {
      if (typeof raw[key] === "string") {
        extractReadableLines(raw[key], out, depth + 1)
      }
    }
    for (const key of ["body", "children", "items", "options"]) {
      if (key in raw) extractReadableLines(raw[key], out, depth + 1)
    }
  }
}

export function buildFallbackCard(raw: unknown, errors: string[]): CardSpec {
  const rawId = isRecord(raw) && typeof raw.id === "string" && raw.id.trim()
    ? raw.id.trim()
    : "card-fallback"
  const rawTitle = isRecord(raw) && typeof raw.title === "string" && raw.title.trim()
    ? raw.title.trim().slice(0, 80)
    : "已降级为纯文本展示"

  const lines: string[] = []
  extractReadableLines(raw, lines)
  const uniqueLines = Array.from(new Set(lines)).filter((l) => l !== rawTitle).slice(0, 6)

  const children: CardNode[] = [
    {
      type: "heading",
      title: rawTitle,
      meta: "纯文本降级",
    },
    {
      type: "callout",
      level: "warning",
      title: "卡片结构未通过校验，已自动转为纯文本",
      text: errors.slice(0, 3).join("；"),
    },
  ]

  if (uniqueLines.length > 0) {
    children.push({
      type: "text",
      content: uniqueLines.join("\n"),
    })
  }

  return {
    id: rawId,
    title: rawTitle,
    body: {
      layout: "stack",
      children,
    },
  }
}

export function validateCardSpec(raw: unknown): ValidationResult {
  const errors: string[] = []

  if (!isRecord(raw)) {
    errors.push("root: 卡片 JSON 必须为对象")
    return { ok: false, spec: buildFallbackCard(raw, errors), errors, degraded: true }
  }

  checkForbiddenAndUnknownKeys(raw, CARD_SPEC_ALLOWED_KEYS, "card", errors)
  checkString(raw.id, "card.id", 80, errors)
  checkString(raw.title, "card.title", CARD_LIMITS.MAX_TITLE_LENGTH, errors, false)
  checkString(raw.submitLabel, "card.submitLabel", 32, errors, false)

  if (raw.preset !== undefined && (typeof raw.preset !== "string" || !PRESET_SET.has(raw.preset))) {
    errors.push(`card.preset: 未知粗卡类型 "${String(raw.preset)}"`)
  }

  if (!("body" in raw)) {
    errors.push("card.body: 缺少卡片内容节点")
  } else {
    const counter = { blocks: 0 }
    validateNode(raw.body, "card.body", 0, counter, errors)
  }

  if (errors.length > 0) {
    return {
      ok: false,
      spec: buildFallbackCard(raw, errors),
      errors,
      degraded: true,
    }
  }

  return {
    ok: true,
    spec: raw as unknown as CardSpec,
    errors: [],
    degraded: false,
  }
}
