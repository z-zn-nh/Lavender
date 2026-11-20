/**
 * Pure helpers for the right-hand panel (TASK-23).
 *
 * Deliberately dependency-free so it can be unit-tested directly under
 * `node --experimental-strip-types` (see `tests/panel.test.mjs`).
 */

export type ArtifactKind = "image" | "pdf" | "markdown" | "text" | "other";

const IMAGE_EXT = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "avif"]);
const TEXT_EXT = new Set([
	"txt", "csv", "tsv", "json", "yaml", "yml", "toml", "ini", "log", "py", "ts", "tsx",
	"js", "jsx", "mjs", "cjs", "css", "html", "htm", "sh", "rs", "go", "java", "c", "h",
	"cpp", "rb", "sql",
]);

/** The basename of a workspace-relative path, for a panel title. */
export function artifactName(path: string): string {
	const clean = path.replace(/\\/g, "/").replace(/\/+$/, "");
	const parts = clean.split("/");
	return parts[parts.length - 1] || clean;
}

/** The file extension (lower-case, no dot) or an empty string. */
export function artifactExt(path: string): string {
	const name = artifactName(path);
	const dot = name.lastIndexOf(".");
	return dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
}

/** How the document panel should preview a file. */
export function artifactKind(path: string): ArtifactKind {
	const ext = artifactExt(path);
	if (IMAGE_EXT.has(ext)) return "image";
	if (ext === "pdf") return "pdf";
	if (ext === "md" || ext === "markdown" || ext === "mdx") return "markdown";
	if (TEXT_EXT.has(ext)) return "text";
	return "other";
}

export type DiffLineType = "add" | "del" | "hunk" | "context";

export interface DiffLine {
	type: DiffLineType;
	text: string;
}

/**
 * Splits a unified diff into displayable lines. The leading marker is kept so
 * the +/- column stays aligned, exactly like a patch.
 */
export function parseDiff(diff: string): DiffLine[] {
	if (!diff) return [];
	return diff.replace(/\r\n?/g, "\n").split("\n").map(line => {
		if (line.startsWith("@@")) return { type: "hunk", text: line };
		if (line.startsWith("+++") || line.startsWith("---")) return { type: "hunk", text: line };
		if (line.startsWith("+")) return { type: "add", text: line };
		if (line.startsWith("-")) return { type: "del", text: line };
		return { type: "context", text: line };
	});
}

/** Human readable label for an Inbox card kind. */
export function cardKindLabel(kind: string): string {
	switch (kind) {
		case "approval": return "审批";
		case "result": return "结果";
		case "connection": return "连接";
		case "error": return "出错";
		default: return "等你处理";
	}
}
