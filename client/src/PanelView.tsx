import { useCallback, useEffect, useRef, useState } from "react";
import { Newspaper, RefreshCw, ShieldAlert, Sparkles } from "lucide-react";
import type { RssPanelResponse } from "./api";
import { ApiError, getPanel } from "./api";
import type { ResourceErrorInfo } from "./useWorkspace";
import { errorText } from "./workspaceModel";
import { Button } from "@/components/ui/button";

function formatItemTime(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function PanelView({
  panelId,
  cachedPanel,
  listError = null,
  hasTopBanner = false,
  onRetryList,
  onAskRouter,
}: {
  panelId: string;
  cachedPanel: RssPanelResponse | null;
  listError?: ResourceErrorInfo | null;
  hasTopBanner?: boolean;
  onRetryList?: () => void;
  onAskRouter: (draftText: string) => void;
}) {
  const [panel, setPanel] = useState<RssPanelResponse | null>(cachedPanel);
  const [loading, setLoading] = useState(!cachedPanel);
  const [loadError, setLoadError] = useState<ResourceErrorInfo | null>(null);
  const fetchSeqRef = useRef(0);

  useEffect(() => {
    setPanel(cachedPanel);
  }, [cachedPanel, panelId]);

  const loadPanel = useCallback(async () => {
    const seq = ++fetchSeqRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const fresh = await getPanel(panelId);
      if (fetchSeqRef.current !== seq) return;
      setPanel(fresh);
    } catch (exc) {
      if (fetchSeqRef.current !== seq) return;
      const status = exc instanceof ApiError ? exc.status : null;
      setLoadError({
        status,
        restrictedLocal: status === 403,
        message: status === 403
          ? "仅本地受信任访问可读取面板内容（HTTP 403）。"
          : errorText(exc),
      });
    } finally {
      if (fetchSeqRef.current === seq) {
        setLoading(false);
      }
    }
  }, [panelId]);

  useEffect(() => {
    void loadPanel();
  }, [loadPanel]);

  const items = panel?.items ?? [];
  const activeError = loadError ?? listError;

  return (
    <section
      aria-label="R 的产出现在面板"
      className={`view-enter flex min-h-0 min-w-0 flex-col overflow-y-auto px-6 pb-8 ${hasTopBanner ? "pt-3" : "pt-[calc(var(--titlebar-h)+16px)]"}`}
    >
      <div className="mx-auto flex w-full max-w-[760px] flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-[12px] border border-border bg-card px-4 py-3">
          <div className="flex min-w-0 items-center gap-3">
            <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-[var(--sidebar-hover)] text-foreground">
              <Newspaper className="size-[18px]" strokeWidth={1.75} />
            </span>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h2 className="truncate text-[14px] font-medium text-foreground">
                  RSS 订阅面板 · {panel?.id ?? panelId}
                </h2>
                <span
                  className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium"
                  style={{
                    backgroundColor: panel?.enabled ? "var(--status-running-soft)" : "var(--sidebar-hover)",
                    color: panel?.enabled ? "var(--status-running)" : "var(--sidebar-muted)",
                  }}
                >
                  {panel?.enabled ? "已启用" : "已停用"}
                </span>
              </div>
              <p className="mt-0.5 truncate text-xs text-muted-foreground tabular-nums">
                维护 Worker：{panel?.worker_id ?? "—"} · 共 {items.length} 条记录 · 只读面板
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={loading}
              onClick={() => void loadPanel()}
              className="h-8 gap-1.5 px-2.5 text-xs text-muted-foreground hover:text-foreground"
            >
              <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} strokeWidth={1.75} />
              <span>刷新</span>
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() =>
                onAskRouter(`请帮我整理 RSS 面板（${panel?.id ?? panelId}）的最新内容并给出重点摘要。`)
              }
              className="h-8 gap-1.5 rounded-full px-3.5 text-xs"
            >
              <Sparkles className="size-3.5" strokeWidth={1.75} />
              <span>让 R 整理此面板</span>
            </Button>
          </div>
        </div>

        {activeError && (
          <div
            role="alert"
            className="flex items-center justify-between gap-2 rounded-lg border border-border bg-[var(--status-error-soft)] px-4 py-2.5 text-xs text-[var(--status-error)]"
          >
            <span className="min-w-0 flex-1 break-words">
              {activeError.message}
              {items.length > 0 ? "（当前展示上次缓存内容）" : ""}
            </span>
            <button
              type="button"
              onClick={() => {
                void loadPanel();
                onRetryList?.();
              }}
              className="shrink-0 underline underline-offset-2"
            >
              重试
            </button>
          </div>
        )}

        {items.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-border px-6 py-12 text-center">
            <p className="text-sm font-medium text-foreground">
              {loading
                ? "正在加载面板内容…"
                : activeError
                  ? (activeError.restrictedLocal ? "当前访问受限，无法读取面板（403）" : "面板内容加载失败")
                  : "暂无面板条目"}
            </p>
            <p className="mt-1 text-xs text-muted-foreground">
              {activeError
                ? "请确认本地服务连接正常后点击重试。"
                : "后台 Worker 同步并提交新内容后，只读条目会显示在这里。"}
            </p>
          </div>
        ) : (
          <ul className="flex flex-col gap-2">
            {items.map((item) => (
              <li
                key={`${item.source_event_id}-${item.received_at}`}
                className="flex flex-col gap-1.5 rounded-[10px] border border-border bg-card px-4 py-3"
              >
                <div className="flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
                  <span className="inline-flex items-center gap-1 rounded bg-[var(--status-attention-soft)] px-1.5 py-0.5 font-medium text-[var(--status-attention)]">
                    <ShieldAlert className="size-3" strokeWidth={1.75} />
                    <span>外部来源 · {item.trust}</span>
                  </span>
                  <time dateTime={item.received_at} className="tabular-nums">
                    {formatItemTime(item.received_at)}
                  </time>
                </div>
                <p className="break-words text-[13.5px] leading-snug text-foreground">
                  {item.title}
                </p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
