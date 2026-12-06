import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const clientRoot = path.resolve(__dirname, "..");
const srcRoot = path.join(clientRoot, "src");
const uiDir = path.join(srcRoot, "components", "ui");

const SCAN_EXTENSIONS = new Set([".ts", ".tsx", ".css"]);

const RULES = [
  {
    id: "arbitrary-font-size",
    label: "Arbitrary font size (text-[Npx])",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /\btext-\[\d+(?:\.\d+)?(?:px|rem|em|pt)\]/g,
  },
  {
    id: "arbitrary-radius",
    label: "Arbitrary or disallowed radius (rounded-[..]/rounded-2xl)",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /\brounded(?:-[trblse]{1,2})?-\[[^\]]+\]|\brounded-2xl\b/g,
  },
  {
    id: "arbitrary-size",
    label: "Arbitrary sizing (h-[..]/w-[..]/size-[..]/max-w-[Npx])",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /(?<![-\w])(?:h|min-h|max-h|w|min-w|size)-\[[^\]]+\]|(?<![-\w])max-w-\[\d+(?:\.\d+)?px\]/g,
  },
  {
    id: "native-control",
    label: "Native HTML control tag (<button>/<input>/<select>/<textarea>/<details>)",
    extensions: new Set([".ts", ".tsx"]),
    regex: /<(?:button|input|select|textarea|details)\b/g,
  },
  {
    id: "inline-style",
    label: "Inline style={{",
    extensions: new Set([".ts", ".tsx"]),
    regex: /\bstyle=\{\{/g,
  },
  {
    id: "gradient",
    label: "Gradient (linear/radial/conic/bg-gradient-*)",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /(?:linear-gradient|radial-gradient|conic-gradient|\bbg-gradient-[a-z-]+\b|\bbg-linear-[a-z-]+\b)/g,
  },
  {
    id: "disallowed-font-weight",
    label: "Disallowed font weight (font-bold/font-light/font-thin)",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /\bfont-(?:bold|light|thin|extralight|extrabold|black)\b/g,
  },
  {
    id: "purple-violet",
    label: "Purple/Violet/Lavender color token",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /\b(?:purple|violet)(?:-\d{2,3})?\b|\b(?:text|bg|border|ring|fill|stroke)-lav\b|--accent-lavender|--lav\b/gi,
  },
  {
    id: "hardcoded-color",
    label: "Hardcoded #hex or rgb()/rgba() color",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(/g,
  },
  {
    id: "emoji",
    label: "Emoji character",
    extensions: new Set([".ts", ".tsx", ".css"]),
    regex: /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu,
  },
];

const OVERRIDE_COMPONENTS = new Set([
  "Alert",
  "Badge",
  "Button",
  "Card",
  "DialogContent",
  "DropdownMenuTrigger",
  "Input",
  "InputGroup",
  "InputGroupAddon",
  "InputGroupButton",
  "InputGroupInput",
  "InputGroupText",
  "InputGroupTextarea",
  "PopoverTrigger",
  "SelectTrigger",
  "Textarea",
  "Toggle",
  "ToggleGroup",
  "ToggleGroupItem",
]);

const EXTRA_RULES = [
  { id: "handwritten-card-shell", label: "Handwritten card shell (rounded-* + border + bg-card/bg-background)" },
  { id: "component-override", label: "Component appearance override (border-0/shadow-none/ring-0/rounded-full)" },
  { id: "disallowed-shadow", label: "Disallowed shadow utility or box-shadow (only verbatim Pine ui shadows allowed)" },
];

// Exact shadow utilities present verbatim in Pine 2f42823d (client/THIRD_PARTY_NOTICES.md).
const PINE_UI_SHADOW_WHITELIST = new Map([
  ["src/components/ui/sheet.tsx", new Set(["shadow-lg"])],
  [
    "src/components/ui/sidebar.tsx",
    new Set([
      "shadow-sm",
      "shadow-[0_0_0_1px_var(--sidebar-border)]",
      "shadow-[0_0_0_1px_var(--sidebar-accent)]",
    ]),
  ],
  ["src/components/ui/popover.tsx", new Set(["shadow-md"])],
  ["src/components/ui/dropdown-menu.tsx", new Set(["shadow-md", "shadow-lg"])],
  ["src/components/ui/select.tsx", new Set(["shadow-md"])],
  ["src/components/ui/context-menu.tsx", new Set(["shadow-lg", "shadow-md"])],
]);

const SHADOW_UTILITY_REGEX = /(?<![-\w])(?:[\w-]+:)?(shadow(?:-(?:2xs|xs|sm|md|lg|xl|2xl|inner|\[[^\]]+\]))?)(?![-\w])/g;
const CSS_BOX_SHADOW_REGEX = /\bbox-shadow\s*:\s*([^;}\n]+)/g;

