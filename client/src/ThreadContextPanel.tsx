import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Approval, ThreadApprovalView } from "./api";
import type { projectThreadContext } from "./threadContextModel";
import { taskStatusLabels } from "./workspaceModel";
import ThreadApprovalCard from "./ThreadApprovalCard";
import type { ThreadApprovalCardProps } from "./ThreadApprovalCard";
import { DiffBlock, DocumentPanel } from "./RightPanel";
import { Alert, AlertAction, AlertDescription } from "./components/ui/alert";
import { Badge } from "./components/ui/badge";
import { Button } from "./components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "./components/ui/card";
import { Item, ItemActions, ItemContent, ItemGroup, ItemTitle } from "./components/ui/item";
import { ScrollArea } from "./components/ui/scroll-area";
import { Separator } from "./components/ui/separator";
import { Sheet, SheetClose, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "./components/ui/sheet";
import { Skeleton } from "./components/ui/skeleton";

export const THREAD_CONTEXT_DRAWER_QUERY = "(max-width: 900px)";
const RUN_LABELS = { pending: "排队中", running: "运行中", delivered: "已完成", stuck: "卡住", failed: "失败", cancelled: "已取消" };
const ARTIFACT_LABELS = { image: "图片", pdf: "PDF", markdown: "Markdown", text: "文本", other: "文件" };

interface PanelProps {
  context: ReturnType<typeof projectThreadContext>;
  drawer: boolean;
  approvals: readonly (Approval | ThreadApprovalView)[];
  receipts: Readonly<Record<string, Approval | ThreadApprovalView>>;
  decisions: Readonly<Record<string, string>>;
  busy: Readonly<Record<string, boolean>>;
  reconcileFailed: ReadonlySet<string>;
  loading: boolean;
  loadFailed: boolean;
  hasMore: boolean;
  onRetry: () => void;
  onMore: () => void;
  onDecide: ThreadApprovalCardProps["onDecide"];
  onRefresh: ThreadApprovalCardProps["onRefreshState"];
  onAskRouter: ThreadApprovalCardProps["onAskRouter"];
  onOpenWorkers: () => void;
  onClose: () => void;
  onRestoreFocus: () => void;
}

export default function ThreadContextPanel({ context, drawer, approvals, receipts, decisions, busy, reconcileFailed,
  loading, loadFailed, hasMore, onRetry, onMore, onDecide, onRefresh, onAskRouter, onOpenWorkers, onClose, onRestoreFocus }: PanelProps) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const backRef = useRef<HTMLButtonElement>(null);
  const artifactButtons = useRef(new Map<string, HTMLButtonElement>());
  const returnToArtifact = useRef<string | null>(null);
  const [path, setPath] = useState<string | null>(null);
  const artifact = context?.artifacts.find(item => item.path === path);
  useEffect(() => { if (path && !artifact) setPath(null); }, [path, artifact]);
  useLayoutEffect(() => {
    if (artifact) backRef.current?.focus({ preventScroll: true });
    else if (returnToArtifact.current) {
      (artifactButtons.current.get(returnToArtifact.current) ?? closeRef.current)?.focus({ preventScroll: true });
      returnToArtifact.current = null;
    }
  }, [artifact?.path]);

  const title = "线程状态";
  const focusClose = (event: Event) => { event.preventDefault(); closeRef.current?.focus({ preventScroll: true }); };
  const restoreFocus = (event: Event) => { event.preventDefault(); onRestoreFocus(); };
  const close = <Button ref={closeRef} type="button" variant="ghost" size="sm" className="self-start" aria-label="关闭线程状态">关闭</Button>;
  const run = context?.latestRun;
  const content = <ScrollArea className="min-h-0 flex-1">
    <div className="flex flex-col gap-3 pr-1 pb-2">
      {artifact ? <>
        <Button ref={backRef} type="button" variant="ghost" size="xs" className="self-start" onClick={() => setPath(null)}>返回产物列表</Button>
        <Card size="sm">
          <CardHeader><CardTitle>{artifact.name}</CardTitle></CardHeader>
          <CardContent><DocumentPanel key={artifact.path} path={artifact.path} /></CardContent>
        </Card>
      </> : <>
        <Card size="sm">
          <CardHeader><CardTitle>{context ? context.name ?? "未命名线程" : "线程不可用"}</CardTitle></CardHeader>
          <CardContent><Badge variant="secondary" role="status">{context?.status === "waiting_user" ? "待确认" : context?.status ? taskStatusLabels[context.status] : "状态未知"}</Badge></CardContent>
        </Card>
        <Separator />
        <Card size="sm">
          <CardHeader><CardTitle>{run && !run.isCurrent ? "最近 Run" : "当前 Run"}</CardTitle>
            <CardDescription>{run?.createdAt ? new Date(run.createdAt).toLocaleString("zh-CN") : run ? null : "暂无运行记录"}</CardDescription>
          </CardHeader>
          {run && <CardContent><Badge variant="secondary" role="status">{RUN_LABELS[run.status]}</Badge></CardContent>}
        </Card>
        <Separator />
        <Card size="sm">
          <CardHeader><CardTitle>审批</CardTitle>{!loading && !loadFailed && approvals.length === 0 && <CardDescription>暂无审批</CardDescription>}</CardHeader>
          <CardContent className="flex flex-col gap-2">{approvals.map(approval => <ThreadApprovalCard key={approval.id} approval={approval} surface="thread" compact
            threadGoal={context?.name} threadCancelled={context?.status === "cancelled"} busy={busy[approval.id]}
            reconcileFailed={reconcileFailed.has(approval.id)} receipt={receipts[approval.id]} optimisticDecision={decisions[approval.id]}
            onDecide={onDecide} onRefreshState={onRefresh} onAskRouter={onAskRouter} renderDiff={diff => <DiffBlock diff={diff} />} />)}</CardContent>
        </Card>
        <Separator />
        <Card size="sm">
          <CardHeader><CardTitle>产物</CardTitle>
            {!loading && !loadFailed && !context?.artifacts.length && <CardDescription>暂无可预览产物</CardDescription>}
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            <ItemGroup>{context?.artifacts.map(item => <Item key={item.path} size="sm">
              <ItemContent><ItemTitle>{item.name}</ItemTitle><Badge variant="secondary">{ARTIFACT_LABELS[item.kind]}</Badge></ItemContent>
              <ItemActions><Button type="button" size="xs" variant="outline" aria-label={`打开 ${item.name}`}
                ref={button => { if (button) artifactButtons.current.set(item.path, button); else artifactButtons.current.delete(item.path); }}
                onClick={() => { returnToArtifact.current = item.path; setPath(item.path); }}>打开</Button></ItemActions>
            </Item>)}</ItemGroup>
            {hasMore && <Button type="button" variant="ghost" size="xs" disabled={loading} onClick={onMore}>加载更多</Button>}
          </CardContent>
        </Card>
        {loading && <Skeleton role="status" aria-label="正在同步线程详情" className="skeleton-wait h-16 w-full" />}
        {loadFailed && (
          <Alert variant="destructive">
            <AlertDescription className="text-xs">线程详情同步失败。</AlertDescription>
            <AlertAction>
              <Button type="button" variant="outline" size="xs" onClick={onRetry}>重试</Button>
            </AlertAction>
          </Alert>
        )}
        <Button type="button" variant="ghost" size="sm" className="self-start" onClick={onOpenWorkers}>查看后台</Button>
      </>}
    </div>
  </ScrollArea>;

  if (drawer) return <Sheet open onOpenChange={open => { if (!open) onClose(); }}>
    <SheetContent side="right" showCloseButton={false} onOpenAutoFocus={focusClose} onCloseAutoFocus={restoreFocus}>
      <SheetHeader><SheetTitle>{title}</SheetTitle><SheetDescription>运行、审批与产物</SheetDescription><SheetClose asChild>{close}</SheetClose></SheetHeader>
      <div className="flex min-h-0 flex-1 flex-col px-3 pb-3">{content}</div>
    </SheetContent>
  </Sheet>;
  return <aside aria-label={title} className="right-panel-enter flex h-full min-h-0 min-w-0 flex-col gap-3 border-l border-border bg-background p-3 pt-[var(--titlebar-h)]">
    <Card size="sm">
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>运行、审批与产物</CardDescription>
        <CardAction><Button ref={closeRef} type="button" variant="ghost" size="xs" aria-label="关闭线程状态"
          onClick={() => { onClose(); onRestoreFocus(); }}>关闭</Button></CardAction>
      </CardHeader>
    </Card>
    {content}
  </aside>;
}
