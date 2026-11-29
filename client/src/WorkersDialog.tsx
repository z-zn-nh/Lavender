import { useState } from "react";
import { Pause, Play } from "lucide-react";
import type { WorkerKind, WorkerStatusView } from "./api";
import type { ResourceErrorInfo } from "./useWorkspace";
import { errorText } from "./workspaceModel";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const WORKER_KIND_LABELS: Record<WorkerKind, string> = {
  async: "异步",
  schedule: "定时",
  subscribe: "订阅",
};

const WORKER_STATUS_LABELS: Record<string, string> = {
  active: "已启用",
  enabled: "已启用",
  running: "运行中",
  paused: "已暂停",
  disabled: "已停用",
};

const RUN_STATUS_LABELS: Record<string, string> = {
  pending: "排队中",
  running: "进行中",
  delivered: "已送达",
  stuck: "卡住",
  failed: "失败",
  cancelled: "已取消",
};

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function WorkersDialog({
  open,
  onOpenChange,
  workers,
  activeCount,
  loadError = null,
  onRetry,
  onPauseWorker,
  onResumeWorker,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workers: WorkerStatusView[];
  activeCount: number;
  loadError?: ResourceErrorInfo | null;
  onRetry?: () => void;
  onPauseWorker: (workerId: string) => Promise<WorkerStatusView>;
  onResumeWorker: (workerId: string) => Promise<WorkerStatusView>;
}) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  async function handleToggle(worker: WorkerStatusView) {
    if (busyId !== null) return;
    setBusyId(worker.id);
    setActionError(null);
    try {
      if (worker.status === "paused") {
        await onResumeWorker(worker.id);
      } else {
        await onPauseWorker(worker.id);
      }
    } catch (exc) {
      setActionError(errorText(exc));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[min(36rem,82dvh)] max-w-[540px] gap-4 overflow-y-auto p-6">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <span>后台 Worker</span>
            <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--sidebar-hover)] px-2 py-0.5 text-xs font-normal tabular-nums text-muted-foreground">
              <span
                aria-hidden="true"
                className="size-1.5 rounded-full"
                style={{ backgroundColor: activeCount > 0 ? "var(--status-running)" : "var(--status-idle)" }}
              />
              {activeCount} 活跃
            </span>
          </DialogTitle>
          <DialogDescription>
            只读查看后台 Worker 与最新运行状态，支持暂停或恢复。
          </DialogDescription>
        </DialogHeader>

        {loadError && (
          <div
            role="alert"
            className="flex items-center justify-between gap-2 rounded-md border border-border bg-[var(--status-error-soft)] px-3 py-2 text-xs text-[var(--status-error)]"
          >
            <span className="min-w-0 flex-1 break-words">
              {loadError.restrictedLocal ? "仅本地受信任访问可查看后台 Worker：" : "后台 Worker 列表同步失败："}
              {loadError.message}
              {workers.length > 0 ? "（当前展示上次缓存数据）" : ""}
            </span>
            {onRetry && (
              <button
                type="button"
                onClick={() => onRetry()}
                className="shrink-0 underline underline-offset-2"
              >
                重试
              </button>
            )}
          </div>
        )}

        {actionError && (
          <p role="alert" className="rounded-md bg-[var(--status-error-soft)] px-3 py-2 text-xs text-[var(--status-error)]">
            {actionError}
          </p>
        )}

        {workers.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border px-4 py-8 text-center text-sm text-muted-foreground">
            {loadError
              ? (loadError.restrictedLocal ? "当前访问受限，无法读取后台 Worker（403）" : "后台 Worker 加载失败，请重试")
              : "暂无后台 Worker"}
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            {workers.map((worker) => {
              const isPaused = worker.status === "paused";
              const isBusy = busyId === worker.id;
              const kindLabel = WORKER_KIND_LABELS[worker.kind] ?? worker.kind;
              const statusLabel = WORKER_STATUS_LABELS[worker.status] ?? worker.status;
              const latestRunLabel = worker.latest_run
                ? `${RUN_STATUS_LABELS[worker.latest_run.status] ?? worker.latest_run.status} · ${formatTime(worker.latest_run.created_at)}`
                : "暂无运行记录";

              return (
                <div
                  key={worker.id}
                  className="flex items-center justify-between gap-3 rounded-[10px] border border-border bg-card px-3.5 py-2.5"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span
                        aria-hidden="true"
                        className="size-2 shrink-0 rounded-full"
                        style={{
                          backgroundColor: worker.active
                            ? "var(--status-running)"
                            : isPaused
                              ? "var(--status-attention)"
                              : "var(--status-idle)",
                        }}
                      />
                      <span className="truncate text-[13px] font-medium text-foreground">
                        {worker.executor}
                      </span>
                      <span className="shrink-0 rounded bg-secondary px-1.5 py-0.5 text-[11px] text-secondary-foreground">
                        {kindLabel}
                      </span>
                      <span className="shrink-0 text-[11px] text-muted-foreground">
                        {statusLabel}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-muted-foreground">
                      <span className="truncate">输出：{worker.output_target}</span>
                      <span aria-hidden="true">·</span>
                      <span className="tabular-nums">{latestRunLabel}</span>
                    </div>
                  </div>

                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busyId !== null}
                    onClick={() => void handleToggle(worker)}
                    className="h-7 shrink-0 gap-1 px-2.5 text-xs"
                  >
                    {isPaused ? (
                      <>
                        <Play className="size-3" strokeWidth={1.75} />
                        <span>{isBusy ? "恢复中…" : "恢复"}</span>
                      </>
                    ) : (
                      <>
                        <Pause className="size-3" strokeWidth={1.75} />
                        <span>{isBusy ? "暂停中…" : "暂停"}</span>
                      </>
                    )}
                  </Button>
                </div>
              );
            })}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