function scanDisallowedShadows(clean, relFile, ext, findings) {
  const allowed = PINE_UI_SHADOW_WHITELIST.get(relFile);
  const lines = clean.split(/\r?\n/);

  for (let lineIdx = 0; lineIdx < lines.length; lineIdx += 1) {
    const line = lines[lineIdx];

    SHADOW_UTILITY_REGEX.lastIndex = 0;
    let match;
    while ((match = SHADOW_UTILITY_REGEX.exec(line)) !== null) {
      const token = match[1];
      if (token === "shadow-none") continue;
      // Ignore JS/TS identifiers/strings that are clearly not Tailwind classes (e.g. "box-shadow" already handled,
      // or CSS transition-[color,box-shadow] which has a leading hyphen caught by (?<![-\w]), or text-shadow).
      const beforeIdx = match.index - 1;
      const beforeChar = beforeIdx >= 0 ? line[beforeIdx] : "";
      if (beforeChar === ".") continue;
      // Bare "shadow" (no suffix): only flag inside Tailwind className/cva/cn/@apply or multi-token class strings,
      // avoiding false positives on dictionary/schema keys such as `"shadow"` in FORBIDDEN_STYLE_KEYS.
      if (token === "shadow") {
        const afterChar = line[match.index + match[0].length] ?? "";
        if (afterChar === ":" || afterChar === "(" || afterChar === "=" || afterChar === ",") continue;
        if (ext === ".css" && !line.includes("@apply")) continue;
        const looksLikeClassList =
          /\b(?:className|cva|cn)\b/.test(line)
          || /["'`][^"'`]*\s+shadow(?:\s|["'`])|["'`]shadow\s+[^"'`]*["'`]/.test(line);
        if (ext !== ".css" && !looksLikeClassList) continue;
      }
      if (allowed?.has(token)) continue;
      findings.push({
        file: relFile,
        line: lineIdx + 1,
        rule: "disallowed-shadow",
        match: match[0],
      });
    }

    if (ext === ".css") {
      CSS_BOX_SHADOW_REGEX.lastIndex = 0;
      let cssMatch;
      while ((cssMatch = CSS_BOX_SHADOW_REGEX.exec(line)) !== null) {
        const value = cssMatch[1].trim().toLowerCase();
        if (value === "none" || value === "none !important" || value === "initial" || value === "unset") {
          continue;
        }
        findings.push({
          file: relFile,
          line: lineIdx + 1,
          rule: "disallowed-shadow",
          match: cssMatch[0].trim(),
        });
      }
    }
  }
}

function stripCommentsPreservingLines(source) {
  let out = "";
  let inBlockComment = false;
  for (let i = 0; i < source.length; i += 1) {
    const ch = source[i];
    const next = source[i + 1];
    if (inBlockComment) {
      if (ch === "*" && next === "/") {
        inBlockComment = false;
        out += "  ";
        i += 1;
      } else {
        out += ch === "\n" ? "\n" : " ";
      }
      continue;
    }
    if (ch === "/" && next === "*") {
      inBlockComment = true;
      out += "  ";
      i += 1;
      continue;
    }
    if (ch === "/" && next === "/" && (i === 0 || /\s/.test(source[i - 1]))) {
      while (i < source.length && source[i] !== "\n") {
        out += " ";
        i += 1;
      }
      if (i < source.length && source[i] === "\n") {
        out += "\n";
      }
      continue;
    }
    out += ch;
  }
  return out;
}

function lineNumberAt(text, index) {
  let line = 1;
  for (let i = 0; i < index; i += 1) {
    if (text[i] === "\n") line += 1;
  }
  return line;
}

function scanJsxClassNameShells(clean, relFile, findings) {
  // Scan className="..." / className='...' / className={`...`} / className={cn(...)} across lines.
  const classAttrRegex = /\bclassName\s*=\s*(?:"([^"]*)"|'([^']*)'|\{(`[^`]*`|cn\([\s\S]*?\))\})/g;
  let match;
  while ((match = classAttrRegex.exec(clean)) !== null) {
    const value = match[1] ?? match[2] ?? match[3] ?? "";
    if (
      /\brounded(?:-[a-zA-Z0-9[\]-]+)?\b/.test(value)
      && /\bborder\b/.test(value)
      && /\bbg-(?:card|background)\b/.test(value)
    ) {
      findings.push({
        file: relFile,
        line: lineNumberAt(clean, match.index),
        rule: "handwritten-card-shell",
        match: value.replace(/\s+/g, " ").trim().slice(0, 80),
      });
    }
  }
}

