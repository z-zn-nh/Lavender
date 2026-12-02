import type { ThreadDiffFile } from "./api";

export function diffContentLabel(content: ThreadDiffFile["content"]): string {
  switch (content) {
    case "text": return "文本差异";
    case "binary": return "二进制文件（不显示内容）";
    case "omitted": return "文件过大或结果已截断";
    case "metadata": return "仅检测到文件变化";
  }
}

export function diffChangeLabel(change: ThreadDiffFile["change"]): string {
  switch (change) {
    case "added": return "新增";
    case "deleted": return "删除";
    case "modified": return "修改";
    case "untracked": return "未跟踪（不读取内容）";
  }
}
