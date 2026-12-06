import { useCallback, useEffect, useRef, useState } from "react";
import { Newspaper, RefreshCw, ShieldAlert, Sparkles } from "lucide-react";
import type { RssPanelResponse } from "./api";
import { ApiError, getPanel } from "./api";
import type { ResourceErrorInfo } from "./useWorkspace";
import { errorText } from "./workspaceModel";
import { Alert, AlertAction, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";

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
      className={`view-enter scrollbar-thin flex min-h-0 min-w-0 flex-col overflow-y-auto px-6 pb-8 ${hasTopBanner ? "pt-3" : "pt-[calc(var(--titlebar-h)+16px)]"}`}
    >
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4">
        <Card size="sm">
          <CardHeader>
            <div className="flex min-w-0 items-center gap-3">
              <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted text-foreground">
                <Newspaper className="size-4" strokeWidth={1.75} />
              </span>
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <CardTitle className="truncate">
                    RSS 订阅面板 · {panel?.id ?? panelId}
                  </CardTitle>
                  <Badge variant={panel?.enabled ? "default" : "secondary"}>
                    {panel?.enabled ? "已启用" : "已停用"}
                  </Badge>
                </div>
                <CardDescription className="mt-0.5 truncate text-xs tabular-nums">
                  维护 Worker：{panel?.worker_id ?? "未绑定"} · 共 {items.length} 条记录 · 只读面板
                </CardDescription>
              </div>
            </div>
            <CardAction className="flex items-center gap-2">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                disabled={loading}
                onClick={() => void loadPanel()}
                className="text-muted-foreground hover:text-foreground"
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
              >
                <Sparkles className="size-3.5" strokeWidth={1.75} />
                <span>让 R 整理此面板</span>
              </Button>
            </CardAction>
          </CardHeader>
        </Card>

        {activeError && (
          <Alert variant="destructive">
            <AlertDescription className="break-words text-xs">
              {activeError.message}
              {items.length > 0 ? "（当前展示上次缓存内容）" : ""}
            </AlertDescription>
            <AlertAction>
              <Button
                type="button"
                variant="link"
                size="xs"
                onClick={() => {
                  void loadPanel();
                  onRetryList?.();
                }}
              >
                重试
              </Button>
            </AlertAction>
          </Alert>
        )}

        {items.length === 0 ? (
          loading ? (
            <div className="flex flex-col gap-2" role="status" aria-label="正在加载面板内容">
              <Skeleton className="h-16 w-full rounded-xl" />
              <Skeleton className="h-16 w-full rounded-xl" />
            </div>
          ) : (
            <Empty className="border py-12">
              <EmptyHeader>
                <EmptyTitle>
                  {activeError
                    ? (activeError.restrictedLocal ? "当前访问受限，无法读取面板（403）" : "面板内容加载失败")
                    : "暂无面板条目"}
                </EmptyTitle>
                <EmptyDescription className="text-xs">
                  {activeError
                    ? "请确认本地服务连接正常后点击重试。"
                    : "后台 Worker 同步并提交新内容后，只读条目会显示在这里。"}
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          )
        ) : (
          <ul className="flex flex-col gap-2">
            {items.map((item) => (
              <li key={`${item.source_event_id}-${item.received_at}`}>
                <Card size="sm">
                  <CardContent className="flex flex-col gap-1.5">
                    <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                      <Badge variant="outline">
                        <ShieldAlert className="size-3" strokeWidth={1.75} />
                        <span>外部来源 · {item.trust}</span>
                      </Badge>
                      <time dateTime={item.received_at} className="tabular-nums">
                        {formatItemTime(item.received_at)}
                      </time>
                    </div>
                    <p className="break-words text-sm leading-snug text-foreground">
                      {item.title}
                    </p>
                  </CardContent>
                </Card>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
