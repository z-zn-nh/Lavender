import * as React from "react"
import { format, parseISO } from "date-fns"
import type { DateRange } from "react-day-picker"
import {
  AlertTriangle,
  ArrowUpRight,
  CalendarDays,
  Check,
  ChevronDownIcon,
  CircleIcon,
  Clock,
  ImageOff,
  Info,
  MapPin,
  Minus,
  Plus,
  Star,
} from "lucide-react"

import { AspectRatio } from "@/components/ui/aspect-ratio"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Calendar } from "@/components/ui/calendar"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Carousel,
  CarouselContent,
  CarouselItem,
} from "@/components/ui/carousel"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSet,
  FieldTitle,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemFooter,
  ItemGroup,
  ItemHeader,
  ItemMedia,
  ItemSeparator,
  ItemTitle,
} from "@/components/ui/item"
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover"
import { Progress } from "@/components/ui/progress"
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import { Switch } from "@/components/ui/switch"
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { cn } from "@/lib/utils"

import { CodeBlockCopyButton } from "@/components/ai-elements/code-block"
import {
  Source,
  Sources,
  SourcesContent,
  SourcesTrigger,
} from "@/components/ai-elements/sources"

import { CARD_TRAY_SURFACE_CLASS, CardTray } from "./CardTray"
import {
  buildCardSubmission,
  extractInitialValues,
  needsFooterSubmit,
} from "./summary"
import {
  type CardSubmitHandler,
  runCardSubmitWithRollback,
} from "./submissionState"
import type {
  BlockNode,
  CardFieldValue,
  CardNode,
  CardSubmission,
  CardValues,
  HeadingBlock,
} from "./types"
import { isDirectRenderableImageUrl, validateCardSpec } from "./validator"

function parseIsoSafe(s?: string): Date | undefined {
  if (!s) return undefined
  try {
    const d = parseISO(s)
    return Number.isNaN(d.getTime()) ? undefined : d
  } catch {
    return undefined
  }
}

function toIsoDate(d: Date): string {
  return format(d, "yyyy-MM-dd")
}

function formatDateDisplay(
  mode: "single" | "range",
  val: { from: string; to?: string } | null | undefined
): string {
  if (!val?.from) return mode === "range" ? "选择日期区间" : "选择日期"
  const fromDate = parseIsoSafe(val.from)
  if (!fromDate) return val.from
  if (mode === "single" || !val.to || val.to === val.from) {
    return format(fromDate, "M 月 d 日")
  }
  const toDate = parseIsoSafe(val.to)
  if (!toDate) return format(fromDate, "M 月 d 日")
  return `${format(fromDate, "M 月 d 日")} — ${format(toDate, "M 月 d 日")}`
}

function parseMermaidLabels(source: string): string[] {
  const nodes: string[] = []
  const matches = source.matchAll(/\[([^\]]+)\]/g)
  for (const m of matches) {
    const label = m[1].trim()
    if (label && !nodes.includes(label)) nodes.push(label)
  }
  return nodes.slice(0, 6)
}

interface BlockRenderCtx {
  values: CardValues
  frozen: boolean
  submitting: boolean
  primaryAssigned: { current: boolean }
  setField: (
    field: string,
    value: CardFieldValue,
    instantSubmit?: boolean
  ) => void | Promise<void>
  triggerAction: (field: string, value: string) => void | Promise<void>
}

