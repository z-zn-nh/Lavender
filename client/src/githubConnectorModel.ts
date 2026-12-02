import type { GitHubBindingRequest, GitHubSourceStatus } from "./api";

export function githubStatusLabel(status: GitHubSourceStatus): string {
  if (!status.enabled) return status.reason === "invalid_token_config" ? "配置无效" : "未配置";
  switch (status.status) {
    case "idle": return "等待首次轮询";
    case "baseline": return "正常 · 已建立基线";
    case "processed":
    case "unchanged": return "正常";
    case "backoff": return "限流或暂被拒绝 · 等待重试";
    case "interrupted": return "轮询未完成";
    case "failed": return "轮询失败";
    default: return "状态未知";
  }
}

export function githubBindingRequest(
  threadId: string, taskId: string, targets: ReadonlyMap<string, unknown>,
): GitHubBindingRequest | null {
  const thread_id = threadId.trim();
  return /^[0-9]{1,32}$/.test(thread_id) && targets.has(taskId) ? { thread_id, task_id: taskId } : null;
}
