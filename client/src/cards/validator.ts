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

export function isHttpUrl(url: string): boolean {
  const trimmed = url.trim()
  if (!trimmed) return false
  try {
    const parsed = new URL(trimmed)
    return parsed.protocol === "http:" || parsed.protocol === "https:"
  } catch {
    return false
  }
}

export function isSafeImageUrl(url: string): boolean {
  const trimmed = url.trim()
  if (!trimmed) return false
  if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return true
  if (trimmed.startsWith("data:image/")) return true
  if (trimmed.startsWith("blob:")) return true
  return isHttpUrl(trimmed)
}

export function isDirectRenderableImageUrl(url: string): boolean {
  const trimmed = url.trim()
  if (!trimmed) return false
  if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return true
  if (/^(data:image\/|blob:)/i.test(trimmed)) return true
  return false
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

function checkOptionalBoolean(
  val: unknown,
  path: string,
  errors: string[]
) {
  if (val !== undefined && typeof val !== "boolean") {
    errors.push(`${path}: 必须为布尔值`)
  }
}

function checkFiniteNumber(
  val: unknown,
  path: string,
  errors: string[],
  required = true
): val is number {
  if (val === undefined) {
    if (required) errors.push(`${path}: 缺少必填数字`)
    return false
  }
  if (typeof val !== "number" || !Number.isFinite(val)) {
    errors.push(`${path}: 必须为有限数字`)
    return false
  }
  return true
}

function checkEnum(
  val: unknown,
  allowed: readonly string[],
  path: string,
  errors: string[],
  required = false
) {
  if (val === undefined) {
    if (required) errors.push(`${path}: 缺少枚举值`)
    return
  }
  if (typeof val !== "string" || !allowed.includes(val)) {
    errors.push(`${path}: 仅支持 ${allowed.join(" | ")}`)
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

function safeDescribeValue(val: unknown): string {
  if (val === null) return "null"
  if (val === undefined) return "undefined"
  if (typeof val === "string") return val.slice(0, 60)
  if (typeof val === "number" || typeof val === "boolean" || typeof val === "bigint") {
    return `${val}`
  }
  if (typeof val === "symbol") return val.description ? `Symbol(${val.description})` : "Symbol"
  if (Array.isArray(val)) return "[array]"
  return `[${typeof val}]`
}

function validateBlock(
  node: Record<string, unknown>,
  path: string,
  errors: string[]
) {
  const rawType = node.type
  if (typeof rawType !== "string" || !BLOCK_TYPE_SET.has(rawType)) {
    errors.push(`${path}: 未知部件类型 "${safeDescribeValue(rawType)}"`)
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
      checkEnum(node.tone, ["default", "muted"], `${path}.tone`, errors, false)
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
        const kvKeys = new Set(["key", "value"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, kvKeys, `${path}.items[${i}]`, errors)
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
      } else {
        node.columns.forEach((col, c) =>
          checkString(col, `${path}.columns[${c}]`, 60, errors)
        )
      }
      if (!Array.isArray(node.rows) || node.rows.length === 0) {
        errors.push(`${path}.rows: 需要数据行数组`)
      } else if (node.rows.length > CARD_LIMITS.MAX_TABLE_ROWS) {
        errors.push(`${path}.rows: 行数超过上限 ${CARD_LIMITS.MAX_TABLE_ROWS}`)
      } else {
        const colCount = Array.isArray(node.columns) ? node.columns.length : CARD_LIMITS.MAX_TABLE_COLS
        node.rows.forEach((row, r) => {
          if (!Array.isArray(row)) {
            errors.push(`${path}.rows[${r}]: 必须为字符串数组`)
          } else {
            if (row.length > colCount) {
              errors.push(`${path}.rows[${r}]: 单元格数量超过列数 ${colCount}`)
            }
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
        const statKeys = new Set(["label", "value", "note"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, statKeys, `${path}.items[${i}]`, errors)
          checkString(it.label, `${path}.items[${i}].label`, 40, errors)
          checkString(it.value, `${path}.items[${i}].value`, 40, errors)
          checkString(it.note, `${path}.items[${i}].note`, 80, errors, false)
        })
      }
      break
    case "progress":
      checkString(node.label, `${path}.label`, 80, errors)
      if (!checkFiniteNumber(node.value, `${path}.value`, errors) || node.value < 0 || node.value > 100) {
        if (typeof node.value === "number" && Number.isFinite(node.value)) {
          errors.push(`${path}.value: 必须为 0–100 的数字`)
        }
      }
      checkString(node.detail, `${path}.detail`, 120, errors, false)
      break
    case "image":
      checkString(node.url, `${path}.url`, 24000, errors)
      if (typeof node.url === "string" && !isSafeImageUrl(node.url)) {
        errors.push(`${path}.url: 不允许的 URL 协议`)
      }
      checkString(node.alt, `${path}.alt`, 120, errors)
      checkString(node.caption, `${path}.caption`, 160, errors, false)
      checkEnum(node.aspect, ["16:9", "4:3", "1:1"], `${path}.aspect`, errors, false)
      break
    case "gallery":
      if (!Array.isArray(node.items) || node.items.length === 0 || node.items.length > 8) {
        errors.push(`${path}.items: 需包含 1–8 张图片`)
      } else {
        const imgKeys = new Set(["url", "alt", "caption"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, imgKeys, `${path}.items[${i}]`, errors)
          checkString(it.url, `${path}.items[${i}].url`, 24000, errors)
          if (typeof it.url === "string" && !isSafeImageUrl(it.url)) {
            errors.push(`${path}.items[${i}].url: 不允许的 URL 协议`)
          }
          checkString(it.alt, `${path}.items[${i}].alt`, 120, errors)
          checkString(it.caption, `${path}.items[${i}].caption`, 160, errors, false)
        })
      }
      break
    case "map":
      checkString(node.name, `${path}.name`, 100, errors)
      checkString(node.address, `${path}.address`, 200, errors)
      checkString(node.distance, `${path}.distance`, 60, errors, false)
      checkString(node.eta, `${path}.eta`, 60, errors, false)
      if (node.coords !== undefined) {
        if (!isRecord(node.coords)) {
          errors.push(`${path}.coords: 必须为 { lat, lng } 对象`)
        } else {
          checkForbiddenAndUnknownKeys(node.coords, new Set(["lat", "lng"]), `${path}.coords`, errors)
          checkFiniteNumber(node.coords.lat, `${path}.coords.lat`, errors)
          checkFiniteNumber(node.coords.lng, `${path}.coords.lng`, errors)
        }
      }
      break
    case "item_row":
      checkString(node.id, `${path}.id`, 60, errors, false)
      checkString(node.title, `${path}.title`, 100, errors)
      checkString(node.subtitle, `${path}.subtitle`, 160, errors, false)
      checkString(node.price, `${path}.price`, 40, errors, false)
      checkString(node.meta, `${path}.meta`, 60, errors, false)
      checkString(node.tag, `${path}.tag`, 40, errors, false)
      checkString(node.field, `${path}.field`, 60, errors, false)
      checkString(node.value, `${path}.value`, 120, errors, false)
      checkOptionalBoolean(node.instantSubmit, `${path}.instantSubmit`, errors)
      if ((node.field !== undefined && node.value === undefined) || (node.field === undefined && node.value !== undefined)) {
        errors.push(`${path}: 可选项 item_row 需要同时提供 field 与 value`)
      }
      if (node.image !== undefined) {
        if (!isRecord(node.image)) {
          errors.push(`${path}.image: 必须为 { url, alt }`)
        } else {
          checkForbiddenAndUnknownKeys(node.image, new Set(["url", "alt"]), `${path}.image`, errors)
          checkString(node.image.url, `${path}.image.url`, 24000, errors)
          if (typeof node.image.url === "string" && !isSafeImageUrl(node.image.url)) {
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
      checkString(node.avatar_url, `${path}.avatar_url`, 24000, errors, false)
      if (typeof node.avatar_url === "string" && !isSafeImageUrl(node.avatar_url)) {
        errors.push(`${path}.avatar_url: 不允许的 URL 协议`)
      }
      checkString(node.initials, `${path}.initials`, 8, errors, false)
      checkString(node.meta, `${path}.meta`, 60, errors, false)
      break
    case "timeline":
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const tlKeys = new Set(["time", "title", "detail", "status"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, tlKeys, `${path}.items[${i}]`, errors)
          checkString(it.time, `${path}.items[${i}].time`, 40, errors)
          checkString(it.title, `${path}.items[${i}].title`, 100, errors)
          checkString(it.detail, `${path}.items[${i}].detail`, 200, errors, false)
          checkEnum(it.status, ["done", "current", "upcoming"], `${path}.items[${i}].status`, errors, false)
        })
      }
      break
    case "schedule":
      checkString(node.dateLabel, `${path}.dateLabel`, 60, errors, false)
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const schedKeys = new Set(["start", "end", "title", "location", "note"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, schedKeys, `${path}.items[${i}]`, errors)
          checkString(it.start, `${path}.items[${i}].start`, 24, errors)
          checkString(it.end, `${path}.items[${i}].end`, 24, errors, false)
          checkString(it.title, `${path}.items[${i}].title`, 100, errors)
          checkString(it.location, `${path}.items[${i}].location`, 100, errors, false)
          checkString(it.note, `${path}.items[${i}].note`, 160, errors, false)
        })
      }
      break
    case "steps":
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const stepKeys = new Set(["title", "detail", "status"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, stepKeys, `${path}.items[${i}]`, errors)
          checkString(it.title, `${path}.items[${i}].title`, 100, errors)
          checkString(it.detail, `${path}.items[${i}].detail`, 200, errors, false)
          checkEnum(it.status, ["done", "current", "pending"], `${path}.items[${i}].status`, errors, false)
        })
      }
      break
    case "links":
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const linkKeys = new Set(["label", "url", "note"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, linkKeys, `${path}.items[${i}]`, errors)
          checkString(it.label, `${path}.items[${i}].label`, 100, errors)
          checkString(it.url, `${path}.items[${i}].url`, 600, errors)
          checkString(it.note, `${path}.items[${i}].note`, 160, errors, false)
          if (typeof it.url === "string" && !isHttpUrl(it.url)) {
            errors.push(`${path}.items[${i}].url: 链接仅允许 http/https`)
          }
        })
      }
      break
    case "sources":
      checkString(node.title, `${path}.title`, 80, errors, false)
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const sourceKeys = new Set(["label", "url"])
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, sourceKeys, `${path}.items[${i}]`, errors)
          checkString(it.label, `${path}.items[${i}].label`, 100, errors)
          checkString(it.url, `${path}.items[${i}].url`, 600, errors)
          if (typeof it.url === "string" && !isHttpUrl(it.url)) {
            errors.push(`${path}.items[${i}].url: 来源仅允许 http/https`)
          }
        })
      }
      break
    case "section_title":
      checkString(node.title, `${path}.title`, 80, errors)
      checkString(node.meta, `${path}.meta`, 60, errors, false)
      break
    case "callout":
      if (node.level !== "info" && node.level !== "warning") {
        errors.push(`${path}.level: 仅支持 info | warning`)
      }
      checkString(node.title, `${path}.title`, 80, errors, false)
      checkString(node.text, `${path}.text`, CARD_LIMITS.MAX_TEXT_LENGTH, errors)
      break
    case "snippet":
      checkString(node.title, `${path}.title`, 80, errors, false)
      checkString(node.language, `${path}.language`, 32, errors, false)
      checkString(node.content, `${path}.content`, CARD_LIMITS.MAX_SNIPPET_LENGTH, errors)
      checkOptionalBoolean(node.copyable, `${path}.copyable`, errors)
      break
    case "diagram":
      if (node.format !== "mermaid" && node.format !== "svg") {
        errors.push(`${path}.format: 仅支持 mermaid | svg`)
      }
      checkString(node.title, `${path}.title`, 80, errors, false)
      checkString(node.source, `${path}.source`, CARD_LIMITS.MAX_SNIPPET_LENGTH, errors)
      checkString(node.summary, `${path}.summary`, 200, errors, false)
      if (
        typeof node.source === "string" &&
        /<(?:script|foreignObject|iframe|object|embed)\b|javascript:|on[a-z]+\s*=/i.test(node.source)
      ) {
        errors.push(`${path}.source: 示意图文本包含不安全脚本内容`)
      }
      break
    case "checklist":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors, false)
      if (!Array.isArray(node.items) || node.items.length === 0) {
        errors.push(`${path}.items: 清单不能为空`)
      } else if (node.items.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.items: 超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const checklistKeys = new Set(["id", "label", "detail", "checked"])
        const seenIds = new Set<string>()
        node.items.forEach((it, i) => {
          if (!isRecord(it)) {
            errors.push(`${path}.items[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(it, checklistKeys, `${path}.items[${i}]`, errors)
          checkString(it.id, `${path}.items[${i}].id`, 60, errors)
          if (typeof it.id === "string" && it.id.trim()) {
            if (seenIds.has(it.id)) {
              errors.push(`${path}.items[${i}].id: 重复的清单项 id "${it.id}"`)
            }
            seenIds.add(it.id)
          }
          checkString(it.label, `${path}.items[${i}].label`, 100, errors)
          checkString(it.detail, `${path}.items[${i}].detail`, 160, errors, false)
          checkOptionalBoolean(it.checked, `${path}.items[${i}].checked`, errors)
        })
      }
      break
    case "single_select":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors, false)
      checkString(node.description, `${path}.description`, 200, errors, false)
      checkEnum(node.variant, ["segmented", "radio"], `${path}.variant`, errors, false)
      checkString(node.defaultValue, `${path}.defaultValue`, 120, errors, false)
      checkOptionalBoolean(node.instantSubmit, `${path}.instantSubmit`, errors)
      if (!Array.isArray(node.options) || node.options.length === 0) {
        errors.push(`${path}.options: 选项不能为空`)
      } else if (node.options.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.options: 选项数超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const optKeys = new Set(["value", "label", "detail"])
        node.options.forEach((opt, i) => {
          if (!isRecord(opt)) {
            errors.push(`${path}.options[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(opt, optKeys, `${path}.options[${i}]`, errors)
          checkString(opt.value, `${path}.options[${i}].value`, 120, errors)
          checkString(opt.label, `${path}.options[${i}].label`, 100, errors)
          checkString(opt.detail, `${path}.options[${i}].detail`, 160, errors, false)
        })
      }
      break
    case "multi_select":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors, false)
      checkString(node.description, `${path}.description`, 200, errors, false)
      if (!Array.isArray(node.options) || node.options.length === 0) {
        errors.push(`${path}.options: 选项不能为空`)
      } else if (node.options.length > CARD_LIMITS.MAX_LIST_ITEMS) {
        errors.push(`${path}.options: 选项数超过上限 ${CARD_LIMITS.MAX_LIST_ITEMS}`)
      } else {
        const optKeys = new Set(["value", "label"])
        node.options.forEach((opt, i) => {
          if (!isRecord(opt)) {
            errors.push(`${path}.options[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(opt, optKeys, `${path}.options[${i}]`, errors)
          checkString(opt.value, `${path}.options[${i}].value`, 120, errors)
          checkString(opt.label, `${path}.options[${i}].label`, 100, errors)
        })
      }
      if (node.defaultValues !== undefined) {
        if (!Array.isArray(node.defaultValues)) {
          errors.push(`${path}.defaultValues: 必须为字符串数组`)
        } else {
          node.defaultValues.forEach((v, i) =>
            checkString(v, `${path}.defaultValues[${i}]`, 120, errors)
          )
        }
      }
      if (node.maxSelect !== undefined) {
        if (checkFiniteNumber(node.maxSelect, `${path}.maxSelect`, errors) && node.maxSelect < 1) {
          errors.push(`${path}.maxSelect: 必须 >= 1`)
        }
      }
      break
    case "toggle":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      checkString(node.description, `${path}.description`, 200, errors, false)
      checkString(node.onLabel, `${path}.onLabel`, 40, errors, false)
      checkString(node.offLabel, `${path}.offLabel`, 40, errors, false)
      checkOptionalBoolean(node.defaultValue, `${path}.defaultValue`, errors)
      break
    case "range_slider":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      checkString(node.description, `${path}.description`, 200, errors, false)
      checkString(node.prefix, `${path}.prefix`, 16, errors, false)
      checkString(node.suffix, `${path}.suffix`, 16, errors, false)
      if (node.step !== undefined && checkFiniteNumber(node.step, `${path}.step`, errors) && node.step <= 0) {
        errors.push(`${path}.step: 必须大于 0`)
      }
      if (
        checkFiniteNumber(node.min, `${path}.min`, errors) &&
        checkFiniteNumber(node.max, `${path}.max`, errors)
      ) {
        if (node.min >= node.max) {
          errors.push(`${path}: min 必须小于 max`)
        }
      }
      if (!Array.isArray(node.defaultValue) || node.defaultValue.length !== 2) {
        errors.push(`${path}.defaultValue: 必须为二元数值数组`)
      } else {
        const loOk = checkFiniteNumber(node.defaultValue[0], `${path}.defaultValue[0]`, errors)
        const hiOk = checkFiniteNumber(node.defaultValue[1], `${path}.defaultValue[1]`, errors)
        if (loOk && hiOk) {
          const [lo, hi] = node.defaultValue as [number, number]
          if (lo > hi) {
            errors.push(`${path}.defaultValue: 下限不能大于上限`)
          }
          if (typeof node.min === "number" && typeof node.max === "number" && (lo < node.min || hi > node.max)) {
            errors.push(`${path}.defaultValue: 必须在 [min, max] 范围内`)
          }
        }
      }
      break
    case "stepper":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      checkString(node.description, `${path}.description`, 200, errors, false)
      checkString(node.unit, `${path}.unit`, 16, errors, false)
      if (node.step !== undefined && checkFiniteNumber(node.step, `${path}.step`, errors) && node.step <= 0) {
        errors.push(`${path}.step: 必须大于 0`)
      }
      if (
        checkFiniteNumber(node.min, `${path}.min`, errors) &&
        checkFiniteNumber(node.max, `${path}.max`, errors) &&
        node.min >= node.max
      ) {
        errors.push(`${path}: min 必须小于 max`)
      }
      if (checkFiniteNumber(node.defaultValue, `${path}.defaultValue`, errors)) {
        if (
          typeof node.min === "number" &&
          typeof node.max === "number" &&
          (node.defaultValue < node.min || node.defaultValue > node.max)
        ) {
          errors.push(`${path}.defaultValue: 必须在 [min, max] 范围内`)
        }
      }
      break
    case "date_picker":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      checkString(node.description, `${path}.description`, 200, errors, false)
      if (node.mode !== "single" && node.mode !== "range") {
        errors.push(`${path}.mode: 仅支持 single | range`)
      }
      if (node.defaultValue !== undefined) {
        if (!isRecord(node.defaultValue)) {
          errors.push(`${path}.defaultValue: 必须为 { from, to? } 对象`)
        } else {
          checkForbiddenAndUnknownKeys(node.defaultValue, new Set(["from", "to"]), `${path}.defaultValue`, errors)
          checkString(node.defaultValue.from, `${path}.defaultValue.from`, 24, errors)
          checkString(node.defaultValue.to, `${path}.defaultValue.to`, 24, errors, false)
        }
      }
      break
    case "text_input":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors)
      checkString(node.description, `${path}.description`, 200, errors, false)
      checkString(node.placeholder, `${path}.placeholder`, 120, errors, false)
      checkString(node.defaultValue, `${path}.defaultValue`, 800, errors, false)
      if (node.maxLength !== undefined && checkFiniteNumber(node.maxLength, `${path}.maxLength`, errors) && node.maxLength <= 0) {
        errors.push(`${path}.maxLength: 必须大于 0`)
      }
      break
    case "rating":
      checkString(node.field, `${path}.field`, 60, errors)
      checkString(node.label, `${path}.label`, 80, errors, false)
      checkString(node.description, `${path}.description`, 200, errors, false)
      checkOptionalBoolean(node.instantSubmit, `${path}.instantSubmit`, errors)
      if (node.max !== undefined) {
        if (checkFiniteNumber(node.max, `${path}.max`, errors) && (node.max < 3 || node.max > 5)) {
          errors.push(`${path}.max: 仅支持 3–5`)
        }
      }
      if (node.defaultValue !== undefined && checkFiniteNumber(node.defaultValue, `${path}.defaultValue`, errors)) {
        const limit = typeof node.max === "number" && Number.isFinite(node.max) ? node.max : 5
        if (node.defaultValue < 0 || node.defaultValue > limit) {
          errors.push(`${path}.defaultValue: 超出评分范围`)
        }
      }
      break
    case "actions":
      checkString(node.field, `${path}.field`, 60, errors)
      if (!Array.isArray(node.buttons) || node.buttons.length === 0 || node.buttons.length > 4) {
        errors.push(`${path}.buttons: 需包含 1–4 个按钮`)
      } else {
        const btnKeys = new Set(["label", "value", "role"])
        node.buttons.forEach((btn, i) => {
          if (!isRecord(btn)) {
            errors.push(`${path}.buttons[${i}]: 必须为对象`)
            return
          }
          checkForbiddenAndUnknownKeys(btn, btnKeys, `${path}.buttons[${i}]`, errors)
          checkString(btn.label, `${path}.buttons[${i}].label`, 40, errors)
          checkString(btn.value, `${path}.buttons[${i}].value`, 80, errors)
          checkEnum(btn.role, ["primary", "secondary"], `${path}.buttons[${i}].role`, errors, false)
        })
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

export const MALFORMED_CARD_FALLBACK_TEXT = "收到一条卡片消息（内容格式不支持，已按普通消息展示）。"

export function formatMalformedCardText(raw: unknown): string {
  try {
    const rawTitle = isRecord(raw) && typeof raw.title === "string" && raw.title.trim()
      ? raw.title.trim().slice(0, 80)
      : ""
    const lines: string[] = []
    extractReadableLines(raw, lines)
    const uniqueLines = Array.from(new Set(lines)).filter((l) => l !== rawTitle).slice(0, 6)
    if (rawTitle && uniqueLines.length > 0) {
      return `${rawTitle}\n${uniqueLines.join("\n")}`
    }
    if (rawTitle) return rawTitle
    if (uniqueLines.length > 0) return uniqueLines.join("\n")
    return MALFORMED_CARD_FALLBACK_TEXT
  } catch {
    return MALFORMED_CARD_FALLBACK_TEXT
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

  try {
    if (!isRecord(raw)) {
      errors.push("root: 卡片 JSON 必须为对象")
      return { ok: false, spec: buildFallbackCard(raw, errors), errors, degraded: true }
    }

    checkForbiddenAndUnknownKeys(raw, CARD_SPEC_ALLOWED_KEYS, "card", errors)
    checkString(raw.id, "card.id", 80, errors)
    checkString(raw.title, "card.title", CARD_LIMITS.MAX_TITLE_LENGTH, errors, false)
    checkString(raw.templateId, "card.templateId", 80, errors, false)
    checkString(raw.compositionSignature, "card.compositionSignature", 200, errors, false)
    checkOptionalBoolean(raw.saveable, "card.saveable", errors)
    checkString(raw.submitLabel, "card.submitLabel", 32, errors, false)

    if (raw.preset !== undefined && (typeof raw.preset !== "string" || !PRESET_SET.has(raw.preset))) {
      errors.push(`card.preset: 未知粗卡类型 "${safeDescribeValue(raw.preset)}"`)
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
  } catch {
    errors.push("card: 卡片数据解析异常")
    return {
      ok: false,
      spec: {
        id: "card-fallback",
        title: "已降级为纯文本展示",
        body: {
          layout: "stack",
          children: [
            {
              type: "text",
              content: MALFORMED_CARD_FALLBACK_TEXT,
            },
          ],
        },
      },
      errors,
      degraded: true,
    }
  }
}

export interface ResolvedCardEntry {
  card?: unknown
  validatedCard?: CardSpec
  text?: string
  plainTextOnly?: boolean
}

/**
 * Shared card assembly path for reply.created, card.inserted and result.created.
 * Guarantees no validation or extraction exception escapes into chat entry construction.
 */
export function resolveCardEntry(rawCard: unknown): ResolvedCardEntry {
  try {
    const validated = validateCardSpec(rawCard)
    if (validated.ok) {
      return { card: rawCard, validatedCard: validated.spec }
    }
  } catch {
    // Never let malformed card validation escape into entry assembly.
  }
  return {
    text: formatMalformedCardText(rawCard),
    plainTextOnly: true,
  }
}