function findJsxOpeningTagEnd(source, startIndex) {
  let depth = 0;
  let quote = null;
  for (let i = startIndex; i < source.length; i += 1) {
    const ch = source[i];
    if (quote) {
      if (ch === "\\" && i + 1 < source.length) {
        i += 1;
        continue;
      }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") {
      quote = ch;
      continue;
    }
    if (ch === "{") {
      depth += 1;
      continue;
    }
    if (ch === "}") {
      if (depth > 0) depth -= 1;
      continue;
    }
    if (ch === ">" && depth === 0) {
      return i;
    }
  }
  return -1;
}

function scanComponentOverrides(clean, relFile, findings) {
  const tagRegex = /<([A-Z][A-Za-z0-9]*)\b/g;
  let tagMatch;
  while ((tagMatch = tagRegex.exec(clean)) !== null) {
    const tagName = tagMatch[1];
    if (!OVERRIDE_COMPONENTS.has(tagName)) continue;
    const tagEnd = findJsxOpeningTagEnd(clean, tagMatch.index + tagMatch[0].length);
    if (tagEnd === -1) continue;
    const attrs = clean.slice(tagMatch.index, tagEnd + 1);
    const overrideRegex = /(?:[\w-]+:)?(?:border-0|shadow-none|ring-0)\b|\brounded-full\b/g;
    let ov;
    while ((ov = overrideRegex.exec(attrs)) !== null) {
      // Pine Composer.tsx:628,786,796 uses rounded-full on icon-only InputGroupButton (attach/send/stop).
      if (
        ov[0] === "rounded-full"
        && tagName === "InputGroupButton"
        && /\bsize\s*=\s*["']icon-(?:xs|sm)["']/.test(attrs)
      ) {
        continue;
      }
      findings.push({
        file: relFile,
        line: lineNumberAt(clean, tagMatch.index + ov.index),
        rule: "component-override",
        match: `<${tagName}> ${ov[0]}`,
      });
    }
  }
}

function isUiPrimitiveFile(filePath) {
  return filePath === uiDir || filePath.startsWith(uiDir + path.sep);
}

function collectFiles(dir, { includeUi = false } = {}, out = []) {
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    if (!includeUi && isUiPrimitiveFile(full)) continue;
    const st = statSync(full);
    if (st.isDirectory()) {
      collectFiles(full, { includeUi }, out);
    } else if (SCAN_EXTENSIONS.has(path.extname(entry))) {
      out.push(full);
    }
  }
  return out;
}

// Narrow per-file rule exemptions for math/palette engines and genuinely dynamic runtime CSS vars.
const FILE_RULE_EXEMPTIONS = new Map([
  // Color palette derivation engine (RGB/hex parsing, mixing & WCAG contrast for 38 Lotion themes;
  // sibling of src/lotionThemesData.ts).
  ["src/lotionThemes.ts", new Set(["hardcoded-color"])],
  // WCAG luminance contrast math (#09090b / #ffffff) for dynamic hexagon mascot eyes.
  ["src/avatarMetrics.ts", new Set(["hardcoded-color"])],
  // Dynamic runtime CSS custom properties (--avatar-size, --ring-width, --ring-gap, --badge-size,
  // --avatar-color) derived from numeric size/color props on <Avatar>.
  ["src/ui.tsx", new Set(["inline-style"])],
  // Continuous user-draggable sidebar resize width (--left-w: `${sidebarWidth}px`, 220-320px).
  ["src/App.tsx", new Set(["inline-style"])],
  // Pine upstream CodeBlockContent dynamic CSS counterReset (`line ${startLine - 1}`) for line numbers.
  ["src/components/ai-elements/code-block.tsx", new Set(["inline-style"])],
]);