function RenderBlock({
  block,
  ctx,
  inGridOrCarousel,
}: {
  block: BlockNode
  ctx: BlockRenderCtx
  inGridOrCarousel: boolean
}) {
  switch (block.type) {
    case "heading":
      return (
        <div className="flex items-start justify-between gap-2">
          <div className="flex flex-col gap-1">
            <CardTitle className="text-[15.5px] font-semibold leading-snug tracking-[-0.01em]">
              {block.title}
            </CardTitle>
            {block.subtitle && (
              <CardDescription>{block.subtitle}</CardDescription>
            )}
          </div>
          {block.meta && <CardDescription>{block.meta}</CardDescription>}
        </div>
      )

    case "text":
      return block.tone === "muted" ? (
        <CardDescription className="whitespace-pre-line">
          {block.content}
        </CardDescription>
      ) : (
        <p className="text-sm leading-relaxed whitespace-pre-line">
          {block.content}
        </p>
      )

    case "badges":
      return (
        <CardDescription>{block.items.join(" · ")}</CardDescription>
      )

    case "kv_list":
      return (
        <ItemGroup>
          {block.items.map((item, idx) => (
            <React.Fragment key={`${item.key}-${idx}`}>
              {idx > 0 && <ItemSeparator />}
              <Item size="sm" className="px-0 py-2">
                <ItemContent>
                  <ItemDescription>{item.key}</ItemDescription>
                </ItemContent>
                <ItemActions>
                  <ItemTitle>{item.value}</ItemTitle>
                </ItemActions>
              </Item>
            </React.Fragment>
          ))}
        </ItemGroup>
      )

    case "table":
      return (
        <Table>
          <TableHeader>
            <TableRow>
              {block.columns.map((col, idx) => (
                <TableHead key={`${col}-${idx}`}>{col}</TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {block.rows.map((row, rIdx) => (
              <TableRow key={rIdx}>
                {row.map((cell, cIdx) => (
                  <TableCell key={cIdx}>{cell}</TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
          {block.caption && <TableCaption>{block.caption}</TableCaption>}
        </Table>
      )

    case "stat":
      return (
        <div
          className={`grid gap-4 ${
            block.items.length === 1
              ? "grid-cols-1"
              : block.items.length === 2
                ? "grid-cols-2"
                : "grid-cols-3"
          }`}
        >
          {block.items.map((st, idx) => (
            <Item key={`${st.label}-${idx}`} size="sm" className="px-0 py-0">
              <ItemContent>
                <ItemDescription>{st.label}</ItemDescription>
                <CardTitle className="text-xl tabular-nums">{st.value}</CardTitle>
                {st.note && <ItemDescription>{st.note}</ItemDescription>}
              </ItemContent>
            </Item>
          ))}
        </div>
      )

    case "progress":
      return (
        <Field>
          <div className="flex items-baseline justify-between gap-2">
            <FieldLabel>{block.label}</FieldLabel>
            <FieldDescription>
              {block.detail
                ? `${block.detail} · ${block.value}%`
                : `${block.value}%`}
            </FieldDescription>
          </div>
          <Progress value={block.value} />
        </Field>
      )

    case "image": {
      const ratio =
        block.aspect === "1:1" ? 1 : block.aspect === "4:3" ? 4 / 3 : 16 / 9
      const canShowImage = isDirectRenderableImageUrl(block.url)
      return (
        <figure className="flex flex-col gap-2">
          <AspectRatio ratio={ratio} className="overflow-hidden rounded-md">
            {canShowImage ? (
              <img
                src={block.url}
                alt={block.alt}
                className="size-full object-cover"
              />
            ) : (
              <div className="flex size-full items-center justify-center bg-muted px-3 text-center text-xs text-muted-foreground">
                {`外部图片暂不显示 · ${block.alt}`}
              </div>
            )}
          </AspectRatio>
          {block.caption && (
            <CardDescription>{block.caption}</CardDescription>
          )}
        </figure>
      )
    }

    case "gallery":
      return (
        <Carousel opts={{ align: "start" }} className="w-full">
          <CarouselContent>
            {block.items.map((img, idx) => (
              <CarouselItem
                key={`${img.alt}-${idx}`}
                className="basis-1/2 sm:basis-1/3"
              >
                <figure className="flex flex-col gap-1.5">
                  <AspectRatio ratio={4 / 3} className="overflow-hidden rounded-md">
                    {isDirectRenderableImageUrl(img.url) ? (
                      <img
                        src={img.url}
                        alt={img.alt}
                        className="size-full object-cover"
                      />
                    ) : (
                      <div className="flex size-full items-center justify-center bg-muted px-2 text-center text-xs text-muted-foreground">
                        {`外部图片暂不显示 · ${img.alt}`}
                      </div>
                    )}
                  </AspectRatio>
                  {img.caption && (
                    <CardDescription className="truncate">
                      {img.caption}
                    </CardDescription>
                  )}
                </figure>
              </CarouselItem>
            ))}
          </CarouselContent>
        </Carousel>
      )

    case "map":
      return (
        <Item size="sm" className="px-0">
          <ItemMedia>
            <MapPin className="size-4" />
          </ItemMedia>
          <ItemContent>
            <ItemTitle>{block.name}</ItemTitle>
            <ItemDescription>{block.address}</ItemDescription>
          </ItemContent>
          {(block.distance || block.eta) && (
            <ItemActions>
              <ItemDescription>
                {[block.distance, block.eta].filter(Boolean).join(" · ")}
              </ItemDescription>
            </ItemActions>
          )}
        </Item>
      )

    case "item_row": {
      const selectable = Boolean(block.field && block.value)
      const isSelected = selectable && ctx.values[block.field!] === block.value
      const canShowImage = Boolean(
        block.image && isDirectRenderableImageUrl(block.image.url)
      )

      const inner = inGridOrCarousel ? (
        <>
          {block.image && (
            <ItemHeader>
              <AspectRatio ratio={16 / 10} className="overflow-hidden rounded-md">
                {canShowImage ? (
                  <img
                    src={block.image.url}
                    alt={block.image.alt}
                    className="size-full object-cover"
                  />
                ) : (
                  <div className="flex size-full items-center justify-center bg-muted px-2 text-center text-xs text-muted-foreground">
                    {`外部图片暂不显示 · ${block.image.alt}`}
                  </div>
                )}
              </AspectRatio>
            </ItemHeader>
          )}
          <ItemContent>
            <ItemTitle>
              <span>{block.title}</span>
              {block.meta && <ItemDescription>{block.meta}</ItemDescription>}
            </ItemTitle>
            {block.subtitle && (
              <ItemDescription>{block.subtitle}</ItemDescription>
            )}
          </ItemContent>
          {(block.price || block.tag || isSelected) && (
            <ItemFooter>
              <div className="flex items-center gap-2">
                {block.price && <ItemTitle>{block.price}</ItemTitle>}
                {block.tag && <ItemDescription>{block.tag}</ItemDescription>}
              </div>
              {isSelected && <Check className="size-4 shrink-0" />}
            </ItemFooter>
          )}
        </>
      ) : (
        <>
          {block.image && (
            canShowImage ? (
              <ItemMedia variant="image">
                <img src={block.image.url} alt={block.image.alt} />
              </ItemMedia>
            ) : (
              <ItemMedia
                variant="icon"
                title={`外部图片暂不显示 · ${block.image.alt}`}
                aria-label={`外部图片暂不显示 · ${block.image.alt}`}
              >
                <ImageOff />
              </ItemMedia>
            )
          )}
          <ItemContent>
            <ItemTitle>
              <span>{block.title}</span>
              {block.tag && <ItemDescription>{block.tag}</ItemDescription>}
            </ItemTitle>
            {block.subtitle && (
              <ItemDescription>{block.subtitle}</ItemDescription>
            )}
            {block.image && !canShowImage && (
              <ItemDescription>
                {`外部图片暂不显示 · ${block.image.alt}`}
              </ItemDescription>
            )}
          </ItemContent>
          {(block.price || block.meta || isSelected) && (
            <ItemActions>
              {block.price && <ItemTitle>{block.price}</ItemTitle>}
              {!block.price && block.meta && (
                <ItemDescription>{block.meta}</ItemDescription>
              )}
              {isSelected && <Check className="size-4" />}
            </ItemActions>
          )}
        </>
      )

      const itemLayoutClass = inGridOrCarousel
        ? cn(
            "h-full w-full items-start rounded-2xl border p-3",
            isSelected
              ? "border-primary/45 bg-muted/60"
              : "border-border/80 bg-transparent hover:bg-accent/40"
          )
        : selectable
          ? cn(
              "w-full rounded-2xl border px-3.5 py-2.5",
              isSelected
                ? "border-primary/45 bg-muted/60"
                : "border-border/80 hover:bg-accent/45"
            )
          : "w-full px-0"

      if (selectable) {
        return (
          <Item
            asChild
            size="sm"
            variant={isSelected ? "muted" : "default"}
            className={itemLayoutClass}
          >
            <button
              type="button"
              className="text-left"
              disabled={ctx.frozen || ctx.submitting}
              onClick={() =>
                void ctx.setField(block.field!, block.value!, block.instantSubmit)
              }
            >
              {inner}
            </button>
          </Item>
        )
      }

      return (
        <Item
          size="sm"
          variant={isSelected ? "muted" : "default"}
          className={itemLayoutClass}
        >
          {inner}
        </Item>
      )
    }

    case "person_row": {
      const initials = block.initials ?? block.name.slice(0, 1)
      const canShowAvatar = Boolean(
        block.avatar_url && isDirectRenderableImageUrl(block.avatar_url)
      )
      return (
        <Item size="sm" className="px-0">
          <ItemMedia>
            <Avatar>
              {canShowAvatar && block.avatar_url && (
                <AvatarImage src={block.avatar_url} alt={block.name} />
              )}
              <AvatarFallback>{initials}</AvatarFallback>
            </Avatar>
          </ItemMedia>
          <ItemContent>
            <ItemTitle>
              <span>{block.name}</span>
              {block.role && <ItemDescription>{block.role}</ItemDescription>}
            </ItemTitle>
            {block.note && <ItemDescription>{block.note}</ItemDescription>}
            {block.avatar_url && !canShowAvatar && (
              <ItemDescription>外部头像暂不显示</ItemDescription>
            )}
          </ItemContent>
          {block.meta && (
            <ItemActions>
              <ItemDescription>{block.meta}</ItemDescription>
            </ItemActions>
          )}
        </Item>
      )
    }

    case "timeline":
      return (
        <ItemGroup>
          {block.items.map((item, idx) => (
            <React.Fragment key={`${item.title}-${idx}`}>
              {idx > 0 && <ItemSeparator />}
              <Item size="sm" className="px-0 py-2">
                <ItemMedia>
                  {item.status === "done" ? (
                    <Check className="size-4" />
                  ) : item.status === "current" ? (
                    <Clock className="size-4" />
                  ) : (
                    <CircleIcon className="size-4" />
                  )}
                </ItemMedia>
                <ItemContent>
                  <ItemTitle>{item.title}</ItemTitle>
                  {item.detail && (
                    <ItemDescription>{item.detail}</ItemDescription>
                  )}
                </ItemContent>
                <ItemActions>
                  <ItemDescription>{item.time}</ItemDescription>
                </ItemActions>
              </Item>
            </React.Fragment>
          ))}
        </ItemGroup>
      )

    case "schedule":
      return (
        <ItemGroup>
          {block.items.map((slot, idx) => (
            <React.Fragment key={`${slot.title}-${idx}`}>
              {idx > 0 && <ItemSeparator />}
              <Item size="sm" className="items-start px-0 py-2">
                <ItemMedia className="w-24 justify-start">
                  <ItemDescription>
                    {slot.end ? `${slot.start}–${slot.end}` : slot.start}
                  </ItemDescription>
                </ItemMedia>
                <ItemContent>
                  <ItemTitle>{slot.title}</ItemTitle>
                  {(slot.location || slot.note) && (
                    <ItemDescription>
                      {[slot.location, slot.note].filter(Boolean).join(" · ")}
                    </ItemDescription>
                  )}
                </ItemContent>
              </Item>
            </React.Fragment>
          ))}
        </ItemGroup>
      )

    case "steps":
      return (
        <ItemGroup>
          {block.items.map((step, idx) => (
            <React.Fragment key={`${step.title}-${idx}`}>
              {idx > 0 && <ItemSeparator />}
              <Item size="sm" className="px-0 py-2">
                <ItemMedia>
                  {step.status === "done" ? (
                    <Check className="size-4" />
                  ) : (
                    <ItemDescription className="tabular-nums">
                      {idx + 1}.
                    </ItemDescription>
                  )}
                </ItemMedia>
                <ItemContent>
                  <ItemTitle>{step.title}</ItemTitle>
                  {step.detail && (
                    <ItemDescription>{step.detail}</ItemDescription>
                  )}
                </ItemContent>
              </Item>
            </React.Fragment>
          ))}
        </ItemGroup>
      )

    case "links":
      return (
        <div className="flex flex-wrap gap-3">
          {block.items.map((link, idx) => (
            <Button
              key={`${link.label}-${idx}`}
              variant="link"
              size="sm"
              asChild
              className="px-0"
            >
              <a href={link.url} target="_blank" rel="noreferrer">
                <span>{link.label}</span>
                <ArrowUpRight />
              </a>
            </Button>
          ))}
        </div>
      )

    case "sources":
      return (
        <Sources className="mb-0">
          <SourcesTrigger count={block.items.length}>
            <span>
              {block.title ?? `已参考 ${block.items.length} 条来源`}
            </span>
            <ChevronDownIcon className="size-4" />
          </SourcesTrigger>
          <SourcesContent>
            {block.items.map((src, idx) => (
              <Source
                key={`${src.label}-${idx}`}
                href={src.url}
                title={src.label}
              />
            ))}
          </SourcesContent>
        </Sources>
      )

    case "section_title":
      return (
        <div className="flex flex-col gap-2">
          <Separator />
          <Item size="sm" className="px-0 py-0">
            <ItemContent>
              <ItemDescription>{block.title}</ItemDescription>
            </ItemContent>
            {block.meta && (
              <ItemActions>
                <ItemDescription>{block.meta}</ItemDescription>
              </ItemActions>
            )}
          </Item>
        </div>
      )

    case "callout":
      return (
        <Item variant="muted" size="sm" className="items-start">
          <ItemMedia>
            {block.level === "warning" ? (
              <FieldError>
                <AlertTriangle className="size-4" />
              </FieldError>
            ) : (
              <Info className="size-4" />
            )}
          </ItemMedia>
          <ItemContent>
            {block.level === "warning" ? (
              <>
                {block.title && <FieldError>{block.title}</FieldError>}
                <FieldError>{block.text}</FieldError>
              </>
            ) : (
              <>
                {block.title && <ItemTitle>{block.title}</ItemTitle>}
                <CardDescription>{block.text}</CardDescription>
              </>
            )}
          </ItemContent>
        </Item>
      )

    case "snippet":
      return (
        <Item variant="muted" size="sm" className="flex-col items-stretch">
          {(block.title || block.language || block.copyable !== false) && (
            <ItemHeader>
              <ItemDescription>
                {block.title ?? block.language ?? "文本片段"}
              </ItemDescription>
              {block.copyable !== false && (
                <CodeBlockCopyButton value={block.content} />
              )}
            </ItemHeader>
          )}
          <pre className="w-full overflow-x-auto font-mono whitespace-pre-wrap">
            <code>{block.content}</code>
          </pre>
        </Item>
      )

    case "diagram": {
      const nodes =
        block.format === "mermaid" ? parseMermaidLabels(block.source) : []
      const safeSvgDataUrl =
        block.format === "svg"
          ? `data:image/svg+xml;charset=utf-8,${encodeURIComponent(block.source)}`
          : null

      return (
        <div className="flex flex-col gap-2">
          <Item size="sm" className="px-0 py-0">
            <ItemContent>
              <ItemTitle>{block.title ?? "示意图"}</ItemTitle>
            </ItemContent>
            <ItemActions>
              <ItemDescription>{block.format}</ItemDescription>
            </ItemActions>
          </Item>

          {safeSvgDataUrl ? (
            <AspectRatio ratio={16 / 7} className="overflow-hidden rounded-md">
              <img
                src={safeSvgDataUrl}
                alt={block.title ?? "SVG 示意图"}
                className="size-full object-contain"
              />
            </AspectRatio>
          ) : nodes.length > 0 ? (
            <div className="flex flex-wrap items-center gap-2">
              {nodes.map((label, i) => (
                <React.Fragment key={`${label}-${i}`}>
                  <ItemTitle>{label}</ItemTitle>
                  {i < nodes.length - 1 && (
                    <ItemDescription>→</ItemDescription>
                  )}
                </React.Fragment>
              ))}
            </div>
          ) : (
            <Item variant="muted" size="sm" className="flex-col items-stretch">
              <pre className="w-full overflow-x-auto font-mono whitespace-pre-wrap">
                <code>{block.source}</code>
              </pre>
            </Item>
          )}

          {block.summary && (
            <CardDescription>{block.summary}</CardDescription>
          )}
        </div>
      )
    }

    // -----------------------------------------------------------------------
    // Interactive Blocks (10)
    // -----------------------------------------------------------------------

    case "checklist": {
      const selected = Array.isArray(ctx.values[block.field])
        ? (ctx.values[block.field] as string[])
        : []
      const toggleItem = (id: string) => {
        if (ctx.frozen || ctx.submitting) return
        const next = selected.includes(id)
          ? selected.filter((v) => v !== id)
          : [...selected, id]
        void ctx.setField(block.field, next)
      }
      return (
        <FieldSet className="gap-3">
          {block.label && (
            <FieldLegend variant="label">{block.label}</FieldLegend>
          )}
          <FieldGroup className="gap-3">
            {block.items.map((item) => {
              const checked = selected.includes(item.id)
              const id = `${block.field}-${item.id}`
              return (
                <Field key={item.id} orientation="horizontal">
                  <Checkbox
                    id={id}
                    checked={checked}
                    disabled={ctx.frozen || ctx.submitting}
                    onCheckedChange={() => toggleItem(item.id)}
                  />
                  <FieldContent>
                    <FieldLabel htmlFor={id}>{item.label}</FieldLabel>
                    {item.detail && (
                      <FieldDescription>{item.detail}</FieldDescription>
                    )}
                  </FieldContent>
                </Field>
              )
            })}
          </FieldGroup>
        </FieldSet>
      )
    }

    case "single_select": {
      const current =
        typeof ctx.values[block.field] === "string"
          ? (ctx.values[block.field] as string)
          : ""
      const isRadio = block.variant === "radio"

      if (isRadio) {
        return (
          <FieldSet className="gap-3">
            {block.label && (
              <FieldLegend variant="label">{block.label}</FieldLegend>
            )}
            {block.description && (
              <FieldDescription>{block.description}</FieldDescription>
            )}
            <RadioGroup
              value={current}
              disabled={ctx.frozen || ctx.submitting}
              onValueChange={(val) =>
                void ctx.setField(block.field, val, block.instantSubmit)
              }
            >
              {block.options.map((opt) => {
                const id = `${block.field}-${opt.value}`
                return (
                  <Field key={opt.value} orientation="horizontal">
                    <RadioGroupItem
                      id={id}
                      value={opt.value}
                      onClick={() => {
                        if (block.instantSubmit && current === opt.value) {
                          void ctx.setField(block.field, opt.value, true)
                        }
                      }}
                    />
                    <FieldContent>
                      <FieldLabel htmlFor={id}>{opt.label}</FieldLabel>
                      {opt.detail && (
                        <FieldDescription>{opt.detail}</FieldDescription>
                      )}
                    </FieldContent>
                  </Field>
                )
              })}
            </RadioGroup>
          </FieldSet>
        )
      }

      return (
        <Field>
          {block.label && <FieldLabel>{block.label}</FieldLabel>}
          {block.description && (
            <FieldDescription>{block.description}</FieldDescription>
          )}
          <ToggleGroup
            type="single"
            size="sm"
            spacing={1}
            className="flex-wrap"
            value={current}
            disabled={ctx.frozen || ctx.submitting}
            onValueChange={(val) => {
              if (val) {
                void ctx.setField(block.field, val, block.instantSubmit)
              } else if (block.instantSubmit && current) {
                void ctx.setField(block.field, current, true)
              }
            }}
          >
            {block.options.map((opt) => (
              <ToggleGroupItem
                key={opt.value}
                value={opt.value}
                className="rounded-full border border-border/80 bg-muted/40 px-3.5 hover:bg-accent data-[state=on]:border-primary data-[state=on]:bg-primary data-[state=on]:text-primary-foreground"
              >
                {opt.label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </Field>
      )
    }

    case "multi_select": {
      const current = Array.isArray(ctx.values[block.field])
        ? (ctx.values[block.field] as string[])
        : []
      return (
        <FieldSet className="gap-2">
          {block.label && (
            <FieldLegend variant="label">{block.label}</FieldLegend>
          )}
          {block.description && (
            <FieldDescription>{block.description}</FieldDescription>
          )}
          <ItemGroup className="gap-2">
            {block.options.map((opt) => {
              const active = current.includes(opt.value)
              const atCap =
                !active &&
                block.maxSelect !== undefined &&
                current.length >= block.maxSelect
              return (
                <Item
                  key={opt.value}
                  asChild
                  size="sm"
                  variant={active ? "muted" : "default"}
                  className={cn(
                    "w-full rounded-full border px-4",
                    active
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border/80 hover:bg-accent/50"
                  )}
                >
                  <button
                    type="button"
                    disabled={ctx.frozen || ctx.submitting || atCap}
                    onClick={() => {
                      if (ctx.frozen || ctx.submitting) return
                      const next = active
                        ? current.filter((v) => v !== opt.value)
                        : [...current, opt.value]
                      void ctx.setField(block.field, next)
                    }}
                  >
                    <ItemContent>
                      <ItemTitle>{opt.label}</ItemTitle>
                    </ItemContent>
                    {active && (
                      <ItemActions>
                        <Check className="size-4" />
                      </ItemActions>
                    )}
                  </button>
                </Item>
              )
            })}
          </ItemGroup>
        </FieldSet>
      )
    }

    case "toggle": {
      const checked = Boolean(ctx.values[block.field])
      return (
        <Field orientation="horizontal">
          <FieldContent>
            <FieldLabel>{block.label}</FieldLabel>
            <FieldDescription>
              {block.description ??
                (checked
                  ? (block.onLabel ?? "已开启")
                  : (block.offLabel ?? "未开启"))}
            </FieldDescription>
          </FieldContent>
          <Switch
            checked={checked}
            disabled={ctx.frozen || ctx.submitting}
            onCheckedChange={(v) => void ctx.setField(block.field, v)}
          />
        </Field>
      )
    }

    case "range_slider": {
      const raw = ctx.values[block.field]
      const val: [number, number] =
        Array.isArray(raw) && raw.length === 2
          ? [Number(raw[0]), Number(raw[1])]
          : block.defaultValue
      const pre = block.prefix ?? ""
      const suf = block.suffix ?? ""
      return (
        <Field>
          <div className="flex items-baseline justify-between gap-3">
            <FieldContent>
              <FieldLabel>{block.label}</FieldLabel>
              {block.description && (
                <FieldDescription>{block.description}</FieldDescription>
              )}
            </FieldContent>
            <FieldTitle>
              {`${pre}${val[0].toLocaleString()}${suf} — ${pre}${val[1].toLocaleString()}${suf}`}
            </FieldTitle>
          </div>
          <Slider
            min={block.min}
            max={block.max}
            step={block.step ?? 1}
            value={val}
            disabled={ctx.frozen || ctx.submitting}
            onValueChange={(next) => {
              if (next.length === 2) {
                void ctx.setField(block.field, [next[0], next[1]])
              }
            }}
          />
          <div className="flex justify-between">
            <FieldDescription>
              {`${pre}${block.min.toLocaleString()}${suf}`}
            </FieldDescription>
            <FieldDescription>
              {`${pre}${block.max.toLocaleString()}${suf}`}
            </FieldDescription>
          </div>
        </Field>
      )
    }

    case "stepper": {
      const val =
        typeof ctx.values[block.field] === "number"
          ? (ctx.values[block.field] as number)
          : block.defaultValue
      const step = block.step ?? 1
      return (
        <Field orientation="horizontal">
          <FieldContent>
            <FieldLabel>{block.label}</FieldLabel>
            {block.description && (
              <FieldDescription>{block.description}</FieldDescription>
            )}
          </FieldContent>
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="icon-sm"
              className="rounded-full"
              disabled={ctx.frozen || ctx.submitting || val <= block.min}
              onClick={() =>
                void ctx.setField(block.field, Math.max(block.min, val - step))
              }
              aria-label={`减少${block.label}`}
            >
              <Minus />
            </Button>
            <FieldTitle className="min-w-10 justify-center tabular-nums">
              {val}
              {block.unit ?? ""}
            </FieldTitle>
            <Button
              type="button"
              variant="outline"
              size="icon-sm"
              className="rounded-full"
              disabled={ctx.frozen || ctx.submitting || val >= block.max}
              onClick={() =>
                void ctx.setField(block.field, Math.min(block.max, val + step))
              }
              aria-label={`增加${block.label}`}
            >
              <Plus />
            </Button>
          </div>
        </Field>
      )
    }

    case "date_picker": {
      const raw = ctx.values[block.field] as { from: string; to?: string } | null
      const selectedSingle =
        block.mode === "single" ? parseIsoSafe(raw?.from) : undefined
      const selectedRange: DateRange | undefined =
        block.mode === "range" && raw?.from
          ? { from: parseIsoSafe(raw.from), to: parseIsoSafe(raw.to) }
          : undefined

      return (
        <Field orientation="horizontal">
          <FieldContent>
            <FieldLabel>{block.label}</FieldLabel>
            {block.description && (
              <FieldDescription>{block.description}</FieldDescription>
            )}
          </FieldContent>
          <Popover>
            <PopoverTrigger asChild>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="rounded-full px-3.5 font-normal"
                disabled={ctx.frozen || ctx.submitting}
              >
                <CalendarDays />
                <span>{formatDateDisplay(block.mode, raw)}</span>
              </Button>
            </PopoverTrigger>
            <PopoverContent align="end" className="w-auto p-0">
              {block.mode === "single" ? (
                <Calendar
                  mode="single"
                  selected={selectedSingle}
                  onSelect={(d) => {
                    if (d) void ctx.setField(block.field, { from: toIsoDate(d) })
                  }}
                />
              ) : (
                <Calendar
                  mode="range"
                  selected={selectedRange}
                  onSelect={(range) => {
                    if (range?.from) {
                      void ctx.setField(block.field, {
                        from: toIsoDate(range.from),
                        to: range.to ? toIsoDate(range.to) : undefined,
                      })
                    }
                  }}
                />
              )}
            </PopoverContent>
          </Popover>
        </Field>
      )
    }

    case "text_input": {
      const val =
        typeof ctx.values[block.field] === "string"
          ? (ctx.values[block.field] as string)
          : ""
      return (
        <Field>
          <FieldLabel>{block.label}</FieldLabel>
          {block.description && (
            <FieldDescription>{block.description}</FieldDescription>
          )}
          <Input
            className="rounded-full px-4"
            value={val}
            disabled={ctx.frozen || ctx.submitting}
            maxLength={block.maxLength ?? 120}
            placeholder={block.placeholder ?? "输入补充说明…"}
            onChange={(e) => void ctx.setField(block.field, e.target.value)}
          />
        </Field>
      )
    }

    case "rating": {
      const max = block.max ?? 5
      const current =
        typeof ctx.values[block.field] === "number"
          ? (ctx.values[block.field] as number)
          : 0
      return (
        <Field orientation="horizontal">
          <FieldContent>
            {block.label && <FieldLabel>{block.label}</FieldLabel>}
            {block.description && (
              <FieldDescription>{block.description}</FieldDescription>
            )}
          </FieldContent>
          <div
            className="flex items-center gap-1"
            role="radiogroup"
            aria-label={block.label ?? "评分"}
          >
            {Array.from({ length: max }, (_, idx) => {
              const score = idx + 1
              const active = score <= current
              return (
                <Button
                  key={score}
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  disabled={ctx.frozen || ctx.submitting}
                  aria-label={`${score} 星`}
                  onClick={() =>
                    void ctx.setField(block.field, score, block.instantSubmit)
                  }
                >
                  <Star fill={active ? "currentColor" : "none"} />
                </Button>
              )
            })}
            {current > 0 && (
              <FieldDescription>
                {current}/{max}
              </FieldDescription>
            )}
          </div>
        </Field>
      )
    }

    case "actions": {
      const chosen = ctx.values[block.field]
      return (
        <div className="flex flex-wrap items-center justify-end gap-2">
          {block.buttons.map((btn) => {
            const wantsPrimary =
              btn.role !== "secondary" && !ctx.primaryAssigned.current
            if (wantsPrimary) ctx.primaryAssigned.current = true
            const isChosen = ctx.frozen && chosen === btn.value
            return (
              <Button
                key={btn.value}
                type="button"
                size="sm"
                variant={wantsPrimary ? "default" : "outline"}
                className="rounded-full px-4"
                disabled={ctx.frozen || ctx.submitting}
                onClick={() => void ctx.triggerAction(block.field, btn.value)}
              >
                {isChosen && <Check />}
                <span>{btn.label}</span>
              </Button>
            )
          })}
        </div>
      )
    }
  }
}

function RenderNode({
  node,
  ctx,
  depth = 0,
  inGridOrCarousel = false,
}: {
  node: CardNode
  ctx: BlockRenderCtx
  depth?: number
  inGridOrCarousel?: boolean
}) {
  if ("layout" in node) {
    if (node.layout === "grid") {
      const colsClass =
        node.columns === 2
          ? "grid-cols-1 sm:grid-cols-2"
          : "grid-cols-1 sm:grid-cols-3"
      return (
        <div className={`grid gap-4 ${colsClass}`}>
          {node.children.map((child, idx) => (
            <div key={idx} className="min-w-0">
              <RenderNode
                node={child}
                ctx={ctx}
                depth={depth + 1}
                inGridOrCarousel
              />
            </div>
          ))}
        </div>
      )
    }

    if (node.layout === "carousel") {
      return (
        <Carousel opts={{ align: "start" }} className="w-full">
          <CarouselContent>
            {node.children.map((child, idx) => (
              <CarouselItem
                key={idx}
                className="basis-4/5 sm:basis-1/2"
              >
                <RenderNode
                  node={child}
                  ctx={ctx}
                  depth={depth + 1}
                  inGridOrCarousel
                />
              </CarouselItem>
            ))}
          </CarouselContent>
        </Carousel>
      )
    }

    return (
      <div
        className={
          depth === 0 ? "flex flex-col gap-4" : "flex flex-col gap-3"
        }
      >
        {node.children.map((child, idx) => (
          <RenderNode
            key={idx}
            node={child}
            ctx={ctx}
            depth={depth + 1}
            inGridOrCarousel={inGridOrCarousel}
          />
        ))}
      </div>
    )
  }

  return (
    <RenderBlock
      block={node}
      ctx={ctx}
      inGridOrCarousel={inGridOrCarousel}
    />
  )
}

export interface CardRendererProps {
  /** Accepts either a typed CardSpec or unknown JSON from R — always validated at runtime. */
  spec: unknown
  submitted?: CardSubmission | null
  highlighted?: boolean
  onSubmit?: CardSubmitHandler
}

export function CardRenderer({
  spec: rawSpec,
  submitted = null,
  highlighted = false,
  onSubmit,
}: CardRendererProps) {
  const validated = React.useMemo(() => validateCardSpec(rawSpec), [rawSpec])
  const spec = validated.spec

  const [draftValues, setDraftValues] = React.useState<CardValues>(() =>
    extractInitialValues(spec)
  )
  const [submitting, setSubmitting] = React.useState(false)
  const submittingRef = React.useRef(false)
  const [failedSubmission, setFailedSubmission] =
    React.useState<CardSubmission | null>(null)

  React.useEffect(() => {
    setDraftValues(extractInitialValues(spec))
    setFailedSubmission(null)
    setSubmitting(false)
    submittingRef.current = false
  }, [spec])

  const frozen = Boolean(submitted)
  React.useEffect(() => {
    if (frozen) setFailedSubmission(null)
  }, [frozen])

  const effectiveValues = submitted ? submitted.values : draftValues

  const submitWithRollback = React.useCallback(
    async (
      previousValues: CardValues,
      nextValues: CardValues,
      submission: CardSubmission
    ) => {
      if (frozen || submittingRef.current) return
      if (!onSubmit) {
        setDraftValues(nextValues)
        setFailedSubmission(null)
        return
      }
      submittingRef.current = true
      setSubmitting(true)
      try {
        const result = await runCardSubmitWithRollback({
          previousValues,
          nextValues,
          submission,
          onSubmit,
        })
        setDraftValues(result.values)
        setFailedSubmission(result.failedSubmission)
      } finally {
        submittingRef.current = false
        setSubmitting(false)
      }
    },
    [frozen, onSubmit]
  )

  const handleFieldChange = React.useCallback(
    async (field: string, value: CardFieldValue, instantSubmit?: boolean) => {
      if (frozen || submittingRef.current) return
      const next = { ...draftValues, [field]: value }
      if (!instantSubmit) {
        setDraftValues(next)
        setFailedSubmission(null)
        return
      }
      const submission = buildCardSubmission(spec, next, field)
      await submitWithRollback(draftValues, next, submission)
    },
    [draftValues, frozen, spec, submitWithRollback]
  )

  const handleTriggerAction = React.useCallback(
    async (field: string, value: string) => {
      if (frozen || submittingRef.current) return
      const next = { ...draftValues, [field]: value }
      const submission = buildCardSubmission(spec, next, field)
      await submitWithRollback(draftValues, next, submission)
    },
    [draftValues, frozen, spec, submitWithRollback]
  )

  const handleConfirmSubmit = React.useCallback(async () => {
    if (frozen || submittingRef.current || !onSubmit) return
    const submission = buildCardSubmission(spec, draftValues)
    await submitWithRollback(draftValues, draftValues, submission)
  }, [draftValues, frozen, onSubmit, spec, submitWithRollback])

  const handleRetryFailed = React.useCallback(async () => {
    if (frozen || submittingRef.current || !failedSubmission) return
    await submitWithRollback(
      draftValues,
      failedSubmission.values,
      failedSubmission
    )
  }, [draftValues, failedSubmission, frozen, submitWithRollback])

  const showFooterSubmit = !validated.degraded && needsFooterSubmit(spec)
  const livePreview = React.useMemo(
    () =>
      showFooterSubmit ? buildCardSubmission(spec, effectiveValues).summary : "",
    [effectiveValues, showFooterSubmit, spec]
  )

  let leadingHeading: HeadingBlock | null = null
  let bodyNode: CardNode | null = spec.body

  if (
    "layout" in spec.body &&
    spec.body.layout === "stack" &&
    spec.body.children.length > 0
  ) {
    const first = spec.body.children[0]
    if (!("layout" in first) && first.type === "heading") {
      leadingHeading = first
      const rest = spec.body.children.slice(1)
      bodyNode = rest.length > 0 ? { ...spec.body, children: rest } : null
    }
  } else if (!("layout" in spec.body) && spec.body.type === "heading") {
    leadingHeading = spec.body
    bodyNode = null
  }

  const ctx: BlockRenderCtx = {
    values: effectiveValues,
    frozen,
    submitting,
    primaryAssigned: { current: showFooterSubmit && !frozen },
    setField: handleFieldChange,
    triggerAction: handleTriggerAction,
  }

  const hasFooter = showFooterSubmit || frozen || Boolean(failedSubmission)

  return (
    <CardTray>
      <Card
        data-slot="lavender-card"
        data-card-id={spec.id}
        data-frozen={frozen ? "true" : "false"}
        data-degraded={validated.degraded ? "true" : "false"}
        data-highlighted={highlighted ? "true" : undefined}
        className={CARD_TRAY_SURFACE_CLASS}
      >
        {leadingHeading && (
          <CardHeader
            className={
              bodyNode || hasFooter ? "border-b border-border pb-4" : undefined
            }
          >
            <CardTitle className="text-[15.5px] font-semibold leading-snug tracking-[-0.01em]">
              {leadingHeading.title}
            </CardTitle>
            {leadingHeading.subtitle && (
              <CardDescription>{leadingHeading.subtitle}</CardDescription>
            )}
            {leadingHeading.meta && (
              <CardAction>
                <CardDescription>{leadingHeading.meta}</CardDescription>
              </CardAction>
            )}
          </CardHeader>
        )}

        {bodyNode && (
          <CardContent>
            <RenderNode node={bodyNode} ctx={ctx} depth={0} />
          </CardContent>
        )}

        {hasFooter && (
          <CardFooter className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-4">
            <div className="flex min-w-0 flex-1 items-center gap-2">
              {frozen && submitted ? (
                <>
                  <Badge variant="secondary">
                    <Check />
                    <span>已按纯文本发送</span>
                  </Badge>
                  <CardDescription className="truncate">
                    {submitted.summary}
                  </CardDescription>
                </>
              ) : failedSubmission ? (
                <>
                  <Badge variant="destructive">
                    <span>发送失败</span>
                  </Badge>
                  <CardDescription className="truncate">
                    未提交：{failedSubmission.summary}
                  </CardDescription>
                </>
              ) : showFooterSubmit ? (
                <CardDescription className="truncate">
                  {livePreview}
                </CardDescription>
              ) : null}
            </div>

            {!frozen && (failedSubmission || showFooterSubmit) && (
              <div className="flex shrink-0 items-center gap-2">
                {failedSubmission ? (
                  <Button
                    type="button"
                    size="sm"
                    variant={showFooterSubmit ? "default" : "outline"}
                    className="rounded-full px-4"
                    disabled={submitting}
                    onClick={() => void handleRetryFailed()}
                  >
                    {submitting ? "发送中…" : "重试"}
                  </Button>
                ) : (
                  <Button
                    type="button"
                    size="sm"
                    className="rounded-full px-4"
                    disabled={submitting}
                    onClick={() => void handleConfirmSubmit()}
                  >
                    {submitting ? "发送中…" : (spec.submitLabel ?? "确定")}
                  </Button>
                )}
              </div>
            )}
          </CardFooter>
        )}
      </Card>
    </CardTray>
  )
}
