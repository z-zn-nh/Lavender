import { useRef, useState } from "react";
import type { WorkerKind, WorkerRunStatus, WorkerStatusView } from "./api";
import type { ResourceErrorInfo } from "./useWorkspace";
import { projectWorkerPanel } from "./threadContextModel";
import { Alert, AlertAction, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Empty, EmptyDescription } from "@/components/ui/empty";
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Skeleton } from "@/components/ui/skeleton";

const KIND_LABELS: Record<WorkerKind, string> = { async: "异步", schedule: "定时", subscribe: "订阅" };
const RUN_LABELS: Record<WorkerRunStatus, string> = {
  pending: "排队中", running: "进行中", delivered: "已送达", stuck: "卡住", failed: "失败", cancelled: "已取消",
};

function registrationStatus(status: string | null) {
  switch (status) {
    case "open":
    case "active":
    case "enabled":
    case "running": return { label: "已启用", action: "pause" as const };
    case "paused": return { label: "已暂停", action: "resume" as const };
    case "archived":
    case "disabled": return { label: "已停用", action: null };
    default: return { label: "状态未知", action: null };
  }
}

type WorkerAction = "pause" | "resume";

export default function WorkersDialog({
  open, onOpenChange, workers, activeCount, loading = false, loadError = null,
  onRetry, onPauseWorker, onResumeWorker,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workers: WorkerStatusView[];
  activeCount: number;
  loading?: boolean;
  loadError?: ResourceErrorInfo | null;
  onRetry: () => Promise<void>;
  onPauseWorker: (workerId: string) => Promise<WorkerStatusView>;
  onResumeWorker: (workerId: string) => Promise<WorkerStatusView>;
}) {
  const { activeCount: count, workers: rows } = projectWorkerPanel({ workers, active_count: activeCount });
  const inFlight = useRef(false);
  const [busy, setBusy] = useState<{ id: string; action: WorkerAction } | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function runAction(action: WorkerAction | "retry", id = "") {
    if (inFlight.current) return;
    inFlight.current = true;
    setError(null);
    if (action === "retry") setRetrying(true);
    else setBusy({ id, action });
    try {
      if (action === "retry") await onRetry();
      else if (action === "resume") await onResumeWorker(id);
      else await onPauseWorker(id);
    } catch {
      // The visible rows always come from the last successful Core snapshot.
      setError(action === "retry" ? "刷新失败，请重试。" : action === "resume" ? "恢复失败，请重试。" : "暂停失败，请重试。");
    } finally {
      inFlight.current = false;
      setBusy(null);
      setRetrying(false);
    }
  }

  const pending = busy !== null || retrying;
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent showCloseButton={false} className="max-h-144 overflow-y-auto scrollbar-thin sm:max-w-md">
      <DialogHeader>
        <div className="flex items-center justify-between gap-2">
          <DialogTitle>后台 Worker</DialogTitle>
          {count !== null && (!loading || rows.length > 0) && (!loadError || rows.length > 0) && (
            <Badge variant="secondary" role="status">{count} 活跃</Badge>
          )}
        </div>
        <DialogDescription>查看后台 Worker 与最新运行状态；暂停不会终止正在运行的任务。</DialogDescription>
      </DialogHeader>
      {loadError && <Alert variant="destructive">
        <AlertTitle>{loadError.restrictedLocal ? "仅本地受信任访问可查看后台 Worker" : "后台 Worker 列表同步失败"}</AlertTitle>
        {rows.length > 0 && <AlertDescription>当前展示上次缓存的数据。</AlertDescription>}
        <AlertAction>
          <Button type="button" size="xs" variant="outline" disabled={pending} onClick={() => void runAction("retry")}>
            {retrying ? "重试中…" : "重试"}
          </Button>
        </AlertAction>
      </Alert>}
      {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
      {rows.length === 0 && (loading && !loadError
        ? <Skeleton role="status" aria-label="正在加载后台 Worker" className="h-14 w-full" />
        : !loadError && <Empty className="py-6"><EmptyDescription>暂无后台 Worker</EmptyDescription></Empty>)}
      {rows.length > 0 && <ScrollArea>
        <ItemGroup aria-label="后台 Worker 列表" className="gap-2">
          {rows.map(worker => {
            const status = registrationStatus(worker.status);
            const action = status.action;
            const rowBusy = busy?.id === worker.id;
            const run = worker.latestRun;
            return <Item key={worker.id} role="listitem" variant="outline" size="sm" aria-busy={rowBusy}>
              <ItemContent>
                <div className="flex flex-wrap items-center gap-1.5">
                  <ItemTitle>{worker.executor ?? "未知执行器"}</ItemTitle>
                  {worker.kind && <Badge variant="outline">{KIND_LABELS[worker.kind]}</Badge>}
                  <Badge variant={worker.active ? "default" : "secondary"}>{status.label}</Badge>
                  {worker.active && <Badge variant="outline">有排队或运行</Badge>}
                </div>
                {worker.outputTarget && <ItemDescription>输出：{worker.outputTarget}</ItemDescription>}
                <ItemDescription className="tabular-nums">{run ? `最近运行：${RUN_LABELS[run.status]}${run.createdAt ? ` · ${new Date(run.createdAt).toLocaleString("zh-CN")}` : ""}` : "暂无运行记录"}</ItemDescription>
              </ItemContent>
              {action && <ItemActions>
                <Button type="button" size="sm" variant="outline" disabled={pending}
                  onClick={() => void runAction(action, worker.id)}>
                  {rowBusy ? (busy.action === "resume" ? "恢复中…" : "暂停中…") : action === "resume" ? "恢复" : "暂停"}
                </Button>
              </ItemActions>}
            </Item>;
          })}
        </ItemGroup>
      </ScrollArea>}
      <DialogFooter>
        <DialogClose asChild><Button type="button" variant="ghost">关闭</Button></DialogClose>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