function scanFile(filePath) {
  const ext = path.extname(filePath);
  const raw = readFileSync(filePath, "utf8");
  const clean = stripCommentsPreservingLines(raw);
  const lines = clean.split(/\r?\n/);
  const relFile = path.relative(clientRoot, filePath).replaceAll("\\", "/");
  const findings = [];

  if (isUiPrimitiveFile(filePath)) {
    scanDisallowedShadows(clean, relFile, ext, findings);
    return findings;
  }

  let inCssTokenBlock = false;
  let cssTokenBraceDepth = 0;

  for (let lineIdx = 0; lineIdx < lines.length; lineIdx += 1) {
    const line = lines[lineIdx];
    if (relFile === "src/index.css") {
      if (!inCssTokenBlock && /^\s*(?::root\b|\.dark\b)/.test(line)) {
        inCssTokenBlock = true;
        cssTokenBraceDepth = 0;
      }
      if (inCssTokenBlock) {
        for (const ch of line) {
          if (ch === "{") cssTokenBraceDepth += 1;
          else if (ch === "}") cssTokenBraceDepth -= 1;
        }
      }
    }

    for (const rule of RULES) {
      if (!rule.extensions.has(ext)) continue;
      if (FILE_RULE_EXEMPTIONS.get(relFile)?.has(rule.id)) continue;
      if (rule.id === "hardcoded-color") {
        if (relFile === "src/lotionThemesData.ts") continue;
        if (relFile === "src/index.css" && inCssTokenBlock) continue;
      }
      if (
        rule.id === "gradient"
        && relFile === "src/index.css"
        && /\bmask-image\s*:\s*linear-gradient\b/.test(line)
      ) {
        continue;
      }
      rule.regex.lastIndex = 0;
      let match;
      while ((match = rule.regex.exec(line)) !== null) {
        // Pine user bubbles use rounded-2xl (fidelity review #9).
        if (
          rule.id === "arbitrary-radius"
          && match[0] === "rounded-2xl"
          && (relFile === "src/components/ai-elements/bubble.tsx" || relFile === "src/chatBubbles.ts")
        ) {
          continue;
        }
        findings.push({
          file: relFile,
          line: lineIdx + 1,
          rule: rule.id,
          match: match[0],
        });
      }
    }

    if (relFile === "src/index.css" && inCssTokenBlock && cssTokenBraceDepth <= 0 && line.includes("}")) {
      inCssTokenBlock = false;
    }
  }

  scanDisallowedShadows(clean, relFile, ext, findings);
  if (ext === ".ts" || ext === ".tsx") {
    scanJsxClassNameShells(clean, relFile, findings);
  }
  if (ext === ".tsx") {
    scanComponentOverrides(clean, relFile, findings);
  }

  return findings;
}

const args = process.argv.slice(2);
const strict = args.includes("--strict");
const jsonMode = args.includes("--json");
const targetArgs = args.filter(arg => !arg.startsWith("--"));

const files = targetArgs.length > 0
  ? targetArgs.map(arg => path.resolve(clientRoot, arg))
  : collectFiles(srcRoot, { includeUi: true });

const ALL_RULE_DEFS = [...RULES, ...EXTRA_RULES];
const allFindings = [];
const byFile = new Map();
const byRule = new Map(ALL_RULE_DEFS.map(r => [r.id, 0]));

for (const file of files.sort()) {
  const findings = scanFile(file);
  if (findings.length > 0) {
    const rel = path.relative(clientRoot, file).replaceAll("\\", "/");
    byFile.set(rel, findings);
    for (const f of findings) {
      allFindings.push(f);
      byRule.set(f.rule, (byRule.get(f.rule) ?? 0) + 1);
    }
  }
}

if (jsonMode) {
  console.log(JSON.stringify({
    scannedFiles: files.length,
    totalViolations: allFindings.length,
    byRule: Object.fromEntries(byRule),
    byFile: Object.fromEntries([...byFile.entries()].map(([k, v]) => [k, v.length])),
    findings: allFindings,
  }, null, 2));
} else {
  console.log(`UI Lint scanned ${files.length} files (including shadow audit on src/components/ui): ${allFindings.length} violations in ${byFile.size} files`);
  console.log("\nBy rule:");
  for (const rule of ALL_RULE_DEFS) {
    console.log(`  ${rule.id.padEnd(24)} ${byRule.get(rule.id) ?? 0}`);
  }
  if (byFile.size > 0) {
    console.log("\nBy file:");
    const sortedFiles = [...byFile.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
    for (const [file, items] of sortedFiles) {
      console.log(`  ${String(items.length).padStart(4)}  ${file}`);
    }
  }
  if (targetArgs.length > 0 && allFindings.length > 0) {
    console.log("\nDetails:");
    for (const f of allFindings) {
      console.log(`  ${f.file}:${f.line} [${f.rule}] ${f.match}`);
    }
  }
}

if (strict && allFindings.length > 0) {
  process.exitCode = 1;
}
