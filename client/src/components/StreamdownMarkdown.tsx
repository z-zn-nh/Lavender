/**
 * Adapted from Pine (https://github.com/pmndre/pine, commit 2f42823d),
 * desktop/src/markdown.tsx (Radix Collapsible & Lavender mention/KaTeX support).
 * MIT License, Copyright (c) 2026 Paul Henschel.
 * See client/THIRD_PARTY_NOTICES.md for the full license text.
 */
import { createCodePlugin, type HighlightResult } from "@streamdown/code";
import katex from "katex";
import { ArrowRightIcon, ChevronRightIcon, FileCodeIcon } from "lucide-react";
import {
	Children,
	createContext,
	createElement,
	Fragment,
	isValidElement,
	memo,
	useContext,
	useState,
	type ComponentProps,
	type CSSProperties,
	type ReactNode,
} from "react";
import rehypeRaw from "rehype-raw";
import rehypeSanitize, { defaultSchema } from "rehype-sanitize";
import {
	defaultComponents,
	Streamdown,
	useIsCodeFenceIncomplete,
	type Components,
	type ControlsConfig,
	type ExtraProps,
} from "streamdown";
import {
	CodeBlock,
	CodeBlockActions,
	CodeBlockContent,
	CodeBlockCopyButton,
	CodeBlockHeader,
	CodeBlockLine,
	CodeBlockTitle,
} from "@/components/ai-elements/code-block";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Kbd } from "@/components/ui/kbd";
import { ScrollArea, ScrollBar } from "@/components/ui/scroll-area";
import { Separator } from "@/components/ui/separator";
import {
	Table,
	TableBody,
	TableCaption,
	TableCell,
	TableFooter,
	TableHead,
	TableHeader,
	TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { splitTaskMentions } from "../chatMentions.ts";
import { MENTION_CHIP_CLASS, splitProseMath } from "../markdown.ts";

interface HastNode {
	type: string;
	tagName?: string;
	value?: string;
	properties?: Record<string, unknown>;
	children?: HastNode[];
}

/**
 * Strict sanitization schema adapted from Pine's CLEAN policy:
 * no scripts, styles, forms, frames, svg, media tags, or inline styles/ids;
 * allows data:image/* inline images, details/summary, kbd, and data-task/data-footnotes.
 */
export const CLEAN = {
	...defaultSchema,
	tagNames: (defaultSchema.tagNames ?? []).filter(
		(tag) =>
			![
				"script",
				"style",
				"form",
				"input",
				"button",
				"select",
				"textarea",
				"iframe",
				"frame",
				"frameset",
				"object",
				"embed",
				"svg",
				"audio",
				"video",
				"source",
			].includes(tag),
	),
	attributes: {
		...defaultSchema.attributes,
		"*": ["title", "dir", "lang"],
		a: ["href", "title"],
		img: ["src", "alt", "title"],
		code: [["className", /^language-[\w-]+$/], "dataBlock", "dataMath", "metastring"],
		details: ["open"],
		li: ["dataTask"],
		section: ["dataFootnotes"],
		ol: ["start"],
		td: ["align", "colSpan", "rowSpan"],
		th: ["align", "colSpan", "rowSpan"],
	},
	protocols: {
		...defaultSchema.protocols,
		href: ["http", "https", "mailto"],
		src: ["http", "https", "data"],
	},
};

function quietFootnotes() {
	const walk = (node: HastNode) => {
		if (node.tagName === "section" && node.properties?.dataFootnotes !== undefined) {
			node.children = (node.children ?? []).map((child) =>
				child.tagName === "h2" && child.properties?.id === "footnote-label"
					? { type: "element", tagName: "hr", properties: {}, children: [] }
					: child,
			);
		}
		node.children?.forEach(walk);
	};
	return walk;
}

function taskBoxes() {
	const isBox = (node: HastNode) => node.tagName === "input" && node.properties?.type === "checkbox";
	const walk = (node: HastNode) => {
		if (node.tagName === "li") {
			const first = node.children?.find((child) => child.type === "element");
			const box =
				first && isBox(first)
					? first
					: first?.tagName === "p"
						? first.children?.find(isBox)
						: undefined;
			if (box) {
				node.properties = { ...node.properties, dataTask: box.properties?.checked ? "done" : "todo" };
				const drop = (parent: HastNode) => {
					parent.children = parent.children?.filter((child) => child !== box);
				};
				drop(node);
				if (first && first !== box) drop(first);
			}
		}
		node.children?.forEach(walk);
	};
	return walk;
}

const ESCAPED_DOLLAR = "\uE000\uE001\uF8FF";
const MATH_SKIP_TAGS = new Set(["code", "pre", "kbd", "script", "style"]);

function restoreEscapedDollar(value: string, inMath: boolean): string {
	return value.includes(ESCAPED_DOLLAR) ? value.split(ESCAPED_DOLLAR).join(inMath ? "\\$" : "$") : value;
}

/**
 * Shields odd-backslash `\$` outside fenced code blocks and inline code spans
 * so CommonMark does not strip the escape before `splitProseMath` runs.
 */
function shieldEscapedDollars(source: string): string {
	if (!source.includes("\\$") || source.includes(ESCAPED_DOLLAR)) return source;

	let out = "";
	let cursor = 0;
	let pos = 0;
	let fenceChar = "";
	let fenceLen = 0;
	let atLineStart = true;

	while (pos < source.length) {
		if (atLineStart) {
			let indent = 0;
			while (indent < 3 && source[pos + indent] === " ") indent += 1;
			const ch = source[pos + indent];
			if (ch === "`" || ch === "~") {
				let run = 0;
				while (source[pos + indent + run] === ch) run += 1;
				if (run >= 3) {
					const nl = source.indexOf("\n", pos + indent + run);
					const lineEnd = nl === -1 ? source.length : nl + 1;
					if (!fenceChar) {
						const info = source.slice(pos + indent + run, nl === -1 ? source.length : nl);
						if (ch === "~" || !info.includes("`")) {
							fenceChar = ch;
							fenceLen = run;
							pos = lineEnd;
							atLineStart = true;
							continue;
						}
					} else if (ch === fenceChar && run >= fenceLen) {
						const tail = source.slice(pos + indent + run, nl === -1 ? source.length : nl);
						if (tail.trim() === "") {
							fenceChar = "";
							fenceLen = 0;
							pos = lineEnd;
							atLineStart = true;
							continue;
						}
					}
				}
			}
			if (fenceChar) {
				const nl = source.indexOf("\n", pos);
				pos = nl === -1 ? source.length : nl + 1;
				atLineStart = true;
				continue;
			}
			atLineStart = false;
		}

		const ch = source[pos];
		if (ch === "\n") {
			pos += 1;
			atLineStart = true;
			continue;
		}
		if (ch === "`") {
			let ticks = 1;
			while (source[pos + ticks] === "`") ticks += 1;
			let search = pos + ticks;
			let closed = -1;
			while (search < source.length) {
				const idx = source.indexOf("`", search);
				if (idx === -1) break;
				let closeTicks = 1;
				while (source[idx + closeTicks] === "`") closeTicks += 1;
				if (closeTicks === ticks) {
					closed = idx + closeTicks;
					break;
				}
				search = idx + closeTicks;
			}
			pos = closed === -1 ? pos + ticks : closed;
			continue;
		}
		if (ch === "$") {
			let bs = 0;
			while (pos - 1 - bs >= cursor && source[pos - 1 - bs] === "\\") bs += 1;
			if (bs % 2 === 1) {
				out += source.slice(cursor, pos - 1) + ESCAPED_DOLLAR;
				cursor = pos + 1;
			}
		}
		pos += 1;
	}

	if (cursor === 0) return source;
	return out + source.slice(cursor);
}

/**
 * Runs after `rehypeSanitize` so raw HTML cannot spoof `data-math` spans.
 * Uses `splitProseMath` from `markdown.ts` to enforce currency-exclusion and
 * `\$` escape rules on prose text nodes while keeping code nodes untouched.
 */
function mathAndRestoreDollars() {
	const walk = (node: HastNode, inSkipped: boolean) => {
		const skip = inSkipped || (node.type === "element" && node.tagName !== undefined && MATH_SKIP_TAGS.has(node.tagName));
		if (node.properties) {
			for (const [key, val] of Object.entries(node.properties)) {
				if (typeof val === "string" && val.includes(ESCAPED_DOLLAR)) {
					node.properties[key] = restoreEscapedDollar(val, false);
				}
			}
		}
		if (!node.children || node.children.length === 0) return;

		if (skip) {
			for (const child of node.children) {
				if (child.type === "text" && typeof child.value === "string" && child.value.includes(ESCAPED_DOLLAR)) {
					child.value = restoreEscapedDollar(child.value, false);
				} else {
					walk(child, true);
				}
			}
			return;
		}

		const nextChildren: HastNode[] = [];
		let changed = false;
		for (const child of node.children) {
			if (child.type === "text" && typeof child.value === "string") {
				const raw = child.value;
				if (!raw.includes("$") && !raw.includes(ESCAPED_DOLLAR)) {
					nextChildren.push(child);
					continue;
				}
				const segments = splitProseMath(raw);
				if (segments.length === 1 && segments[0].type === "text") {
					const restored = restoreEscapedDollar(segments[0].value, false);
					if (restored !== raw) {
						nextChildren.push({ type: "text", value: restored });
						changed = true;
					} else {
						nextChildren.push(child);
					}
					continue;
				}
				changed = true;
				for (const seg of segments) {
					if (seg.type === "text") {
						const restored = restoreEscapedDollar(seg.value, false);
						if (restored) nextChildren.push({ type: "text", value: restored });
					} else {
						const latex = restoreEscapedDollar(seg.value, true);
						nextChildren.push({
							type: "element",
							tagName: "span",
							properties: { dataMath: seg.type === "math-block" ? "block" : "inline" },
							children: [{ type: "text", value: latex }],
						});
					}
				}
			} else {
				walk(child, false);
				nextChildren.push(child);
			}
		}
		if (changed) {
			node.children = nextChildren;
		}
	};
	return (tree: HastNode) => walk(tree, false);
}

const REHYPE = [rehypeRaw, quietFootnotes, taskBoxes, [rehypeSanitize, CLEAN], mathAndRestoreDollars] as const;

const isWeb = (url: string) => /^https?:\/\//i.test(url);
const DATA_IMAGE = /^data:image\/(png|jpeg|gif|webp);base64,/i;
const FOCUS = "rounded-sm outline-none focus-visible:ring-1 focus-visible:ring-ring";
const MAX_MATH_LENGTH = 4096;

const MentionContext = createContext<readonly string[] | undefined>(undefined);

function shortUrl(url: string, max: number): string {
	return url.length <= max ? url : `${url.slice(0, max - 1)}…`;
}

type Node = ExtraProps["node"];
const textOf = (node: Node | { type: string; value?: string; children?: unknown[] }): string => {
	if (!node) return "";
	if (node.type === "text") return (node as { value?: string }).value ?? "";
	return ((node as { children?: Node[] }).children ?? []).map(textOf).join("");
};

function renderMathString(latex: string, displayMode: boolean): string | null {
	const trimmed = latex.trim();
	if (!trimmed || trimmed.length > MAX_MATH_LENGTH) return null;
	try {
		return katex.renderToString(trimmed, {
			displayMode,
			throwOnError: false,
			strict: "ignore",
			trust: false,
			output: "html",
		});
	} catch {
		return null;
	}
}

function renderMentionsInString(text: string, mentionTitles: readonly string[] | undefined, prefix: string): ReactNode {
	if (!mentionTitles || mentionTitles.length === 0 || !text.includes("@")) return text;
	const segments = splitTaskMentions(text, mentionTitles);
	if (segments.length <= 1 && !segments[0]?.isMention) return text;
	return segments.map((seg, idx) =>
		seg.isMention ? (
			<span key={`${prefix}-m-${idx}`} className={MENTION_CHIP_CLASS}>
				{seg.text}
			</span>
		) : (
			<Fragment key={`${prefix}-t-${idx}`}>{seg.text}</Fragment>
		),
	);
}

function enhanceChildren(children: ReactNode, mentionTitles: readonly string[] | undefined): ReactNode {
	if (!mentionTitles || mentionTitles.length === 0) return children;
	return Children.map(children, (child, i) => {
		if (typeof child === "string") return renderMentionsInString(child, mentionTitles, `c${i}`);
		return child;
	});
}

function Link({ href, children, node }: ComponentProps<"a"> & ExtraProps) {
	const url = typeof href === "string" ? href : "";
	const shown = textOf(node).trim();
	if (url.startsWith("#user-content-fnref-")) return null;
	if (url.startsWith("#")) return <>{children}</>;
	if (!isWeb(url)) {
		return <span>{url && shown !== url ? <>{children} ({url})</> : children}</span>;
	}
	const plain = shown === url || shown === url.replace(/^https?:\/\//, "").replace(/\/$/, "");
	return (
		<>
			<a
				href={url}
				data-href={url}
				target="_blank"
				rel="noreferrer"
				className={cn(
					"cursor-pointer text-link underline decoration-link/40 underline-offset-2 transition-colors hover:decoration-link",
					FOCUS,
				)}
			>
				{children}
			</a>
			{plain ? null : (
				<a
					href={url}
					data-target=""
					target="_blank"
					rel="noreferrer"
					className={cn(
						"ml-1 inline cursor-pointer font-mono text-xs text-faint wrap-anywhere hover:text-muted-foreground",
						FOCUS,
					)}
				>
					<ArrowRightIcon className="mr-1 inline size-3" aria-hidden />
					{shortUrl(url.replace(/^https?:\/\//, ""), 72)}
				</a>
			)}
		</>
	);
}

function Picture({ src, alt }: ComponentProps<"img"> & ExtraProps) {
	const url = typeof src === "string" ? src : "";
	const words = alt ?? "";
	if (DATA_IMAGE.test(url)) {
		return (
			<span className="my-2.5 block max-w-md">
				<img
					src={url}
					alt={words}
					draggable={false}
					className="block max-h-80 max-w-full rounded-md border border-border"
				/>
				{words ? <span className="mt-1 block text-xs text-faint">{words}</span> : null}
			</span>
		);
	}
	if (isWeb(url)) {
		return (
			<a
				href={url}
				target="_blank"
				rel="noreferrer"
				className={cn(
					"inline-flex max-w-full items-center gap-1 rounded-md border border-border px-2 py-0.5 text-xs text-muted-foreground hover:bg-muted hover:text-foreground",
					FOCUS,
				)}
			>
				<span className="truncate">{words ? `${words} · ${shortUrl(url, 64)}` : shortUrl(url, 72)}</span>
			</a>
		);
	}
	return <>{words || url}</>;
}

function Details({ open, children }: ComponentProps<"details"> & ExtraProps) {
	const parts = Children.toArray(children);
	const isSummary = (part: ReactNode) =>
		isValidElement<ExtraProps>(part) && part.props.node?.tagName === "summary";
	return (
		<Collapsible
			defaultOpen={open !== undefined && open !== false}
			data-details=""
			className="my-3 rounded-lg border border-border px-3"
		>
			{parts.filter(isSummary)}
			<CollapsibleContent className="pb-2.5">{parts.filter((part) => !isSummary(part))}</CollapsibleContent>
		</Collapsible>
	);
}

function Summary({ children }: ComponentProps<"summary"> & ExtraProps) {
	return (
		<CollapsibleTrigger
			className={cn(
				"group flex w-full cursor-pointer items-center gap-1 py-2 text-left text-sm font-medium text-muted-foreground select-none hover:text-foreground",
				FOCUS,
			)}
		>
			<ChevronRightIcon
				className="size-4 shrink-0 transition-transform group-data-[state=open]:rotate-90"
				aria-hidden
			/>
			{children}
		</CollapsibleTrigger>
	);
}

const DefaultCode = defaultComponents.code as React.ComponentType<ComponentProps<"code"> & ExtraProps>;

/**
 * Pine's unified --code-* Shiki theme: reads CSS variables from src/index.css so
 * light and dark themes share one highlighter theme with zero hardcoded colors.
 */
const v = (name: string) => `var(--code-${name})`;
export const CODE_THEME = {
	name: "pine-code",
	type: "dark" as const,
	fg: v("text"),
	bg: "transparent",
	colors: { "editor.foreground": v("text"), "editor.background": "transparent" },
	settings: [
		{ settings: { foreground: v("text") } },
		{ scope: ["comment", "punctuation.definition.comment"], settings: { foreground: v("comment"), fontStyle: "italic" } },
		{ scope: ["meta.decorator", "meta.preprocessor"], settings: { foreground: v("meta") } },
		{ scope: ["keyword", "storage"], settings: { foreground: v("keyword") } },
		{ scope: ["storage.type"], settings: { foreground: v("definition") } },
		{ scope: ["keyword.control"], settings: { foreground: v("control") } },
		{
			scope: [
				"storage.modifier",
				"keyword.operator.new",
				"keyword.operator.expression",
				"variable.language.this",
				"variable.language.self",
			],
			settings: { foreground: v("modifier") },
		},
		{ scope: ["string", "punctuation.definition.string"], settings: { foreground: v("string") } },
		{ scope: ["string.regexp", "constant.character.escape"], settings: { foreground: v("regexp") } },
		{
			scope: ["constant.numeric", "constant.language.boolean", "constant.other", "markup.underline.link"],
			settings: { foreground: v("literal") },
		},
		{
			scope: ["constant.language.null", "constant.language.undefined", "constant.language.nil"],
			settings: { foreground: v("null") },
		},
		{
			scope: ["variable", "variable.other.property", "meta.object-literal.key", "support.type.property-name"],
			settings: { foreground: v("name") },
		},
		{ scope: ["entity.other.attribute-name"], settings: { foreground: v("attribute") } },
		{
			scope: ["entity.name.function", "support.function", "meta.function-call entity.name.function"],
			settings: { foreground: v("call") },
		},
		{
			scope: [
				"meta.definition.function entity.name.function",
				"meta.function entity.name.function",
				"entity.name.class",
				"entity.name.type.class",
			],
			settings: { foreground: v("function") },
		},
		{ scope: ["entity.name.type", "support.type", "support.class"], settings: { foreground: v("type") } },
		{ scope: ["entity.name.namespace", "entity.name.module"], settings: { foreground: v("namespace") } },
		{ scope: ["entity.name.tag"], settings: { foreground: v("tag") } },
		{ scope: ["markup.heading", "entity.name.section"], settings: { foreground: v("heading"), fontStyle: "bold" } },
		{ scope: ["markup.italic", "markup.bold"], settings: { foreground: v("emphasis") } },
		{ scope: ["markup.inserted"], settings: { foreground: v("inserted") } },
		{ scope: ["markup.deleted"], settings: { foreground: v("deleted") } },
		{ scope: ["punctuation"], settings: { foreground: v("punctuation") } },
		{ scope: ["keyword.operator"], settings: { foreground: v("operator") } },
	],
};

const CODE_THEMES: [typeof CODE_THEME, typeof CODE_THEME] = [CODE_THEME, CODE_THEME];
const PLUGINS = { code: createCodePlugin({ themes: CODE_THEMES }) };
const CONTROLS: ControlsConfig = { code: { copy: true, download: false }, table: false, mermaid: false, image: false };
const LINK_SAFETY = { enabled: false } as const;

function useCodeLines(code: string, language: string, incomplete: boolean): ReactNode[] {
	const [late, setLate] = useState<{ code: string; tokens: HighlightResult } | undefined>();
	const known = language !== "" && PLUGINS.code.supportsLanguage(language as never);
	const now = known
		? PLUGINS.code.highlight(
				{ code, language: language as never, themes: CODE_THEMES, isIncomplete: incomplete },
				(tokens) => setLate({ code, tokens }),
			)
		: null;
	const tokens = now ?? (late?.code === code ? late.tokens : undefined);
	if (!tokens) return code.split("\n");
	return tokens.tokens.map((line) =>
		line.map((token, i) => {
			const raw = (token.htmlStyle ?? {}) as Record<string, string>;
			const tokenStyle: CSSProperties = {
				color: raw.color,
				fontStyle: raw["--shiki-dark-font-style"],
			};
			return (
				<span key={i} style={tokenStyle}>
					{token.content}
				</span>
			);
		}),
	);
}

function AnswerCode({ code, language, file }: { code: string; language: string; file?: string }) {
	const incomplete = useIsCodeFenceIncomplete();
	const lines = useCodeLines(code, language, incomplete);
	const isDiff = language === "diff";
	return (
		<CodeBlock data-language={language || undefined} className="my-2">
			<CodeBlockHeader>
				{file ? (
					<CodeBlockTitle>
						<FileCodeIcon />
						{file}
					</CodeBlockTitle>
				) : (
					<CodeBlockTitle>{language || "text"}</CodeBlockTitle>
				)}
				<CodeBlockActions>
					<CodeBlockCopyButton value={code} />
				</CodeBlockActions>
			</CodeBlockHeader>
			<CodeBlockContent>
				{isDiff
					? code.split("\n").map((rawLine, i) => {
							const variant =
								rawLine.startsWith("+") && !rawLine.startsWith("+++")
									? "added"
									: rawLine.startsWith("-") && !rawLine.startsWith("---")
										? "removed"
										: rawLine.startsWith("@@")
											? "highlighted"
											: "default";
							return (
								<CodeBlockLine key={i} variant={variant}>
									{rawLine}
								</CodeBlockLine>
							);
						})
					: lines.map((line, i) => <CodeBlockLine key={i}>{line}</CodeBlockLine>)}
			</CodeBlockContent>
		</CodeBlock>
	);
}

function Code(props: ComponentProps<"code"> & ExtraProps) {
	if (!("data-block" in props)) return createElement(DefaultCode, props);
	const language = /(?:^|\s)language-(\S+)/.exec(props.className ?? "")?.[1]?.toLowerCase() ?? "";
	const meta = (props as { metastring?: unknown }).metastring;
	const title = typeof meta === "string" ? /\btitle=(?:"([^"]*)"|'([^']*)'|(\S+))/.exec(meta) : null;
	return (
		<AnswerCode
			code={textOf(props.node).replace(/\n$/, "")}
			language={language}
			file={(title?.[1] ?? title?.[2] ?? title?.[3])?.trim() || undefined}
		/>
	);
}

function AnswerTable({ node: _, className, ...props }: ComponentProps<"table"> & ExtraProps) {
	return (
		<ScrollArea className="my-2 *:data-[slot=scroll-area-viewport]:scroll-fade-x **:data-[slot=table-container]:overflow-visible">
			<div className="min-w-fit">
				<Table className={cn("wrap-break-word [&_:is(a,code)]:wrap-anywhere", className)} {...props} />
			</div>
			<ScrollBar orientation="horizontal" />
		</ScrollArea>
	);
}

function AnswerCell({ node: _, className, children, ...props }: ComponentProps<"td"> & ExtraProps) {
	const mentionTitles = useContext(MentionContext);
	return (
		<TableCell className={cn("align-top whitespace-normal", className)} {...props}>
			{enhanceChildren(children, mentionTitles)}
		</TableCell>
	);
}

function Paragraph({ node: _, className, children, ...props }: ComponentProps<"p"> & ExtraProps) {
	const mentionTitles = useContext(MentionContext);
	return (
		<p className={cn("leading-relaxed", className)} {...props}>
			{enhanceChildren(children, mentionTitles)}
		</p>
	);
}

function List({ node: _, className, ...props }: ComponentProps<"ul"> & ExtraProps) {
	return <ul className={cn("ml-6 list-disc [&>li]:mt-1.5", className)} {...props} />;
}

function NumberedList({ node: _, className, ...props }: ComponentProps<"ol"> & ExtraProps) {
	return <ol className={cn("ml-6 list-decimal [&>li]:mt-1.5", className)} {...props} />;
}

function ListItem({
	node: _,
	className,
	children,
	...props
}: ComponentProps<"li"> & ExtraProps & { "data-task"?: "done" | "todo" }) {
	const mentionTitles = useContext(MentionContext);
	const task = props["data-task"];
	const enhanced = enhanceChildren(children, mentionTitles);
	if (task) {
		return (
			<li className={cn("-ms-6 flex list-none items-start gap-2", className)} {...props}>
				<span className="flex h-lh items-center">
					<Checkbox
						checked={task === "done"}
						disabled
						aria-label={task === "done" ? "已完成" : "待办"}
					/>
				</span>
				<div className="min-w-0 flex-1 [&>p:not(:first-child)]:mt-2">{enhanced}</div>
			</li>
		);
	}
	return (
		<li className={cn("[&>p:not(:first-child)]:mt-2", className)} {...props}>
			{enhanced}
		</li>
	);
}

function Quote({ node: _, className, children, ...props }: ComponentProps<"blockquote"> & ExtraProps) {
	const mentionTitles = useContext(MentionContext);
	return (
		<blockquote className={cn("flex flex-col gap-2 border-s-2 border-border ps-4 text-muted-foreground", className)} {...props}>
			{enhanceChildren(children, mentionTitles)}
		</blockquote>
	);
}

const HEADING = {
	h1: "mt-6 text-2xl leading-tight font-semibold tracking-tight",
	h2: "mt-6 border-b border-border pb-1.5 text-xl leading-tight font-semibold tracking-tight",
	h3: "mt-5 text-lg leading-snug font-semibold tracking-tight",
	h4: "mt-4 text-read font-semibold",
	h5: "mt-4 text-read font-semibold",
	h6: "mt-4 text-read font-semibold text-muted-foreground",
} as const;

function heading(Tag: keyof typeof HEADING) {
	return function Heading({ node: _, className, children, ...props }: ComponentProps<"h1"> & ExtraProps) {
		const mentionTitles = useContext(MentionContext);
		return (
			<Tag className={cn("scroll-mt-4 text-balance first:mt-0", HEADING[Tag], className)} {...props}>
				{enhanceChildren(children, mentionTitles)}
			</Tag>
		);
	};
}

function KeyName({ node: _, ...props }: ComponentProps<"kbd"> & ExtraProps) {
	return <Kbd {...props} />;
}

function Strong({ node: _, children, ...props }: ComponentProps<"strong"> & ExtraProps) {
	const mentionTitles = useContext(MentionContext);
	return (
		<strong className="font-semibold" {...props}>
			{enhanceChildren(children, mentionTitles)}
		</strong>
	);
}

function Rule() {
	return <Separator className="my-3" />;
}

function Section({
	node: _,
	className,
	...props
}: ComponentProps<"section"> & ExtraProps & { "data-footnotes"?: unknown }) {
	return (
		<section
			className={cn(props["data-footnotes"] !== undefined && "text-sm text-muted-foreground", className)}
			{...props}
		/>
	);
}

function Span({
	node,
	children,
	...props
}: ComponentProps<"span"> & ExtraProps & { "data-math"?: string }) {
	const mode = props["data-math"];
	if (mode === "inline" || mode === "block") {
		const latex = textOf(node);
		const html = renderMathString(latex, mode === "block");
		if (html) {
			return (
				<span
					data-slot={mode === "block" ? "markdown-math-block" : "markdown-math-inline"}
					className={
						mode === "block"
							? "my-2 block max-w-full overflow-x-auto py-1 text-center text-foreground"
							: "align-baseline text-foreground"
					}
					dangerouslySetInnerHTML={{ __html: html }}
				/>
			);
		}
		return <>{mode === "block" ? `$$${latex}$$` : `$${latex}$`}</>;
	}
	return <span {...props}>{children}</span>;
}

function bare<P extends object>(Part: React.ComponentType<P>) {
	return function Bare({ node: _, ...props }: P & ExtraProps) {
		return <Part {...(props as P)} />;
	};
}

const COMPONENTS: Components = {
	a: Link,
	img: Picture,
	p: Paragraph,
	span: Span,
	details: Details,
	summary: Summary,
	code: Code,
	ul: List,
	ol: NumberedList,
	li: ListItem,
	blockquote: Quote,
	h1: heading("h1"),
	h2: heading("h2"),
	h3: heading("h3"),
	h4: heading("h4"),
	h5: heading("h5"),
	h6: heading("h6"),
	kbd: KeyName,
	strong: Strong,
	hr: Rule,
	section: Section,
	table: AnswerTable,
	thead: bare(TableHeader),
	tbody: bare(TableBody),
	tfoot: bare(TableFooter),
	tr: bare(TableRow),
	th: bare(TableHead),
	td: AnswerCell,
	caption: bare(TableCaption),
};

const LOOK = "markdown cursor-auto select-text text-read wrap-anywhere space-y-2.5";

export const StreamdownMarkdown = memo(function StreamdownMarkdown({
	text,
	live = false,
	mentionTitles,
	className,
}: {
	text: string;
	live?: boolean;
	mentionTitles?: readonly string[];
	className?: string;
}): ReactNode {
	const shielded = shieldEscapedDollars(text);
	return (
		<MentionContext.Provider value={mentionTitles}>
			<Streamdown
				data-slot="markdown"
				data-live={live || undefined}
				className={cn(LOOK, className)}
				caret="block"
				rehypePlugins={REHYPE as never}
				components={COMPONENTS}
				plugins={PLUGINS}
				controls={CONTROLS}
				linkSafety={LINK_SAFETY}
				shikiTheme={CODE_THEMES}
				isAnimating={live}
				lineNumbers={false}
			>
				{shielded}
			</Streamdown>
		</MentionContext.Provider>
	);
});
