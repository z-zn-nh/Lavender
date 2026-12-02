import type { MailSourceStatus } from "./api";

export function mailConnectorState(source: MailSourceStatus | null) {
  const authorization = source?.authorization;
  const connected = source?.enabled === true && authorization === "authorized";
  switch (authorization) {
    case "authorized": {
      const label = !connected ? "连接状态未知" : source.status === "backoff" ? "已连接 · 等待重试"
        : source.status === "failed" ? "已连接 · 轮询失败" : "已连接";
      return { label, connected, authorizing: false, canAuthorize: false, canRevoke: connected };
    }
    case "authorizing":
      return { label: "等待浏览器授权", connected: false, authorizing: true, canAuthorize: false, canRevoke: true };
    case "unauthorized":
    case "reauthorization_required":
    case "authorization_failed":
      return { label: authorization === "reauthorization_required" ? "需要重新授权"
        : authorization === "authorization_failed" ? "授权失败" : "未连接",
      connected: false, authorizing: false, canAuthorize: true, canRevoke: false };
    case "unconfigured":
      return { label: "Core 未配置 Gmail", connected: false, authorizing: false, canAuthorize: false, canRevoke: true };
    case "storage_error":
      return { label: "凭据存储异常", connected: false, authorizing: false, canAuthorize: false, canRevoke: true };
    default:
      return { label: "状态未知", connected: false, authorizing: false, canAuthorize: false, canRevoke: false };
  }
}
